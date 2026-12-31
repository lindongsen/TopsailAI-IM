'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the page's Markdown parser and its safety properties.

The page is one self-contained document with no build step, so the parser is
plain JavaScript inside the page. It is delimited by two comment markers and is
a pure function, so a test can extract it and run it under node without a DOM.
The properties worth pinning are the ones that decide whether a message body can
inject markup and whether the common Markdown shapes render:

1. The parser turns the supported subset into the expected node tree.
2. Only http, https and mailto links become anchors; any other scheme stays text.
3. The page never writes markup: no `innerHTML`, and every text node is built
   with `textContent`.
'''

import json
import os
import re
import shutil
import subprocess

import pytest

import im_web_page

PARSER_START = "// <markdown-parser>"
PARSER_END = "// </markdown-parser>"


def _parser_source() -> str:
    """Return the parser block of the page script.

    Returns:
        str: The JavaScript between the two parser markers.
    """
    document = im_web_page.render_page()
    start = document.index(PARSER_START) + len(PARSER_START)
    end = document.index(PARSER_END)
    return document[start:end]


def _run_node(script: str) -> str:
    """Run one JavaScript snippet under node and return its stdout.

    Args:
        script (str): The script to run.

    Returns:
        str: The standard output.
    """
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


def _parse(text: str):
    """Parse one message body with the page's own parser.

    Args:
        text (str): The message body.

    Returns:
        list: The node tree the parser produced.
    """
    script = (
        _parser_source()
        + "\nprocess.stdout.write(JSON.stringify(parseMarkdown("
        + json.dumps(text)
        + ", 0)));"
    )
    return json.loads(_run_node(script))


def _page_script(show_meta: bool = False, time_format: str = "local") -> str:
    """Return the whole page script, including the renderer and event wiring.

    Args:
        show_meta (bool): Whether the page is rendered with the metadata line.
        time_format (str): How a message timestamp is rendered.

    Returns:
        str: The JavaScript between the script tags.
    """
    document = im_web_page.render_page(show_meta=show_meta, time_format=time_format)
    start = document.index("<script>") + len("<script>")
    end = document.index("</script>")
    return document[start:end]


_DOM_HARNESS = """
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
    insertBefore: function (child, reference) {
      if (!reference) { this.children.push(child); return child; }
      var index = this.children.indexOf(reference);
      if (index < 0) { this.children.push(child); return child; }
      this.children.splice(index, 0, child);
      return child;
    },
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
function messageRows() {
  return elements.messages.children.filter(function (child) {
    return (" " + child.className + " ").indexOf(" message ") >= 0;
  });
}
var elements = {};
[
  "messages", "state", "notice", "send-form", "text", "file", "attachments",
  "quote-preview", "quote-text", "quote-clear", "ledger-tree", "ledger-document",
  "ledger-refresh", "ledger-modal", "ledger-modal-title", "ledger-modal-close",
  "scroll-hint"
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
var payloads = [
  { ok: true, logged_in: true, messages: [
    { id: 1, source: "user_wechat", destination: "agent", kind: "text", text: "hi", timestamp_ms: 1 },
    { id: 2, source: "agent", destination: "user_wechat", kind: "text", text: "hello", timestamp_ms: 2 },
    { id: 3, source: "im_web", destination: "agent", kind: "text", text: "typed", timestamp_ms: 3 }
  ] },
  { ok: true, logged_in: true, messages: [
    { id: 1, source: "user_wechat", destination: "agent", kind: "text", text: "hi", timestamp_ms: 1 },
    { id: 2, source: "agent", destination: "user_wechat", kind: "text", text: "hello", timestamp_ms: 2 },
    { id: 3, source: "im_web", destination: "agent", kind: "text", text: "typed", timestamp_ms: 3 },
    { id: 4, source: "agent", destination: "user_wechat", kind: "text", text: "new", timestamp_ms: 4 }
  ] }
];
var fetchIndex = 0;
var fetchUrls = [];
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
global.fetch = function (url) {
  fetchUrls.push(url);
  if (Object.prototype.hasOwnProperty.call(ledgerPayloads, url)) {
    var ledgerPayload = ledgerPayloads[url];
    return Promise.resolve({ json: function () { return Promise.resolve(ledgerPayload); } });
  }
  var payload = payloads[Math.min(fetchIndex, payloads.length - 1)];
  fetchIndex += 1;
  return Promise.resolve({ json: function () { return Promise.resolve(payload); } });
};
var intervalFn = null;
global.setInterval = function (fn) { intervalFn = fn; return 1; };
"""

_DOM_PROBE = """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var first = {
    classes: messageRows().map(function (child) { return child.className; }),
    scrollTop: elements.messages.scrollTop,
    hintHidden: elements["scroll-hint"].hidden
  };
  elements.messages.scrollTop = 0;
  intervalFn();
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var second = {
    classes: messageRows().map(function (child) { return child.className; }),
    scrollTop: elements.messages.scrollTop,
    hintHidden: elements["scroll-hint"].hidden
  };
  elements["scroll-hint"].dispatch("click");
  var afterClick = {
    scrollTop: elements.messages.scrollTop,
    hintHidden: elements["scroll-hint"].hidden
  };
  process.stdout.write(JSON.stringify({ first: first, second: second, afterClick: afterClick }));
})();
"""


def test_heading_and_paragraph_blocks():
    """A heading and a paragraph become their own blocks."""
    blocks = _parse("# Title\n\nbody text")

    assert blocks[0]["type"] == "heading"
    assert blocks[0]["level"] == 1
    assert blocks[0]["children"] == [{"type": "text", "text": "Title"}]
    assert blocks[1]["type"] == "paragraph"
    assert blocks[1]["children"] == [{"type": "text", "text": "body text"}]


def test_inline_code_bold_and_italic():
    """Inline markers become their own nodes."""
    blocks = _parse("a `code` **bold** *em*")

    children = blocks[0]["children"]
    assert {"type": "code", "text": "code"} in children
    assert {"type": "strong", "children": [{"type": "text", "text": "bold"}]} in children
    assert {"type": "em", "children": [{"type": "text", "text": "em"}]} in children


def test_fenced_code_keeps_its_lines_verbatim():
    """A fenced block is one code block, not parsed inline."""
    blocks = _parse("```\n# not a heading\n**not bold**\n```")

    assert blocks == [
        {"type": "code", "text": "# not a heading\n**not bold**"}
    ]


def test_lists_and_blockquote():
    """A bullet list and a quote become their own blocks."""
    blocks = _parse("- one\n- two\n\n> quoted")

    assert blocks[0]["type"] == "list"
    assert blocks[0]["ordered"] is False
    assert len(blocks[0]["items"]) == 2
    assert blocks[1]["type"] == "quote"
    assert blocks[1]["children"][0]["type"] == "paragraph"


def test_only_safe_link_schemes_become_anchors():
    """A javascript: link must stay literal text, not an anchor."""
    safe = _parse("[docs](https://example.com)")
    unsafe = _parse("[click](javascript:alert(1))")

    assert safe[0]["children"][0]["type"] == "link"
    assert safe[0]["children"][0]["href"] == "https://example.com"
    assert all(node["type"] != "link" for node in unsafe[0]["children"])


def test_underscore_inside_a_word_is_not_emphasis():
    """A snake_case identifier must not turn into italic text."""
    blocks = _parse("a_b_c")

    assert blocks[0]["children"] == [{"type": "text", "text": "a_b_c"}]


def test_html_in_a_message_stays_text():
    """A message body is text, so a tag must not become a node."""
    blocks = _parse("<script>alert(1)</script>")

    assert blocks[0]["children"] == [
        {"type": "text", "text": "<script>alert(1)</script>"}
    ]


def test_page_never_writes_markup():
    """The page must build nodes with textContent and never innerHTML."""
    document = im_web_page.render_page()

    assert "innerHTML" not in document
    assert "textContent" in document
    assert "createTextNode" in document
    assert re.search(r"document\.createElement\(\"a\"\)", document)


def test_page_offers_the_upload_row():
    """The page must carry the file input and the upload call."""
    document = im_web_page.render_page()

    assert 'id="attachments"' in document
    assert 'id="media-form"' not in document
    assert 'type="file"' in document
    assert "api/media?name=" in document
    assert "application/octet-stream" in document


def test_page_marks_a_failed_delivery():
    """A failed delivery remains visible as text and a border cue."""
    document = im_web_page.render_page()

    assert 'message.delivery === "failed"' in document
    assert 'appendLabel("delivery", message.delivery' in document
    assert "undelivered" in document


def test_user_source_messages_sit_on_the_right_and_colour_the_bubble():
    """User-source messages align right and the bubble background names the source."""
    document = im_web_page.render_page()

    assert ".message.inbound" not in document
    assert ".message.outbound" not in document
    assert ".message.user-source { align-self: flex-end; }" in document
    assert ".message.source-user-wechat { background:" in document
    assert ".message.source-im-web { background:" in document
    assert ".message.source-agent { background:" in document
    assert ".message.source-scheduler { background:" in document
    assert ".message.source-hook { background:" in document
    assert ".message .label-source { color: inherit;" in document
    assert ".message .label-destination { color: inherit;" in document
    assert ".message .label-kind { color: inherit;" in document
    assert 'appendLabel("source", message.source, "label-source")' in document
    assert 'appendLabel("destination", message.destination, "label-destination")' in document
    assert 'appendLabel("kind", message.kind, "label-kind")' in document


def test_bubble_background_is_prominent_and_covers_the_small_text():
    """The bubble colour is strong and the small labels do not paint over it."""
    document = im_web_page.render_page()

    assert ".message.source-user-wechat { background: #2563eb55; }" in document
    assert ".message.source-im-web { background: #7c3aed55; }" in document
    assert ".message.source-agent { background: #04785755; }" in document
    assert ".message.source-scheduler { background: #b4530955; }" in document
    assert ".message.source-hook { background: #a21caf55; }" in document
    assert ".message.source-system { background: #47556955; }" in document
    assert ".message.source-command { background: #0369a155; }" in document
    assert ".message .label-source { color: inherit; background: transparent; }" in document
    assert ".message .label-destination { color: inherit; background: transparent; }" in document
    assert ".message .label-kind { color: inherit; background: transparent; }" in document
    assert ".message .label-secondary { color: inherit; background: transparent; }" in document


def test_meta_text_sits_inside_the_message_box():
    """The small meta text is a child of the message element, not a sibling."""
    result = json.loads(
        _run_node(
            _DOM_HARNESS
            + "\n"
            + _page_script(show_meta=True)
            + "\n"
            + """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var item = messageRows()[0];
  var meta = item.children.filter(function (child) { return child.className === "meta"; });
  process.stdout.write(JSON.stringify({
    childClasses: item.children.map(function (child) { return child.className; }),
    metaCount: meta.length,
    metaLabels: meta.length ? meta[0].children.map(function (c) { return c.className; }) : []
  }));
})();
"""
        )
    )

    assert result["childClasses"] == ["meta", "body"]
    assert result["metaCount"] == 1
    assert "label label-source" in result["metaLabels"]
    assert "time" in result["metaLabels"]


def test_meta_labels_are_hidden_by_default():
    """The small metadata line is off by default, so only time and Quote remain."""
    result = json.loads(
        _run_node(
            _DOM_HARNESS
            + "\n"
            + _page_script()
            + "\n"
            + """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var item = messageRows()[0];
  var meta = item.children.filter(function (child) { return child.className === "meta"; });
  process.stdout.write(JSON.stringify({
    metaLabels: meta.length ? meta[0].children.map(function (c) { return c.className; }) : [],
    metaText: meta.length ? meta[0].children.map(function (c) { return c.textContent; }) : []
  }));
})();
"""
        )
    )

    assert result["metaLabels"] == ["time", "quote-action"]
    assert all("source:" not in text for text in result["metaText"])
    assert all("destination:" not in text for text in result["metaText"])
    assert all("kind:" not in text for text in result["metaText"])


def test_meta_labels_appear_when_the_option_is_enabled():
    """Enabling the option restores the source, destination and kind labels."""
    result = json.loads(
        _run_node(
            _DOM_HARNESS
            + "\n"
            + _page_script(show_meta=True)
            + "\n"
            + """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var item = messageRows()[0];
  var meta = item.children.filter(function (child) { return child.className === "meta"; });
  process.stdout.write(JSON.stringify({
    metaText: meta.length ? meta[0].children.map(function (c) { return c.textContent; }) : []
  }));
})();
"""
        )
    )

    assert "source: user_wechat" in result["metaText"]
    assert "destination: agent" in result["metaText"]
    assert "kind: text" in result["metaText"]


def test_render_places_user_sources_right_and_keeps_the_reader_scroll():
    """Rendered classes follow the source, and a scrolled-up reader keeps position."""
    result = json.loads(
        _run_node(_DOM_HARNESS + "\n" + _page_script() + "\n" + _DOM_PROBE)
    )

    assert result["first"]["classes"] == [
        "message source-user-wechat user-source",
        "message source-agent",
        "message source-im-web user-source",
    ]
    assert result["first"]["scrollTop"] == 1000
    assert result["first"]["hintHidden"] is True
    assert result["second"]["classes"] == [
        "message source-user-wechat user-source",
        "message source-agent",
        "message source-im-web user-source",
        "message source-agent",
    ]
    assert result["second"]["scrollTop"] == 0
    assert result["second"]["hintHidden"] is False
    assert result["afterClick"]["scrollTop"] == 1000
    assert result["afterClick"]["hintHidden"] is True


_COLLECTION_HARNESS = """
function collectionView(list) {
  var view = { length: list.length };
  for (var index = 0; index < list.length; index += 1) { view[index] = list[index]; }
  return view;
}
(function () {
  var backing = [];
  var box = elements.messages;
  Object.defineProperty(box, "children", {
    get: function () { return collectionView(backing); },
    set: function (value) { backing = value; }
  });
  box.appendChild = function (child) { backing.push(child); return child; };
  box.insertBefore = function (child, reference) {
    if (!reference) { backing.push(child); return child; }
    var index = backing.indexOf(reference);
    if (index < 0) { backing.push(child); return child; }
    backing.splice(index, 0, child);
    return child;
  };
  box.removeChild = function (child) {
    var index = backing.indexOf(child);
    if (index >= 0) { backing.splice(index, 1); }
    return child;
  };
})();
"""

_COLLECTION_PROBE = """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  process.stdout.write(JSON.stringify({
    rows: __imweb.messageRows().length,
    state: elements.state.textContent
  }));
})();
"""


def test_render_works_when_children_is_an_html_collection():
    """A browser exposes children as an HTMLCollection, which has no array methods."""
    result = json.loads(
        _run_node(
            _DOM_HARNESS
            + "\n"
            + _COLLECTION_HARNESS
            + "\n"
            + _page_script()
            + "\n"
            + _COLLECTION_PROBE
        )
    )

    assert result["rows"] == 3
    assert result["state"] == "connected"


def test_enter_sends_and_shift_enter_keeps_a_newline():
    """Plain Enter submits while Shift+Enter retains textarea behaviour."""
    document = im_web_page.render_page()

    assert 'textBox.addEventListener("keydown"' in document
    assert 'event.key !== "Enter" || event.shiftKey || event.isComposing' in document
    assert "event.preventDefault();" in document
    assert "form.requestSubmit();" in document


def test_page_shows_a_short_id_when_the_message_has_one():
    """The page renders the persisted id as a compact label at the meta start."""
    document = im_web_page.render_page()

    assert 'appendLabel("", "#" + message.id, "label-id")' in document
    assert "if (message.id)" in document
    assert ".message .label-id { color: inherit;" in document
    assert "id / 编号" not in document


def test_the_id_label_is_the_first_meta_label():
    """The id chip leads the meta line, ahead of source and the other labels."""
    result = json.loads(
        _run_node(
            _DOM_HARNESS
            + "\n"
            + _page_script(show_meta=True)
            + "\n"
            + """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var meta = messageRows()[0].children.filter(function (child) {
    return child.className === "meta";
  })[0];
  process.stdout.write(JSON.stringify({
    classes: meta.children.map(function (child) { return child.className; }),
    texts: meta.children.map(function (child) { return child.textContent; })
  }));
})();
"""
        )
    )

    assert result["classes"][0] == "label label-id"
    assert result["texts"][0] == "#1"
    assert result["classes"][1] == "label label-source"
    assert result["texts"][1] == "source: user_wechat"


def test_the_marker_label_shows_the_business_tag_verbatim():
    """A message marker is shown as given, and only when the message has one."""
    result = json.loads(
        _run_node(
            _DOM_HARNESS
            + "\n"
            + 'payloads = [{ ok: true, logged_in: true, messages: [\n'
            + '  { id: 1, source: "agent", destination: "user_wechat", kind: "text",\n'
            + '    text: "hi", timestamp_ms: 1, marker: "biz-tag" },\n'
            + '  { id: 2, source: "agent", destination: "user_wechat", kind: "text",\n'
            + '    text: "plain", timestamp_ms: 2 }\n'
            + '] }];\n'
            + _page_script(show_meta=True)
            + "\n"
            + """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var metas = messageRows().map(function (row) {
    return row.children.filter(function (child) { return child.className === "meta"; })[0];
  });
  process.stdout.write(JSON.stringify({
    tagged: metas[0].children.map(function (c) { return c.textContent; }),
    plain: metas[1].children.map(function (c) { return c.textContent; })
  }));
})();
"""
        )
    )

    assert "marker: biz-tag" in result["tagged"]
    assert not any(text.startswith("marker:") for text in result["plain"])


def test_bubble_is_wide_enough_for_the_meta_row_to_stay_on_one_line():
    """The bubble may grow to hold the whole meta row, so the row does not wrap."""
    document = im_web_page.render_page()

    assert ".message {\n    max-width: min(100%, 52rem);" in document
    assert "width: 0;\n    min-width: 100%;" not in document
def test_time_format_defaults_to_local():
    """The page script carries the local time mode unless configured otherwise."""
    document = im_web_page.render_page()

    assert 'var TIME_FORMAT = "local";' in document


def test_time_format_relative_is_injected_when_configured():
    """A channel configured with the relative mode injects it into the page."""
    document = im_web_page.render_page(time_format="relative")

    assert 'var TIME_FORMAT = "relative";' in document


def test_local_mode_renders_the_message_local_time():
    """In local mode a recent message shows its own clock time, not "min ago"."""
    result = json.loads(
        _run_node(
            _DOM_HARNESS
            + "\n"
            + _page_script(time_format="local")
            + "\n"
            + """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var now = Date.now();
  var item = messageRows()[0];
  var meta = item.children.filter(function (child) { return child.className === "meta"; });
  var time = meta.length ? meta[0].children.filter(function (c) { return c.className === "time"; }) : [];
  process.stdout.write(JSON.stringify({
    timeText: time.length ? time[0].textContent : "",
    local: __imweb.formatTime(now)
  }));
})();
"""
        )
    )

    # The message timestamp is 1 ms, so local mode shows the 1970 date, never
    # a relative form; formatTime(now) is today's clock time.
    assert "ago" not in result["timeText"]
    assert "1970" in result["timeText"]
    assert "ago" not in result["local"]


def test_relative_mode_renders_a_relative_form():
    """In relative mode a recent message shows "min ago", not its clock time."""
    result = json.loads(
        _run_node(
            _DOM_HARNESS
            + "\n"
            + _page_script(time_format="relative")
            + "\n"
            + """
(async function () {
  await new Promise(function (resolve) { setTimeout(resolve, 0); });
  var now = Date.now();
  process.stdout.write(JSON.stringify({
    recent: __imweb.formatTime(now),
    minute: __imweb.formatTime(now - 5 * 60000)
  }));
})();
"""
        )
    )

    assert result["recent"] == "just now"
    assert result["minute"] == "5 min ago"