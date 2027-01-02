'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-11-24
Purpose: Serve the local bridge socket that channel clients call.

A channel client is stdlib-only and never talks to a transport directly. It
sends one JSON line to this socket and reads one JSON line back. The listener
owns the transport credentials and the long-poll cursor, so the client cannot
corrupt either.

The socket is created with mode 0600 inside a 0700 directory: it can send
messages as the operator's identity, so another local user must not reach it.
'''

import asyncio
import hashlib
import json
import os
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from bridge_state import BridgeState
from channel_policy import ChannelPolicy, NoOpChannelPolicy
from channels import DeliveryChannel, ImWebChannel
from im_bridge import (
    DELIVERY_PENDING,
    DELIVERY_SENT,
    DIRECTION_OUT,
    SOURCE_AGENT,
    SOURCE_AGENT_HOOK,
    SOURCE_AGENT_TOOL,
    SOURCE_IM_WEB,
    BridgeMessage,
    ImBridge,
    normalize_source,
    normalize_subkind,
)

MAX_REQUEST_BYTES = 64 * 1024
MAX_TEXT_CHARS = 8000
# The marker is the business side's own label on a message. The bridge carries
# it verbatim and never interprets it, so the only limit is a length that keeps
# the stored column bounded.
MAX_MARKER_CHARS = 128
MAX_MEDIA_BYTES = 20 * 1024 * 1024
MAX_VIDEO_BYTES = 64 * 1024 * 1024
MEDIA_KINDS = frozenset({"image", "video", "voice", "file"})
MEDIA_SUFFIXES = {
    "image": frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp"}),
    "video": frozenset({".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}),
    "voice": frozenset(
        {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".amr"}
    ),
}

# One entry per agent that has delivered an answer. Bounded because an ai_team
# session can start an unbounded number of members, and an unbounded map would
# grow until the process is killed. Eviction only costs one duplicate check.
MAX_AGENT_DIGESTS = 200


def _now_ms() -> int:
    """Return the current wall-clock time in epoch milliseconds.

    Returns:
        int: Milliseconds since the Unix epoch.
    """
    return int(time.time() * 1000)

SendText = Callable[[str, str], Awaitable[None]]


@dataclass
class MediaSendResult:
    """The outcome of one media send: the persisted row and the WeChat leg.

    The durable im_bridge row is the success boundary. `sent` names only the
    WeChat leg, so a recorded message whose WeChat send failed is still an
    accepted send and the failure stays a service-layer diagnostic.
    """

    row_id: int | None = None
    sent: bool = False
    reason: str = ""

    @property
    def accepted(self) -> bool:
        """Return whether the message was persisted before the send.

        Returns:
            bool: True when the store returned a positive local row id.
        """
        return isinstance(self.row_id, int) and self.row_id > 0


# A media send returns the persisted row id of the outbound record it wrote, or
# None when no message bus recorded it. The bridge passes that id back to the
# caller so a reader can name the record the media belongs to. A listener that
# reports the WeChat leg separately returns a `MediaSendResult` instead; a bare
# row id keeps the older reply shape for callers that only record.
SendMedia = Callable[
    [str, str, str, bool], Awaitable["MediaSendResult | int | None"]
]

# Feeds one synthetic inbound message through the listener's own intake, so an
# injected message passes the same allowlist, command dispatch, short-message
# guard and queue as a message that arrived from a channel. The listener
# supplies this callback; the bridge never reimplements those gates. The
# optional keyword-only `source` names the endpoint that produced the message;
# the bridge passes it only when the request named one, so a three-argument
# callback keeps working. The optional keyword-only `marker` is the business
# side's own label on the message and is passed on the same rule: only when the
# request named one.

class InjectInbound(Protocol):
    """The listener's synthetic inbound intake."""

    async def __call__(
        self,
        user_id: str,
        text: str,
        kind: str,
        *,
        source: str = ...,
        marker: str = ...,
    ) -> dict | None:
        """Feed one synthetic message through the listener's intake.

        Returns:
            dict | None: The intake outcome (`accepted`, `reason`, `detail`), or
                None when the callback reports no outcome, which is read as
                accepted so a three-argument callback keeps working.
        """

# Feeds one message into the running agent's injection queue through the
# standard `runtime btw` CLI path, without ever launching a process. The
# listener supplies this callback; the bridge never reimplements the target
# resolution or the launch decision. The optional second argument is the
# sender's session id, used by the CLI-agent layer to reject a self-to-self
# injection (sender == target) without relying on a manual exclude list.
InjectBtw = Callable[[str, "str | None"], Awaitable[bool]]


class BridgeServer:
    """Unix-socket server exposing send, recent and status to channel clients."""

    def __init__(
        self,
        socket_path: str,
        state: BridgeState,
        send_text: SendText,
        send_media: SendMedia | None = None,
        outbound_media_dirs: tuple[str, ...] = (),
        media_max_bytes: int = MAX_MEDIA_BYTES,
        video_max_bytes: int = MAX_VIDEO_BYTES,
        inject_inbound: InjectInbound | None = None,
        inject_btw: InjectBtw | None = None,
        channel_policy: ChannelPolicy | None = None,
        exclude_session_ids: tuple[str, ...] = (),
        message_bus: ImBridge | None = None,
        im_web_channel: DeliveryChannel | None = None,
    ) -> None:
        """Store the socket location, shared state and callbacks.

        Args:
            socket_path (str): Absolute path of the bridge socket.
            state (BridgeState): Shared listener state.
            send_text (SendText): Coroutine that sends text to one user.
            send_media (SendMedia | None): Coroutine that sends one validated
                local media file to a user.
            outbound_media_dirs (tuple[str, ...]): Resolved roots from which
                local media may be sent.
            media_max_bytes (int): Size cap for image, file, and voice.
            video_max_bytes (int): Separate bounded video size cap.
            inject_inbound (InjectInbound | None): Coroutine that feeds one
                synthetic inbound message through the listener's own intake.
                Optional so a test can build a server without a listener.
            inject_btw (InjectBtw | None): Coroutine that queues one message
                into the running agent's injection queue through the standard
                `runtime btw` CLI path, without ever launching a process.
                Optional so a test can build a server without a listener.
            channel_policy (ChannelPolicy | None): Channel-owned delivery,
                reachability, pending-target, fallback, and refusal policy. A
                missing policy uses the channel-neutral no-op implementation.
            exclude_session_ids (tuple[str, ...]): Session ids that must never
                receive an injected btw message. The bridge refuses such a
                request instead of delivering it, so a producer that loops
                back into its own session is stopped at the bridge instead of
                relying on the producer's own guard.
            message_bus (ImBridge | None): The listener-owned message bus used
                to persist and dispatch accepted mid-turn replies. None keeps
                the legacy direct-send path for isolated test servers.
            im_web_channel (DeliveryChannel | None): The im_web sibling channel.
                It is a delivery target in its own right, not a fallback for the
                WeChat channel, so it is held beside it and asked its own
                questions. A missing channel uses the built-in local channel.
        """
        self._socket_path = socket_path
        self._state = state
        self._send_text = send_text
        self._send_media = send_media
        self._outbound_media_dirs = tuple(
            Path(directory).expanduser().resolve()
            for directory in outbound_media_dirs
        )
        self._media_max_bytes = media_max_bytes
        self._video_max_bytes = video_max_bytes
        self._inject_inbound = inject_inbound
        self._inject_btw = inject_btw
        self._channel = channel_policy or NoOpChannelPolicy()
        self._im_web = im_web_channel or ImWebChannel()
        self._exclude_session_ids = frozenset(exclude_session_ids)
        self._message_bus = message_bus
        self._server: asyncio.AbstractServer | None = None
        # Last delivered answer digest per agent, oldest first. It exists so one
        # agent cannot deliver the identical answer twice; it is not a rate
        # limit, and the human explicitly removed every window and count limit.
        self._last_agent_digest: dict[str, str] = {}

    async def start(self) -> None:
        """Bind the socket and start accepting connections.

        Raises:
            OSError: When the socket path cannot be bound.
        """
        directory = os.path.dirname(self._socket_path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        self._remove_stale_socket()

        self._server = await asyncio.start_unix_server(
            self._handle_client,
            path=self._socket_path,
        )
        os.chmod(self._socket_path, 0o600)

    def _remove_stale_socket(self) -> None:
        """Remove a leftover socket file, but never steal a live one.

        A socket file left behind by a crashed run is safe to remove. A socket
        that still answers belongs to a running listener: unlinking it would
        orphan that process, which keeps polling its transport while its reply
        path silently dies. So a live socket is refused instead of replaced.

        Raises:
            OSError: When the path holds a live socket or a non-socket file.
        """
        try:
            mode = os.lstat(self._socket_path).st_mode
        except FileNotFoundError:
            return
        if not socket_is_socket(mode):
            raise OSError(
                f"{self._socket_path} exists and is not a socket; refusing to replace it"
            )
        if socket_is_live(self._socket_path):
            raise OSError(
                f"{self._socket_path} is served by a running listener; "
                "refusing to steal it"
            )
        os.unlink(self._socket_path)

    async def stop(self) -> None:
        """Stop accepting connections and remove the socket file."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        try:
            os.unlink(self._socket_path)
        except FileNotFoundError:
            pass

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Serve one request and close the connection.

        Args:
            reader (asyncio.StreamReader): Request stream.
            writer (asyncio.StreamWriter): Reply stream.
        """
        try:
            raw = await reader.readline()
        except ValueError:
            # The stream limit fired before a full line arrived, which means the
            # request is larger than the documented maximum. Report the same
            # error the size guard uses instead of leaking the reader's own
            # exception text.
            reply = {"ok": False, "error": "empty or oversized request"}
        else:
            try:
                reply = await self._dispatch(raw)
            except Exception as error:
                reply = {"ok": False, "error": f"{type(error).__name__}: {error}"}

        try:
            writer.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            await writer.drain()
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, BrokenPipeError):
                pass

    async def _dispatch(self, raw: bytes) -> dict[str, Any]:
        """Decode one request and route it to the matching action.

        Args:
            raw (bytes): One JSON request line.

        Returns:
            dict[str, Any]: The reply body.
        """
        if not raw or len(raw) > MAX_REQUEST_BYTES:
            return {"ok": False, "error": "empty or oversized request"}

        try:
            request = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            return {"ok": False, "error": f"invalid JSON request: {error}"}

        if not isinstance(request, dict):
            return {"ok": False, "error": "request must be a JSON object"}

        action = request.get("action")
        if action == "send":
            return await self._action_send(request)
        if action == "send_media":
            return await self._action_send_media(request)
        if action == "send_media_now":
            return await self._action_send_media_now(request)
        if action == "reply_pending":
            return await self._action_reply_pending(request)
        if action == "reply_agent":
            return await self._action_reply_agent(request)
        if action == "notify_pending":
            return await self._action_notify_pending(request)
        if action == "reply_now":
            return await self._action_reply_now(request)
        if action == "recent":
            return self._action_recent(request)
        if action == "inject_inbound":
            return await self._action_inject_inbound(request)
        if action == "inject_btw":
            return await self._action_inject_btw(request)
        if action == "status":
            return self._action_status()
        return {"ok": False, "error": f"unknown action: {action!r}"}

    def _request_session(
        self, request: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        """Read the optional session id that scopes a pending-conversation action.

        Multi-user mode keeps one pending-reply slot per session, so a hook that
        knows which session produced an answer names it here. The parameter is
        optional: an absent or empty value keeps the single shared slot, so
        every existing caller is unchanged.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            tuple: The session id (empty when absent) and a refusal reply, or
                None when the value is usable.
        """
        session_id = request.get("session_id", "")
        if session_id is None:
            return "", None
        if not isinstance(session_id, str):
            return "", {
                "ok": False,
                "error": "parameter 'session_id' must be a string",
            }
        return session_id.strip(), None

    def _request_destination(
        self, request: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        """Read the optional destination filter that scopes a recent read.

        A reader that wants one destination's records names it here. The
        parameter is optional: an absent or empty value keeps every
        destination, so every existing caller is unchanged. A non-string value
        is refused rather than read as "no filter", because a malformed filter
        that silently widens the read is worse than an explicit error.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            tuple: The destination (empty when absent) and a refusal reply, or
                None when the value is usable.
        """
        destination = request.get("destination", "")
        if destination is None:
            return "", None
        if not isinstance(destination, str):
            return "", {
                "ok": False,
                "error": "parameter 'destination' must be a string",
            }
        return destination.strip(), None

    def _request_marker(
        self, request: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        """Read the optional marker the business side attaches to a message.

        The marker is opaque to the bridge: its meaning belongs to the caller,
        so the value is carried verbatim and never trimmed, case-folded, or
        checked against a vocabulary. Only the type and the length are
        validated, because the value is stored in a bounded column. An absent
        or empty value means "no marker", which is what every existing caller
        already sends.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            tuple: The marker (empty when absent) and a refusal reply, or None
                when the value is usable.
        """
        marker = request.get("marker", "")
        if marker is None:
            return "", None
        if not isinstance(marker, str):
            return "", {
                "ok": False,
                "error": "parameter 'marker' must be a string",
            }
        if len(marker) > MAX_MARKER_CHARS:
            return "", {
                "ok": False,
                "error": f"marker is longer than {MAX_MARKER_CHARS} characters",
            }
        return marker, None

    def _request_subkind(
        self, request: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        """Read the optional sub-kind the sender declares for a message.

        The sub-kind is the sender's own sub-classification of `kind`, and the
        receiver decides retryability from it instead of inspecting the text.
        The vocabulary is closed, so a value outside it is refused here rather
        than silently treated as body content: a typo that turned a notice into
        body content would bring back the replay flood the field exists to
        stop. An absent or empty value means the sender declared nothing, which
        is body content and keeps every existing caller working.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            tuple: The sub-kind (empty when absent) and a refusal reply, or None
                when the value is usable.
        """
        try:
            subkind = normalize_subkind(request.get("subkind", ""))
        except ValueError as error:
            return "", {"ok": False, "error": f"parameter 'subkind': {error}"}
        return subkind, None

    async def _action_send(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send text to one explicit recipient.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            dict[str, Any]: Success or a reason the send was refused.
        """
        user_id = request.get("to")
        text = request.get("text")
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal
        subkind, refusal = self._request_subkind(request)
        if refusal:
            return refusal

        if not isinstance(user_id, str) or not user_id.strip():
            return {"ok": False, "error": "parameter 'to' must be a non-empty string"}
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "parameter 'text' must be a non-empty string"}
        if len(text) > MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": f"text is longer than {MAX_TEXT_CHARS} characters",
            }

        user_id = user_id.strip()
        refusal = self._channel.recipient_refusal(user_id, explicit=True)
        if refusal:
            return {"ok": False, "error": refusal}

        try:
            await self._channel.deliver(
                self._send_text, user_id, text, marker=marker, subkind=subkind
            )
        except Exception as error:
            self._state.set_error(f"send failed: {type(error).__name__}: {error}")
            return {"ok": False, "error": f"send failed: {error}"}

        return {"ok": True}

    def _validate_media_path(self, media_path: str, kind: str) -> Path:
        """Resolve and authorize one outbound media source.

        Args:
            media_path (str): Absolute source path supplied by the tool.
            kind (str): One of image, video, voice, or file.

        Returns:
            Path: The resolved regular file.

        Raises:
            ValueError: When the source violates path, kind, or size policy.
        """
        path = Path(media_path).expanduser()
        if not path.is_absolute():
            raise ValueError("parameter 'media_path' must be an absolute path")
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise ValueError("media file does not exist") from error
        if not resolved.is_file():
            raise ValueError("media path must name a regular file")
        if not self._outbound_media_dirs:
            raise ValueError("outbound media directories are not configured")
        if not any(
            resolved != root and resolved.is_relative_to(root)
            for root in self._outbound_media_dirs
        ):
            raise ValueError("media path is outside the approved directories")
        suffixes = MEDIA_SUFFIXES.get(kind)
        if suffixes is not None and resolved.suffix.lower() not in suffixes:
            allowed = ", ".join(sorted(suffixes))
            raise ValueError(f"{kind} media must use one of: {allowed}")
        try:
            size = resolved.stat().st_size
        except OSError as error:
            raise ValueError("media file could not be inspected") from error
        if size <= 0:
            raise ValueError("media file cannot be empty")
        limit = self._video_max_bytes if kind == "video" else self._media_max_bytes
        if size > limit:
            raise ValueError(f"{kind} media exceeds the {limit} byte cap")
        return resolved

    def _parse_media_request(
        self, request: dict[str, Any]
    ) -> tuple[tuple[str, str, bool] | None, dict[str, Any] | None]:
        """Validate the media parameters shared by both media actions.

        Both the recipient-bearing send and the recipient-less mid-turn send
        accept the same path, kind, and fallback arguments, so the rules live
        here once instead of being copied into each action.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            tuple: The validated (media_path, kind, fallback_as_file) triple and
                None, or None and the refusal reply when a parameter is invalid.
        """
        media_path = request.get("media_path")
        kind = request.get("kind")
        fallback_as_file = request.get("fallback_as_file", True)
        if not isinstance(media_path, str) or not media_path.strip():
            return None, {
                "ok": False,
                "error": "parameter 'media_path' must be a non-empty string",
            }
        if not isinstance(kind, str) or kind not in MEDIA_KINDS:
            return None, {
                "ok": False,
                "error": "parameter 'kind' must be image, video, voice, or file",
            }
        if not isinstance(fallback_as_file, bool):
            return None, {
                "ok": False,
                "error": "parameter 'fallback_as_file' must be a boolean",
            }
        refusal = self._channel.media_refusal(kind, fallback_as_file)
        if refusal:
            return None, {"ok": False, "error": refusal}
        return (media_path.strip(), kind, fallback_as_file), None

    def _media_reply(
        self, result: "MediaSendResult | int | None", to: str | None = None
    ) -> dict[str, Any]:
        """Build the reply for one media send from the listener's result.

        A `MediaSendResult` separates the durable record from the WeChat leg:
        the row is the success boundary, so a recorded message whose WeChat
        send failed still answers `ok` and carries the failure as `reason`.
        A bare row id keeps the older reply shape for callers that only record.

        Args:
            result (MediaSendResult | int | None): What the listener returned.
            to (str | None): The recipient, when the action names one.

        Returns:
            dict[str, Any]: The reply for the caller.
        """
        reply: dict[str, Any] = {"ok": True}
        if to is not None:
            reply["to"] = to
        if isinstance(result, MediaSendResult):
            reply["accepted"] = result.accepted
            reply["sent"] = result.sent
            if isinstance(result.row_id, int) and result.row_id > 0:
                reply["message_id"] = result.row_id
            if not result.sent and result.reason:
                reply["reason"] = result.reason
            return reply
        if to is not None:
            reply["sent"] = True
        if isinstance(result, int) and result > 0:
            reply["message_id"] = result
        return reply

    async def _action_send_media(self, request: dict[str, Any]) -> dict[str, Any]:
        """Validate and send one image, video, voice message, or file."""
        user_id = request.get("to")
        if not isinstance(user_id, str) or not user_id.strip():
            return {"ok": False, "error": "parameter 'to' must be a non-empty string"}
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal
        parsed, refusal = self._parse_media_request(request)
        if refusal is not None:
            return refusal
        media_path, kind, fallback_as_file = parsed
        user_id = user_id.strip()
        refusal = self._channel.recipient_refusal(user_id, explicit=True)
        if refusal:
            return {"ok": False, "error": refusal}
        if self._send_media is None:
            return {"ok": False, "error": "media sending is not configured"}
        try:
            path = self._validate_media_path(media_path, kind)
            extra = {"marker": marker} if marker else {}
            result = await self._send_media(
                user_id, str(path), kind, fallback_as_file, **extra
            )
        except ValueError as error:
            return {"ok": False, "error": str(error)}
        except Exception as error:
            self._state.set_error(
                f"media send failed: {type(error).__name__}: {error}"
            )
            return {"ok": False, "error": f"media send failed: {error}"}
        return self._media_reply(result)

    async def _action_send_media_now(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one media item to the waiting conversation, keeping the marker.

        The agent calls this through the media tool while a task is running. It
        carries no recipient: the channel policy resolves the conversation
        currently recorded as waiting, or its configured fallback when the turn
        was started from a channel that never reached this one.

        The marker is peeked rather than consumed, so the final answer still
        has a recipient when the turn ends.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            dict[str, Any]: Whether the media was sent, and to whom.
        """
        session_id, refusal = self._request_session(request)
        if refusal is not None:
            return refusal
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal
        parsed, refusal = self._parse_media_request(request)
        if refusal is not None:
            return refusal
        media_path, kind, fallback_as_file = parsed

        user_id = self._channel.pending_target(
            allow_fallback=True, session_id=session_id
        )
        if not user_id:
            return {
                "ok": True,
                "sent": False,
                "reason": self._channel.missing_pending_reason(),
            }

        refusal = self._channel.recipient_refusal(user_id, explicit=False)
        if refusal:
            return {"ok": True, "sent": False, "reason": refusal}

        if self._send_media is None:
            return {"ok": False, "error": "media sending is not configured"}
        try:
            path = self._validate_media_path(media_path, kind)
            extra = {"marker": marker} if marker else {}
            result = await self._send_media(
                user_id, str(path), kind, fallback_as_file, **extra
            )
        except ValueError as error:
            return {"ok": False, "error": str(error)}
        except Exception as error:
            self._state.set_error(
                f"media send failed: {type(error).__name__}: {error}"
            )
            return {
                "ok": False,
                "error": f"media send failed: {error}",
                "to": user_id,
            }
        return self._media_reply(result, to=user_id)

    async def _action_reply_pending(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send text to the conversation that is waiting for a reply.

        The reply hook runs after every final answer, so it must not guess a
        recipient. The channel policy records the conversation that just
        messaged the channel, and this action consumes that marker atomically.
        When nothing is pending the answer belongs to a turn that this channel
        did not start, so it is deliberately not sent anywhere.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            dict[str, Any]: Whether a reply was sent, and to whom.
        """
        text = request.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "parameter 'text' must be a non-empty string"}
        if len(text) > MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": f"text is longer than {MAX_TEXT_CHARS} characters",
            }
        session_id, refusal = self._request_session(request)
        if refusal is not None:
            return refusal
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal
        subkind, refusal = self._request_subkind(request)
        if refusal:
            return refusal

        user_id = self._channel.pending_target(consume=True, session_id=session_id)
        if not user_id:
            return {
                "ok": True,
                "sent": False,
                "reason": self._channel.missing_pending_reason(),
            }

        refusal = self._channel.recipient_refusal(user_id, explicit=False)
        if refusal:
            return {"ok": True, "sent": False, "reason": refusal}

        try:
            await self._channel.deliver(
                self._send_text, user_id, text, marker=marker, subkind=subkind
            )
        except Exception as error:
            self._state.set_error(f"reply failed: {type(error).__name__}: {error}")
            return {"ok": False, "error": f"reply failed: {error}", "to": user_id}

        return {"ok": True, "sent": True, "to": user_id}

    async def _action_reply_agent(self, request: dict[str, Any]) -> dict[str, Any]:
        """Deliver one agent's final answer without consuming the marker.

        Every agent in an ai_team session shares one pending-reply marker, and
        the consuming action lets the first agent to finish take the recipient
        away from every other agent. The manager has the longest turn, so it
        loses almost every time and its answer never reaches the channel.

        This action therefore peeks the marker instead of consuming it: the
        recipient stays available for the next agent, so the manager and every
        member can each deliver their own answer. When no conversation is
        waiting the channel policy's fallback is addressed, which is the same
        recipient `reply_now` already falls back to, so a turn started from
        another channel still reaches the operator.

        The human explicitly removed every window and rate limit, so there is
        no time bound and no per-turn count. The only suppression is identical
        text from the same agent, which stops one agent from delivering the
        same answer twice and is not a rate limit. The digest is recorded
        before the send, so a failed attempt is final and a repeated identical
        call is suppressed as a duplicate rather than retried.

        Args:
            request (dict[str, Any]): The decoded request. `text` is the answer
                and `agent_id` identifies the sender.

        Returns:
            dict[str, Any]: Whether the answer was sent, and to whom.
        """
        text = request.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "parameter 'text' must be a non-empty string"}
        if len(text) > MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": f"text is longer than {MAX_TEXT_CHARS} characters",
            }

        agent_id = request.get("agent_id")
        if not isinstance(agent_id, str) or not agent_id.strip():
            return {
                "ok": False,
                "error": "parameter 'agent_id' must be a non-empty string",
            }
        agent_id = agent_id.strip()

        session_id, refusal = self._request_session(request)
        if refusal is not None:
            return refusal
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal
        subkind, refusal = self._request_subkind(request)
        if refusal:
            return refusal

        user_id = self._channel.pending_target(
            allow_fallback=True, session_id=session_id
        )
        if not user_id:
            return {
                "ok": True,
                "sent": False,
                "reason": self._channel.missing_pending_reason(),
            }

        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if self._last_agent_digest.get(agent_id) == digest:
            return {
                "ok": True,
                "sent": False,
                "reason": f"duplicate answer from {agent_id}",
            }

        # Two sibling channels sit beside each other: WeChat and im_web. Each
        # one answers from its own facts only. The WeChat leg is asked first
        # because it is the channel the conversation started on; its preconditions
        # — a connected channel and a cached context token for this conversation —
        # are WeChat facts and decide only the WeChat leg. They never gate the
        # im_web leg, and the im_web leg never gates the WeChat leg.
        if self._wechat_takes(user_id):
            # Record the digest before the send so a failed attempt is final for
            # this agent and text: a repeated identical call is treated as a
            # duplicate rather than a retry.
            self._remember_agent_digest(agent_id, digest)
            try:
                await self._channel.deliver(
                    self._send_text,
                    user_id,
                    text,
                    source=SOURCE_AGENT_HOOK,
                    marker=marker,
                    subkind=subkind,
                )
            except Exception as error:
                # The marker was never consumed, so a failed send needs no
                # restore; the failure is final and is reported to the caller.
                self._state.set_error(
                    f"reply failed: {type(error).__name__}: {error}"
                )
                return {"ok": False, "error": f"reply failed: {error}", "to": user_id}

            return {"ok": True, "sent": True, "to": user_id, "agent_id": agent_id}

        # The WeChat sibling did not take this answer. That says nothing about
        # the im_web sibling, which is asked next and decides for itself: an
        # im_web-originated conversation never reaches WeChat (its synthetic
        # inbound carries no context token), and refusing it would lose the
        # answer.
        return self._record_im_web_only(
            text, user_id, agent_id, digest, session_id, marker, subkind
        )

    def _wechat_takes(self, user_id: str) -> bool:
        """Ask the WeChat sibling whether it can take this recipient now.

        The answer comes from WeChat's own facts only: the connect marker, the
        configured credentials, the login state, and the cached context token for
        this conversation. No other channel is consulted here, and the result is
        never used to decide another channel's delivery.

        Args:
            user_id (str): The conversation the answer is addressed to.

        Returns:
            bool: True when the WeChat channel may take the delivery.
        """
        if not self._channel.available():
            return False
        return not self._channel.recipient_refusal(user_id, explicit=False)

    def _record_im_web_only(
        self,
        text: str,
        user_id: str,
        agent_id: str,
        digest: str,
        session_id: str = "",
        marker: str = "",
        subkind: str = "",
    ) -> dict[str, Any]:
        """Persist one agent answer for the im_web sibling channel.

        The WeChat transport is never called. The answer is written as an
        `agent -> im_web` record with delivery `sent`, so the im_web page can
        observe it and the caller learns the message was accepted for im_web.

        The im_web sibling is asked its own questions here. Nothing above it
        vetoes it: the WeChat channel's availability and context token decided
        only the WeChat leg, so they never reach this method.

        Args:
            text (str): The agent answer.
            user_id (str): The conversation the answer was addressed to.
            agent_id (str): The agent that produced the answer.
            digest (str): Digest of the answer, recorded on success.
            session_id (str): The session that produced the answer, so the
                im_web session filter can select it.
            marker (str): The business side's own label, stored verbatim.
            subkind (str): The sender's sub-classification of `kind`, stored on
                the record so a reader sees the declared nature of the message.

        Returns:
            dict[str, Any]: Acceptance and the im_web destination, or the
                im_web channel's own refusal, or an error when the record could
                not be persisted.
        """
        refusal = self._im_web.refusal(user_id)
        if not self._im_web.available() or refusal:
            # The im_web sibling declined on its own facts. Report it as the
            # im_web channel's refusal, never as a WeChat outcome.
            return {
                "ok": True,
                "sent": False,
                "reason": refusal or "im_web channel unavailable",
                "to": user_id,
            }

        message = BridgeMessage(
            source=SOURCE_AGENT_HOOK,
            text=text,
            user_id=user_id,
            timestamp_ms=_now_ms(),
            destination=self._im_web.name,
            direction=DIRECTION_OUT,
            delivery=DELIVERY_SENT,
            session_id=session_id,
            marker=marker,
            subkind=subkind,
        )
        row_id = self._im_web.record(self._message_bus, message)
        if row_id is None:
            self._state.set_error("reply failed: im_bridge persistence failed")
            return {
                "ok": False,
                "accepted": False,
                "error": "reply failed: im_bridge persistence failed",
                "to": user_id,
            }
        self._remember_agent_digest(agent_id, digest)
        return {
            "ok": True,
            "accepted": True,
            "sent": True,
            "message_id": row_id,
            "destination": self._im_web.name,
            "to": user_id,
            "agent_id": agent_id,
        }

    def _remember_agent_digest(self, agent_id: str, digest: str) -> None:
        """Record the last delivered answer digest for one agent.

        The map is bounded because an ai_team session can start an unbounded
        number of members over its lifetime, and an unbounded map would grow
        until the process is killed. Eviction only costs one duplicate check.

        Args:
            agent_id (str): The agent that just delivered.
            digest (str): Digest of the delivered text.
        """
        self._last_agent_digest.pop(agent_id, None)
        self._last_agent_digest[agent_id] = digest
        while len(self._last_agent_digest) > MAX_AGENT_DIGESTS:
            self._last_agent_digest.pop(next(iter(self._last_agent_digest)))

    async def _action_notify_pending(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send text to the waiting conversation without consuming the marker.

        The before-input hook fires when the agent is about to read a message,
        which is earlier than the final answer. It reports the prompt the agent
        is waiting for, so the operator can see in the channel what the agent
        wants.
        The marker must survive this call: consuming it here would leave the
        answer hook with nothing to send to, and the answer would be lost.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            dict[str, Any]: Whether the notice was sent, and to whom.
        """
        return await self._send_to_pending(
            request, "notice", source=SOURCE_AGENT_HOOK
        )

    async def _action_reply_now(self, request: dict[str, Any]) -> dict[str, Any]:
        """Persist a mid-turn reply and route it by channel availability.

        The tool's success boundary is the durable im_bridge row. An available
        channel is dispatched normally. An unavailable channel is never called;
        the same message is persisted as an im_web-only record instead.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            dict[str, Any]: Acceptance and independent channel delivery status.
        """
        text = request.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "parameter 'text' must be a non-empty string"}
        if len(text) > MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": f"text is longer than {MAX_TEXT_CHARS} characters",
            }

        session_id, refusal = self._request_session(request)
        if refusal is not None:
            return refusal
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal
        subkind, refusal = self._request_subkind(request)
        if refusal:
            return refusal
        user_id = self._channel.pending_target(
            allow_fallback=True, session_id=session_id
        )
        if not user_id:
            return {
                "ok": True,
                "sent": False,
                "reason": self._channel.missing_pending_reason(),
            }
        destination = self._channel.destination
        if self._message_bus is None or not destination:
            return await self._send_to_pending(
                request,
                "reply",
                decorate=True,
                allow_operator_fallback=True,
                source=SOURCE_AGENT_TOOL,
            )

        message = BridgeMessage(
            source=SOURCE_AGENT_TOOL,
            text=self._channel.decorate_reply(text),
            user_id=user_id,
            timestamp_ms=_now_ms(),
            destination=destination,
            direction=DIRECTION_OUT,
            delivery=DELIVERY_PENDING,
            session_id=session_id,
            marker=marker,
            subkind=subkind,
        )
        if not self._channel.available():
            # The WeChat sibling is not available, so it does not take this
            # reply. The im_web sibling is asked next and decides for itself;
            # the WeChat channel's unavailability never gates it.
            message.destination = self._im_web.name
            row_id = self._im_web.record(self._message_bus, message)
            if row_id is None:
                self._state.set_error("reply failed: im_bridge persistence failed")
                return {
                    "ok": False,
                    "accepted": False,
                    "error": "reply failed: im_bridge persistence failed",
                    "to": user_id,
                }
            return {
                "ok": True,
                "accepted": True,
                "sent": True,
                "message_id": row_id,
                "destination": self._im_web.name,
            }

        result = await self._message_bus.dispatch(message, require_persistence=True)
        if not result.accepted:
            self._state.set_error("reply failed: im_bridge persistence failed")
            return {
                "ok": False,
                "accepted": False,
                "error": "reply failed: im_bridge persistence failed",
                "to": user_id,
            }

        sent = destination in result.delivered
        response = {
            "ok": True,
            "accepted": True,
            "sent": sent,
            "message_id": result.row_id,
            "to": user_id,
            "destination": destination,
        }
        if not sent:
            reason = result.failed.get(destination, "delivery failed")
            self._state.set_error(
                f"reply delivery failed: message_id={result.row_id} "
                f"to={user_id} reason={reason}"
            )
            response["reason"] = reason
        return response

    async def _send_to_pending(
        self,
        request: dict[str, Any],
        label: str,
        decorate: bool = False,
        allow_operator_fallback: bool = False,
        source: str = "",
    ) -> dict[str, Any]:
        """Send text to the pending conversation without consuming the marker.

        Both the notice hook and the mid-turn reply tool address the same
        conversation and must both leave the marker intact, so they share one
        implementation and differ only in the name recorded on failure, in
        whether the channel decorates the text, and in whether the channel's
        fallback may be used when nothing is pending.

        Decoration is applied after the length check so the documented limit
        still measures the caller's own text, and so a decorated message can
        never exceed the limit by the width of the decoration.

        Args:
            request (dict[str, Any]): The decoded request.
            label (str): Short name used in the recorded error, for example
                "notice" or "reply".
            decorate (bool): Whether the channel should decorate the text.
            allow_operator_fallback (bool): Whether to address the channel's
                fallback when no conversation is waiting. Only the mid-turn
                reply sets this; the automatic hooks must not, because they run
                on every turn.
            source (str): The provenance the channel records for the delivered
                text. The notice hook names `agent_hook` and the mid-turn reply
                names `agent_tool`, so the outbound record says which agent
                path produced it.

        Returns:
            dict[str, Any]: Whether the text was sent, and to whom.
        """
        text = request.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "parameter 'text' must be a non-empty string"}
        if len(text) > MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": f"text is longer than {MAX_TEXT_CHARS} characters",
            }

        session_id, refusal = self._request_session(request)
        if refusal is not None:
            return refusal
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal
        subkind, refusal = self._request_subkind(request)
        if refusal:
            return refusal
        user_id = self._channel.pending_target(
            allow_fallback=allow_operator_fallback, session_id=session_id
        )
        if not user_id:
            return {
                "ok": True,
                "sent": False,
                "reason": self._channel.missing_pending_reason(),
            }
        refusal = self._channel.recipient_refusal(user_id, explicit=False)
        if refusal:
            return {"ok": True, "sent": False, "reason": refusal}

        if not self._channel.available():
            # A stage notice or a reply with no bus to persist to must fail
            # closed: the channel is unavailable, so the transport is never
            # called and no im_web-only record is invented here.
            self._state.set_error(f"{label} failed: channel unavailable")
            return {"ok": False, "error": f"{label} failed: channel unavailable"}

        delivered_text = self._channel.decorate_reply(text) if decorate else text
        try:
            await self._channel.deliver(
                self._send_text,
                user_id,
                delivered_text,
                source=source,
                marker=marker,
                subkind=subkind,
            )
        except Exception as error:
            self._state.set_error(f"{label} failed: {type(error).__name__}: {error}")
            return {"ok": False, "error": f"{label} failed: {error}", "to": user_id}

        return {"ok": True, "accepted": True, "sent": True, "to": user_id}

    async def _action_inject_inbound(self, request: dict[str, Any]) -> dict[str, Any]:
        """Feed one synthetic message through the listener's inbound intake.

        This is the inbound counterpart of `send`: instead of pushing text out to
        a channel, it pushes text in, so a local producer such as a scheduled task
        can reach the agent exactly the way the operator does. The message is
        handed to the listener's own intake rather than queued here, so it passes
        the same allowlist, command dispatch, short-message guard and queue-full
        check as a real message. Reimplementing those gates here would create a
        second, weaker path into the agent.

        The message is deliberately marked as injected in the log, so an operator
        reading the log can tell a synthetic message from one the human typed.

        The request may name the endpoint that produced the message in an
        optional `source` field. A value outside the closed vocabulary is
        refused before the intake runs, because an unattributed message cannot
        be routed or diagnosed; a request that names none leaves the source to
        the intake, which attributes it to the delivering endpoint.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            dict[str, Any]: Whether the message was accepted, and by whom.
        """
        if self._inject_inbound is None:
            return {
                "ok": False,
                "error": "this listener was started without inbound injection",
            }

        user_id = request.get("user_id")
        text = request.get("text")
        kind = request.get("kind") or "text"
        source = request.get("source")
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal

        if not isinstance(user_id, str) or not user_id.strip():
            return {"ok": False, "error": "parameter 'user_id' must be a non-empty string"}
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "parameter 'text' must be a non-empty string"}
        if not isinstance(kind, str) or not kind.strip():
            return {"ok": False, "error": "parameter 'kind' must be a non-empty string"}
        if len(text) > MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": f"text is longer than {MAX_TEXT_CHARS} characters",
            }

        named_source = ""
        if source is not None:
            try:
                named_source = normalize_source(source)
            except ValueError as error:
                return {"ok": False, "error": f"parameter 'source' is invalid: {error}"}

        user_id = user_id.strip()
        kind = kind.strip()

        extra: dict[str, str] = {}
        if named_source:
            extra["source"] = named_source
        if marker:
            extra["marker"] = marker
        try:
            outcome = await self._inject_inbound(user_id, text, kind, **extra)
        except Exception as error:
            self._state.set_error(
                f"inbound injection failed: {type(error).__name__}: {error}"
            )
            return {"ok": False, "error": f"inbound injection failed: {error}"}

        # A gate inside the intake can drop the message after the callback
        # returns, so the outcome is reported instead of a blanket success: a
        # producer that only sees `ok:true` would believe the agent received a
        # message the listener refused. A callback that reports no outcome is
        # read as accepted, which keeps a three-argument callback working.
        if isinstance(outcome, dict) and outcome.get("accepted") is False:
            reason = str(outcome.get("reason") or "refused")
            detail = str(outcome.get("detail") or "")
            return {
                "ok": False,
                "injected": False,
                "reason": reason,
                "detail": detail,
                "error": detail or f"the listener refused the message ({reason})",
                "user_id": user_id,
            }

        return {"ok": True, "injected": True, "user_id": user_id}

    async def _action_inject_btw(self, request: dict[str, Any]) -> dict[str, Any]:
        """Queue one message into the running agent's injection queue.

        This is the non-launching counterpart of `inject_inbound`. The inbound
        action feeds the listener's intake, which starts an agent when none is
        running, because an inbound message must reach the operator's agent even
        after it has exited. A side injection has the opposite contract: its
        whole purpose is to feed a process that already exists, so this action
        refuses when no live process is recorded instead of starting one.

        The request may carry a `session_id` field identifying the producer's
        own session. When it matches an excluded session id, the bridge refuses
        the injection instead of delivering it, so a producer that loops back
        into its own session is stopped at the bridge instead of relying on the
        producer's own guard. A request without `session_id` is never filtered
        by this rule, keeping the action backward compatible.

        The message is handed to the listener's callback rather than queued
        here, so the target resolution, the launch decision and the `runtime
        btw` invocation stay in the CLI-agent layer that owns them. The bridge
        only validates the request and reports the outcome.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            dict[str, Any]: Whether the message was queued.
        """
        if self._inject_btw is None:
            return {
                "ok": False,
                "error": "this listener was started without btw injection",
            }

        text = request.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "parameter 'text' must be a non-empty string"}
        if len(text) > MAX_TEXT_CHARS:
            return {
                "ok": False,
                "error": f"text is longer than {MAX_TEXT_CHARS} characters",
            }

        # A btw injection writes no message record, so a marker would be
        # silently dropped. Refuse it instead of accepting a value the caller
        # would never read back.
        marker, refusal = self._request_marker(request)
        if refusal:
            return refusal
        if marker:
            return {
                "ok": False,
                "error": "parameter 'marker' is not supported by inject_btw",
            }

        session_id = request.get("session_id")
        if (
            isinstance(session_id, str)
            and session_id
            and session_id in self._exclude_session_ids
        ):
            return {
                "ok": False,
                "error": f"session {session_id} is excluded from btw injection",
            }

        # Pass the sender's session_id to the CLI-agent layer so it can
        # compare sender vs target and reject a self-to-self injection
        # automatically, without relying on the manual exclude list above.
        sender_session_id = session_id if isinstance(session_id, str) and session_id else None

        try:
            queued = await self._inject_btw(text, sender_session_id)
        except Exception as error:
            self._state.set_error(
                f"btw injection failed: {type(error).__name__}: {error}"
            )
            return {"ok": False, "error": f"btw injection failed: {error}"}

        if not queued:
            return {
                "ok": True,
                "injected": False,
                "reason": "no live agent process to inject into",
            }
        return {"ok": True, "injected": True}

    def _action_recent(self, request: dict[str, Any]) -> dict[str, Any]:
        """Return the newest messages.

        The read is inbound-only by default. `include_outbound` merges the
        bridge's outbound delivery records into the same arrival-ordered list
        and labels every message with its direction. `include_meta` is a second
        opt-in that adds source, destination, delivery and session labels.
        Diagnostic readers observe these records without becoming delivery
        endpoints.

        `session_id` is an optional filter: a non-empty value selects only the
        records that belong to that session, so a reader can show one session's
        conversation. `destination` is the same kind of optional filter for the
        destination a record was written for, so a reader can show one
        destination's records. An absent or empty value keeps the global view,
        which is what every existing caller sees.

        Args:
            request (dict[str, Any]): The decoded request.

        Returns:
            dict[str, Any]: The selected messages.
        """
        limit = request.get("limit", 10)
        if isinstance(limit, bool) or not isinstance(limit, int):
            return {"ok": False, "error": "parameter 'limit' must be an integer"}
        if limit < 1 or limit > 50:
            return {"ok": False, "error": "parameter 'limit' must be between 1 and 50"}
        include_outbound = request.get("include_outbound", False)
        if not isinstance(include_outbound, bool):
            return {
                "ok": False,
                "error": "parameter 'include_outbound' must be a boolean",
            }
        include_meta = request.get("include_meta", False)
        if not isinstance(include_meta, bool):
            return {
                "ok": False,
                "error": "parameter 'include_meta' must be a boolean",
            }
        persisted = request.get("persisted", False)
        if not isinstance(persisted, bool):
            return {
                "ok": False,
                "error": "parameter 'persisted' must be a boolean",
            }
        session_id, refusal = self._request_session(request)
        if refusal is not None:
            return refusal
        destination, refusal = self._request_destination(request)
        if refusal is not None:
            return refusal
        after_id = request.get("after_id")
        before_id = request.get("before_id")
        for name, value in (("after_id", after_id), ("before_id", before_id)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                return {"ok": False, "error": f"parameter '{name}' must be a positive integer"}
        if after_id is not None and before_id is not None:
            return {"ok": False, "error": "after_id and before_id are mutually exclusive"}
        if persisted and self._message_bus is not None:
            return {
                "ok": True,
                "messages": self._message_bus.history(
                    limit,
                    after_id=after_id,
                    before_id=before_id,
                    session_id=session_id or None,
                    destination=destination or None,
                ),
            }
        return {
            "ok": True,
            "messages": self._state.recent(
                limit,
                include_outbound,
                include_meta=include_meta,
                session_id=session_id,
                destination=destination,
            ),
        }

    def _action_status(self) -> dict[str, Any]:
        """Return the current login state.

        Returns:
            dict[str, Any]: Login state, account id, last error, and whether a
                pending reply marker exists.
        """
        return {"ok": True, **self._state.snapshot()}


def socket_is_socket(mode: int) -> bool:
    """Report whether a stat mode describes a Unix socket.

    Args:
        mode (int): The st_mode value from lstat.

    Returns:
        bool: True when the path is a socket.
    """
    import stat

    return stat.S_ISSOCK(mode)


def socket_is_live(path: str, timeout_s: float = 0.5) -> bool:
    """Report whether a Unix socket still has a process accepting on it.

    A socket file survives a crash, so its presence proves nothing. Connecting
    is the only reliable test: a live listener accepts, a dead one refuses.

    Args:
        path (str): Absolute path of the socket.
        timeout_s (float): Connect timeout in seconds.

    Returns:
        bool: True when a process accepted the connection.
    """
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(timeout_s)
    try:
        probe.connect(path)
        return True
    except (ConnectionRefusedError, FileNotFoundError):
        return False
    except OSError:
        # A timeout or an unexpected error means the socket did not answer, so
        # it is treated as stale rather than blocking startup forever.
        return False
    finally:
        probe.close()
