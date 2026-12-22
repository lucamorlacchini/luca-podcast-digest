import os
import re
import subprocess
import tempfile
import time

import imageio_ffmpeg
import requests

from podcast_digest.feeds import HEADERS

GROQ_TRANSCRIBE_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_MODEL = "whisper-large-v3-turbo"
GROQ_MAX_BYTES = 25 * 1024 * 1024
# How long to wait out a Groq rate limit before giving up on that episode.
MAX_RATE_LIMIT_WAIT_S = 120
# Waits before retrying a transient failure (Groq 5xx / 408 / 498 over capacity,
# network errors). 4 attempts over ~1 minute, then fall back to the show notes.
TRANSIENT_RETRY_WAITS_S = (5, 15, 40)
TRANSIENT_STATUS = {408, 498}


# Groq's free tier caps audio seconds per hour/day (counted on the uploaded
# file's duration). Sending the audio 1.5x faster bills a third fewer seconds;
# Whisper still transcribes speech at this speed reliably (22 Dec 2026).
AUDIO_SPEEDUP = 1.5


class TranscriptionError(Exception):
    """Raised with a short Italian reason that ends up in the email next to the episode."""


def download_audio(audio_url: str, dest_path: str) -> None:
    with requests.get(audio_url, headers=HEADERS, stream=True, timeout=60) as response:
        response.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                f.write(chunk)


def compress_audio(src_path: str, dest_path: str) -> None:
    # Mono 16 kHz Opus at 16 kbit/s: ~7 MB per hour of (sped-up) audio, so episodes up to ~5 h
    # fit Groq's 25 MB upload limit, and speech recognition quality is unaffected.
    subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
         "-i", src_path, "-vn", "-filter:a", f"atempo={AUDIO_SPEEDUP}", "-ac", "1", "-ar", "16000",
         "-c:a", "libopus", "-b:a", "16k", "-application", "voip", dest_path],
        check=True,
    )


def _error_reason(response) -> str:
    """Short Italian reason with the HTTP status and Groq's own message, for the email."""
    detail = ""
    try:
        detail = str(response.json().get("error", {}).get("message", ""))
    except Exception:
        pass
    # Groq puts the limit that was hit (e.g. "audio seconds per hour (ASH): Limit
    # 7200") at the end of the message, so keep it whole; drop the org id.
    detail = " ".join(detail.split()).replace(" in organization ", " ")
    detail = re.sub(r"org_\w+\s*", "", detail)[:300]
    if response.status_code == 413:
        reason = "quota audio di Groq superata (errore 413)"
    else:
        reason = f"errore {response.status_code} del servizio di trascrizione"
    return f"{reason}: {detail}" if detail else reason


def transcribe_file(path: str, api_key: str) -> str:
    if not api_key:
        raise TranscriptionError("chiave Groq non valida o scaduta")
    rate_limit_tries = 0
    for attempt in range(len(TRANSIENT_RETRY_WAITS_S) + 1):
        last_try = attempt == len(TRANSIENT_RETRY_WAITS_S)
        try:
            with open(path, "rb") as f:
                response = requests.post(
                    GROQ_TRANSCRIBE_URL,
                    headers={"Authorization": f"Bearer {api_key}"},
                    data={"model": GROQ_MODEL, "response_format": "text"},
                    files={"file": (os.path.basename(path), f, "audio/ogg")},
                    timeout=600,
                )
        except (requests.ConnectionError, requests.Timeout) as exc:
            # Network hiccup or Groq not answering: transient, try again.
            if last_try:
                raise TranscriptionError(
                    f"servizio di trascrizione non raggiungibile ({type(exc).__name__})"
                ) from exc
            time.sleep(TRANSIENT_RETRY_WAITS_S[attempt])
            continue
        if response.status_code == 429:
            wait = float(response.headers.get("retry-after", 60))
            rate_limit_tries += 1
            if wait > MAX_RATE_LIMIT_WAIT_S or rate_limit_tries >= 3 or last_try:
                raise TranscriptionError("limite giornaliero/orario di Groq raggiunto")
            time.sleep(wait)
            continue
        if response.status_code == 401:
            raise TranscriptionError("chiave Groq non valida o scaduta")
        if response.status_code in TRANSIENT_STATUS or response.status_code >= 500:
            # Groq overloaded or briefly down (22 Dec 2026: 13 of 18 episodes lost
            # to errors that the old code did not retry).
            if last_try:
                raise TranscriptionError(_error_reason(response))
            time.sleep(TRANSIENT_RETRY_WAITS_S[attempt])
            continue
        if response.status_code >= 400:
            raise TranscriptionError(_error_reason(response))
        return response.text.strip()
    raise TranscriptionError("limite di Groq raggiunto")


def transcribe_episode(audio_url: str, api_key: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        original = os.path.join(tmp, "episode_audio")
        compressed = os.path.join(tmp, "episode.ogg")
        try:
            download_audio(audio_url, original)
        except requests.RequestException as exc:
            raise TranscriptionError(f"download dell'audio non riuscito ({type(exc).__name__})") from exc
        try:
            compress_audio(original, compressed)
        except subprocess.CalledProcessError as exc:
            raise TranscriptionError("conversione dell'audio non riuscita") from exc
        if os.path.getsize(compressed) > GROQ_MAX_BYTES:
            raise TranscriptionError("episodio troppo lungo per la trascrizione (oltre ~5 ore)")
        try:
            text = transcribe_file(compressed, api_key)
        except requests.RequestException as exc:
            raise TranscriptionError(f"errore del servizio di trascrizione ({type(exc).__name__})") from exc
        if not text:
            raise TranscriptionError("trascrizione vuota")
        return text
