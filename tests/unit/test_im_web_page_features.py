'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Page-level tests for the im_web sidebar, quote, attachments, composer,
history cursors, and source classes.

The page is one self-contained document, so these tests run its real script
under node against a small DOM harness. The properties worth pinning are the
ones a user sees:

1. The right sidebar expands a ledger folder and reads a file.
2. A message can be quoted, the composer shows it, and the sent text carries
   the quote envelope; a quoted bubble shows the original summary.
3. Selected files become removable chips and are uploaded before the text.
4. The composer is several lines tall, resizable, and remembers its height.
5. Polling uses `after_id` and top scrolling uses `before_id`.
6. `system` and `command` sources have their own classes.
'''

import json
import shutil
import subprocess

import pytest

import im_web_page


def _page_script() -> str:
    """Return the whole page script, including the renderer and event wiring."""
    document = im_web_page.render_page()
    start = document.index("<script>") + len("<script>")
    end = document.index("</script>")
    return document[start:end]


def _run_node(script: str) -> str:
    """Run one JavaScript snippet under node and return its stdout."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


_HARNESS = """
function makeElement(tag) {
  var el = {
    tagName: tag,
    className: "",
    hidden: false,
    scrollTop: 0,
    scrollHeight: 1000,
    clientHeight: 0,
    value: "",
    files: [],
    children: [],
    listeners: {},
    style: {},
    appendChild: function (child) { this.children.push(child); return child; },
    removeChild: function (child) {
      var index = this.children.indexOf(child);
      if (index >= 0) { this.children.splice(index, 1); }
      return child;
    },
    addEventListener: function (name, fn) {
      if (!this.listeners[name]) { this.listeners[name] = []; }
      this.listeners[name].push(fn);
    },
    requestSubmit: function () {},
    focus: function () {},
    dispatch: function (name, event) {
      var list = this.listeners[name] || [];
      list.forEach(function (fn) { fn(event || {}); });
    }
  };
  var text = "";
  Object.defineProperty(el, "textContent", {
    get: function () { return text; },
    set: function (value) { text = value; if (value === "") { el.children = []; } }
  });
  return el;
}
function findButton(element, className) {
  for (var index = 0; index < element.children.length; index += 1) {
    var child = element.children[index];
    if (child.className === className) { return child; }
    var found = findButton(child, className);
    if (found) { return found; }
  }
  return null;
}
var elements = {};
[
  "messages", "state", "notice", "send-form", "text", "file", "attachments",
  "quote-preview", "quote-text", "quote-clear", "ledger-tree", "ledger-document",
  "ledger-refresh", "ledger-filter", "ledger-modal", "ledger-modal-title",
  "ledger-modal-close", "scroll-hint", "session-filter", "session-clear"
].forEach(function (id) {
  elements[id] = makeElement("div");
});
global.document = {
  getElementById: function (id) { return elements[id]; },
  createElement: function (tag) { return makeElement(tag); },
  createTextNode: function (text) { return { textContent: text }; },
  createDocumentFragment: function () { return makeElement("fragment"); },
  addEventListener: function (name, fn) {
    if (!this.listeners) { this.listeners = {}; }
    if (!this.listeners[name]) { this.listeners[name] = []; }
    this.listeners[name].push(fn);
  },
  dispatch: function (name, event) {
    var list = (this.listeners || {})[name] || [];
    list.forEach(function (fn) { fn(event || {}); });
  }
};
var stored = {};
global.localStorage = {
  getItem: function (key) { return Object.prototype.hasOwnProperty.call(stored, key) ? stored[key] : null; },
  setItem: function (key, value) { stored[key] = String(value); }
};
var fetchUrls = [];
var fetchOptions = [];
var messagePayloads = [
  { ok: true, logged_in: true, messages: [
    { id: 1, source: "user_wechat", destination: "agent", kind: "text", text: "hi", timestamp_ms: 1 },
    { id: 2, source: "agent", destination: "user_wechat", kind: "text", text: "hello", timestamp_ms: 2 },
    { id: 3, source: "system", destination: "user_wechat", kind: "text", text: "working", timestamp_ms: 3 },
    { id: 4, source: "command", destination: "user_wechat", kind: "text", text: "done", timestamp_ms: 4 },
    { id: 5, source: "agent", destination: "user_wechat", kind: "text",
      text: "[Quoted message]\\noriginal text\\n[End quote]\\n\\nreply text", timestamp_ms: 5 }
  ] },
  { ok: true, logged_in: true, messages: [
    { id: 6, source: "agent", destination: "user_wechat", kind: "text", text: "new", timestamp_ms: 6 }
  ] },
  { ok: true, logged_in: true, messages: [
    { id: 0, source: "user_wechat", destination: "agent", kind: "text", text: "older", timestamp_ms: 0 }
  ] }
];
var messageIndex = 0;
var ledgerPayloads = {
  "api/ledger/tree?path=.": { ok: true, path: ".", entries: [
    { name: "2026", folder: true },
    { name: "ledger.md", folder: false }
  ] },
  "api/ledger/tree?path=2026": { ok: true, path: "2026", entries: [
    { name: "done", folder: true }
  ] },
  "api/ledger/file?path=ledger.md": { ok: true, path: "ledger.md", content: "# Ledger", truncated: false }
};
global.fetch = function (url, options) {
  fetchUrls.push(url);
  fetchOptions.push(options || null);
  if (Object.prototype.hasOwnProperty.call(ledgerPayloads, url)) {
    var ledgerPayload = ledgerPayloads[url];
    return Promise.resolve({ json: function () { return Promise.resolve(ledgerPayload); } });
  }
  if (url.indexOf("api/media") === 0) {
    return Promise.resolve({ json: function () { return Promise.resolve({ ok: true }); } });
  }
  if (url.indexOf("api/send") === 0) {
    return Promise.resolve({ json: function () { return Promise.resolve({ ok: true }); } });
  }
  var payload = messagePayloads[Math.min(messageIndex, messagePayloads.length - 1)];
  messageIndex += 1;
  return Promise.resolve({ json: function () { return Promise.resolve(payload); } });
};
var intervalFn = null;
global.setInterval = function (fn) { intervalFn = fn; return 1; };
"""


def _probe(body: str) -> dict:
    """Run one probe body after the page script and return its JSON result."""
    script = (
        _HARNESS
        + "\n"
        + _page_script()
        + "\n(async function () {\n"
        + "  await new Promise(function (resolve) { setTimeout(resolve, 0); });\n"
        + body
        + "\n})();\n"
    )
    return json.loads(_run_node(script))


def test_ledger_sidebar_expands_a_folder_and_opens_a_file_in_a_modal():
    """The sidebar loads the root, expands a folder, and opens a file in a modal."""
    result = _probe(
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
    result = _probe(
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
    result = _probe(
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
    result = _probe(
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
    result = _probe(
        """
  var first = elements["messages"].children[0];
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
    result = _probe(
        """
  var first = elements["messages"].children[0];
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
    result = _probe(
        """
  var last = elements["messages"].children[4];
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
    result = _probe(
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
    result = _probe(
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
    result = _probe(
        """
  var last = elements["messages"].children[4];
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
    assert "topsailai-weixin-im-web-composer-height" in document


def test_polling_uses_after_id_and_top_scroll_uses_before_id():
    """Polling asks for rows after the newest id; top scroll asks before the oldest."""
    result = _probe(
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
    result = _probe(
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
    result = _probe(
        """
  var before = elements["messages"].children.length;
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
    result = _probe(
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
    result = _probe(
        """
  var before = elements["messages"].children.length;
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
    after: elements["messages"].children.length,
    state: elements["state"].textContent
  }));
"""
    )

    assert result["before"] == 5
    assert result["after"] == 5
    assert result["state"] == "listener down — showing stored history"


def test_session_filter_applies_on_enter_without_a_blur():
    """Pressing Enter in the session box narrows the list immediately."""
    result = _probe(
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
    result = _probe(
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
    result = _probe(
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
    result = _probe(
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
    result = _probe(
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
    result = _probe(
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
    result = _probe(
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
