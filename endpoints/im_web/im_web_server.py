'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Serve the local im_web endpoint page and its bridge-backed actions.

The channel is a bridge client, not a second listener. It reads the bridge's
bounded message view through the existing `recent` action and shows source,
destination and kind without directional chat sides. Text from the page enters
the listener's own inbound intake through `inject_inbound`; the bridge routes it
to the default agent destination, and the channel does not copy it to WeChat.
An explicitly selected upload still uses `send_media` to reach WeChat, and a
recorded upload is also injected into the listener's inbound intake so the
agent sees the media the operator sent. The channel never owns the bot token,
polls WeChat, or reads listener state files.

There is no user identity: no login, no account, no user id in the page or in
its API. The single recipient is the configured operator, resolved by the
server from the first entry of `TOPSAILAI_IM_ALLOWED_USERS`. An empty
allowlist leaves no operator, and the channel then refuses to send instead of
guessing a recipient.

Access control is structural rather than a login:

- the server binds loopback by default, because the channel has no
  authentication;
- a request whose Host header is not an allowed host name is refused, because a
  page on another origin could otherwise reach the loopback port through DNS
  rebinding and read the conversation;
- the send and upload endpoints require a custom request header, which a
  cross-origin page cannot set without a preflight the server never answers, so
  a foreign page cannot drive them;
- the send endpoint requires a JSON content type, and the upload endpoint
  requires `application/octet-stream`, so a form post cannot reach either;
