'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-31
Purpose: Serve the TCP adapter channel over HTTP on a TCP port.

The adapter is a sibling channel beside im_web and WeChat: a separate process
that connects to the bridge socket and offers a network-facing transport. It is
off by default (`TOPSAILAI_WEIXIN_TCP_CHANNEL_ENABLED`), so a deployment that
sets nothing keeps the Unix socket path and every existing behaviour unchanged.

The channel has no user identity and no login of its own, so the network
transport is guarded by a bearer token read from the environment:

- an enabled channel with an empty token refuses to start, never listens open;
- every request must carry `Authorization: Bearer <token>`, compared in
  constant time;
- the bind stays loopback by default;
- a request whose Host header is not an allowed host name is refused, because a
  page on another origin could otherwise reach the port through DNS rebinding;
- the request body is bounded, so one request cannot exhaust memory.

One route, `POST /api/action`, carries a JSON object whose `action` names one of
the four actions the local web channel already uses. The adapter adds no bridge
action and forwards nothing else: the dispatch table stays at eleven actions.
'''

from __future__ import annotations

import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tcp_channel_bridge  # noqa: E402  (path is prepared above)
from tcp_channel_config import TcpChannelConfig, load_config  # noqa: E402

# A request body is bounded: the bridge refuses text above 8000 characters, and
# a JSON envelope adds a little on top. The cap keeps one request from
# exhausting memory.
MAX_BODY_BYTES = 64 * 1024
# The content type the action endpoint accepts. A form post cannot set it, so a
# cross-origin form cannot reach the endpoint.
ACTION_CONTENT_TYPE = "application/json"
# The fields the caller may see. `user_id` is deliberately absent: the channel
# has no user concept and must not disclose the transport identity.
VISIBLE_FIELDS = ("text", "kind", "timestamp_ms", "source", "destination")
OPTIONAL_VISIBLE_FIELDS = ("id", "direction", "delivery", "session_id", "marker")


def _visible(message):
    """Reduce one bridge message to the fields a caller may see.

    Args:
        message (dict): One message as the bridge reported it.

    Returns:
        dict: The visible fields only.
    """
    visible = {field: message.get(field) for field in VISIBLE_FIELDS}
    for field in OPTIONAL_VISIBLE_FIELDS:
        value = message.get(field)
        if value:
            visible[field] = value
    return visible


class TcpChannel:
    """The bridge-facing half of the channel, kept free of HTTP details."""

    def __init__(self, config: TcpChannelConfig, log_sink=None) -> None:
        """Store the resolved configuration.

        Args:
            config (TcpChannelConfig): Resolved TCP channel configuration.
            log_sink: Optional sink exposing `write(text)`.
        """
        self._config = config
        self._log = log_sink

    def _write_log(self, text: str) -> None:
        """Write one line to the log sink when one is configured.

        Args:
            text (str): The line to record.
        """
        if self._log is not None:
            self._log.write("tcp_channel: " + text)

    def status(self):
        """Read the bridge login state.

        Returns:
            dict: `ok` and the bridge status fields, or an explicit error.
        """
        try:
            reply = tcp_channel_bridge.status(self._config)
        except tcp_channel_bridge.BridgeError as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, "logged_in": bool(reply.get("logged_in"))}

    def recent(self, request):
        """Read the newest messages the bridge has observed.

        Args:
            request (dict): The decoded request body.

        Returns:
            dict: `ok` and the visible messages, or an explicit error.
        """
        limit = request.get("limit", 50)
        if isinstance(limit, bool) or not isinstance(limit, int):
            return {"ok": False, "error": "parameter 'limit' must be an integer"}
        after_id = request.get("after_id")
        before_id = request.get("before_id")
        for name, value in (("after_id", after_id), ("before_id", before_id)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                return {
                    "ok": False,
                    "error": f"parameter '{name}' must be a positive integer",
                }
        if after_id is not None and before_id is not None:
            return {"ok": False, "error": "after_id and before_id are mutually exclusive"}
        session_id = request.get("session_id") or ""
        if not isinstance(session_id, str):
            return {"ok": False, "error": "parameter 'session_id' must be a string"}
        try:
            messages = tcp_channel_bridge.recent(
                self._config,
                limit,
                after_id=after_id,
                before_id=before_id,
                session_id=session_id.strip(),
            )
        except tcp_channel_bridge.BridgeError as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, "messages": [_visible(message) for message in messages]}

    def inject_inbound(self, request):
        """Feed one message through the listener's own inbound intake.

        The recipient is the configured operator, never a caller-supplied user
        id: a network caller must not be able to address another conversation.

        Args:
            request (dict): The decoded request body.

        Returns:
            dict: `ok` and `injected` when the bridge accepted the message.
        """
        text = request.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "message text must not be empty"}
        if len(text) > tcp_channel_bridge.MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": (
                    f"text is longer than {tcp_channel_bridge.MAX_TEXT_CHARS} characters"
                ),
            }
        kind = request.get("kind") or "text"
        if not isinstance(kind, str) or not kind.strip():
            return {"ok": False, "error": "parameter 'kind' must be a non-empty string"}
        operator = self._config.operator_user
        if not operator:
            return {
                "ok": False,
                "error": (
                    "no operator is configured; set the first entry of "
                    "TOPSAILAI_WEIXIN_ALLOWED_USERS so the channel has intake context"
                ),
            }
        try:
            injected = tcp_channel_bridge.inject_inbound(
                self._config, operator, text, kind=kind.strip()
            )
        except tcp_channel_bridge.BridgeError as error:
            return {"ok": False, "error": str(error)}
        if not injected.get("ok"):
            refusal = {
                "ok": False,
                "error": injected.get("error") or "the listener refused the message",
            }
            if injected.get("reason"):
                refusal["reason"] = injected["reason"]
            if injected.get("detail"):
                refusal["detail"] = injected["detail"]
            return refusal
        return {"ok": True, "injected": True}

    def send_media(self, request):
        """Send one local media file to the configured WeChat conversation.

        The path must sit inside the channel's own media directory, so a network
        caller cannot name an arbitrary file the bridge would accept.

        Args:
            request (dict): The decoded request body.

        Returns:
            dict: `ok` and the bridge reply fields, or an explicit error.
        """
        media_path = request.get("media_path")
        refusal = tcp_channel_bridge.media_path_refusal(
            self._config.media_dir, media_path
        )
        if refusal:
            self._write_log(f"media send refused: {refusal}")
            return {"ok": False, "error": refusal}
        kind = request.get("kind") or "file"
        if not isinstance(kind, str) or not kind.strip():
            return {"ok": False, "error": "parameter 'kind' must be a non-empty string"}
        operator = self._config.operator_user
        if not operator:
            return {
                "ok": False,
                "error": (
                    "no operator is configured; set the first entry of "
                    "TOPSAILAI_WEIXIN_ALLOWED_USERS so the channel has a recipient"
                ),
            }
        try:
            reply = tcp_channel_bridge.send_media(
                self._config, operator, media_path.strip(), kind.strip()
            )
        except tcp_channel_bridge.BridgeError as error:
            return {"ok": False, "error": str(error)}
        if not reply.get("ok"):
            return {
                "ok": False,
                "error": reply.get("error") or "the bridge refused the media send",
            }
        result = {"ok": True, "sent": bool(reply.get("sent", True))}
        message_id = reply.get("message_id")
        if isinstance(message_id, int) and not isinstance(message_id, bool):
            result["message_id"] = message_id
        return result

    def dispatch(self, request):
        """Route one decoded request to the matching action.

        Args:
            request (dict): The decoded request body.

        Returns:
            dict: The action reply, or an explicit refusal.
        """
        action = request.get("action")
        if not isinstance(action, str) or action not in tcp_channel_bridge.ALLOWED_ACTIONS:
            return {
                "ok": False,
                "error": f"action not allowed: {action!r}",
            }
        if action == "status":
            return self.status()
        if action == "recent":
            return self.recent(request)
        if action == "inject_inbound":
            return self.inject_inbound(request)
        return self.send_media(request)


class TcpChannelHandler(BaseHTTPRequestHandler):
    """Serve the one action route."""

    server_version = "TopsailAIWeixinTcpChannel/1.0"
    channel: TcpChannel | None = None
    allowed_hosts: tuple[str, ...] = ()
    token: str = ""
    log_sink = None

    def log_message(self, format, *args):  # noqa: A002 (stdlib signature)
        """Route the stdlib access log into the channel's own log sink.

        Args:
            format (str): The stdlib format string.
            *args: The format arguments.
        """
        sink = self.log_sink
        if sink is not None:
            sink.write("tcp_channel: " + (format % args))

    def _host_allowed(self) -> bool:
        """Report whether the request's Host header names an allowed host.

        Returns:
            bool: True when the host name is allowed.
        """
        raw = (self.headers.get("Host") or "").strip().lower()
        if not raw:
            return False
        host = raw.rsplit(":", 1)[0] if not raw.startswith("[") else raw.split("]")[0] + "]"
        host = host.strip("[]")
        return host in self.allowed_hosts

    def _token_allowed(self) -> bool:
        """Report whether the request carries the configured bearer token.

        The comparison is constant time, so a caller cannot learn the token one
        byte at a time from the response timing.

        Returns:
            bool: True when the Authorization header carries the token.
        """
        header = (self.headers.get("Authorization") or "").strip()
        if not header.lower().startswith("bearer "):
            return False
        presented = header[len("bearer "):].strip()
        if not presented or not self.token:
            return False
        return hmac.compare_digest(presented, self.token)

    def _send_json(self, status: int, payload: dict) -> None:
        """Write one JSON reply.

        Args:
            status (int): HTTP status code.
            payload (dict): The reply body.
        """
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_length(self):
        """Read the declared body length, or report why it is unusable.

        Returns:
            tuple: The length and None, or None and the refusal reply.
        """
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return None, {"ok": False, "error": "invalid Content-Length"}
        if length <= 0:
            return None, {"ok": False, "error": "request body is empty"}
        return length, None

    def do_POST(self):  # noqa: N802 (stdlib naming)
        """Accept one action request."""
        if not self._host_allowed():
            self._send_json(403, {"ok": False, "error": "host not allowed"})
            return
        if not self._token_allowed():
            self._send_json(401, {"ok": False, "error": "unauthorized"})
            return
        if self.path.split("?", 1)[0] != "/api/action":
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0]
        if content_type.strip().lower() != ACTION_CONTENT_TYPE:
            self._send_json(
                415, {"ok": False, "error": "Content-Type must be application/json"}
            )
            return

        length, refusal = self._read_length()
        if refusal is not None:
            self._send_json(400, refusal)
            return
        if length > MAX_BODY_BYTES:
            self._send_json(413, {"ok": False, "error": "request body is too large"})
            return

        raw = self.rfile.read(length)
        try:
            request = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            self._send_json(400, {"ok": False, "error": f"invalid JSON: {error}"})
            return
        if not isinstance(request, dict):
            self._send_json(400, {"ok": False, "error": "request must be a JSON object"})
            return

        result = self.channel.dispatch(request)
        self._send_json(200 if result.get("ok") else 400, result)


def build_server(config: TcpChannelConfig, log_sink=None) -> ThreadingHTTPServer:
    """Build the HTTP server for one channel run.

    Args:
        config (TcpChannelConfig): Resolved TCP channel configuration.
        log_sink: Optional sink exposing `write(text)`.

    Returns:
        ThreadingHTTPServer: The bound server, ready to serve.
    """
    channel = TcpChannel(config, log_sink=log_sink)

    class BoundHandler(TcpChannelHandler):
        """The handler bound to this channel's configuration."""

        pass

    BoundHandler.channel = channel
    BoundHandler.allowed_hosts = tuple(host.lower() for host in config.allowed_hosts)
    BoundHandler.token = config.token
    BoundHandler.log_sink = log_sink

    server = ThreadingHTTPServer((config.host, config.port), BoundHandler)
    server.daemon_threads = True
    return server


class StderrLog:
    """Write channel log lines to stderr, which the unit sends to journald."""

    def write(self, message: str) -> None:
        """Write one line to stderr and flush it.

        Args:
            message (str): The line to record.
        """
        sys.stderr.write(f"[weixin-tcp-channel] {message}\n")
        sys.stderr.flush()


def main() -> int:
    """Run the TCP adapter channel until it is stopped.

    Returns:
        int: Process exit code.
    """
    config = load_config()
    if not config.enabled:
        sys.stderr.write(
            "[weixin-tcp-channel] disabled; set "
            "TOPSAILAI_WEIXIN_TCP_CHANNEL_ENABLED=1 to serve\n"
        )
        sys.stderr.flush()
        return 0
    if not config.token:
        sys.stderr.write(
            "[weixin-tcp-channel] refusing to start: "
            "TOPSAILAI_WEIXIN_TCP_CHANNEL_TOKEN is empty\n"
        )
        sys.stderr.flush()
        return 1
    server = build_server(config, log_sink=StderrLog())
    host, port = server.server_address[:2]
    sys.stderr.write(f"[weixin-tcp-channel] listening on http://{host}:{port}\n")
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
