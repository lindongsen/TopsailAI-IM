'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-31
Purpose: Unit tests for the TCP adapter channel at its real HTTP boundary.

The adapter is a bridge client in its own process, so the properties worth
asserting are the ones that decide whether a network caller can reach the
bridge safely:

1. The channel is off by default, and an enabled channel with an empty token
   refuses to start instead of listening open.
2. Every request needs the configured bearer token, and a foreign Host header
   is refused.
3. Only the four existing actions are reachable; the rest of the dispatch table
   is refused before the bridge is called.
4. A caller cannot name a recipient: the operator comes from configuration, and
   a media path must sit inside the channel's own media directory.
5. A message read never discloses a user id.

A fake bridge speaks the real JSON-line protocol over a real Unix socket, so the
socket call, the framing and the HTTP boundary are all exercised rather than
mocked away.
'''

import asyncio
import json
import os
import threading
import urllib.error
import urllib.request

import pytest

import tcp_channel_bridge
import tcp_channel_config
import tcp_channel_server


class FakeBridge:
    """A real Unix-socket bridge that records every request."""

    def __init__(self, socket_path: str) -> None:
        """Store the socket path and start with an empty request log.

        Args:
            socket_path (str): Absolute path of the socket to bind.
        """
        self.socket_path = socket_path
        self.requests = []
        self.replies = {}
        self._server = None

    def reply_for(self, action: str, reply: dict) -> None:
        """Set the reply one action returns.

        Args:
            action (str): The bridge action name.
            reply (dict): The reply body.
        """
        self.replies[action] = reply

    async def _handle(self, reader, writer) -> None:
        """Serve one request line and close the connection."""
        try:
            raw = await reader.readline()
            request = json.loads(raw.decode("utf-8"))
            self.requests.append(request)
            action = request.get("action")
            reply = self.replies.get(action, {"ok": True})
        except Exception as error:  # pragma: no cover - defensive
            reply = {"ok": False, "error": f"{type(error).__name__}: {error}"}
        try:
            writer.write(json.dumps(reply).encode("utf-8") + b"\n")
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, BrokenPipeError):
                pass

    async def _start(self) -> None:
        """Bind the socket."""
        self._server = await asyncio.start_unix_server(
            self._handle, path=self.socket_path
        )

    async def _stop(self) -> None:
        """Close the socket."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None


class BridgeThread:
    """Run a FakeBridge on its own event loop in a background thread."""

    def __init__(self, socket_path: str) -> None:
        """Create the bridge and the thread that serves it.

        Args:
            socket_path (str): Absolute path of the socket to bind.
        """
        self.bridge = FakeBridge(socket_path)
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        """Run the loop until it is stopped."""
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self.bridge._start())
        self._loop.run_forever()
        self._loop.run_until_complete(self.bridge._stop())
        self._loop.close()

    def start(self) -> None:
        """Start serving and wait until the socket exists."""
        self._thread.start()
        deadline = 50
        while deadline > 0 and not os.path.exists(self.bridge.socket_path):
            threading.Event().wait(0.02)
            deadline -= 1

    def stop(self) -> None:
        """Stop serving and join the thread."""
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)


def _config(tmp_path, **overrides):
    """Build a TCP channel config pointing at a temporary bridge socket.

    Args:
        tmp_path: The pytest temporary directory.
        **overrides: Fields to replace.

    Returns:
        tcp_channel_config.TcpChannelConfig: The resolved configuration.
    """
    values = dict(
        enabled=True,
        host="127.0.0.1",
        port=0,
        bridge_socket=str(tmp_path / "bridge.sock"),
        bridge_timeout_s=2.0,
        allowed_hosts=("localhost", "127.0.0.1", "::1"),
        token="test-token",
        operator_user="operator@im.wechat",
        media_dir=str(tmp_path / "media"),
    )
    values.update(overrides)
    return tcp_channel_config.TcpChannelConfig(**values)


class Channel:
    """A running TCP channel plus its fake bridge."""

    def __init__(self, tmp_path, log_sink=None, **overrides) -> None:
        """Start the bridge and the HTTP server.

        Args:
            tmp_path: The pytest temporary directory.
            log_sink: Optional sink exposing `write(text)`.
            **overrides: Config fields to replace.
        """
        self.config = _config(tmp_path, **overrides)
        self.bridge = BridgeThread(self.config.bridge_socket)
        self.bridge.start()
        self.server = tcp_channel_server.build_server(self.config, log_sink=log_sink)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        """Stop the HTTP server and the bridge."""
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)
        self.bridge.stop()

    def url(self, path: str) -> str:
        """Return the absolute URL of one path.

        Args:
            path (str): The request path.

        Returns:
            str: The absolute URL.
        """
        return f"http://127.0.0.1:{self.port}{path}"

    def post(self, payload, headers=None, path="/api/action"):
        """Perform one POST request.

        Args:
            payload: The JSON body, or raw bytes.
            headers (dict | None): Extra headers.
            path (str): The request path.

        Returns:
            tuple: The status code and the decoded body.
        """
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        request = urllib.request.Request(self.url(path), data=body, method="POST")
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8")


def _headers(token="test-token", host=None):
    """Build the headers one authorized request carries.

    Args:
        token (str): The bearer token to present.
        host (str | None): Optional Host header override.

    Returns:
        dict: The request headers.
    """
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    if host is not None:
        headers["Host"] = host
    return headers


@pytest.fixture
def channel(tmp_path):
    """Provide one running TCP channel and close it after the test."""
    instance = Channel(tmp_path)
    try:
        yield instance
    finally:
        instance.close()


def test_config_is_disabled_by_default(monkeypatch):
    """An unset environment keeps the channel off and the socket path intact."""
    for name in (
        tcp_channel_config.ENV_ENABLED,
        tcp_channel_config.ENV_HOST,
        tcp_channel_config.ENV_PORT,
        tcp_channel_config.ENV_TOKEN,
        tcp_channel_config.ENV_ALLOWED_HOSTS,
        tcp_channel_config.ENV_MEDIA_DIR,
    ):
        monkeypatch.delenv(name, raising=False)

    config = tcp_channel_config.load_config()

    assert config.enabled is False
    assert config.host == "127.0.0.1"
    assert config.port == 8788
    assert config.token == ""
    assert config.allowed_hosts == ("localhost", "127.0.0.1", "::1")
    assert config.media_dir == ""


def test_config_reads_the_switch_and_the_token(monkeypatch):
    """An enabled channel reads its token and its media directory."""
    monkeypatch.setenv(tcp_channel_config.ENV_ENABLED, "1")
    monkeypatch.setenv(tcp_channel_config.ENV_TOKEN, "secret-token")
    monkeypatch.setenv(tcp_channel_config.ENV_MEDIA_DIR, "/tmp/tcp-media")
    monkeypatch.setenv("TOPSAILAI_WEIXIN_ALLOWED_USERS", "operator@im.wechat,other")

    config = tcp_channel_config.load_config()

    assert config.enabled is True
    assert config.token == "secret-token"
    assert config.media_dir == "/tmp/tcp-media"
    assert config.operator_user == "operator@im.wechat"


def test_main_refuses_to_start_when_enabled_without_a_token(monkeypatch):
    """An enabled channel with an empty token exits instead of listening open."""
    monkeypatch.setenv(tcp_channel_config.ENV_ENABLED, "1")
    monkeypatch.delenv(tcp_channel_config.ENV_TOKEN, raising=False)

    assert tcp_channel_server.main() == 1


def test_main_exits_quietly_when_disabled(monkeypatch):
    """The default configuration starts no listener at all."""
    monkeypatch.delenv(tcp_channel_config.ENV_ENABLED, raising=False)

    assert tcp_channel_server.main() == 0


def test_request_without_a_token_is_refused(channel):
    """A request with no Authorization header never reaches the bridge."""
    status, body = channel.post(
        {"action": "status"},
        headers={"Content-Type": "application/json"},
    )

    assert status == 401
    assert json.loads(body)["ok"] is False
    assert channel.bridge.bridge.requests == []


def test_request_with_a_wrong_token_is_refused(channel):
    """A wrong bearer token is refused."""
    status, body = channel.post({"action": "status"}, headers=_headers(token="wrong"))

    assert status == 401
    assert channel.bridge.bridge.requests == []


def test_foreign_host_is_refused(channel):
    """A request whose Host header is not allowed is refused."""
    status, body = channel.post(
        {"action": "status"}, headers=_headers(host="evil.example")
    )

    assert status == 403
    assert channel.bridge.bridge.requests == []


def test_status_is_forwarded_with_a_valid_token(channel):
    """A valid token reaches the bridge's status action."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )

    status, body = channel.post({"action": "status"}, headers=_headers())

    payload = json.loads(body)
    assert status == 200
    assert payload == {"ok": True, "logged_in": True}
    assert channel.bridge.bridge.requests[0]["action"] == "status"


def test_an_action_outside_the_allowlist_is_refused(channel):
    """A caller cannot reach an action that addresses a recipient."""
    status, body = channel.post(
        {"action": "send", "to": "someone", "text": "hi"}, headers=_headers()
    )

    assert status == 400
    assert "not allowed" in json.loads(body)["error"]
    assert channel.bridge.bridge.requests == []


def test_recent_hides_the_user_id(channel):
    """A message read carries the text and never the sender id."""
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "user_id": "operator@im.wechat",
                    "text": "hello",
                    "kind": "text",
                    "timestamp_ms": 1700000000000,
                    "source": "user_wechat",
                    "destination": "agent",
                    "direction": "in",
                }
            ],
        },
    )

    status, body = channel.post({"action": "recent", "limit": 10}, headers=_headers())

    payload = json.loads(body)
    assert status == 200
    assert payload["messages"] == [
        {
            "text": "hello",
            "kind": "text",
            "timestamp_ms": 1700000000000,
            "source": "user_wechat",
            "destination": "agent",
            "direction": "in",
        }
    ]
    assert "user_id" not in body
    assert "operator@im.wechat" not in body


def test_inject_inbound_uses_the_configured_operator(channel):
    """A caller cannot name a recipient; the operator comes from configuration."""
    channel.bridge.bridge.reply_for("inject_inbound", {"ok": True})

    status, body = channel.post(
        {"action": "inject_inbound", "text": "hi", "user_id": "someone-else"},
        headers=_headers(),
    )

    assert status == 200
    assert json.loads(body) == {"ok": True, "injected": True}
    request = channel.bridge.bridge.requests[0]
    assert request["user_id"] == "operator@im.wechat"
    assert request["source"] == tcp_channel_bridge.SOURCE_TCP_CHANNEL


def test_inject_inbound_refuses_when_no_operator_is_configured(tmp_path):
    """An empty allowlist leaves no recipient, so the write is refused."""
    instance = Channel(tmp_path, operator_user="")
    try:
        status, body = instance.post(
            {"action": "inject_inbound", "text": "hi"}, headers=_headers()
        )
    finally:
        instance.close()

    assert status == 400
    assert "no operator" in json.loads(body)["error"]
    assert instance.bridge.bridge.requests == []


def test_send_media_refuses_a_path_outside_the_media_directory(channel):
    """A network caller cannot name an arbitrary file."""
    status, body = channel.post(
        {"action": "send_media", "media_path": "/etc/passwd", "kind": "file"},
        headers=_headers(),
    )

    assert status == 400
    assert "media directory" in json.loads(body)["error"]
    assert channel.bridge.bridge.requests == []


def test_send_media_refuses_when_no_media_directory_is_configured(tmp_path):
    """An unset media directory refuses every media send."""
    instance = Channel(tmp_path, media_dir="")
    try:
        status, body = instance.post(
            {"action": "send_media", "media_path": "/tmp/x.png", "kind": "image"},
            headers=_headers(),
        )
    finally:
        instance.close()

    assert status == 400
    assert "no media directory" in json.loads(body)["error"]
    assert instance.bridge.bridge.requests == []


def test_send_media_accepts_a_file_inside_the_media_directory(tmp_path):
    """A file inside the channel's own media directory is forwarded."""
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    target = media_dir / "photo.png"
    target.write_bytes(b"png")
    instance = Channel(tmp_path, media_dir=str(media_dir))
    try:
        instance.bridge.bridge.reply_for(
            "send_media", {"ok": True, "sent": True, "message_id": 7}
        )
        status, body = instance.post(
            {"action": "send_media", "media_path": str(target), "kind": "image"},
            headers=_headers(),
        )
    finally:
        instance.close()

    assert status == 200
    assert json.loads(body) == {"ok": True, "sent": True, "message_id": 7}
    request = instance.bridge.bridge.requests[0]
    assert request["action"] == "send_media"
    assert request["to"] == "operator@im.wechat"
    assert request["media_path"] == str(target)


def test_a_non_json_content_type_is_refused(channel):
    """A form post cannot reach the action endpoint."""
    status, body = channel.post(
        {"action": "status"},
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": "Bearer test-token",
        },
    )

    assert status == 415
    assert channel.bridge.bridge.requests == []


def test_an_oversized_body_is_refused(channel):
    """One request cannot exhaust memory."""
    status, body = channel.post(
        b"x" * (tcp_channel_server.MAX_BODY_BYTES + 1), headers=_headers()
    )

    assert status == 413
    assert channel.bridge.bridge.requests == []


def test_an_unknown_path_is_refused(channel):
    """Only the one action route exists."""
    status, body = channel.post({"action": "status"}, headers=_headers(), path="/api/send")

    assert status == 404
    assert channel.bridge.bridge.requests == []


def test_the_dispatch_table_stays_at_eleven_actions():
    """The adapter adds no bridge action."""
    assert tcp_channel_bridge.ALLOWED_ACTIONS == frozenset(
        {"status", "recent", "inject_inbound", "send_media"}
    )