- the request body is bounded, so one request cannot exhaust memory.
'''

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import im_web_bridge  # noqa: E402  (path is prepared above)
import im_web_media  # noqa: E402  (path is prepared above)
import im_web_ledger  # noqa: E402  (path is prepared above)
from im_web_config import DEFAULT_TIME_FORMAT, ImWebConfig, load_config  # noqa: E402
from im_web_page import render_page  # noqa: E402

# A message body is bounded: the bridge refuses text above 8000 characters, and
# a JSON envelope adds a little on top. The cap keeps one request from
# exhausting memory.
MAX_BODY_BYTES = 64 * 1024
# An upload is bounded by the bridge's own largest cap, so a body the bridge
# would refuse is never written to disk in the first place.
MAX_UPLOAD_BYTES = im_web_media.MAX_VIDEO_BYTES
# The content type the upload endpoint accepts. A form post cannot set it, so a
# cross-origin form cannot reach the endpoint.
UPLOAD_CONTENT_TYPE = "application/octet-stream"
# The header a same-origin page sets on send and upload. A cross-origin page
# cannot set a custom header without a preflight, and this server answers no
# preflight.
SEND_HEADER = "X-Requested-With"
SEND_HEADER_VALUE = "topsailai-im-web"
# The fields the page is allowed to see. `user_id` is deliberately absent: the
# channel has no user concept and must not disclose the transport identity.
# Source, destination and kind are the page's primary labels. The persisted id,
# direction, delivery, session and the source family are secondary labels
# retained when the bridge reported them, so an older bridge that sends no
# family keeps the documented shape and the page derives it from the source.
VISIBLE_FIELDS = ("text", "kind", "timestamp_ms", "source", "destination")
OPTIONAL_VISIBLE_FIELDS = (
    "id", "direction", "delivery", "session_id", "source_kind", "marker"
)


def _visible(message):
    """Reduce one bridge message to the fields the page may show.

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


class ImWebChannel:
    """The bridge-facing half of the channel, kept free of HTTP details."""

    def __init__(self, config: ImWebConfig, log_sink=None) -> None:
        """Store the resolved configuration and the upload store.

        Args:
            config (ImWebConfig): Resolved im_web channel configuration.
            log_sink: Optional sink exposing `write(text)`.
        """
        self._config = config
        self._log = log_sink
        self._uploads = im_web_media.UploadStore(config.upload_dir, log=log_sink)
        self._ledger = im_web_ledger.LedgerReader(
            config.ledger_object, executable=config.ledger_cli
        )

    def _write_log(self, text: str) -> None:
        """Write one line to the log sink when one is configured.

        Args:
            text (str): The line to record.
        """
        if self._log is not None:
            self._log.write("im_web: " + text)

    def _effective_limit(self, limit):
        """Resolve the page's requested read size against the configured ceiling.

        The configured maximum stays the ceiling, so a caller can ask for fewer
        messages than the page shows by default but never for more. An absent
        value keeps the configured maximum, which is what every caller that
        does not page gets.

        Args:
            limit (int | None): The caller's requested size, or None.

        Returns:
            int: The bounded number of messages to read.
        """
        if limit is None:
            return self._config.max_messages
        return max(1, min(int(limit), self._config.max_messages))

    def messages(
        self, after_id=None, before_id=None, session_id="", limit=None, destination=""
    ):
        """Read the newest messages in both directions and the login state.
        When the bridge socket is unreachable the listener is not running, so
        the read falls back to the durable message store and reports that the
        listener is down. A store that cannot be read is still an explicit
        error, never an empty success.

        Args:
            after_id (int | None): Select rows newer than this id.
            before_id (int | None): Select rows older than this id.
            session_id (str): Optional session filter.
            limit (int | None): Requested read size, bounded by the configured
                maximum; None keeps the configured maximum.
            destination (str): Optional destination filter; a non-empty value
                selects only the records written for that destination.

        Returns:
            dict: `ok`, `messages`, `logged_in`, `durable`, and `error` when
                neither the bridge nor the durable store could be read.
        """
        bounded = self._effective_limit(limit)
        try:
            state = im_web_bridge.status(self._config)
            messages = im_web_bridge.recent(
                self._config,
                bounded,
                after_id=after_id,
                before_id=before_id,
                session_id=session_id,
                destination=destination,
            )
        except im_web_bridge.BridgeError as error:
            return self._durable_messages(str(error), session_id, bounded, destination)
        return {
            "ok": True,
            "logged_in": bool(state.get("logged_in")),
            "messages": [self._with_media(message) for message in messages],
        }

    def _with_media(self, message):
        """Add the media reference the page may show for one message.

        A media message the channel sent carries only the placeholder text, so
        the page needs the upload it kept to show the image itself. The
        reference is added only when the upload is still kept, so a message
        whose file was pruned shows its text and nothing broken.

        Args:
            message (dict): One message as the bridge reported it.

        Returns:
            dict: The visible fields, plus `media` when an upload is kept.
        """
        visible = _visible(message)
        media = self._uploads.lookup(message.get("id"))
        if media is not None:
            visible["media"] = {
                "kind": media["kind"],
                "name": media["name"],
            }
        return visible

    def media(self, message_id):
        """Return the kept upload one persisted message may show.

        Args:
            message_id (str): The persisted row id from the request path.

        Returns:
            dict | None: The upload record, or None when it is unknown.
        """
        return self._uploads.lookup(message_id)

    def ledger_folder(self, path="."):
        """List one configured ledger folder through topsailai-data."""
        try:
            listing = self._ledger.list_folder(path)
        except im_web_ledger.LedgerError as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, **listing}

    def ledger_file(self, path):
        """Read one configured ledger Markdown file through topsailai-data."""
        try:
            document = self._ledger.read_file(path)
        except im_web_ledger.LedgerError as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, **document}
    def _durable_messages(self, bridge_error, session_id="", limit=None, destination=""):
        """Read the durable store after the bridge socket was unreachable.

        Args:
            bridge_error (str): The bridge failure that triggered the fallback.
            session_id (str): Optional session filter forwarded to the store.
            limit (int | None): Requested read size, bounded by the configured
                maximum; None keeps the configured maximum.
            destination (str): Optional destination filter forwarded to the
                store, so the listener-down read honours the same scope as the
                bridge read.

        Returns:
            dict: The durable read result, or the bridge error when the store
                itself cannot be read.
        """
        try:
            messages = im_web_bridge.durable_recent(
                self._config,
                self._effective_limit(limit),
                session_id,
                destination,
            )
        except im_web_bridge.BridgeError as error:
            return {
                "ok": False,
                "error": f"{bridge_error}; {error}",
                "messages": [],
            }
        return {
            "ok": True,
            "logged_in": False,
            "durable": True,
            "messages": [self._with_media(message) for message in messages],
        }

    def send(self, text):
        """Feed one im_web message through the listener's inbound intake.

        The request names im_web as its source. The bridge owns the routing and
        sends a message with no explicit destination to the default `agent`
        endpoint. No WeChat send follows this accepted injection.

        Args:
            text (str): The message text.

        Returns:
            dict: `ok` and `injected` when the bridge accepted the message.
        """
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "message text must not be empty"}
        if len(text) > im_web_bridge.MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": (
                    f"text is longer than {im_web_bridge.MAX_TEXT_CHARS} characters"
                ),
            }
        operator = self._config.operator_user
        if not operator:
            return {
                "ok": False,
                "error": (
                    "no operator is configured; set the first entry of "
                    "TOPSAILAI_IM_ALLOWED_USERS so the channel has intake context"
                ),
            }

        try:
            injected = im_web_bridge.inject_inbound(self._config, operator, text)
        except im_web_bridge.BridgeError as error:
            return {"ok": False, "error": str(error)}
        if not injected.get("ok"):
            # The listener's intake can refuse the message after the bridge
            # accepted the request, so the refusal reason travels to the page
            # instead of a blanket success the operator cannot act on.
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

    def media_refusal(self, name, length):
        """Report why an upload cannot be accepted, before any byte is written.

        The checks run before the body is stored, so a refused upload never
        touches the disk. The bridge stays the authority on the path, the kind
        and the size; this only refuses what the bridge would refuse anyway, so
        the operator gets a usable message instead of a written file.

        Args:
            name (str): The uploaded file name.
            length (int): The declared body length in bytes.

        Returns:
            str: The refusal reason, or an empty string when the upload may be
                stored.
        """
        if not self._config.operator_user:
            return (
                "no operator is configured; set the first entry of "
                "TOPSAILAI_IM_ALLOWED_USERS so the channel has a recipient"
            )
        if not self._config.upload_dir:
            return "no upload directory is configured"
        if length <= 0:
            return "upload body is empty"
        kind = im_web_media.kind_for(name)
        cap = im_web_media.max_bytes_for(kind)
        if length > cap:
            return f"{kind} upload exceeds the {cap} byte cap"
        return ""

    def send_media(self, name, stream, length):
        """Store one upload, feed it to the agent, and try the WeChat leg.

        The agent intake is the success boundary: once the listener's inbound
        intake accepts the media, the upload has reached the agent and the
        reply reflects the file content. The WeChat leg is an optional outbound
        attempt whose refusal is a service-layer diagnostic, never a failure,
        because a deployment with the weixin channel closed has no WeChat
        conversation to send to and the agent must still see the file.

        The injection runs before the WeChat leg so a closed weixin channel
        cannot stop the upload. The injected text mirrors the WeChat inbound
        media format so the agent receives the stored path and can open the
        file. A refused injection is logged and reported, because then the
        agent never saw the media. A recorded WeChat send is kept for a bounded
        display window and indexed by the persisted message id, so the page can
        show the media it sent.


        Args:
            name (str): The uploaded file name.
            stream: Object exposing `read(size)`.
            length (int): The declared body length in bytes.

        Returns:
            dict: `ok`, `sent`, `kind`, `injected` when the agent intake
                accepted the media, `message_id` when the bridge recorded the
                WeChat send, and `error` when the upload could not be stored or
                the agent intake refused it.
        """
        refusal = self.media_refusal(name, length)
        if refusal:
            self._write_log(f"media upload refused: name={name} reason={refusal}")
            return {"ok": False, "error": refusal}
        kind = im_web_media.kind_for(name)
        try:
            path = self._uploads.save(name, stream, length)
        except (OSError, ValueError) as error:
            self._write_log(f"media upload could not be stored: {error}")
            return {"ok": False, "error": f"upload could not be stored: {error}"}

        # The agent intake runs first: it is the weixin-free path, so a closed
        # weixin channel cannot stop the upload from reaching the agent.
        injected = self._inject_media(kind, path)
        if not injected:
            self._uploads.remove(path)
            self._write_log(
                f"media upload refused by the agent intake: kind={kind} name={name}"
            )
            return {
                "ok": False,
                "error": "the agent intake refused the media",
            }

        result = {"ok": True, "sent": True, "kind": kind, "injected": True}

        # The WeChat leg is optional. A refusal is logged as a diagnostic and
        # does not turn a delivered upload into a failure.
        try:
            reply = im_web_bridge.send_media(
                self._config, self._config.operator_user, path, kind
            )
        except im_web_bridge.BridgeError as error:
            self._write_log(f"media wechat leg failed: kind={kind} error={error}")
            return result
        if not reply.get("ok"):
            self._write_log(
                f"media wechat leg refused: kind={kind} "
                f"error={reply.get('error') or 'the bridge refused the media send'}"
            )
            return result
        message_id = reply.get("message_id")
        if isinstance(message_id, int) and not isinstance(message_id, bool) and message_id > 0:
            self._uploads.remember(message_id, path, kind, name)
            result["message_id"] = message_id
            if not reply.get("sent", True):
                self._write_log(
                    f"media recorded but not delivered: kind={kind} "
                    f"message_id={message_id} "
                    f"reason={reply.get('reason') or 'unknown'}"
                )
        return result

    def _inject_media(self, kind, path):
        """Feed one stored upload into the listener's inbound intake.

        The injected text mirrors the WeChat inbound media format so the agent
        sees the same `[<kind> message]` header and the stored path it would
        get from a real WeChat media item. A non-text kind bypasses the
        listener's short-message guard, so the injection is accepted even
        though the text is short.

        Args:
            kind (str): The media kind, one of image, video, voice, or file.
            path (str): Absolute path of the stored upload.

        Returns:
            bool: True when the bridge accepted the injection, False otherwise.
        """
        text = f"[{kind} message]\n[{kind} saved at {path}]"
        try:
            injected = im_web_bridge.inject_inbound(
                self._config, self._config.operator_user, text, kind=kind
            )
        except im_web_bridge.BridgeError as error:
            self._write_log(f"media intake injection failed: kind={kind} error={error}")
            return False
        if not injected.get("ok"):
            self._write_log(
                f"media intake injection refused: kind={kind} "
                f"reason={injected.get('reason') or injected.get('error') or 'unknown'}"
            )
            return False
        return True


class ImWebHandler(BaseHTTPRequestHandler):
    """Serve the page and the two JSON endpoints."""

    server_version = "TopsailAIWeixinImWeb/1.0"
    # The channel is a local tool, so the default per-request log line is
    # replaced by the listener-style log the caller supplies.
    channel: ImWebChannel | None = None
    allowed_hosts: tuple[str, ...] = ()
    # Whether the page shows the small message metadata line; bound from the
    # channel configuration by build_server.
    show_meta: bool = False
    # How a message timestamp is rendered ("local" or "relative"); bound from
    # the channel configuration by build_server.
    time_format: str = DEFAULT_TIME_FORMAT
    log_sink = None

    def log_message(self, format, *args):  # noqa: A002 (stdlib signature)
        """Route the stdlib access log into the channel's own log sink.

        Args:
            format (str): The stdlib format string.
            *args: The format arguments.
        """
        sink = self.log_sink
        if sink is not None:
            sink.write("im_web: " + (format % args))

    def _host_allowed(self) -> bool:
        """Report whether the request's Host header names an allowed host.

        A page on another origin can reach a loopback port through DNS
        rebinding, so the Host header is checked before any data is served.

        Returns:
            bool: True when the host name is allowed.
        """
        raw = (self.headers.get("Host") or "").strip().lower()
        if not raw:
            return False
        host = raw.rsplit(":", 1)[0] if not raw.startswith("[") else raw.split("]")[0] + "]"
        host = host.strip("[]")
        return host in self.allowed_hosts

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
        self.end_headers()
        if not getattr(self, "_head_only", False):
            self.wfile.write(body)

    def _send_html(self, status: int, document: str) -> None:
        """Write one HTML reply.

        Args:
            status (int): HTTP status code.
            document (str): The page document.
        """
        body = document.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not getattr(self, "_head_only", False):
            self.wfile.write(body)

    def do_HEAD(self):  # noqa: N802 (stdlib naming)
        """Answer a HEAD request with the GET headers and no body.

        A probe such as a health check or a browser preflight sends HEAD, and
        the stdlib handler answers 501 when no method exists. The headers are
        the GET headers, so a probe sees the same status and length the page
        would receive.
        """
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

    def do_GET(self):  # noqa: N802 (stdlib naming)
        """Serve the page or the message list."""
        if not self._host_allowed():
            self._send_json(403, {"ok": False, "error": "host not allowed"})
            return
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send_html(200, render_page(show_meta=self.show_meta, time_format=self.time_format))
            return
        if path == "/api/messages":
            query = parse_qs(urlsplit(self.path).query)
            try:
                after_raw = (query.get("after_id") or [""])[0]
                before_raw = (query.get("before_id") or [""])[0]
                after_id = int(after_raw) if after_raw else None
                before_id = int(before_raw) if before_raw else None
            except ValueError:
                self._send_json(400, {"ok": False, "error": "message cursor must be an integer"})
                return
            limit_raw = (query.get("limit") or [""])[0]
            try:
                limit = int(limit_raw) if limit_raw else None
            except ValueError:
                self._send_json(400, {"ok": False, "error": "message limit must be an integer"})
                return
            session_id = (query.get("session_id") or [""])[0]
            destination = (query.get("destination") or [""])[0]
            self._send_json(
                200,
                self.channel.messages(
                    after_id=after_id,
                    before_id=before_id,
                    session_id=session_id,
                    limit=limit,
                    destination=destination,
                ),
            )
            return
        if path.startswith("/api/media/"):
            self._get_media(path[len("/api/media/"):])
            return
        if path == "/api/ledger/tree":
            query = parse_qs(urlsplit(self.path).query)
            result = self.channel.ledger_folder((query.get("path") or ["."])[0])
            self._send_json(200 if result.get("ok") else 400, result)
            return
        if path == "/api/ledger/file":
            query = parse_qs(urlsplit(self.path).query)
            result = self.channel.ledger_file((query.get("path") or [""])[0])
            self._send_json(200 if result.get("ok") else 400, result)
            return
        self._send_json(404, {"ok": False, "error": "not found"})

    def _get_media(self, message_id: str) -> None:
        """Serve the kept upload one persisted message may show.

        The route answers only a message id the channel itself indexed, so a
        path cannot be named by the caller and a traversal has nothing to
        resolve against. The file is streamed in bounded chunks, so one large
        video cannot exhaust memory.

        Args:
            message_id (str): The persisted row id from the request path.
        """
        media = self.channel.media(message_id)
        if media is None:
            self._send_json(404, {"ok": False, "error": "media not found"})
            return
        try:
            size = media["path"].stat().st_size
            handle = open(media["path"], "rb")
        except OSError as error:
            self._send_json(404, {"ok": False, "error": f"media unavailable: {error}"})
            return
        with handle:
            self.send_response(200)
            self.send_header("Content-Type", media["content_type"])
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            remaining = size
            while remaining > 0:
                chunk = handle.read(min(im_web_media.CHUNK_BYTES, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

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

    def _post_send(self):
        """Accept one text message to send."""
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0]
        if content_type.strip().lower() != "application/json":
            self._send_json(
                415, {"ok": False, "error": "Content-Type must be application/json"}
            )
            return
        if (self.headers.get(SEND_HEADER) or "").strip() != SEND_HEADER_VALUE:
            self._send_json(
                403,
                {"ok": False, "error": f"missing {SEND_HEADER} header"},
            )
            return

        length, refusal = self._read_length()
        if refusal is not None:
            self._send_json(400, refusal)
            return
        if length > MAX_BODY_BYTES:
            self._send_json(
                413, {"ok": False, "error": "request body is too large"}
            )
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

        result = self.channel.send(request.get("text"))
        self._send_json(200 if result.get("ok") else 400, result)

    def _post_media(self, query):
        """Accept one uploaded file and send it to WeChat.

        The body is the file itself, streamed to disk in bounded chunks rather
        than buffered whole in memory, so a large video cannot exhaust the
        process. The name travels in the query string because the body is the
        bytes; it is reduced to one safe path component before use.
        """
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0]
        if content_type.strip().lower() != UPLOAD_CONTENT_TYPE:
            self._send_json(
                415,
                {
                    "ok": False,
                    "error": f"Content-Type must be {UPLOAD_CONTENT_TYPE}",
                },
            )
            return
        if (self.headers.get(SEND_HEADER) or "").strip() != SEND_HEADER_VALUE:
            self._send_json(
                403,
                {"ok": False, "error": f"missing {SEND_HEADER} header"},
            )
            return

        length, refusal = self._read_length()
        if refusal is not None:
            self._send_json(400, refusal)
            return
        if length > MAX_UPLOAD_BYTES:
            self._send_json(
                413, {"ok": False, "error": "upload is too large"}
            )
            return

        name = (parse_qs(query).get("name") or [""])[0]
        refusal = self.channel.media_refusal(name, length)
        if refusal:
            # The body is deliberately not read: a refused upload must not be
            # written anywhere, and the connection closes with the reply.
            self.channel._write_log(
                f"media upload refused: name={name} reason={refusal}"
            )
            self.close_connection = True
            self._send_json(400, {"ok": False, "error": refusal})
            return

        result = self.channel.send_media(name, self.rfile, length)
        self._send_json(200 if result.get("ok") else 400, result)

    def do_POST(self):  # noqa: N802 (stdlib naming)
        """Accept one message to send, or one uploaded file."""
        if not self._host_allowed():
            self._send_json(403, {"ok": False, "error": "host not allowed"})
            return
        parts = urlsplit(self.path)
        if parts.path == "/api/send":
            self._post_send()
            return
        if parts.path == "/api/media":
            self._post_media(parts.query)
            return
        self._send_json(404, {"ok": False, "error": "not found"})


def build_server(config: ImWebConfig, log_sink=None) -> ThreadingHTTPServer:
    """Build the HTTP server for one channel run.

    Args:
        config (ImWebConfig): Resolved im_web channel configuration.
        log_sink: Optional sink exposing `write(text)`.

    Returns:
        ThreadingHTTPServer: The bound server, ready to serve.
    """
    channel = ImWebChannel(config, log_sink=log_sink)

    class BoundHandler(ImWebHandler):
        """The handler bound to this channel's configuration."""

        pass

    BoundHandler.channel = channel
    BoundHandler.allowed_hosts = tuple(
        host.lower() for host in config.allowed_hosts
    )
    BoundHandler.show_meta = bool(config.show_meta)
    BoundHandler.time_format = config.time_format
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
        sys.stderr.write(f"[weixin-im-web] {message}\n")
        sys.stderr.flush()


def main() -> int:
    """Run the im_web channel until it is stopped.

    Returns:
        int: Process exit code.
    """
    config = load_config()
    server = build_server(config, log_sink=StderrLog())
    host, port = server.server_address[:2]
    sys.stderr.write(f"[weixin-im-web] listening on http://{host}:{port}\n")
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
