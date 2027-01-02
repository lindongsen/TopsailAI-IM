'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Shared node DOM harness for the im_web page tests.

The page is one self-contained document, so its real script runs under node
against a small DOM harness. The page test files import this module instead of
repeating the harness, so one element list serves them all.
'''

import json
import shutil
import subprocess

import pytest

import im_web_page


def page_script(show_meta: bool = False) -> str:
    """Return the whole page script, including the renderer and event wiring.

    Args:
        show_meta (bool): Whether the page is rendered with the metadata line.
    """
    document = im_web_page.render_page(show_meta=show_meta)
    start = document.index("<script>") + len("<script>")
    end = document.index("</script>")
    return document[start:end]


def run_node(script: str) -> str:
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


HARNESS = """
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
    attributes: {},
    setAttribute: function (name, value) { this.attributes[name] = String(value); },
    getAttribute: function (name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name)
        ? this.attributes[name] : null;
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
  "messages", "state", "notice", "notice-dismiss", "send-form", "text", "file", "attachments",
  "quote-preview", "quote-text", "quote-clear", "ledger-tree", "ledger-document",
  "ledger-refresh", "ledger-filter", "ledger-modal", "ledger-modal-title",
  "ledger-modal-close", "scroll-hint", "session-filter", "session-clear",
  "destination-filter",
  "ledger-panel", "ledger-toggle", "ledger-close", "header", "header-toggle"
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


def probe(body: str, show_meta: bool = False) -> dict:
    """Run one probe body after the page script and return its JSON result.

    The page script is one IIFE that exposes its internals on ``__imweb``; the
    probe body reaches them through that object.

    Args:
        body (str): The probe body to run after the page script.
        show_meta (bool): Whether the page is rendered with the metadata line.
    """
    script = (
        HARNESS
        + "\n"
        + page_script(show_meta=show_meta)
        + "\n(async function () {\n"
        + "  await new Promise(function (resolve) { setTimeout(resolve, 0); });\n"
        + "  var showNotice = __imweb.showNotice;\n"
        + "  var clearNotice = __imweb.clearNotice;\n"
        + "  var expireNotice = __imweb.expireNotice;\n"
        + "  var setState = __imweb.setState;\n"
        + "  var refresh = __imweb.refresh;\n"
        + "  var render = __imweb.render;\n"
        + "  var messageRows = __imweb.messageRows;\n"
        + body
        + "\n})();\n"
    )
    return json.loads(run_node(script))


def parse_blocks(text: str) -> list:
    """Parse one message body with the page's own Markdown parser.

    Args:
        text (str): The message body.

    Returns:
        list: The node tree the parser produced.
    """
    document = im_web_page.render_page()
    start = document.index("// <markdown-parser>") + len("// <markdown-parser>")
    end = document.index("// </markdown-parser>")
    parser = document[start:end]
    script = (
        parser
        + "\nprocess.stdout.write(JSON.stringify(parseMarkdown("
        + json.dumps(text)
        + ", 0)));"
    )
    return json.loads(run_node(script))
