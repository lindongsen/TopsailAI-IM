'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-11-24
Purpose: Unit tests for the listener state and its bounded recent buffer.
'''

import state
import weixin_channel_state


def test_context_token_round_trip():
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "token-1")
    assert shared.context_token_for("user-a") == "token-1"


def test_context_token_ignores_empty_values():
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("", "token-1")
    shared.remember_context("user-a", "")
    assert shared.context_token_for("user-a") == ""
    assert shared.context_token_for("") == ""


def test_recent_is_bounded():
    shared = state.ListenerState()
    for index in range(state.MAX_RECENT_MESSAGES + 50):
        shared.add_recent(
            state.RecentMessage(
                user_id="user-a",
                text=f"m{index}",
                kind="text",
                timestamp_ms=index,
            )
        )

    messages = shared.recent(state.MAX_RECENT_MESSAGES)
    assert len(messages) == state.MAX_RECENT_MESSAGES
    assert messages[-1]["text"] == f"m{state.MAX_RECENT_MESSAGES + 49}"
    assert messages[0]["text"] == "m50"


def test_recent_returns_newest_in_order():
    shared = state.ListenerState()
    for index in range(5):
        shared.add_recent(
            state.RecentMessage("user-a", f"m{index}", "text", index)
        )

    assert [m["text"] for m in shared.recent(2)] == ["m3", "m4"]


def test_recent_zero_limit_returns_nothing():
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "m0", "text", 0))
    assert shared.recent(0) == []


def test_login_state_transitions():
    shared = state.ListenerState()
    shared.set_logged_in("bot-1")
    snapshot = shared.snapshot()
    assert snapshot["logged_in"] is True
    assert snapshot["account_id"] == "bot-1"
    assert snapshot["last_error"] == ""

    shared.set_error("poll failed")
    assert shared.snapshot()["logged_in"] is True
    assert shared.snapshot()["last_error"] == "poll failed"

    shared.set_logged_out("session expired")
    snapshot = shared.snapshot()
    assert snapshot["logged_in"] is False
    assert snapshot["last_error"] == "session expired"


def test_pending_reply_is_consumed_once():
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a")
    assert shared.take_pending_reply() == "user-a"
    assert shared.take_pending_reply() == ""


def test_pending_reply_ignores_empty_user():
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("")
    assert shared.take_pending_reply() == ""


def test_pending_reply_keeps_newest_user():
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a")
    shared.mark_pending_reply("user-b")
    assert shared.take_pending_reply() == "user-b"


def test_context_tokens_are_bounded():
    shared = weixin_channel_state.WeixinChannelState()
    for index in range(weixin_channel_state.MAX_CONTEXT_TOKENS + 50):
        shared.remember_context(f"user-{index}", f"token-{index}")

    assert len(shared._context_tokens) == weixin_channel_state.MAX_CONTEXT_TOKENS
    assert shared.context_token_for("user-0") == ""
    assert shared.context_token_for(f"user-{weixin_channel_state.MAX_CONTEXT_TOKENS + 49}") == (
        f"token-{weixin_channel_state.MAX_CONTEXT_TOKENS + 49}"
    )


def test_context_token_lookup_refreshes_recency():
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "token-a")
    for index in range(weixin_channel_state.MAX_CONTEXT_TOKENS - 1):
        shared.remember_context(f"user-{index}", f"token-{index}")

    assert shared.context_token_for("user-a") == "token-a"
    shared.remember_context("user-new", "token-new")

    assert shared.context_token_for("user-a") == "token-a"
    assert shared.context_token_for("user-0") == ""


def test_peek_pending_reply_does_not_consume():
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a")

    assert shared.peek_pending_reply() == "user-a"
    assert shared.peek_pending_reply() == "user-a"
    assert shared.take_pending_reply() == "user-a"
    assert shared.peek_pending_reply() == ""


def test_peek_pending_reply_is_empty_without_marker():
    shared = weixin_channel_state.WeixinChannelState()

    assert shared.peek_pending_reply() == ""


def test_snapshot_reports_whether_a_pending_reply_exists():
    """The marker has no other outlet, so its presence must be observable.

    Only presence is reported: the user id stays private, because a status read
    must not disclose who is talking to the bot.
    """
    shared = weixin_channel_state.WeixinChannelState()
    assert shared.snapshot()["has_pending_reply"] is False

    shared.mark_pending_reply("user-a")
    snapshot = shared.snapshot()
    assert snapshot["has_pending_reply"] is True
    assert "user-a" not in snapshot.values()

    shared.take_pending_reply()
    assert shared.snapshot()["has_pending_reply"] is False


def test_restore_pending_reply_puts_the_claim_back():
    """A claimed marker must be recoverable when the send fails.

    The claim is taken before the send, so without a restore a failed send
    leaves the conversation waiting with no marker, and the next hook in the
    same turn silently skips the answer.
    """
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a")

    claimed = shared.take_pending_reply()
    assert claimed == "user-a"
    assert shared.peek_pending_reply() == ""

    shared.restore_pending_reply(claimed)
    assert shared.peek_pending_reply() == "user-a"
    assert shared.snapshot()["has_pending_reply"] is True


def test_restore_pending_reply_keeps_a_newer_inbound_message():
    """A message that arrived during the send is the one now waiting.

    Restoring into an occupied slot would overwrite the newer conversation and
    route the answer to the wrong person.
    """
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a")
    claimed = shared.take_pending_reply()

    shared.mark_pending_reply("user-b")
    shared.restore_pending_reply(claimed)

    assert shared.peek_pending_reply() == "user-b"


def test_restore_pending_reply_ignores_empty_user():
    """Restoring nothing must not create a marker out of an empty claim."""
    shared = weixin_channel_state.WeixinChannelState()

    shared.restore_pending_reply("")

    assert shared.peek_pending_reply() == ""
    assert shared.snapshot()["has_pending_reply"] is False


def test_recent_default_stays_inbound_only():
    """The documented inbound read must keep its shape and its contents."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-1", "text", 1))
    shared.add_outbound(state.RecentMessage("user-a", "out-1", "text", 2))

    messages = shared.recent(10)

    assert messages == [
        {"user_id": "user-a", "text": "in-1", "kind": "text", "timestamp_ms": 1}
    ]


def test_recent_with_outbound_merges_both_directions_in_arrival_order():
    """Both directions must come back in one list, labelled, oldest first."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-1", "text", 1))
    shared.add_outbound(state.RecentMessage("user-a", "out-1", "text", 2))
    shared.add_recent(state.RecentMessage("user-a", "in-2", "text", 3))

    messages = shared.recent(10, include_outbound=True)

    assert [m["text"] for m in messages] == ["in-1", "out-1", "in-2"]
    assert [m["direction"] for m in messages] == ["in", "out", "in"]


def test_recent_with_outbound_orders_by_arrival_not_by_timestamp():
    """The two clocks differ, so arrival order decides the merged order."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-1", "text", 9_000))
    shared.add_outbound(state.RecentMessage("user-a", "out-1", "text", 1))

    messages = shared.recent(10, include_outbound=True)

    assert [m["text"] for m in messages] == ["in-1", "out-1"]


def test_outbound_buffer_is_bounded_and_does_not_evict_inbound():
    """A burst of outbound notices must not push inbound messages out."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-1", "text", 1))
    for index in range(state.MAX_RECENT_MESSAGES + 50):
        shared.add_outbound(
            state.RecentMessage("user-a", f"out-{index}", "text", index)
        )

    inbound = shared.recent(10)
    assert [m["text"] for m in inbound] == ["in-1"]

    merged = shared.recent(state.MAX_RECENT_MESSAGES, include_outbound=True)
    assert len(merged) == state.MAX_RECENT_MESSAGES
    assert merged[-1]["text"] == f"out-{state.MAX_RECENT_MESSAGES + 49}"


def test_recent_with_outbound_zero_limit_returns_nothing():
    """A zero limit must return nothing in either mode."""
    shared = state.ListenerState()
    shared.add_outbound(state.RecentMessage("user-a", "out-1", "text", 1))

    assert shared.recent(0, include_outbound=True) == []


def test_recent_meta_is_opt_in_and_names_source_and_destination():
    """The provenance labels appear only when the caller asks for them."""
    shared = state.ListenerState()
    shared.add_recent(
        state.RecentMessage(
            "user-a",
            "in-1",
            "text",
            1,
            source="user_wechat",
            destination="agent",
            delivery="sent",
        )
    )

    plain = shared.recent(10)
    assert plain == [
        {"user_id": "user-a", "text": "in-1", "kind": "text", "timestamp_ms": 1}
    ]

    labelled = shared.recent(10, include_meta=True)
    assert labelled == [
        {
            "user_id": "user-a",
            "text": "in-1",
            "kind": "text",
            "timestamp_ms": 1,
            "source": "user_wechat",
            "source_kind": "user",
            "destination": "agent",
            "delivery": "sent",
        }
    ]


def test_recent_meta_defaults_describe_an_agent_bound_message():
    """A message built without provenance still names the agent as target."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-1", "text", 1))

    labelled = shared.recent(10, include_meta=True)

    assert labelled[0]["source"] == ""
    assert labelled[0]["destination"] == "agent"
    assert labelled[0]["delivery"] == "sent"


def test_recent_session_filter_selects_only_that_session():
    """A non-empty session filter returns only the rows of that session."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-a", "text", 1, session_id="s-a"))
    shared.add_recent(state.RecentMessage("user-b", "in-b", "text", 2, session_id="s-b"))
    shared.add_outbound(
        state.RecentMessage("user-a", "out-a", "text", 3, session_id="s-a")
    )

    filtered = shared.recent(10, include_outbound=True, session_id="s-a")

    assert [message["text"] for message in filtered] == ["in-a", "out-a"]


def test_recent_session_filter_is_empty_when_no_row_matches():
    """A session with no recorded message returns an empty list, not every row."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-a", "text", 1, session_id="s-a"))

    assert shared.recent(10, session_id="s-missing") == []


def test_recent_meta_reports_the_session_only_when_it_is_set():
    """The session label is opt-in and absent for a single-user message."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-a", "text", 1, session_id="s-a"))
    shared.add_recent(state.RecentMessage("user-a", "in-b", "text", 2))

    labelled = shared.recent(10, include_meta=True)

    assert labelled[0]["session_id"] == "s-a"
    assert "session_id" not in labelled[1]


def test_recent_meta_reports_the_persisted_row_id():
    """The id rides with the opt-in metadata and is absent when unset."""
    shared = state.ListenerState()
    shared.add_recent(
        state.RecentMessage("user-a", "in-1", "text", 1, id=17)
    )
    shared.add_recent(state.RecentMessage("user-a", "in-2", "text", 2))

    plain = shared.recent(10)
    assert all("id" not in message for message in plain)

    labelled = shared.recent(10, include_meta=True)
    assert labelled[0]["id"] == 17
    assert "id" not in labelled[1]


def test_add_recent_returns_the_record_so_the_caller_can_stamp_the_id():
    """The caller keeps the record it appended and can set the row id."""
    shared = state.ListenerState()
    record = shared.add_recent(
        state.RecentMessage("user-a", "in-1", "text", 1)
    )

    record.id = 9

    assert shared.recent(10, include_meta=True)[0]["id"] == 9


def test_recent_destination_filter_selects_only_that_destination():
    """A non-empty destination filter returns only the rows for that destination."""
    shared = state.ListenerState()
    shared.add_recent(
        state.RecentMessage("user-a", "in-a", "text", 1, destination="agent")
    )
    shared.add_outbound(
        state.RecentMessage("user-a", "out-a", "text", 2, destination="user_wechat")
    )
    shared.add_outbound(
        state.RecentMessage("user-a", "out-b", "text", 3, destination="im_web")
    )

    filtered = shared.recent(10, include_outbound=True, destination="user_wechat")

    assert [message["text"] for message in filtered] == ["out-a"]


def test_recent_destination_filter_is_empty_when_no_row_matches():
    """A destination with no recorded message returns an empty list, not every row."""
    shared = state.ListenerState()
    shared.add_recent(state.RecentMessage("user-a", "in-a", "text", 1))

    assert shared.recent(10, destination="user_wechat") == []


def test_recent_destination_filter_combines_with_the_session_filter():
    """Both filters apply together, so one session's destination rows are selected."""
    shared = state.ListenerState()
    shared.add_outbound(
        state.RecentMessage(
            "user-a", "out-a", "text", 1, destination="user_wechat", session_id="s-a"
        )
    )
    shared.add_outbound(
        state.RecentMessage(
            "user-a", "out-b", "text", 2, destination="user_wechat", session_id="s-b"
        )
    )

    filtered = shared.recent(
        10, include_outbound=True, session_id="s-a", destination="user_wechat"
    )

    assert [message["text"] for message in filtered] == ["out-a"]
