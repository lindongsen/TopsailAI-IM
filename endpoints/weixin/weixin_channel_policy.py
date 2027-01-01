'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: WeChat-owned policy for the channel-neutral bridge socket.

All WeChat semantics live here: context-token reachability, the pending reply
marker, operator fallback, direction naming, refusal wording, reply decoration,
media restrictions, retry, and failed-reply caching. The bridge calls the shared
ChannelPolicy seam and never imports this module.
'''

from channel_policy import SendText
from hint_messages import is_hint_message
from im_bridge import SOURCE_AGENT_HOOK, SOURCE_USER_WECHAT
from reply_cache import DIRECTION_WECHAT, deliver_or_cache

REPLY_PREFIX = "💬 [Reply] "


class WeixinChannelPolicy:
    """Adapt listener state and WeChat delivery rules to ChannelPolicy."""

    direction_label = DIRECTION_WECHAT
    destination = SOURCE_USER_WECHAT

    def __init__(
        self,
        state,
        operator_user: str = "",
        connect_enabled=None,
        configured=None,
        multi_user: bool = False,
    ) -> None:
        """Store the WeChat state owner and optional operator fallback.

        Args:
            state: WeixinChannelState that owns tokens, pending targets and
                caches.
            operator_user (str): Only recipient allowed as a fallback when no
                WeChat conversation is pending; empty disables the fallback.
            connect_enabled: Callable reporting whether the connect marker
                allows talking to WeChat, or None when the marker is not used.
            configured: Callable reporting whether WeChat credentials exist, or
                None when the channel is always considered configured.
            multi_user (bool): Whether the pending-reply marker is kept per
                session. Off by default, so single-user behaviour is unchanged.
        """
        self._state = state
        self._operator_user = operator_user
        self._connect_enabled = connect_enabled or (lambda: True)
        self._configured = configured or (lambda: True)
        self._multi_user = multi_user

    def available(self) -> bool:
        """Return whether WeChat may receive a delivery now.

        WeChat is unavailable when the connect marker closed the connection,
        when no credentials are configured, or when the listener is not logged
        in. The bridge must not call the transport in any of those cases.
        """
        if not self._connect_enabled():
            return False
        if not self._configured():
            return False
        snapshot = self._state.snapshot()
        return bool(snapshot.get("logged_in") and snapshot.get("account_id"))

    def recipient_refusal(self, recipient: str, *, explicit: bool) -> str:
        """Refuse recipients that have no cached WeChat context token."""
        if self._state.context_token_for(recipient):
            return ""
        if explicit:
            return (
                f"no conversation with {recipient}; WeChat only allows a reply "
                "after that user messages the bot"
            )
        return f"no context token for {recipient}"

    def pending_target(
        self,
        *,
        consume: bool = False,
        allow_fallback: bool = False,
        session_id: str = "",
    ) -> str:
        """Claim or inspect the pending WeChat conversation.

        In multi-user mode the lookup is scoped to the session that asked, and
        it never falls back to the operator: that would send one user's answer
        to the operator. In single-user mode the session id is ignored, so a
        hook may always send it and the behaviour stays unchanged.
        """
        scoped = session_id if self._multi_user else ""
        recipient = (
            self._state.take_pending_reply(scoped)
            if consume
            else self._state.peek_pending_reply(scoped)
        )
        if not recipient and allow_fallback and not scoped:
            return self._operator_user
        return recipient

    def restore_pending_target(self, recipient: str, session_id: str = "") -> None:
        """Restore a target consumed before a failed send."""
        scoped = session_id if self._multi_user else ""
        self._state.restore_pending_reply(recipient, scoped)

    def missing_pending_reason(self) -> str:
        """Keep the existing bridge reply text byte-identical."""
        return "no pending weixin reply"

    def media_refusal(self, kind: str, fallback_as_file: bool) -> str:
        """Require the supported file fallback for WeChat voice delivery."""
        if kind == "voice" and not fallback_as_file:
            return (
                "native WeChat bot voice messages are not rendered; set "
                "fallback_as_file=true to convert the audio to MP3 and send it as a file"
            )
        return ""

    def decorate_reply(self, text: str) -> str:
        """Mark an interim answer so it differs from the final result."""
        return f"{REPLY_PREFIX}{text}"

    async def deliver(
        self, send: SendText, recipient: str, text: str, source: str = "", *, marker: str = ""
    ) -> None:
        """Enqueue into the WeChat direction's outbound queue.

        The bridge only enqueues; a successful enqueue is the delivery success
        the caller sees. The adaptor's drain worker sends the entry later and
        retries a provably refused send. WeChat allows a reply only after that
        user messaged the bot, so the drain applies the cached context token as
        its reachability test; the queue module never has to know the WeChat
        rule, so the policy does not pass it here.

        A stage notice is delivered once and dropped on a provable refusal
        instead of being kept queued for replay, because replaying a stale
        notice after channel recovery would re-deliver noise. The policy owns
        that classification, because the bridge `action=send` path reaches the
        queue only through here and only this module knows the WeChat notice
        convention.

        A hook notice is non-retryable by its source, not by its text shape.
        The hook path already states that its text is a notice, so keying the
        decision on `SOURCE_AGENT_HOOK` covers every hook notice, including the
        `#`-prefixed ones the tag classifier does not recognise, without reading
        a human body message that happens to start with `#` as a notice.

        The marker is carried into the send and never changes the delivery
        decision, because the bridge does not interpret it.

        Args:
            send (SendText): The transport the adaptor drains with. It is not
                called here, because the drain worker owns the send.
            recipient (str): The WeChat user the reply is addressed to.
            text (str): The reply text.
            source (str): The provenance the bridge dispatched the text with.
                It rides with the queued entry so the drain records the same
                source instead of the queue's default, and it decides whether a
                provable refusal keeps the entry for replay.
            marker (str): The business side's own label on the message, carried
                verbatim and never interpreted; empty means no marker.
        """
        await deliver_or_cache(
            self._state,
            recipient,
            text,
            self.direction_label,
            source or "agent",
            retryable=not (is_hint_message(text) or source == SOURCE_AGENT_HOOK),
            marker=marker,
        )
