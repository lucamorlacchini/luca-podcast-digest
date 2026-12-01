import base64
import sys
from datetime import datetime, timezone
from pathlib import Path
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests

from podcast_digest.email_html import to_html
from podcast_digest.main import load_json as load_config
from podcast_digest.google_auth import refresh_access_token

GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

# One digest email per day. The routine agent sometimes delegates summaries to
# background sub-agents that inherit the "send the email" instruction; on
# 29 Nov 2026 two of them each sent the digest. The marker makes any second
# send in the same run a no-op, whoever runs the command.
SENT_MARKER_DIR = Path("out")


def claim_send_slot(marker_dir: Path, day: str) -> bool:
    """Atomically create today's marker; False if a send already claimed it."""
    marker_dir = Path(marker_dir)
    marker_dir.mkdir(parents=True, exist_ok=True)
    try:
        with open(marker_dir / f".sent-{day}", "x", encoding="utf-8") as f:
            f.write(datetime.now(timezone.utc).isoformat())
        return True
    except FileExistsError:
        return False


def release_send_slot(marker_dir: Path, day: str) -> None:
    """Free the slot again so a failed send can be retried."""
    (Path(marker_dir) / f".sent-{day}").unlink(missing_ok=True)


def send_email(access_token: str, to_address: str, from_address: str, subject: str, body_text: str) -> None:
    # HTML so the text reflows to the phone width; plain text stays as the fallback part.
    message = MIMEMultipart("alternative")
    message.attach(MIMEText(body_text, "plain", "utf-8"))
    message.attach(MIMEText(to_html(body_text), "html", "utf-8"))
    message["To"] = to_address
    message["From"] = from_address
    message["Subject"] = subject
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")

    response = requests.post(
        GMAIL_SEND_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        json={"raw": raw},
        timeout=15,
    )
    response.raise_for_status()


if __name__ == "__main__":
    # --force skips the once-per-day lock (for manual test sends).
    force = "--force" in sys.argv
    config_path, subject, body_path = [a for a in sys.argv[1:] if a != "--force"][:3]
    config = load_config(config_path)
    access_token = refresh_access_token(
        config["google_client_id"],
        config["google_client_secret"],
        config["google_refresh_token"],
    )
    with open(body_path, encoding="utf-8") as f:
        body_text = f.read()
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not force and not claim_send_slot(SENT_MARKER_DIR, day):
        print(f"already sent today ({day}): skipped, nothing to do")
        sys.exit(0)
    try:
        send_email(access_token, config["email_to"], config["email_from"], subject, body_text)
    except Exception:
        if not force:
            release_send_slot(SENT_MARKER_DIR, day)
        raise
    print("sent")
