'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Unit tests for the im_web channel at its real HTTP boundary.

The channel is a bridge client, so the properties worth asserting are the ones
that decide whether the page exposes bridge provenance safely, whether typed
text takes only the normal intake path, and whether a foreign page can reach it:

1. The page shows source, destination, and kind, and never a user id.
2. A message typed on the web uses only `inject_inbound`; no `send` call copies
   it to WeChat, and a refused injection is reported.
3. No operator configured means no send and no guessed intake context.
4. A cross-origin page cannot drive the send endpoint, and a foreign Host is
   refused.

A fake bridge server speaks the real JSON-line protocol over a real Unix
socket, so the socket call, the framing and the HTTP boundary are all exercised
rather than mocked away.
'''

import asyncio
import json
import os
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest

import im_web_bridge
import im_web_config
import im_web_server
import weixin_direct_store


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
    """Build a im_web channel config pointing at a temporary bridge socket.

    Args:
        tmp_path: The pytest temporary directory.
        **overrides: Fields to replace.

    Returns:
        im_web_config.ImWebConfig: The resolved configuration.
    """
    values = dict(
        host="127.0.0.1",
        port=0,
        max_messages=50,
        bridge_socket=str(tmp_path / "bridge.sock"),
        bridge_timeout_s=2.0,
        operator_user="operator@im.wechat",
        allowed_hosts=("localhost", "127.0.0.1", "::1"),
        upload_dir=str(tmp_path / "uploads"),
    )
    values.update(overrides)
    return im_web_config.ImWebConfig(**values)


class Channel:
    """A running im_web channel plus its fake bridge."""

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
        self.server = im_web_server.build_server(self.config, log_sink=log_sink)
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

    def get(self, path: str, host: str | None = None):
        """Perform one GET request.

        Args:
            path (str): The request path.
            host (str | None): Optional Host header override.

        Returns:
            tuple: The status code and the decoded body.
        """
        request = urllib.request.Request(self.url(path))
        if host is not None:
            request.add_header("Host", host)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8")

    def post(self, path: str, payload, headers=None):
        """Perform one POST request.

        Args:
            path (str): The request path.
            payload: The JSON body, or raw bytes.
            headers (dict | None): Extra headers.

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

    def head(self, path: str):
        """Perform one HEAD request.

        Args:
            path (str): The request path.

        Returns:
            tuple: The status code, the headers, and the body length.
        """
        request = urllib.request.Request(self.url(path), method="HEAD")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, dict(response.headers), len(response.read())
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), len(error.read())


@pytest.fixture
def channel(tmp_path):
    """Provide one running im_web channel and close it after the test."""
    instance = Channel(tmp_path)
    try:
        yield instance
    finally:
        instance.close()


SEND_HEADERS = {
    "Content-Type": "application/json",
    "X-Requested-With": "topsailai-im-web",
}


def test_page_is_served_without_a_user_id(channel):
    """The page must render and must not name a user id."""
    status, body = channel.get("/")

    assert status == 200
    assert "TopsailAI IM" in body
    assert "user_id" not in body
    assert "operator@im.wechat" not in body


def test_page_hides_the_metadata_line_by_default(channel):
    """The served page carries the metadata switch off unless configured on."""
    status, body = channel.get("/")

    assert status == 200
    assert "var SHOW_META = false;" in body


def test_page_shows_the_metadata_line_when_the_option_is_enabled(tmp_path):
    """A channel configured with show_meta serves the page with the labels on."""
    instance = Channel(tmp_path, show_meta=True)
    try:
        status, body = instance.get("/")
    finally:
        instance.close()

    assert status == 200
    assert "var SHOW_META = true;" in body


def test_page_defaults_to_the_local_time_format(channel):
    """The served page carries the local time mode unless configured otherwise."""
    status, body = channel.get("/")

    assert status == 200
    assert 'var TIME_FORMAT = "local";' in body


def test_page_uses_the_relative_time_format_when_configured(tmp_path):
    """A channel configured with the relative mode serves the page with it on."""
    instance = Channel(tmp_path, time_format="relative")
    try:
        status, body = instance.get("/")
    finally:
        instance.close()

    assert status == 200
    assert 'var TIME_FORMAT = "relative";' in body


def test_messages_endpoint_shows_inbound_text_without_user_id(channel):
    """The message list must carry the text and never the sender id."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "user_id": "operator@im.wechat",
                    "text": "hello from wechat",
                    "kind": "text",
                    "timestamp_ms": 1700000000000,
                    "source": "user_wechat",
                    "destination": "agent",
                    "direction": "in",
                }
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["logged_in"] is True
    assert payload["messages"] == [
        {
            "text": "hello from wechat",
            "kind": "text",
            "timestamp_ms": 1700000000000,
            "source": "user_wechat",
            "destination": "agent",
            "direction": "in",
        }
    ]
    assert "user_id" not in body
    assert "operator@im.wechat" not in body


def test_messages_endpoint_asks_the_bridge_for_both_directions(channel):
    """The page requests both record buffers for one arrival-ordered view."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("include_outbound") is True


def test_messages_endpoint_shows_an_outbound_reply_beside_the_inbound_one(channel):
    """The page may display records for different endpoint destinations."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "user_id": "operator@im.wechat",
                    "text": "hello from wechat",
                    "kind": "text",
                    "timestamp_ms": 1700000000000,
                    "source": "user_wechat",
                    "destination": "agent",
                    "direction": "in",
                },
                {
                    "user_id": "operator@im.wechat",
                    "text": "the agent's answer",
                    "kind": "text",
                    "timestamp_ms": 1700000001000,
                    "source": "agent",
                    "destination": "user_wechat",
                    "direction": "out",
                },
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert [message["text"] for message in payload["messages"]] == [
        "hello from wechat",
        "the agent's answer",
    ]
    assert [message["direction"] for message in payload["messages"]] == ["in", "out"]
    assert "user_id" not in body
    assert "operator@im.wechat" not in body


def test_messages_endpoint_reports_an_unreachable_bridge(tmp_path):
    """A missing bridge must be reported, not rendered as an empty list."""
    config = _config(tmp_path, bridge_socket=str(tmp_path / "absent.sock"))
    channel = im_web_server.ImWebChannel(config)

    result = channel.messages()

    assert result["ok"] is False
    assert "error" in result
    assert result["messages"] == []



def test_messages_endpoint_reads_the_durable_store_when_the_bridge_is_down(tmp_path):
    """A listener-down read shows the stored im_web-only message."""
    store_url = f"sqlite:///{tmp_path / 'messages.db'}"
    weixin_direct_store.record_im_web_message(
        store_url, "the agent's answer", user_id="operator@im.wechat"
    )
    config = _config(
        tmp_path,
        bridge_socket=str(tmp_path / "absent.sock"),
        message_store_url=store_url,
    )
    channel = im_web_server.ImWebChannel(config)

    result = channel.messages()

    assert result["ok"] is True
    assert result["durable"] is True
    assert result["logged_in"] is False
    assert [message["text"] for message in result["messages"]] == [
        "the agent's answer"
    ]
    assert result["messages"][0]["destination"] == "im_web"
    assert result["messages"][0]["source"] == "agent"


def test_messages_endpoint_reports_an_unreadable_durable_store(tmp_path):
    """A store that cannot be read is an explicit error, never an empty success."""
    config = _config(
        tmp_path,
        bridge_socket=str(tmp_path / "absent.sock"),
        message_store_url=f"sqlite:///{tmp_path / 'missing.db'}",
    )
    channel = im_web_server.ImWebChannel(config)

    result = channel.messages()

    assert result["ok"] is False
    assert "durable message store unavailable" in result["error"]
    assert result["messages"] == []


def test_messages_endpoint_keeps_the_bridge_path_when_the_socket_answers(channel):
    """A reachable bridge is still the primary read path."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "text": "from the bridge",
                    "kind": "text",
                    "timestamp_ms": 1700000000000,
                    "source": "agent",
                    "destination": "user_wechat",
                }
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["logged_in"] is True
    assert "durable" not in payload
    assert [message["text"] for message in payload["messages"]] == [
        "from the bridge"
    ]

def test_send_injects_to_agent_without_copying_to_wechat(channel):
    """A web message takes only the normal inbound route to the agent."""
    status, body = channel.post("/api/send", {"text": "hello agent"}, SEND_HEADERS)

    payload = json.loads(body)
    assert status == 200
    assert payload == {"ok": True, "injected": True}
    actions = [request["action"] for request in channel.bridge.bridge.requests]
    assert actions == ["inject_inbound"]
    injected = channel.bridge.bridge.requests[0]
    assert injected["user_id"] == "operator@im.wechat"
    assert injected["text"] == "hello agent"
    assert injected["kind"] == "text"
    assert injected["source"] == "im_web"
    assert "destination" not in injected


def test_refused_injection_sends_nothing_else(channel):
    """A refused intake does not trigger any second bridge action."""
    channel.bridge.bridge.reply_for(
        "inject_inbound", {"ok": False, "error": "listener refused"}
    )

    status, body = channel.post("/api/send", {"text": "hello"}, SEND_HEADERS)

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False
    assert "listener refused" in payload["error"]
    actions = [request["action"] for request in channel.bridge.bridge.requests]
    assert actions == ["inject_inbound"]


def test_send_surfaces_the_intake_refusal_reason(channel):
    """A refusal from the listener's intake reaches the page with its reason."""
    channel.bridge.bridge.reply_for(
        "inject_inbound",
        {
            "ok": False,
            "injected": False,
            "reason": "single-word",
            "detail": "Message rejected: it was too short to be a real request.",
            "error": "Message rejected: it was too short to be a real request.",
        },
    )

    status, body = channel.post("/api/send", {"text": "hello"}, SEND_HEADERS)

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False
    assert payload["reason"] == "single-word"
    assert payload["detail"] == (
        "Message rejected: it was too short to be a real request."
    )
    assert "too short" in payload["error"]


def test_head_answers_with_the_get_headers_and_no_body(channel):
    """A HEAD probe must not receive 501, and must carry no body."""
    status, headers, length = channel.head("/")

    assert status == 200
    assert headers.get("Content-Type") == "text/html; charset=utf-8"
    assert int(headers.get("Content-Length", "0")) > 0
    assert length == 0


def test_send_without_an_operator_is_refused(tmp_path):
    """An empty allowlist leaves no recipient, so nothing is sent."""
    channel = Channel(tmp_path, operator_user="")
    try:
        status, body = channel.post("/api/send", {"text": "hello"}, SEND_HEADERS)
    finally:
        channel.close()

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False
    assert "operator" in payload["error"]
    assert channel.bridge.bridge.requests == []


def test_send_refuses_empty_and_oversized_text(channel):
    """An empty or over-long message must not reach the bridge."""
    status, body = channel.post("/api/send", {"text": "   "}, SEND_HEADERS)
    assert status == 400
    assert json.loads(body)["ok"] is False

    too_long = "a" * (im_web_bridge.MAX_TEXT_CHARS + 1)
    status, body = channel.post("/api/send", {"text": too_long}, SEND_HEADERS)
    assert status == 400
    assert json.loads(body)["ok"] is False

    assert channel.bridge.bridge.requests == []


def test_send_requires_the_json_content_type(channel):
    """A form-encoded cross-origin post must be refused."""
    status, body = channel.post(
        "/api/send",
        {"text": "hello"},
        {"Content-Type": "text/plain", "X-Requested-With": "topsailai-im-web"},
    )

    assert status == 415
    assert channel.bridge.bridge.requests == []


def test_send_requires_the_custom_header(channel):
    """A cross-origin page cannot set the custom header without a preflight."""
    status, body = channel.post(
        "/api/send", {"text": "hello"}, {"Content-Type": "application/json"}
    )

    assert status == 403
    assert channel.bridge.bridge.requests == []


def test_foreign_host_is_refused(channel):
    """A DNS-rebinding request must not read the conversation."""
    status, body = channel.get("/api/messages", host="evil.example:8787")

    assert status == 403
    assert json.loads(body)["ok"] is False


def test_unknown_path_is_not_found(channel):
    """An unknown path must answer 404, not the page."""
    status, body = channel.get("/nope")

    assert status == 404


def test_oversized_body_is_refused(channel):
    """One request must not be able to exhaust memory."""
    status, body = channel.post(
        "/api/send", b"x" * (im_web_server.MAX_BODY_BYTES + 1), SEND_HEADERS
    )

    assert status == 413
    assert channel.bridge.bridge.requests == []


def test_config_defaults_are_loopback(monkeypatch):
    """The channel must bind loopback and read the operator from the allowlist."""
    for name in (
        "TOPSAILAI_IM_IM_WEB_HOST",
        "TOPSAILAI_IM_IM_WEB_PORT",
        "TOPSAILAI_IM_IM_WEB_MAX_MESSAGES",
        "TOPSAILAI_IM_IM_WEB_ALLOWED_HOSTS",
        "TOPSAILAI_IM_IM_WEB_UPLOAD_DIR",
        "TOPSAILAI_IM_IM_WEB_SHOW_META",
        "TOPSAILAI_IM_LEDGER_OBJECT",
        "TOPSAILAI_IM_MEDIA_DIR",
        "TOPSAILAI_IM_STATE_DIR",
        "TOPSAILAI_IM_BRIDGE_SOCKET",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TOPSAILAI_IM_ALLOWED_USERS", " user-a , user-b ")

    resolved = im_web_config.load_config()

    assert resolved.host == "127.0.0.1"
    assert resolved.port == im_web_config.DEFAULT_PORT
    assert resolved.max_messages == im_web_config.DEFAULT_MAX_MESSAGES
    assert resolved.operator_user == "user-a"
    assert resolved.allowed_hosts == im_web_config.DEFAULT_ALLOWED_HOSTS
    assert resolved.upload_dir.endswith(os.path.join("media", "im-web-uploads"))
    assert resolved.show_meta is False


def test_config_show_meta_is_off_by_default(monkeypatch):
    """The metadata line is hidden unless the operator turns it on."""
    monkeypatch.delenv("TOPSAILAI_IM_IM_WEB_SHOW_META", raising=False)

    assert im_web_config.load_config().show_meta is False


def test_config_show_meta_is_on_when_the_flag_is_set(monkeypatch):
    """A truthy flag turns the metadata line on."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_SHOW_META", "1")

    assert im_web_config.load_config().show_meta is True


def test_config_show_meta_accepts_the_other_true_spellings(monkeypatch):
    """The flag reads the same spellings the listener's boolean flags use."""
    for value in ("true", "yes", "on", "TRUE"):
        monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_SHOW_META", value)

        assert im_web_config.load_config().show_meta is True


def test_config_time_format_defaults_to_local(monkeypatch):
    """The timestamp shows the message's own local time unless configured."""
    monkeypatch.delenv("TOPSAILAI_IM_IM_WEB_TIME_FORMAT", raising=False)

    assert im_web_config.load_config().time_format == "local"


def test_config_time_format_accepts_relative(monkeypatch):
    """The relative mode is selected by its exact spelling."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_TIME_FORMAT", "relative")

    assert im_web_config.load_config().time_format == "relative"


def test_config_time_format_is_case_insensitive(monkeypatch):
    """The mode reads regardless of the operator's capitalisation."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_TIME_FORMAT", "RELATIVE")

    assert im_web_config.load_config().time_format == "relative"


def test_config_time_format_falls_back_on_an_unknown_value(monkeypatch):
    """An unknown mode falls back to local instead of reaching the page."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_TIME_FORMAT", "epoch")

    assert im_web_config.load_config().time_format == "local"


def test_config_time_format_falls_back_on_an_empty_value(monkeypatch):
    """An empty value means unset, so the default decides."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_TIME_FORMAT", "   ")

    assert im_web_config.load_config().time_format == "local"


def test_config_ledger_cli_defaults_to_the_bare_name(monkeypatch):
    """The bare CLI name is the default, resolved through the unit's PATH."""
    monkeypatch.delenv("TOPSAILAI_IM_LEDGER_CLI", raising=False)

    assert im_web_config.load_config().ledger_cli == im_web_config.DEFAULT_LEDGER_CLI
    assert im_web_config.DEFAULT_LEDGER_CLI == "topsailai-data"


def test_config_ledger_cli_accepts_an_absolute_path(monkeypatch):
    """An operator whose CLI lives off the unit's PATH names it explicitly."""
    monkeypatch.setenv("TOPSAILAI_IM_LEDGER_CLI", "/opt/custom/bin/topsailai-data")

    assert im_web_config.load_config().ledger_cli == "/opt/custom/bin/topsailai-data"


def test_config_ledger_cli_falls_back_on_an_empty_value(monkeypatch):
    """An empty value means unset, so the bare name decides."""
    monkeypatch.setenv("TOPSAILAI_IM_LEDGER_CLI", "   ")

    assert im_web_config.load_config().ledger_cli == im_web_config.DEFAULT_LEDGER_CLI


def test_config_show_meta_is_off_for_every_false_spelling(monkeypatch):
    """An explicit false spelling keeps the metadata line hidden."""
    for value in ("0", "false", "no", "off", "FALSE"):
        monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_SHOW_META", value)

        assert im_web_config.load_config().show_meta is False


def test_config_show_meta_falls_back_on_an_empty_value(monkeypatch):
    """An empty value means unset, so the default decides."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_SHOW_META", "   ")

    assert im_web_config.load_config().show_meta is False


def test_config_upload_dir_follows_the_media_dir(monkeypatch, tmp_path):
    """An operator who moved the media root moves the upload directory with it."""
    monkeypatch.delenv("TOPSAILAI_IM_IM_WEB_UPLOAD_DIR", raising=False)
    monkeypatch.setenv("TOPSAILAI_IM_MEDIA_DIR", str(tmp_path / "media"))

    resolved = im_web_config.load_config()

    assert resolved.upload_dir == str(tmp_path / "media" / "im-web-uploads")


def test_config_upload_dir_explicit_value_wins(monkeypatch, tmp_path):
    """An explicit upload directory is used as given."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_UPLOAD_DIR", str(tmp_path / "up"))

    assert im_web_config.load_config().upload_dir == str(tmp_path / "up")


def test_config_clamps_the_message_bound(monkeypatch):
    """A bound above the bridge limit must be clamped, not rejected by it."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_MAX_MESSAGES", "999")

    assert im_web_config.load_config().max_messages == 50


def test_config_ignores_an_older_env_spelling(monkeypatch, tmp_path):
    """No compatibility layer: an older spelling configures nothing."""
    for name in (
        "TOPSAILAI_IM_IM_WEB_HOST",
        "TOPSAILAI_IM_IM_WEB_PORT",
        "TOPSAILAI_IM_IM_WEB_MAX_MESSAGES",
        "TOPSAILAI_IM_IM_WEB_ALLOWED_HOSTS",
        "TOPSAILAI_IM_IM_WEB_UPLOAD_DIR",
        "TOPSAILAI_IM_LEDGER_OBJECT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TOPSAILAI_IM_WEB_HOST", "192.0.2.10")
    monkeypatch.setenv("TOPSAILAI_IM_WEB_PORT", "8791")
    monkeypatch.setenv("TOPSAILAI_IM_WEB_MAX_MESSAGES", "20")
    monkeypatch.setenv("TOPSAILAI_IM_WEB_ALLOWED_HOSTS", "192.0.2.10,localhost")
    monkeypatch.setenv("TOPSAILAI_IM_WEB_UPLOAD_DIR", str(tmp_path / "legacy-up"))

    resolved = im_web_config.load_config()

    assert resolved.host == im_web_config.DEFAULT_HOST
    assert resolved.port == im_web_config.DEFAULT_PORT
    assert resolved.max_messages == im_web_config.DEFAULT_MAX_MESSAGES
    assert resolved.allowed_hosts == im_web_config.DEFAULT_ALLOWED_HOSTS
    assert resolved.upload_dir != str(tmp_path / "legacy-up")


def test_config_falls_back_on_invalid_values(monkeypatch):
    """An invalid port or timeout must not become zero."""
    monkeypatch.setenv("TOPSAILAI_IM_IM_WEB_PORT", "not-a-port")
    monkeypatch.setenv("TOPSAILAI_IM_TIMEOUT_MS", "-5")

    resolved = im_web_config.load_config()

    assert resolved.port == im_web_config.DEFAULT_PORT
    assert resolved.bridge_timeout_s == pytest.approx(15.0)


MEDIA_HEADERS = {
    "Content-Type": "application/octet-stream",
    "X-Requested-With": "topsailai-im-web",
}


def test_upload_sends_the_file_through_the_bridge(channel):
    """An uploaded image must reach the agent intake and then WeChat."""
    status, body = channel.post(
        "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
    )

    payload = json.loads(body)
    assert status == 200
    assert payload == {"ok": True, "sent": True, "kind": "image", "injected": True}
    requests = channel.bridge.bridge.requests
    assert [request["action"] for request in requests] == [
        "inject_inbound",
        "send_media",
    ]
    sent = requests[1]
    assert sent["to"] == "operator@im.wechat"
    assert sent["kind"] == "image"
    assert sent["fallback_as_file"] is True
    assert sent["media_path"].endswith("shot.png")
    assert os.path.exists(sent["media_path"]), "a delivered upload is kept"


def test_upload_of_an_unknown_suffix_is_sent_as_a_file(channel):
    """An unusual suffix must not be refused; the bridge accepts any file."""
    status, body = channel.post(
        "/api/media?name=report.pdf", b"pdf-bytes", MEDIA_HEADERS
    )

    payload = json.loads(body)
    assert status == 200
    assert payload["kind"] == "file"
    assert channel.bridge.bridge.requests[0]["kind"] == "file"


def test_a_bridge_refusal_is_reported_and_the_upload_is_kept(channel):
    """A refused WeChat leg is a diagnostic; the agent already saw the file."""
    channel.bridge.bridge.reply_for(
        "send_media", {"ok": False, "error": "media path is outside the approved directories"}
    )

    status, body = channel.post(
        "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
    )

    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["injected"] is True
    assert "message_id" not in payload
    sent = channel.bridge.bridge.requests[1]
    assert os.path.exists(sent["media_path"]), "the agent intake accepted the upload"


def test_upload_requires_the_octet_stream_content_type(channel):
    """A form post cannot reach the upload endpoint."""
    status, body = channel.post(
        "/api/media?name=shot.png",
        b"png-bytes",
        {"Content-Type": "multipart/form-data", "X-Requested-With": "topsailai-im-web"},
    )

    assert status == 415
    assert channel.bridge.bridge.requests == []


def test_upload_requires_the_custom_header(channel):
    """A cross-origin page cannot set the custom header without a preflight."""
    status, body = channel.post(
        "/api/media?name=shot.png",
        b"png-bytes",
        {"Content-Type": "application/octet-stream"},
    )

    assert status == 403
    assert channel.bridge.bridge.requests == []


def test_upload_without_an_operator_is_refused_and_writes_nothing(tmp_path):
    """An empty allowlist leaves no recipient, so nothing is stored."""
    channel = Channel(tmp_path, operator_user="")
    try:
        status, body = channel.post(
            "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
        )
        uploads = tmp_path / "uploads"
        stored = list(uploads.iterdir()) if uploads.exists() else []
    finally:
        channel.close()

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False
    assert "operator" in payload["error"]
    assert channel.bridge.bridge.requests == []
    assert stored == []


def test_upload_without_a_directory_is_refused(tmp_path):
    """An unconfigured upload directory must refuse instead of guessing one."""
    channel = Channel(tmp_path, upload_dir="")
    try:
        status, body = channel.post(
            "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
        )
    finally:
        channel.close()

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False
    assert "upload directory" in payload["error"]
    assert channel.bridge.bridge.requests == []


def test_upload_refuses_an_empty_body(channel):
    """An empty upload must not reach the bridge."""
    status, body = channel.post("/api/media?name=shot.png", b"", MEDIA_HEADERS)

    assert status == 400
    assert json.loads(body)["ok"] is False
    assert channel.bridge.bridge.requests == []


def test_upload_refuses_a_body_above_the_cap(channel, monkeypatch):
    """One request must not be able to exhaust memory or disk."""
    monkeypatch.setattr(im_web_server, "MAX_UPLOAD_BYTES", 8)

    status, body = channel.post(
        "/api/media?name=shot.png", b"x" * 9, MEDIA_HEADERS
    )

    assert status == 413
    assert channel.bridge.bridge.requests == []


def test_media_refusal_uses_the_kind_cap(tmp_path):
    """Video has its own larger cap, so a 30 MiB clip is accepted and a 30 MiB image is not."""
    config = _config(tmp_path)
    channel = im_web_server.ImWebChannel(config)

    assert channel.media_refusal("clip.mp4", 30 * 1024 * 1024) == ""
    assert "cap" in channel.media_refusal("shot.png", 30 * 1024 * 1024)


def test_page_carries_the_file_row_and_no_inner_html(channel):
    """The page must offer an attachment row and must never write markup."""
    status, body = channel.get("/")

    assert status == 200
    assert 'id="attachments"' in body
    assert 'id="media-form"' not in body
    assert 'type="file"' in body
    assert "innerHTML" not in body


def test_messages_endpoint_asks_the_bridge_for_the_provenance_labels(channel):
    """The channel asks for source, destination, and delivery metadata."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("include_meta") is True


def test_messages_endpoint_shows_a_failed_wechat_delivery(channel):
    """A message whose WeChat leg failed must still appear, labelled failed."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "user_id": "operator@im.wechat",
                    "text": "the agent's answer",
                    "kind": "text",
                    "timestamp_ms": 1700000001000,
                    "source": "agent",
                    "destination": "user_wechat",
                    "direction": "out",
                    "delivery": "failed",
                }
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert payload["messages"] == [
        {
            "text": "the agent's answer",
            "kind": "text",
            "timestamp_ms": 1700000001000,
            "source": "agent",
            "destination": "user_wechat",
            "direction": "out",
            "delivery": "failed",
        }
    ]
    assert "user_id" not in body
    assert "operator@im.wechat" not in body


def _fake_ledger_cli(tmp_path):
    """Write a fake topsailai-data executable and return its directory.

    Args:
        tmp_path: The pytest temporary directory.

    Returns:
        str: Directory containing the fake executable.
    """
    directory = tmp_path / "bin"
    directory.mkdir()
    script = directory / "topsailai-data"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['file', 'list-dirs']:\n"
        "    folder = args[2]\n"
        "    if folder == '.':\n"
        "        print(json.dumps({'.': ['ledger.md', '2026']}))\n"
        "    else:\n"
        "        print(json.dumps({folder: ['Error: objectfs: folder does not exist']}))\n"
        "elif args[:2] == ['file', 'list']:\n"
        "    print(json.dumps({'folder': '.', 'files': ['ledger.md'], 'total': 1}))\n"
        "elif args[:2] == ['file', 'read']:\n"
        "    print('# Ledger')\n"
        "else:\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    os.chmod(script, 0o755)
    return str(directory)


def test_ledger_tree_endpoint_lists_the_configured_object(tmp_path, monkeypatch):
    """The sidebar tree reads the configured object through the CLI."""
    monkeypatch.setenv("PATH", _fake_ledger_cli(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    instance = Channel(tmp_path, ledger_object="ledger--object")
    try:
        status, body = instance.get("/api/ledger/tree?path=.")
    finally:
        instance.close()

    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["entries"] == [
        {"name": "2026", "folder": True},
        {"name": "ledger.md", "folder": False},
    ]


def test_ledger_tree_endpoint_reports_a_missing_folder(tmp_path, monkeypatch):
    """A missing folder is a 400 with the CLI's reason."""
    monkeypatch.setenv("PATH", _fake_ledger_cli(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    instance = Channel(tmp_path, ledger_object="ledger--object")
    try:
        status, body = instance.get("/api/ledger/tree?path=missing")
    finally:
        instance.close()

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False
    assert "does not exist" in payload["error"]


def test_ledger_file_endpoint_reads_markdown(tmp_path, monkeypatch):
    """The sidebar reads one Markdown file through the CLI."""
    monkeypatch.setenv("PATH", _fake_ledger_cli(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    instance = Channel(tmp_path, ledger_object="ledger--object")
    try:
        status, body = instance.get("/api/ledger/file?path=ledger.md")
    finally:
        instance.close()

    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["content"] == "# Ledger\n"


def test_ledger_tree_endpoint_uses_the_configured_cli_path(tmp_path, monkeypatch):
    """An absolute CLI path is used even when the service PATH cannot find it.

    The service runs with a minimal PATH that does not contain the topsailai-data
    install directory, so the configured path must be honoured on its own.
    """
    directory = _fake_ledger_cli(tmp_path)
    # The fake CLI's shebang is `env python3`, so PATH must still resolve the
    # interpreter; only the CLI's own directory is absent.
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    instance = Channel(
        tmp_path,
        ledger_object="ledger--object",
        ledger_cli=os.path.join(directory, "topsailai-data"),
    )
    try:
        status, body = instance.get("/api/ledger/tree?path=.")
    finally:
        instance.close()

    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["entries"] == [
        {"name": "2026", "folder": True},
        {"name": "ledger.md", "folder": False},
    ]


def test_ledger_tree_endpoint_reports_a_cli_that_is_not_installed(tmp_path, monkeypatch):
    """A CLI the PATH cannot resolve is reported, not silently skipped."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    instance = Channel(tmp_path, ledger_object="ledger--object")
    try:
        status, body = instance.get("/api/ledger/tree?path=.")
    finally:
        instance.close()

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False
    assert "not installed" in payload["error"]


def test_ledger_endpoints_are_disabled_without_a_configured_object(tmp_path):
    """An empty ledger object disables the sidebar instead of guessing."""
    instance = Channel(tmp_path)
    try:
        status, body = instance.get("/api/ledger/tree?path=.")
    finally:
        instance.close()

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False


def test_messages_endpoint_forwards_the_after_cursor(channel):
    """Polling asks the bridge for rows after the newest id."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages?after_id=42")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("after_id") == 42
    assert recent_requests[0].get("persisted") is True


def test_messages_endpoint_forwards_the_before_cursor(channel):
    """Backward history asks the bridge for rows before the oldest id."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages?before_id=7")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("before_id") == 7


def test_messages_endpoint_refuses_a_non_integer_cursor(channel):
    """A malformed cursor is a 400, not a silent full list."""
    status, body = channel.get("/api/messages?after_id=abc")

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False


def test_messages_endpoint_forwards_the_session_filter(channel):
    """A session query narrows the bridge read to that session only."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages?session_id=s-a")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("session_id") == "s-a"


def test_messages_endpoint_omits_the_session_filter_when_absent(channel):
    """Without a session query the bridge read stays unfiltered."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert "session_id" not in recent_requests[0]


def test_messages_endpoint_shows_the_session_label_when_the_bridge_reports_it(channel):
    """The session label is visible so the page can tell sessions apart."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "text": "hello",
                    "kind": "text",
                    "timestamp_ms": 1700000000000,
                    "source": "user_wechat",
                    "destination": "agent",
                    "session_id": "s-a",
                }
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert payload["messages"][0]["session_id"] == "s-a"


def test_messages_endpoint_carries_the_message_marker(channel):
    """The page API passes the business marker through and omits it when unset."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "text": "tagged",
                    "kind": "text",
                    "timestamp_ms": 1700000000000,
                    "source": "agent",
                    "destination": "user_wechat",
                    "marker": "biz-tag",
                },
                {
                    "text": "plain",
                    "kind": "text",
                    "timestamp_ms": 1700000000001,
                    "source": "agent",
                    "destination": "user_wechat",
                },
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert payload["messages"][0]["marker"] == "biz-tag"
    assert "marker" not in payload["messages"][1]


def test_messages_endpoint_reports_the_persisted_id_when_the_bridge_has_one(channel):
    """The page API carries the id and still never carries a user id."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "user_id": "operator@im.wechat",
                    "id": 42,
                    "text": "hello from wechat",
                    "kind": "text",
                    "timestamp_ms": 1700000000000,
                    "source": "user_wechat",
                    "destination": "agent",
                    "direction": "in",
                }
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert payload["messages"][0]["id"] == 42
    assert "user_id" not in body
    assert "operator@im.wechat" not in body


def test_messages_endpoint_omits_an_absent_id(channel):
    """A message the bridge never persisted carries no id key."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "text": "hello from wechat",
                    "kind": "text",
                    "timestamp_ms": 1700000000000,
                    "source": "user_wechat",
                    "destination": "agent",
                }
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert "id" not in payload["messages"][0]


def test_messages_endpoint_filters_the_durable_store_by_session(tmp_path):
    """A listener-down read honours the session filter on the stored rows."""
    store_url = f"sqlite:///{tmp_path / 'messages.db'}"
    weixin_direct_store.record_im_web_message(
        store_url, "answer a", user_id="operator@im.wechat", session_id="s-a"
    )
    weixin_direct_store.record_im_web_message(
        store_url, "answer b", user_id="operator@im.wechat", session_id="s-b"
    )
    config = _config(
        tmp_path,
        bridge_socket=str(tmp_path / "absent.sock"),
        message_store_url=store_url,
    )
    channel = im_web_server.ImWebChannel(config)

    result = channel.messages(session_id="s-a")

    assert result["ok"] is True
    assert [message["text"] for message in result["messages"]] == ["answer a"]


class _RecordingLog:
    """Record channel log lines in memory."""

    def __init__(self) -> None:
        self.lines = []

    def write(self, message: str) -> None:
        """Record one line."""
        self.lines.append(message)


def test_a_refused_upload_writes_one_log_line(tmp_path):
    """A refused upload must leave a diagnosable line in the channel log."""
    log = _RecordingLog()
    channel = Channel(tmp_path, log_sink=log, operator_user="")
    try:
        status, body = channel.post(
            "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
        )
    finally:
        channel.close()

    assert status == 400
    refused = [line for line in log.lines if "media upload refused" in line]
    assert len(refused) == 1
    assert refused[0].startswith("im_web: media upload refused: name=shot.png")


def test_a_bridge_refusal_writes_one_log_line(tmp_path):
    """A bridge refusal must leave a diagnosable line in the channel log."""
    log = _RecordingLog()
    channel = Channel(tmp_path, log_sink=log)
    channel.bridge.bridge.reply_for(
        "send_media", {"ok": False, "error": "media path is outside the approved directories"}
    )
    try:
        status, body = channel.post(
            "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
        )
    finally:
        channel.close()

    assert status == 200
    failed = [line for line in log.lines if "media wechat leg refused" in line]
    assert failed == [
        "im_web: media wechat leg refused: kind=image "
        "error=media path is outside the approved directories"
    ]


def _get_bytes(channel, path: str, host: str | None = None):
    """Perform one GET request and return the status, headers and raw bytes."""
    request = urllib.request.Request(channel.url(path))
    if host is not None:
        request.add_header("Host", host)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def test_a_delivered_upload_is_kept_and_named_by_the_message_id(channel):
    """A delivered upload stays on disk and the reply names its record."""
    channel.bridge.bridge.reply_for("send_media", {"ok": True, "message_id": 7})

    status, body = channel.post(
        "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
    )

    payload = json.loads(body)
    assert status == 200
    assert payload == {
        "ok": True,
        "sent": True,
        "kind": "image",
        "injected": True,
        "message_id": 7,
        "injected": True,
    }
    sent = channel.bridge.bridge.requests[1]
    assert os.path.exists(sent["media_path"]), "a delivered upload is kept"


def test_a_delivered_upload_is_injected_into_the_agent_intake(channel):
    """An upload must reach the agent through inject_inbound before WeChat."""
    channel.bridge.bridge.reply_for("send_media", {"ok": True, "message_id": 7})

    status, body = channel.post(
        "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
    )

    payload = json.loads(body)
    assert status == 200
    assert payload["injected"] is True
    requests = channel.bridge.bridge.requests
    assert [request["action"] for request in requests] == [
        "inject_inbound",
        "send_media",
    ]
    injected = requests[0]
    assert injected["kind"] == "image"
    assert injected["source"] == "im_web"
    assert injected["user_id"] == "operator@im.wechat"
    assert "[image message]" in injected["text"]
    assert "shot.png" in injected["text"]


def test_a_refused_injection_refuses_the_upload(channel):
    """A refused intake injection means the agent never saw the media."""
    channel.bridge.bridge.reply_for("send_media", {"ok": True, "message_id": 7})
    channel.bridge.bridge.reply_for(
        "inject_inbound", {"ok": False, "reason": "intake refused"}
    )

    status, body = channel.post(
        "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
    )

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False
    assert "agent intake refused" in payload["error"]
    # The WeChat leg must not run when the agent intake refused the media.
    assert [request["action"] for request in channel.bridge.bridge.requests] == [
        "inject_inbound"
    ]


def test_a_wechat_refusal_does_not_fail_a_delivered_upload(channel):
    """A closed weixin channel must not stop the upload from reaching the agent."""
    channel.bridge.bridge.reply_for(
        "send_media", {"ok": False, "error": "no conversation with operator"}
    )

    status, body = channel.post(
        "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
    )

    payload = json.loads(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["sent"] is True
    assert payload["injected"] is True
    assert "message_id" not in payload
    # The agent intake still ran, so the agent saw the file.
    assert [request["action"] for request in channel.bridge.bridge.requests] == [
        "inject_inbound",
        "send_media",
    ]


def test_a_delivered_upload_is_served_by_its_message_id(channel):
    """The page can fetch the bytes of the upload it sent."""
    channel.bridge.bridge.reply_for("send_media", {"ok": True, "message_id": 7})
    channel.post("/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS)

    status, headers, body = _get_bytes(channel, "/api/media/7")

    assert status == 200
    assert body == b"png-bytes"
    assert headers["Content-Type"] == "image/png"
    assert headers["Content-Length"] == str(len(b"png-bytes"))


def test_the_media_route_refuses_an_unknown_message_id(channel):
    """A message the channel never indexed has no media to serve."""
    status, headers, body = _get_bytes(channel, "/api/media/999")

    assert status == 404
    assert json.loads(body)["ok"] is False


def test_the_media_route_refuses_a_foreign_host(channel):
    """A foreign Host header must not reach the media route."""
    channel.bridge.bridge.reply_for("send_media", {"ok": True, "message_id": 7})
    channel.post("/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS)

    status, headers, body = _get_bytes(channel, "/api/media/7", host="evil.example")

    assert status == 403
    assert json.loads(body)["error"] == "host not allowed"


def test_the_media_route_refuses_a_path_like_message_id(channel):
    """A traversal attempt has no indexed message to resolve against."""
    status, headers, body = _get_bytes(channel, "/api/media/../../etc/passwd")

    assert status == 404


def test_a_message_with_a_kept_upload_carries_its_media_reference(channel):
    """The message list names the media the page may show for one record."""
    channel.bridge.bridge.reply_for("send_media", {"ok": True, "message_id": 7})
    channel.post("/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS)
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "id": 7,
                    "text": "[image message]",
                    "kind": "image",
                    "timestamp_ms": 1700000000000,
                    "source": "agent",
                    "destination": "user_wechat",
                    "direction": "out",
                    "delivery": "sent",
                }
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert payload["messages"][0]["media"] == {"kind": "image", "name": "shot.png"}


def test_a_message_without_a_kept_upload_carries_no_media_reference(channel):
    """A pruned or unknown upload leaves the message as plain text."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for(
        "recent",
        {
            "ok": True,
            "messages": [
                {
                    "id": 8,
                    "text": "[image message]",
                    "kind": "image",
                    "timestamp_ms": 1700000000000,
                    "source": "agent",
                    "destination": "user_wechat",
                    "direction": "out",
                    "delivery": "sent",
                }
            ],
        },
    )

    status, body = channel.get("/api/messages")

    payload = json.loads(body)
    assert status == 200
    assert "media" not in payload["messages"][0]


def test_a_recorded_upload_whose_wechat_leg_failed_is_kept_and_shown(tmp_path):
    """A recorded message is a success even when the WeChat leg failed."""
    log = _RecordingLog()
    channel = Channel(tmp_path, log_sink=log)
    channel.bridge.bridge.reply_for(
        "send_media",
        {
            "ok": True,
            "accepted": True,
            "sent": False,
            "message_id": 9,
            "reason": "ApiError: prepare failed",
        },
    )
    try:
        status, body = channel.post(
            "/api/media?name=shot.png", b"png-bytes", MEDIA_HEADERS
        )
        sent = channel.bridge.bridge.requests[1]
        kept = os.path.exists(sent["media_path"])
        served_status, _, served_body = _get_bytes(channel, "/api/media/9")
    finally:
        channel.close()

    payload = json.loads(body)
    assert status == 200
    assert payload == {
        "ok": True,
        "sent": True,
        "kind": "image",
        "injected": True,
        "message_id": 9,
        "injected": True,
    }
    assert kept, "a recorded upload is kept for the page"
    assert served_status == 200
    assert served_body == b"png-bytes"
    assert any("media recorded but not delivered" in line for line in log.lines)
    assert any("media recorded but not delivered" in line for line in log.lines)


def test_messages_endpoint_forwards_the_limit(channel):
    """A page that asks for a page of messages gets that many, not the ceiling."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages?limit=5")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("limit") == 5


def test_messages_endpoint_uses_the_configured_maximum_when_limit_is_absent(channel):
    """A read without a limit keeps the configured maximum."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("limit") == channel.config.max_messages


def test_messages_endpoint_clamps_the_limit_to_the_configured_maximum(tmp_path):
    """A limit above the configured maximum cannot widen the read."""
    channel = Channel(tmp_path, max_messages=20)
    try:
        channel.bridge.bridge.reply_for(
            "status", {"ok": True, "logged_in": True, "account_id": "bot"}
        )
        channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

        channel.get("/api/messages?limit=100")

        recent_requests = [
            request
            for request in channel.bridge.bridge.requests
            if request.get("action") == "recent"
        ]
        assert recent_requests
        assert recent_requests[0].get("limit") == 20
    finally:
        channel.close()


def test_messages_endpoint_clamps_a_non_positive_limit_to_one(channel):
    """A zero or negative limit reads one message rather than none."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages?limit=0")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("limit") == 1


def test_messages_endpoint_refuses_a_non_integer_limit(channel):
    """A malformed limit is a 400, not a silent full list."""
    status, body = channel.get("/api/messages?limit=abc")

    payload = json.loads(body)
    assert status == 400
    assert payload["ok"] is False


def test_messages_endpoint_durable_read_honours_the_limit(tmp_path):
    """The listener-down fallback reads no more than the requested page."""
    store_url = f"sqlite:///{tmp_path / 'messages.db'}"
    for index in range(3):
        weixin_direct_store.record_im_web_message(
            store_url, f"answer {index}", user_id="operator@im.wechat"
        )
    config = _config(
        tmp_path,
        bridge_socket=str(tmp_path / "absent.sock"),
        message_store_url=store_url,
    )
    channel = im_web_server.ImWebChannel(config)

    result = channel.messages(limit=2)

    assert result["ok"] is True
    assert result["durable"] is True
    assert [message["text"] for message in result["messages"]] == [
        "answer 1",
        "answer 2",
    ]


def test_messages_endpoint_forwards_the_destination_filter(channel):
    """A destination query narrows the bridge read to that destination only."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages?destination=user_wechat")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert recent_requests[0].get("destination") == "user_wechat"


def test_messages_endpoint_omits_the_destination_filter_when_absent(channel):
    """Without a destination query the bridge read stays unfiltered."""
    channel.bridge.bridge.reply_for(
        "status", {"ok": True, "logged_in": True, "account_id": "bot"}
    )
    channel.bridge.bridge.reply_for("recent", {"ok": True, "messages": []})

    channel.get("/api/messages")

    recent_requests = [
        request
        for request in channel.bridge.bridge.requests
        if request.get("action") == "recent"
    ]
    assert recent_requests
    assert "destination" not in recent_requests[0]


def test_messages_endpoint_filters_the_durable_store_by_destination(tmp_path):
    """A listener-down read honours the destination filter on the stored rows."""
    store_url = f"sqlite:///{tmp_path / 'messages.db'}"
    weixin_direct_store.record_im_web_message(
        store_url, "web answer", user_id="operator@im.wechat"
    )
    weixin_direct_store.record_im_web_message(
        store_url, "wechat notice", user_id="operator@im.wechat"
    )
    connection = sqlite3.connect(str(tmp_path / "messages.db"))
    try:
        connection.execute(
            "UPDATE bridge_messages SET destination = ? WHERE text = ?",
            ("user_wechat", "wechat notice"),
        )
        connection.commit()
    finally:
        connection.close()
    config = _config(
        tmp_path,
        bridge_socket=str(tmp_path / "absent.sock"),
        message_store_url=store_url,
    )
    channel = im_web_server.ImWebChannel(config)

    result = channel.messages(destination="user_wechat")

    assert result["ok"] is True
    assert result["durable"] is True
    assert [message["text"] for message in result["messages"]] == ["wechat notice"]
