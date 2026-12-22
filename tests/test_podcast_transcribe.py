from unittest.mock import MagicMock, patch

import pytest

from podcast_digest import transcribe
from podcast_digest.transcribe import TranscriptionError, transcribe_file


def response(status, text="", headers=None):
    r = MagicMock()
    r.status_code = status
    r.text = text
    r.headers = headers or {}
    return r


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "episode.ogg"
    path.write_bytes(b"fake audio")
    return str(path)


def test_transcribe_file_returns_text(audio):
    with patch.object(transcribe.requests, "post", return_value=response(200, " ciao mondo \n")) as mock_post:
        assert transcribe_file(audio, "gsk_fake") == "ciao mondo"

    kwargs = mock_post.call_args.kwargs
    assert kwargs["headers"] == {"Authorization": "Bearer gsk_fake"}
    assert kwargs["data"]["model"] == "whisper-large-v3-turbo"


def test_transcribe_file_waits_out_short_rate_limit(audio):
    responses = [response(429, headers={"retry-after": "1"}), response(200, "ok")]
    with patch.object(transcribe.requests, "post", side_effect=responses), \
         patch.object(transcribe.time, "sleep") as mock_sleep:
        assert transcribe_file(audio, "gsk_fake") == "ok"

    mock_sleep.assert_called_once_with(1.0)


def test_transcribe_file_gives_up_on_long_rate_limit(audio):
    with patch.object(transcribe.requests, "post", return_value=response(429, headers={"retry-after": "3600"})):
        with pytest.raises(TranscriptionError, match="limite"):
            transcribe_file(audio, "gsk_fake")


def test_transcribe_file_reports_expired_key(audio):
    with patch.object(transcribe.requests, "post", return_value=response(401)):
        with pytest.raises(TranscriptionError, match="scaduta"):
            transcribe_file(audio, "gsk_fake")


def test_transcribe_file_retries_server_errors(audio):
    responses = [response(503), response(500), response(200, "ok")]
    with patch.object(transcribe.requests, "post", side_effect=responses), \
         patch.object(transcribe.time, "sleep") as mock_sleep:
        assert transcribe_file(audio, "gsk_fake") == "ok"

    assert [c.args[0] for c in mock_sleep.call_args_list] == [5, 15]


def test_transcribe_file_retries_network_errors(audio):
    side_effect = [transcribe.requests.ConnectionError("reset"), response(200, "ok")]
    with patch.object(transcribe.requests, "post", side_effect=side_effect), \
         patch.object(transcribe.time, "sleep"):
        assert transcribe_file(audio, "gsk_fake") == "ok"


def test_transcribe_file_reports_status_after_persistent_server_error(audio):
    failing = response(503)
    failing.json.return_value = {"error": {"message": "Service Unavailable"}}
    with patch.object(transcribe.requests, "post", return_value=failing) as mock_post, \
         patch.object(transcribe.time, "sleep"):
        with pytest.raises(TranscriptionError, match="errore 503 .*Service Unavailable"):
            transcribe_file(audio, "gsk_fake")

    assert mock_post.call_count == 4


def test_transcribe_file_does_not_retry_client_errors(audio):
    bad = response(400)
    bad.json.return_value = {"error": {"message": "file is not a valid audio"}}
    with patch.object(transcribe.requests, "post", return_value=bad) as mock_post:
        with pytest.raises(TranscriptionError, match="errore 400"):
            transcribe_file(audio, "gsk_fake")

    assert mock_post.call_count == 1


def test_transcribe_file_reports_groq_audio_quota(audio):
    quota = response(413)
    quota.json.return_value = {"error": {"message": (
        "Request too large for model `whisper-large-v3-turbo` in organization `org_abc123` "
        "service tier `on_demand` on audio seconds per day (ASD): Limit 28800, Used 27000, Requested 2400.")}}
    with patch.object(transcribe.requests, "post", return_value=quota) as mock_post:
        with pytest.raises(TranscriptionError) as exc:
            transcribe_file(audio, "gsk_fake")

    assert mock_post.call_count == 1
    assert "quota audio di Groq superata" in str(exc.value)
    assert "Limit 28800" in str(exc.value)
    assert "org_abc123" not in str(exc.value)


def test_compress_audio_speeds_up_to_save_groq_quota(tmp_path):
    with patch.object(transcribe.subprocess, "run") as mock_run:
        transcribe.compress_audio("in.mp3", "out.ogg")

    cmd = mock_run.call_args.args[0]
    assert cmd[cmd.index("-filter:a") + 1] == "atempo=1.5"
