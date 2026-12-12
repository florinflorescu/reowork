from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from reowork.config import Settings
from reowork.files import durable_write

READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
DELETE_SCOPE = "https://mail.google.com/"


def save_token(path: Path, credentials: Credentials):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    durable_write(path, credentials.to_json().encode())
    path.chmod(0o600)


def authorize(settings: Settings, allow_permanent_delete: bool = False):
    if settings.gmail.permanent_delete and not allow_permanent_delete:
        raise ValueError("Permanent deletion requires gmail-auth --allow-permanent-delete")
    secret = settings.gmail.client_secret
    if secret is None or not secret.is_file():
        raise ValueError(
            "Set gmail.client_secret to your local Desktop-app OAuth client JSON first. "
            "See README.md: Gmail setup."
        )
    scopes = [DELETE_SCOPE] if allow_permanent_delete else [READ_SCOPE]
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), scopes=scopes)
    credentials = flow.run_local_server(
        port=0, access_type="offline", prompt="consent", timeout_seconds=180
    )
    if not credentials.refresh_token:
        raise RuntimeError("Google did not issue an offline refresh token; authorize again")
    save_token(settings.gmail_token, credentials)


def load_credentials(settings: Settings) -> Credentials:
    if not settings.gmail_token.is_file():
        raise RuntimeError("Gmail is not authorized; run reowork --config CONFIG gmail-auth")
    credentials = Credentials.from_authorized_user_file(str(settings.gmail_token))
    required = DELETE_SCOPE if settings.gmail.permanent_delete else READ_SCOPE
    if not credentials.has_scopes([DELETE_SCOPE]) and not credentials.has_scopes([required]):
        raise RuntimeError(
            "Gmail authorization has insufficient permissions; run gmail-auth "
            "with --allow-permanent-delete to enable permanent deletion"
        )
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        save_token(settings.gmail_token, credentials)
    if not credentials.valid:
        raise RuntimeError("Gmail token is not valid; run gmail-auth again")
    return credentials
