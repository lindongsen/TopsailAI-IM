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
  "scroll-hint"
].forEach(function (id) {
  elements[id] = makeElement("div");
});
global.document = {
  getElementById: function (id) { return elements[id]; },
  createElement: function (tag) { return makeElement(tag); },
  createTextNode: function (text) { return { textContent: text }; },
  createDocumentFragment: function () { return makeElement("fragment"); }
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


def test_ledger_sidebar_expands_a_folder_and_reads_a_file():
    """The sidebar loads the root, expands a folder, and opens a file."""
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
  process.stdout.write(JSON.stringify({
    labels: rootButtons.map(function (button) { return button.textContent; }),
    expanded: expanded,
    document: elements["ledger-document"].textContent,
    urls: fetchUrls
  }));
"""
    )

    assert result["labels"] == ["> 2026", "ledger.md"]
    assert result["expanded"] == 2
    assert result["document"] == "# Ledger"
    assert "api/ledger/tree?path=." in result["urls"]
    assert "api/ledger/tree?path=2026" in result["urls"]
    assert "api/ledger/file?path=ledger.md" in result["urls"]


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


def test_composer_is_tall_resizable_and_remembers_its_height():
    """The composer has several rows, vertical resize, and localStorage restore."""
    document = im_web_page.render_page()

    assert 'rows="5"' in document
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


def test_a_message_with_a_kept_upload_renders_the_image_and_a_link():
    """A media message shows the image the channel kept for it."""
    result = _probe(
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
    result = _probe(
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
    result = _probe(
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
