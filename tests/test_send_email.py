import base64
import email
from unittest.mock import patch, MagicMock

from podcast_digest.send_email import send_email


def test_send_email_posts_correct_gmail_payload():
    response = MagicMock()
    response.raise_for_status.return_value = None

    with patch("podcast_digest.send_email.requests.post", return_value=response) as mock_post:
        send_email(
            access_token="fake-token",
            to_address="luca@alesea.com",
            from_address="luca.morlacchini@gmail.com",
            subject="Test Subject",
            body_text="Ciao mondo",
        )

    assert mock_post.call_count == 1
    args, kwargs = mock_post.call_args
    assert args[0] == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
    assert kwargs["headers"] == {"Authorization": "Bearer fake-token"}

    raw = kwargs["json"]["raw"]
    raw_bytes = base64.urlsafe_b64decode(raw.encode("ascii"))
    parsed = email.message_from_bytes(raw_bytes)
    assert parsed["Subject"] == "Test Subject"
    assert parsed["To"] == "luca@alesea.com"
    assert parsed["From"] == "luca.morlacchini@gmail.com"
    plain, rich = parsed.get_payload()
    assert plain.get_content_type() == "text/plain"
    assert plain.get_payload(decode=True).decode("utf-8") == "Ciao mondo"
    assert rich.get_content_type() == "text/html"
    assert "Ciao mondo" in rich.get_payload(decode=True).decode("utf-8")


def test_send_email_raises_on_http_error():
    response = MagicMock()
    response.raise_for_status.side_effect = Exception("500 server error")

    with patch("podcast_digest.send_email.requests.post", return_value=response):
        try:
            send_email(
                access_token="fake-token",
                to_address="luca@alesea.com",
                from_address="luca.morlacchini@gmail.com",
                subject="Test Subject",
                body_text="Ciao mondo",
            )
            assert False, "expected an exception to propagate"
        except Exception as exc:
            assert "500 server error" in str(exc)


def test_claim_send_slot_allows_only_one_send_per_day(tmp_path):
    from podcast_digest.send_email import claim_send_slot

    assert claim_send_slot(tmp_path, "2026-11-29") is True
    # A second agent in the same run (e.g. a background sub-agent) must not send again.
    assert claim_send_slot(tmp_path, "2026-11-29") is False
    # The next day is a new slot.
    assert claim_send_slot(tmp_path, "2026-11-30") is True


def test_release_send_slot_allows_retry_after_failed_send(tmp_path):
    from podcast_digest.send_email import claim_send_slot, release_send_slot

    assert claim_send_slot(tmp_path, "2026-11-29") is True
    release_send_slot(tmp_path, "2026-11-29")
    assert claim_send_slot(tmp_path, "2026-11-29") is True
