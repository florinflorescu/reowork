import asyncio
import logging
from unittest.mock import Mock

import pytest
import uvicorn
from uvicorn.server import ServerState

from reowork.http_protocol import ClosingSafeH11Protocol


@pytest.mark.parametrize(
    "late_data",
    [
        b"more invalid bytes\r\n\r\n",
        b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n",
    ],
)
def test_invalid_request_closes_once_and_ignores_already_queued_reads(caplog, late_data):
    async def app(scope, receive, send):
        raise AssertionError("Invalid requests must not reach the application")

    async def exercise():
        transport = Mock(spec=asyncio.Transport)
        transport.is_closing.return_value = False
        transport.get_extra_info.return_value = None
        transport.close.side_effect = lambda: setattr(
            transport.is_closing,
            "return_value",
            True,
        )
        state = ServerState()
        protocol = ClosingSafeH11Protocol(
            uvicorn.Config(app, lifespan="off", log_config=None),
            state,
            {},
        )
        protocol.connection_made(transport)
        try:
            protocol.data_received(b"not HTTP\r\n\r\n")
            protocol.data_received(late_data)
            output = b"".join(call.args[0] for call in transport.write.call_args_list)
            assert output.count(b"HTTP/1.1 400 Bad Request") == 1
            assert b"connection: close" in output.lower()
            transport.close.assert_called_once()
            assert not state.tasks
        finally:
            protocol.connection_lost(None)

    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        asyncio.run(exercise())
    assert caplog.messages.count("Invalid HTTP request received.") == 1


def test_normal_http_still_serves_requests_and_keepalive_after_an_invalid_connection():
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ready"})

    async def exercise():
        config = uvicorn.Config(app, lifespan="off", log_config=None)
        state = ServerState()
        broken_transport = Mock(spec=asyncio.Transport)
        broken_transport.is_closing.return_value = False
        broken_transport.get_extra_info.return_value = None
        broken_transport.close.side_effect = lambda: setattr(
            broken_transport.is_closing,
            "return_value",
            True,
        )
        broken = ClosingSafeH11Protocol(config, state, {})
        broken.connection_made(broken_transport)
        broken.data_received(b"not HTTP\r\n\r\n")
        broken.data_received(b"more bad data\r\n\r\n")
        broken.connection_lost(None)
        transport = Mock(spec=asyncio.Transport)
        transport.is_closing.return_value = False
        transport.get_extra_info.return_value = None
        protocol = ClosingSafeH11Protocol(config, state, {})
        protocol.connection_made(transport)
        try:
            for _ in range(2):
                protocol.data_received(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                await asyncio.gather(*state.tasks)
            output = b"".join(call.args[0] for call in transport.write.call_args_list)
            assert output.count(b"HTTP/1.1 200 OK") == 2
            assert output.count(b"ready") == 2
            transport.close.assert_not_called()
        finally:
            protocol.connection_lost(None)

    asyncio.run(exercise())
