import os
from datetime import UTC, datetime, timedelta

import pytest
from google.oauth2.credentials import Credentials

from reowork.gmail_auth import DELETE_SCOPE, READ_SCOPE, authorize, load_credentials, save_token


def credentials(scopes):
    return Credentials(
        token="test-access-token",
        refresh_token="test-refresh-token",
        token_uri="https://oauth2.googleapis.com/token",
        client_id="test-client-id",
        client_secret="test-client-secret",
        scopes=scopes,
        expiry=datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
    )


@pytest.fixture(autouse=True)
def no_oauth_network(monkeypatch):
    def refuse_refresh(*args, **kwargs):
        pytest.fail("OAuth unit tests must not refresh credentials over the network")

    monkeypatch.setattr(Credentials, "refresh", refuse_refresh)


def test_missing_auth_and_readonly_token_cannot_enable_deletion(settings):
    with pytest.raises(RuntimeError, match="not authorized"):
        load_credentials(settings)
    save_token(settings.gmail_token, credentials([READ_SCOPE]))
    assert load_credentials(settings).has_scopes([READ_SCOPE])
    settings.gmail.permanent_delete = True
    with pytest.raises(RuntimeError, match="insufficient"):
        load_credentials(settings)
    save_token(settings.gmail_token, credentials([DELETE_SCOPE]))
    assert load_credentials(settings).has_scopes([DELETE_SCOPE])


@pytest.mark.parametrize("allow_delete", [False, True])
def test_browser_authorization_requests_only_explicitly_approved_scope(
    settings, tmp_path, monkeypatch, allow_delete
):
    from unittest.mock import Mock

    scope = DELETE_SCOPE if allow_delete else READ_SCOPE
    secret = tmp_path / "gmail-client.json"
    secret.write_text("{}")
    settings.gmail.client_secret = secret
    factory = Mock()
    factory.return_value.run_local_server.return_value = credentials([scope])
    monkeypatch.setattr("reowork.gmail_auth.InstalledAppFlow.from_client_secrets_file", factory)
    authorize(settings, allow_delete)
    factory.assert_called_once_with(str(secret), scopes=[scope])
    # Windows file access is governed by ACLs, not POSIX mode bits.
    if os.name != "nt":
        assert settings.gmail_token.stat().st_mode & 0o777 == 0o600
    assert load_credentials(settings).has_scopes([scope])


def test_auth_never_silently_requests_delete_access(settings):
    settings.gmail.permanent_delete = True
    with pytest.raises(ValueError, match="allow-permanent-delete"):
        authorize(settings)
