import sys
from unittest.mock import Mock

import pytest

from reowork.__main__ import main
from reowork.http_protocol import ClosingSafeH11Protocol


@pytest.mark.parametrize(
    "arguments, configured_host, configured_names, expected_host, expected_names",
    [
        ([], "127.0.0.1", [], "127.0.0.1", []),
        ([], "0.0.0.0", ["reowork.lan"], "0.0.0.0", ["reowork.lan"]),
        (["--host", "0.0.0.0", "--allow-host", "*"], "127.0.0.1", [], "0.0.0.0", ["*"]),
        (
            ["--host", "0.0.0.0", "--allow-host", "192.168.68.68"],
            "127.0.0.1",
            ["reowork.lan"],
            "0.0.0.0",
            ["reowork.lan", "192.168.68.68"],
        ),
    ],
)
def test_serve_passes_configured_or_overridden_network_settings(
    settings,
    monkeypatch,
    arguments,
    configured_host,
    configured_names,
    expected_host,
    expected_names,
):
    settings.listen_host = configured_host
    settings.allowed_hosts = configured_names
    monkeypatch.setattr("reowork.__main__.load_settings", lambda path: settings)
    monkeypatch.setattr(sys, "argv", ["reowork", "serve", "--port", "8123", *arguments])
    run = Mock()
    app = Mock()
    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setattr("reowork.api.app.create_app", app)
    main()
    run.assert_called_once_with(
        app.return_value,
        host=expected_host,
        port=8123,
        http=ClosingSafeH11Protocol,
        use_colors=False,
    )
    effective = app.call_args.args[0]
    assert effective.allowed_hosts == expected_names


@pytest.mark.parametrize(
    "arguments, error",
    [
        (["--host", "0.0.0.0"], "--allow-host"),
        (["--host", "not-an-ip"], "listen_host"),
        (["--allow-host", "*.example.com"], "allowed_hosts"),
    ],
)
def test_serve_rejects_missing_or_invalid_network_allowlist(
    settings, monkeypatch, capsys, arguments, error
):
    monkeypatch.setattr("reowork.__main__.load_settings", lambda path: settings)
    monkeypatch.setattr(sys, "argv", ["reowork", "serve", *arguments])
    run = Mock()
    monkeypatch.setattr("uvicorn.run", run)
    with pytest.raises(SystemExit) as failure:
        main()
    assert failure.value.code == 1
    assert error in capsys.readouterr().err
    run.assert_not_called()
