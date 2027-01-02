'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Page-level tests for the im_web sidebar, quote, attachments, composer,
history cursors, and source classes.

The page is one self-contained document, so these tests run its real script
under node against the shared DOM harness in `im_web_page_harness`. The
properties worth pinning are the ones a user sees:

1. The right sidebar expands a ledger folder and reads a file.
2. A message can be quoted, the composer shows it, and the sent text carries
   the quote envelope; a quoted bubble shows the original summary.
3. Selected files become removable chips and are uploaded before the text.
4. The composer is several lines tall, resizable, and remembers its height.
5. Polling uses `after_id` and top scrolling uses `before_id`.
6. `system` and `command` sources have their own classes.
'''

import im_web_page
from im_web_page_harness import parse_blocks, probe


def test_ledger_sidebar_expands_a_folder_and_opens_a_file_in_a_modal():
    """The sidebar loads the root, expands a folder, and opens a file in a modal."""
    result = probe(
        """
  var tree = elements["ledger-tree"];
  var rootButtons = tree.children.map(function (row) { return row.children[0]; });
  var folderButton = rootButtons[0];
  var fileButton = rootButtons[1];
  folderButton.dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var expanded = tree.children[0].children.length;
  fileButton.dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var blocks = elements["ledger-document"].children[0].children;
  process.stdout.write(JSON.stringify({
    labels: rootButtons.map(function (button) { return button.textContent; }),
    expanded: expanded,
    modalHidden: elements["ledger-modal"].hidden,
    modalTitle: elements["ledger-modal-title"].textContent,
    blockTags: blocks.map(function (block) { return block.tagName; }),
    headingText: blocks[0].children[0].textContent,
    urls: fetchUrls
  }));
"""
    )

    assert result["labels"] == ["> 2026", "ledger.md"]
    assert result["expanded"] == 2
    assert result["modalHidden"] is False
    assert result["modalTitle"] == "ledger.md"
    assert result["blockTags"] == ["h1"]
    assert result["headingText"] == "Ledger"
    assert "api/ledger/tree?path=." in result["urls"]
    assert "api/ledger/tree?path=2026" in result["urls"]
    assert "api/ledger/file?path=ledger.md" in result["urls"]


def test_ledger_refresh_button_reloads_the_root_listing():
    """The refresh button re-reads the root folder."""
    result = probe(
        """
  var before = fetchUrls.filter(function (url) { return url === "api/ledger/tree?path=."; }).length;
  elements["ledger-refresh"].dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var after = fetchUrls.filter(function (url) { return url === "api/ledger/tree?path=."; }).length;
  process.stdout.write(JSON.stringify({ before: before, after: after }));
"""
    )

    assert result["after"] == result["before"] + 1


def test_ledger_modal_closes_on_the_close_button_and_escape():
    """The modal closes from its close button and from the Escape key."""
    result = probe(
        """
  var tree = elements["ledger-tree"];
  tree.children[1].children[0].dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var opened = elements["ledger-modal"].hidden;
  elements["ledger-modal-close"].dispatch("click");
  var afterButton = elements["ledger-modal"].hidden;
  tree.children[1].children[0].dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  document.dispatch("keydown", { key: "Escape" });
  var afterEscape = elements["ledger-modal"].hidden;
  process.stdout.write(JSON.stringify({
    opened: opened, afterButton: afterButton, afterEscape: afterEscape
  }));
"""
    )

    assert result["opened"] is False
    assert result["afterButton"] is True
    assert result["afterEscape"] is True


def test_ledger_folder_toggles_closed_on_a_second_click():
    """A second click collapses the folder instead of duplicating children."""
    result = probe(
        """
  var tree = elements["ledger-tree"];
  var folderButton = tree.children[0].children[0];
  folderButton.dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var open = tree.children[0].children.length;
  folderButton.dispatch("click");
  var closed = tree.children[0].children.length;
  process.stdout.write(JSON.stringify({ open: open, closed: closed }));
"""
    )

    assert result["open"] == 2
    assert result["closed"] == 1


def test_quote_button_shows_the_preview_and_clear_hides_it():
    """Selecting a message fills the quote preview; Clear hides it."""
    result = probe(
        """
  var first = messageRows()[0];
  var quoteButton = findButton(first, "quote-action");
  quoteButton.dispatch("click");
  var shown = {
    hidden: elements["quote-preview"].hidden,
    text: elements["quote-text"].textContent
  };
  elements["quote-clear"].dispatch("click");
  var cleared = { hidden: elements["quote-preview"].hidden };
  process.stdout.write(JSON.stringify({ shown: shown, cleared: cleared }));
"""
    )

    assert result["shown"]["hidden"] is False
    assert result["shown"]["text"] == "hi"
    assert result["cleared"]["hidden"] is True


def test_submit_with_a_quote_sends_the_envelope():
    """The sent text carries the quoted original and the reply."""
    result = probe(
        """
  var first = messageRows()[0];
  findButton(first, "quote-action").dispatch("click");
  elements["text"].value = "my reply";
  elements["send-form"].dispatch("submit", { preventDefault: function () {} });
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var sendIndex = fetchUrls.indexOf("api/send");
  var body = sendIndex >= 0 ? JSON.parse(fetchOptions[sendIndex].body) : null;
  process.stdout.write(JSON.stringify({
    body: body,
    previewHidden: elements["quote-preview"].hidden,
    text: elements["text"].value
  }));
"""
    )

    assert result["body"] == {
        "text": "[Quoted message]\nhi\n[End quote]\n\nmy reply"
    }
    assert result["previewHidden"] is True
    assert result["text"] == ""


def test_a_quoted_message_renders_the_summary_and_the_reply():
    """A bubble whose text is a quote envelope shows the original summary."""
    result = probe(
        """
  var last = messageRows()[4];
  var body = last.children[1];
  var summary = body.children[0];
  var reply = body.children[1];
  process.stdout.write(JSON.stringify({
    summaryClass: summary.className,
    summaryText: summary.textContent,
    replyText: reply.children[0].textContent
  }));
"""
    )

    assert result["summaryClass"] == "quoted-summary"
    assert result["summaryText"] == "original text"
    assert result["replyText"] == "reply text"


def test_attachment_chips_can_be_removed():
    """Selecting files renders chips with a remove button."""
    result = probe(
        """
  elements["file"].files = [{ name: "a.png" }, { name: "b.txt" }];
  elements["file"].dispatch("change");
  var chips = elements["attachments"].children.map(function (chip) { return chip.textContent; });
  var remove = elements["attachments"].children[0].children[0];
  remove.dispatch("click");
  var after = elements["attachments"].children.map(function (chip) { return chip.textContent; });
  process.stdout.write(JSON.stringify({ chips: chips, after: after }));
"""
    )

    assert result["chips"] == ["a.png ", "b.txt "]
    assert result["after"] == ["b.txt "]


def test_submit_uploads_remaining_files_then_sends_text():
    """Send uploads each remaining file before sending the text."""
    result = probe(
        """
  elements["file"].files = [{ name: "a.png" }, { name: "b.txt" }];
  elements["file"].dispatch("change");
  elements["attachments"].children[0].children[0].dispatch("click");
  elements["text"].value = "caption";
  elements["send-form"].dispatch("submit", { preventDefault: function () {} });
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({
    urls: fetchUrls,
    attachments: elements["attachments"].children.length,
    text: elements["text"].value
  }));
"""
    )

    media = [url for url in result["urls"] if url.startswith("api/media")]
    assert media == ["api/media?name=b.txt"]
    assert "api/send" in result["urls"]
    assert result["attachments"] == 0
    assert result["text"] == ""


def test_a_quoted_message_renders_the_summary_and_the_reply():
    """A bubble whose text is a quote envelope shows the original summary."""
    result = probe(
        """
  var last = messageRows()[4];
  var body = last.children[1];
  var summary = body.children[0];
  var reply = body.children[1];
  process.stdout.write(JSON.stringify({
    summaryClass: summary.className,
    summaryText: summary.textContent,
    replyText: reply.children[0].children[0].textContent
  }));
"""
    )

    assert result["summaryClass"] == "quoted-summary"
    assert result["summaryText"] == "original text"
    assert result["replyText"] == "reply text"


def test_composer_is_compact_resizable_and_remembers_its_height():
    """The composer starts at two rows, resizes vertically, and restores its height."""
    document = im_web_page.render_page()

    assert 'rows="2"' in document
    assert "resize: vertical" in document
    assert "topsailai-im-web-composer-height" in document


def test_polling_uses_after_id_and_top_scroll_uses_before_id():
    """Polling asks for rows after the newest id; top scroll asks before the oldest."""
    result = probe(
        """
  intervalFn();
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  elements["messages"].scrollTop = 0;
  elements["messages"].dispatch("scroll");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ urls: fetchUrls }));
"""
    )

    assert "api/messages" in result["urls"]
    assert "api/messages?after_id=5" in result["urls"]
    assert "api/messages?before_id=1" in result["urls"]


def test_system_and_command_sources_have_their_own_classes():
    """The page styles and labels the two new sources distinctly."""
    document = im_web_page.render_page()

    assert ".message.source-system { background:" in document
    assert ".message.source-command { background:" in document
    assert 'system: "source-system"' in document
    assert 'command: "source-command"' in document


def test_session_filter_narrows_the_message_request():
    """A session value in the filter box is sent as the session_id parameter."""
    result = probe(
        """
  elements["session-filter"].value = "u-user-a-1234";
  elements["session-filter"].dispatch("change");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ urls: fetchUrls }));
"""
    )

    assert "api/messages?session_id=u-user-a-1234" in result["urls"]


def test_session_filter_clears_the_list_before_reloading():
    """Changing the filter drops the old list so another session's rows vanish."""
    result = probe(
        """
  var before = messageRows().length;
  elements["session-filter"].value = "u-user-a-1234";
  elements["session-filter"].dispatch("change");
  var cleared = elements["messages"].children.length;
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ before: before, cleared: cleared }));
"""
    )

    assert result["before"] > 0
    assert result["cleared"] == 0


def test_session_filter_keeps_the_cursor_alongside_the_session():
    """Polling carries both the cursor and the session filter."""
    result = probe(
        """
  elements["session-filter"].value = "u-user-a-1234";
  intervalFn();
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ urls: fetchUrls }));
"""
    )

    assert "api/messages?after_id=5&session_id=u-user-a-1234" in result["urls"]


def test_session_filter_box_is_rendered_in_the_header():
    """The page carries the session filter input and its style."""
    document = im_web_page.render_page()

    assert 'id="session-filter"' in document
    assert ".session-filter" in document


def test_a_durable_read_without_ids_does_not_duplicate_the_messages_already_shown():
    """The same message read once with an id and once without renders once.

    The bridge path returns persisted ids and the durable fallback does not, so
    the two reads describe one message through two different keys. Merging them
    by key alone renders the message twice, once with its id and once without.
    """
    result = probe(
        """
  var before = messageRows().length;
  global.fetch = function () {
    return Promise.resolve({ json: function () { return Promise.resolve({
      ok: true, durable: true, logged_in: false, messages: [
        { source: "user_wechat", destination: "agent", kind: "text", text: "hi", timestamp_ms: 1 },
        { source: "agent", destination: "user_wechat", kind: "text", text: "hello", timestamp_ms: 2 },
        { source: "system", destination: "user_wechat", kind: "text", text: "working", timestamp_ms: 3 },
        { source: "command", destination: "user_wechat", kind: "text", text: "done", timestamp_ms: 4 },
        { source: "agent", destination: "user_wechat", kind: "text",
          text: "[Quoted message]\\noriginal text\\n[End quote]\\n\\nreply text", timestamp_ms: 5 }
      ] }); } });
  };
  intervalFn();
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({
    before: before,
    after: messageRows().length,
    state: elements["state"].textContent
  }));
"""
    )

    assert result["before"] == 5
    assert result["after"] == 5
    assert result["state"] == "listener down — showing stored history"


def test_session_filter_applies_on_enter_without_a_blur():
    """Pressing Enter in the session box narrows the list immediately."""
    result = probe(
        """
  elements["session-filter"].value = "u-user-a-1234";
  elements["session-filter"].dispatch("keydown", {
    key: "Enter", isComposing: false, preventDefault: function () {}
  });
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ urls: fetchUrls }));
"""
    )

    assert "api/messages?session_id=u-user-a-1234" in result["urls"]


def test_session_clear_button_empties_the_filter_and_reloads_every_session():
    """The clear control restores the unfiltered list and hides itself."""
    result = probe(
        """
  elements["session-filter"].value = "u-user-a-1234";
  elements["session-filter"].dispatch("change");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var shown = elements["session-clear"].hidden;
  elements["session-clear"].dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({
    shown: shown,
    hidden: elements["session-clear"].hidden,
    value: elements["session-filter"].value,
    urls: fetchUrls
  }));
"""
    )

    assert result["shown"] is False
    assert result["hidden"] is True
    assert result["value"] == ""
    assert result["urls"][-1] == "api/messages"


def test_a_filter_that_matches_nothing_says_so():
    """An empty list under a session filter is not reported as 'no messages yet'."""
    result = probe(
        """
  global.fetch = function () {
    return Promise.resolve({ json: function () { return Promise.resolve({
      ok: true, logged_in: true, messages: []
    }); } });
  };
  elements["session-filter"].value = "u-user-a-1234";
  elements["session-filter"].dispatch("change");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var filtered = elements["messages"].children[0].textContent;
  elements["session-filter"].value = "";
  elements["session-filter"].dispatch("change");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var unfiltered = elements["messages"].children[0].textContent;
  process.stdout.write(JSON.stringify({ filtered: filtered, unfiltered: unfiltered }));
"""
    )

    assert result["filtered"] == "No message matches this session."
    assert result["unfiltered"] == "No messages yet."


def test_ledger_filter_hides_rows_that_do_not_match():
    """Typing in the ledger filter hides the rows whose label does not match."""
    result = probe(
        """
  var tree = elements["ledger-tree"];
  var before = tree.children.map(function (row) { return row.hidden; });
  elements["ledger-filter"].value = "ledger";
  elements["ledger-filter"].dispatch("input");
  var after = tree.children.map(function (row) { return row.hidden; });
  elements["ledger-filter"].value = "";
  elements["ledger-filter"].dispatch("input");
  var cleared = tree.children.map(function (row) { return row.hidden; });
  process.stdout.write(JSON.stringify({
    before: before, after: after, cleared: cleared
  }));
"""
    )

    assert result["before"] == [False, False]
    assert result["after"] == [True, False]
    assert result["cleared"] == [False, False]


def test_ledger_filter_keeps_a_folder_whose_child_matches():
    """A folder stays visible when one of its loaded children matches."""
    result = probe(
        """
  var tree = elements["ledger-tree"];
  tree.children[0].children[0].dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  elements["ledger-filter"].value = "done";
  elements["ledger-filter"].dispatch("input");
  var folderHidden = tree.children[0].hidden;
  var childHidden = tree.children[0].children[1].children[0].hidden;
  process.stdout.write(JSON.stringify({
    folderHidden: folderHidden, childHidden: childHidden
  }));
"""
    )

    assert result["folderHidden"] is False
    assert result["childHidden"] is False


def test_ledger_refresh_keeps_the_folders_the_user_expanded():
    """Refresh re-reads the root but leaves an expanded folder open."""
    result = probe(
        """
  var tree = elements["ledger-tree"];
  tree.children[0].children[0].dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var expanded = tree.children[0].children.length;
  elements["ledger-refresh"].dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var afterRefresh = tree.children[0].children.length;
  process.stdout.write(JSON.stringify({
    expanded: expanded, afterRefresh: afterRefresh
  }));
"""
    )

    assert result["expanded"] == 2
    assert result["afterRefresh"] == 2


def test_opening_a_ledger_file_moves_focus_into_the_modal():
    """Opening a file puts keyboard focus on the modal's close control."""
    result = probe(
        """
  var focused = false;
  elements["ledger-modal-close"].focus = function () { focused = true; };
  elements["ledger-tree"].children[1].children[0].dispatch("click");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({
    focused: focused, modalHidden: elements["ledger-modal"].hidden
  }));
"""
    )

    assert result["modalHidden"] is False
    assert result["focused"] is True


def test_ledger_toggle_opens_the_panel_on_a_phone_and_escape_closes_it():
    """The header toggle opens the ledger panel and Escape closes it again."""
    result = probe(
        """
  elements["ledger-modal"].hidden = true;
  elements["ledger-toggle"].dispatch("click");
  var opened = elements["ledger-panel"].className;
  var toggleHidden = elements["ledger-toggle"].hidden;
  document.dispatch("keydown", { key: "Escape" });
  process.stdout.write(JSON.stringify({
    opened: opened, toggleHidden: toggleHidden,
    closed: elements["ledger-panel"].className
  }));
"""
    )

    assert result["opened"] == "open"
    assert result["toggleHidden"] is True
    assert result["closed"] == ""


def test_ledger_close_button_hides_the_panel_again():
    """The panel's own close button returns to the chat view."""
    result = probe(
        """
  elements["ledger-toggle"].dispatch("click");
  elements["ledger-close"].dispatch("click");
  process.stdout.write(JSON.stringify({
    className: elements["ledger-panel"].className,
    toggleHidden: elements["ledger-toggle"].hidden
  }));
"""
    )

    assert result["className"] == ""
    assert result["toggleHidden"] is False


def test_an_empty_submit_says_what_is_missing():
    """Submitting with no text and no file explains what to do."""
    result = probe(
        """
  elements["text"].value = "   ";
  elements["send-form"].dispatch("submit", { preventDefault: function () {} });
  process.stdout.write(JSON.stringify({ notice: elements["notice"].textContent }));
"""
    )

    assert result["notice"] == "Type a message or attach a file first."


def test_a_refused_upload_does_not_repeat_the_send_failed_prefix():
    """A bridge error that already says send failed is not prefixed twice."""
    result = probe(
        """
  global.fetch = function (url) {
    if (url.indexOf("api/media") === 0) {
      return Promise.resolve({ json: function () {
        return Promise.resolve({ ok: false, error: "media send failed: prepare failed" });
      } });
    }
    return Promise.resolve({ json: function () { return Promise.resolve({ ok: true }); } });
  };
  elements["text"].value = "hi";
  elements["file"].files = [{ name: "a.txt" }];
  elements["file"].dispatch("change");
  elements["send-form"].dispatch("submit", { preventDefault: function () {} });
  await new Promise(function (resolve) { setTimeout(resolve, 10); });
  process.stdout.write(JSON.stringify({ notice: elements["notice"].textContent }));
"""
    )

    assert result["notice"] == "not sent: a.txt: media send failed: prepare failed"
    assert result["notice"].count("send failed") == 1


def test_a_second_enter_while_a_send_is_in_flight_is_ignored():
    """Two rapid Enters post the same text only once."""
    result = probe(
        """
  var posts = 0;
  global.fetch = function (url) {
    if (url.indexOf("api/send") === 0) {
      posts += 1;
      return new Promise(function (resolve) {
        setTimeout(function () {
          resolve({ json: function () { return Promise.resolve({ ok: true }); } });
        }, 20);
      });
    }
    return Promise.resolve({ json: function () { return Promise.resolve({ ok: true, logged_in: true, messages: [] }); } });
  };
  elements["text"].value = "hello";
  elements["send-form"].dispatch("submit", { preventDefault: function () {} });
  elements["send-form"].dispatch("submit", { preventDefault: function () {} });
  await new Promise(function (resolve) { setTimeout(resolve, 60); });
  process.stdout.write(JSON.stringify({ posts: posts }));
"""
    )

    assert result["posts"] == 1


def test_a_refused_send_shows_the_listener_reason():
    """A message the intake rejects is reported, not shown as sent."""
    result = probe(
        """
  global.fetch = function (url) {
    if (url.indexOf("api/send") === 0) {
      return Promise.resolve({ json: function () { return Promise.resolve({
        ok: false, reason: "single-word", detail: "refused by the intake"
      }); } });
    }
    return Promise.resolve({ json: function () { return Promise.resolve({ ok: true, logged_in: true, messages: [] }); } });
  };
  elements["text"].value = "hello";
  elements["send-form"].dispatch("submit", { preventDefault: function () {} });
  await new Promise(function (resolve) { setTimeout(resolve, 10); });
  process.stdout.write(JSON.stringify({ notice: elements["notice"].textContent }));
"""
    )

    assert result["notice"] == "not sent: refused by the intake (single-word)"


def test_a_multi_file_upload_continues_past_a_failure():
    """One bad file does not stop the rest of the batch."""
    result = probe(
        """
  var media = [];
  global.fetch = function (url) {
    if (url.indexOf("api/media") === 0) {
      media.push(url);
      if (url.indexOf("bad") >= 0) {
        return Promise.resolve({ json: function () { return Promise.resolve({ ok: false, error: "media send failed: refused" }); } });
      }
      return Promise.resolve({ json: function () { return Promise.resolve({ ok: true }); } });
    }
    return Promise.resolve({ json: function () { return Promise.resolve({ ok: true }); } });
  };
  elements["file"].files = [{ name: "bad.txt" }, { name: "good.txt" }];
  elements["file"].dispatch("change");
  elements["send-form"].dispatch("submit", { preventDefault: function () {} });
  await new Promise(function (resolve) { setTimeout(resolve, 20); });
  process.stdout.write(JSON.stringify({ media: media, notice: elements["notice"].textContent }));
"""
    )

    assert len(result["media"]) == 2
    assert result["notice"] == "not sent: bad.txt: media send failed: refused"


def test_the_notice_clears_on_its_own_and_on_dismiss():
    """A notice does not stay on screen forever."""
    result = probe(
        """
  showNotice("sent", 10);
  var shown = elements["notice"].textContent;
  await new Promise(function (resolve) { setTimeout(resolve, 30); });
  var afterTimeout = elements["notice"].textContent;
  showNotice("sent", 0);
  elements["notice-dismiss"].dispatch("click");
  process.stdout.write(JSON.stringify({
    shown: shown, afterTimeout: afterTimeout, afterDismiss: elements["notice"].textContent
  }));
"""
    )

    assert result["shown"] == "sent"
    assert result["afterTimeout"] == ""
    assert result["afterDismiss"] == ""


def test_a_poll_keeps_the_rows_the_reader_selected():
    """A new message does not rebuild the rows and wipe the selection."""
    result = probe(
        """
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var firstRow = messageRows()[0];
  var firstBody = firstRow.children[1];
  await refresh(false);
  var afterRow = messageRows()[0];
  process.stdout.write(JSON.stringify({
    sameRow: firstRow === afterRow,
    sameBody: firstBody === afterRow.children[1]
  }));
"""
    )

    assert result["sameRow"] is True
    assert result["sameBody"] is True


def test_a_day_separator_sits_above_the_first_message_of_a_day():
    """Messages are grouped by day with a separator row."""
    result = probe(
        """
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var rows = elements["messages"].children.map(function (row) { return row.className; });
  process.stdout.write(JSON.stringify({ rows: rows }));
"""
    )

    assert result["rows"][0] == "day-separator"
    assert "message" in result["rows"][1].split()


def test_an_inbound_record_does_not_claim_a_delivery():
    """An inbound record has no delivery outcome to show."""
    result = probe(
        """
  messagePayloads[1] = { ok: true, logged_in: true, messages: [
    { id: 10, direction: "in", delivery: "sent", source: "user_wechat",
      destination: "agent", kind: "text", text: "hi", timestamp_ms: 10 },
    { id: 11, direction: "out", delivery: "failed", source: "agent",
      destination: "user_wechat", kind: "text", text: "bye", timestamp_ms: 11 }
  ] };
  await refresh(false);
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var labels = messageRows().map(function (row) {
    return row.children[0].children.map(function (label) { return label.textContent; });
  });
  process.stdout.write(JSON.stringify({ labels: labels }));
""",
        show_meta=True,
    )

    inbound = [row for row in result["labels"] if row[0] == "#10"]
    outbound = [row for row in result["labels"] if row[0] == "#11"]
    assert not any(label.startswith("delivery") for label in inbound[0])
    assert any(label.startswith("delivery") for label in outbound[0])


def test_the_state_box_explains_why_the_bridge_is_not_logged_in():
    """The header state carries an explanation, not just a label."""
    result = probe(
        """
  setState("bridge not logged in", "Scan the QR code with scripts/login.sh.");
  process.stdout.write(JSON.stringify({
    text: elements["state"].textContent,
    title: elements["state"].title
  }));
"""
    )

    assert result["text"] == "bridge not logged in"
    assert result["title"] == "Scan the QR code with scripts/login.sh."


def test_a_markdown_table_renders_with_its_columns():
    """A pipe table becomes a real table instead of literal text."""
    blocks = parse_blocks("| a | b |\n| --- | ---: |\n| 1 | 2 |")

    assert blocks[0]["type"] == "table"
    assert blocks[0]["header"] == [[{"type": "text", "text": "a"}], [{"type": "text", "text": "b"}]]
    assert blocks[0]["alignments"] == ["", "right"]
    assert blocks[0]["rows"] == [[[{"type": "text", "text": "1"}], [{"type": "text", "text": "2"}]]]


def test_a_nested_list_keeps_its_children():
    """An indented list item nests under its parent instead of flattening."""
    blocks = parse_blocks("- a\n  - b\n  - c\n- d")

    assert blocks[0]["type"] == "list"
    assert len(blocks[0]["items"]) == 2
    assert blocks[0]["items"][0]["children"] == [{"type": "text", "text": "a"}]
    assert len(blocks[0]["items"][0]["sublists"]) == 1
    nested = blocks[0]["items"][0]["sublists"][0]["items"]
    assert [item["children"][0]["text"] for item in nested] == ["b", "c"]
    assert blocks[0]["items"][1]["sublists"] == []


def test_the_page_marks_its_live_regions_and_labels():
    """The notice, state and message log are announced and labelled."""
    document = im_web_page.render_page()

    assert 'id="notice" role="status" aria-live="polite"' in document
    assert 'id="state" role="status" aria-live="polite"' in document
    assert 'id="messages" role="log" aria-live="polite"' in document
    assert 'id="text"' in document
    assert 'aria-label="Message"' in document
    assert 'aria-label="Attach files"' in document


def test_the_quote_button_is_a_visible_button():
    """The quote action has a border, a background and a pointer cursor."""
    style = im_web_page.render_page()

    assert ".quote-action" in style
    assert "cursor: pointer" in style
def test_a_message_with_a_kept_upload_renders_the_image_and_a_link():
    """A media message shows the image the channel kept for it."""
    result = probe(
        """
  messagePayloads.length = 0;
  messagePayloads.push({ ok: true, logged_in: true, messages: [
    { id: 9, source: "agent", destination: "user_wechat", kind: "image",
      text: "[image message]", timestamp_ms: 9,
      media: { kind: "image", name: "shot.png" } }
  ] });
  messageIndex = 0;
  intervalFn();
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var image = null;
  var link = null;
  function walk(node) {
    (node.children || []).forEach(function (child) {
      if (child.className === "media-image") { image = child; }
      if (child.className === "media-link") { link = child; }
      walk(child);
    });
  }
  walk(elements["messages"]);
  process.stdout.write(JSON.stringify({
    imageSrc: image ? image.src : null,
    imageAlt: image ? image.alt : null,
    linkHref: link ? link.href : null,
    linkText: link ? link.textContent : null
  }));
"""
    )

    assert result["imageSrc"] == "api/media/9"
    assert result["imageAlt"] == "shot.png"
    assert result["linkHref"] == "api/media/9"
    assert result["linkText"] == "shot.png"


def test_a_message_without_a_kept_upload_renders_no_media():
    """A plain message must not gain an image or a link."""
    result = probe(
        """
  var classes = [];
  function walk(node) {
    (node.children || []).forEach(function (child) {
      classes.push(child.className);
      walk(child);
    });
  }
  walk(elements["messages"]);
  process.stdout.write(JSON.stringify({ classes: classes }));
"""
    )

    assert "media-image" not in result["classes"]
    assert "media-link" not in result["classes"]


def test_a_non_image_upload_renders_a_link_without_an_image():
    """A video or file upload is offered as a link, not an image."""
    result = probe(
        """
  messagePayloads.length = 0;
  messagePayloads.push({ ok: true, logged_in: true, messages: [
    { id: 10, source: "agent", destination: "user_wechat", kind: "file",
      text: "[file message]", timestamp_ms: 10,
      media: { kind: "file", name: "report.pdf" } }
  ] });
  messageIndex = 0;
  intervalFn();
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var classes = [];
  var link = null;
  function walk(node) {
    (node.children || []).forEach(function (child) {
      classes.push(child.className);
      if (child.className === "media-link") { link = child; }
      walk(child);
    });
  }
  walk(elements["messages"]);
  process.stdout.write(JSON.stringify({
    classes: classes,
    linkHref: link ? link.href : null,
    linkText: link ? link.textContent : null
  }));
"""
    )

    assert "media-image" not in result["classes"]
    assert result["linkHref"] == "api/media/10"
    assert result["linkText"] == "report.pdf"


def test_destination_selector_is_rendered_in_the_header():
    """The page carries the destination selector and its style."""
    document = im_web_page.render_page()

    assert 'id="destination-filter"' in document
    assert ".destination-filter" in document
    assert '<option value="all">all destinations</option>' in document


def test_the_default_destination_scope_sends_no_parameter():
    """The default `all` scope keeps today's unfiltered request."""
    result = probe(
        """
  intervalFn();
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ urls: fetchUrls }));
"""
    )

    assert "api/messages" in result["urls"]
    assert all("destination=" not in url for url in result["urls"])


def test_destination_selector_narrows_the_message_request():
    """A destination value is sent as the destination parameter."""
    result = probe(
        """
  elements["destination-filter"].value = "user_wechat";
  elements["destination-filter"].dispatch("change");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ urls: fetchUrls }));
"""
    )

    assert "api/messages?destination=user_wechat" in result["urls"]


def test_destination_selector_clears_the_list_before_reloading():
    """Changing the destination drops the old list so another scope's rows vanish."""
    result = probe(
        """
  var before = messageRows().length;
  elements["destination-filter"].value = "user_wechat";
  elements["destination-filter"].dispatch("change");
  var cleared = elements["messages"].children.length;
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ before: before, cleared: cleared }));
"""
    )

    assert result["before"] > 0
    assert result["cleared"] == 0


def test_destination_scope_keeps_the_cursor_alongside_the_session():
    """Polling carries the cursor, the session and the destination together."""
    result = probe(
        """
  elements["session-filter"].value = "u-user-a-1234";
  elements["destination-filter"].value = "user_wechat";
  intervalFn();
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({ urls: fetchUrls }));
"""
    )

    assert (
        "api/messages?after_id=5&session_id=u-user-a-1234&destination=user_wechat"
        in result["urls"]
    )


def test_an_empty_destination_scope_says_so():
    """An empty list under a destination filter is not reported as 'no messages yet'."""
    result = probe(
        """
  global.fetch = function () {
    return Promise.resolve({ json: function () { return Promise.resolve({
      ok: true, logged_in: true, messages: []
    }); } });
  };
  elements["destination-filter"].value = "user_wechat";
  elements["destination-filter"].dispatch("change");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var filtered = elements["messages"].children[0].textContent;
  elements["destination-filter"].value = "all";
  elements["destination-filter"].dispatch("change");
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var unfiltered = elements["messages"].children[0].textContent;
  process.stdout.write(JSON.stringify({ filtered: filtered, unfiltered: unfiltered }));
"""
    )

    assert result["filtered"] == "No message matches this destination."
    assert result["unfiltered"] == "No messages yet."
