'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Hold the self-contained im_web browser application script.
'''

from im_web_page_parser import PAGE_PARSER

PAGE_SCRIPT = (
    r'''
(function () {
  "use strict";
  // The page is one self-contained document with no build step, so its script
  // is an IIFE. The test harness unwraps the IIFE and exposes the handful of
  // functions it drives directly; the page itself keeps them private.
  var __imweb = {};

  // Whether the small message metadata line is shown. The server injects this
  // from TOPSAILAI_IM_IM_WEB_SHOW_META, and it is off by default: the
  // bubble colour already names the source.
  var SHOW_META = __SHOW_META__;
  // How a message timestamp is rendered. The server injects this from
  // TOPSAILAI_IM_IM_WEB_TIME_FORMAT: "local" (the default) shows the
  // message's own local time, "relative" shows "1 min ago".
  var TIME_FORMAT = __TIME_FORMAT__;
  var messagesBox = document.getElementById("messages");
  var stateBox = document.getElementById("state");
  var noticeBox = document.getElementById("notice");
  var noticeDismiss = document.getElementById("notice-dismiss");
  var sending = false;
  var noticeExpiresAt = 0;
  var noticeTimer = 0;
  // A notice is a transient status line: it clears itself after a few seconds
  // and the operator can dismiss it at once, so a stale "sent" never sits on
  // screen forever.
  function showNotice(text, ttlMs) {
    noticeBox.textContent = text || "";
    if (noticeDismiss) { noticeDismiss.hidden = !text; }
    if (noticeTimer) { clearTimeout(noticeTimer); noticeTimer = 0; }
    noticeExpiresAt = text ? Date.now() + (ttlMs || 8000) : 0;
    if (text && ttlMs !== 0) {
      noticeTimer = setTimeout(clearNotice, ttlMs || 8000);
    }
  }
  function clearNotice() {
    noticeBox.textContent = "";
    if (noticeDismiss) { noticeDismiss.hidden = true; }
    if (noticeTimer) { clearTimeout(noticeTimer); noticeTimer = 0; }
    noticeExpiresAt = 0;
  }
  function expireNotice() {
    if (noticeExpiresAt && Date.now() >= noticeExpiresAt) { clearNotice(); }
  }
  var form = document.getElementById("send-form");
  var textBox = document.getElementById("text");
  var fileBox = document.getElementById("file");
  var attachmentsBox = document.getElementById("attachments");
  var quotePreview = document.getElementById("quote-preview");
  var quoteText = document.getElementById("quote-text");
  var quoteClear = document.getElementById("quote-clear");
  var ledgerTree = document.getElementById("ledger-tree");
  var ledgerRefresh = document.getElementById("ledger-refresh");
  var ledgerFilter = document.getElementById("ledger-filter");
  var ledgerPanel = document.getElementById("ledger-panel");
  var ledgerToggle = document.getElementById("ledger-toggle");
  var ledgerClose = document.getElementById("ledger-close");
  var ledgerModal = document.getElementById("ledger-modal");
  var ledgerModalTitle = document.getElementById("ledger-modal-title");
  var ledgerModalClose = document.getElementById("ledger-modal-close");
  var ledgerDocument = document.getElementById("ledger-document");
  var expandedPaths = {};
  var selectedFiles = [];
  var selectedQuote = null;
  var messages = [];
  var lastKey = "";
  var hintBox = document.getElementById("scroll-hint");
  var sessionFilter = document.getElementById("session-filter");
  var sessionClear = document.getElementById("session-clear");
  var destinationFilter = document.getElementById("destination-filter");
  var headerBox = document.getElementById("header");
  var headerToggle = document.getElementById("header-toggle");
  // The session filter is a plain text box: an empty value shows every
  // session, and a non-empty value narrows the list to that one session.
  function sessionQuery() {
    var value = sessionFilter && sessionFilter.value ? sessionFilter.value.trim() : "";
    return value ? "session_id=" + encodeURIComponent(value) : "";
  }
  function sessionActive() {
    return !!sessionQuery();
  }
  // The destination selector is a closed list: `all` is the default and sends
  // no parameter, so the default page is exactly the unfiltered page. Any other
  // value narrows the list to the records written for that destination, which
  // is how the operator reaches the user_wechat notices the page otherwise
  // never shows.
  function destinationQuery() {
    var value = destinationFilter && destinationFilter.value ? destinationFilter.value.trim() : "";
    return value && value !== "all" ? "destination=" + encodeURIComponent(value) : "";
  }
  function destinationActive() {
    return !!destinationQuery();
  }
  function queryString(parts) {
    var kept = parts.filter(function (part) { return !!part; });
    return kept.length ? "?" + kept.join("&") : "";
  }
  // A message whose source belongs to the user sits on the right, and the
  // bubble background colour names the source instead of the small label text.
  // The grouping reads the family (`source_kind`) the bridge sends, so a new
  // concrete source in an existing family needs no page change; the fallback
  // table keeps an older bridge that sends no family working.
  var USER_KINDS = { user: true };
  var SOURCE_KIND_FALLBACK = {
    user_wechat: "user",
    im_web: "user",
    agent: "agent",
    agent_tool: "agent",
    agent_hook: "agent",
    scheduler: "scheduler",
    hook: "hook",
    system: "system",
    command: "system"
  };
  var SOURCE_CLASSES = {
    user_wechat: "source-user-wechat",
    im_web: "source-im-web",
    agent: "source-agent",
    agent_tool: "source-agent",
    agent_hook: "source-agent",
    scheduler: "source-scheduler",
    hook: "source-hook",
    system: "source-system",
    command: "source-command"
  };
  function sourceKindOf(message) {
    if (message.source_kind) { return message.source_kind; }
    return SOURCE_KIND_FALLBACK[message.source] || message.source || "";
  }
'''
    + PAGE_PARSER
    + r'''
  function renderInline(nodes, parent) {
    nodes.forEach(function (node) {
      if (node.type === "text") {
        parent.appendChild(document.createTextNode(node.text));
        return;
      }
      if (node.type === "br") {
        parent.appendChild(document.createElement("br"));
        return;
      }
      if (node.type === "code") {
        var code = document.createElement("code");
        code.textContent = node.text;
        parent.appendChild(code);
        return;
      }
      if (node.type === "strong" || node.type === "em") {
        var wrapper = document.createElement(node.type);
        renderInline(node.children, wrapper);
        parent.appendChild(wrapper);
        return;
      }
      if (node.type === "link") {
        var anchor = document.createElement("a");
        anchor.href = node.href;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        renderInline(node.children, anchor);
        parent.appendChild(anchor);
      }
    });
  }

  function renderBlocks(blocks, parent) {
    blocks.forEach(function (block) {
      if (block.type === "paragraph") {
        var paragraph = document.createElement("p");
        renderInline(block.children, paragraph);
        parent.appendChild(paragraph);
        return;
      }
      if (block.type === "heading") {
        var heading = document.createElement("h" + block.level);
        renderInline(block.children, heading);
        parent.appendChild(heading);
        return;
      }
      if (block.type === "code") {
        var pre = document.createElement("pre");
        var code = document.createElement("code");
        code.textContent = block.text;
        pre.appendChild(code);
        parent.appendChild(pre);
        return;
      }
      if (block.type === "quote") {
        var quote = document.createElement("blockquote");
        renderBlocks(block.children, quote);
        parent.appendChild(quote);
        return;
      }
      if (block.type === "list") {
        var list = document.createElement(block.ordered ? "ol" : "ul");
        block.items.forEach(function (item) {
          var entry = document.createElement("li");
          renderInline(item.children, entry);
          (item.sublists || []).forEach(function (sublist) {
            renderBlocks([sublist], entry);
          });
          list.appendChild(entry);
        });
        parent.appendChild(list);
        return;
      }
      if (block.type === "table") {
        var table = document.createElement("table");
        var head = document.createElement("thead");
        var headRow = document.createElement("tr");
        block.header.forEach(function (cell, column) {
          var th = document.createElement("th");
          renderInline(cell, th);
          if (block.alignments && block.alignments[column]) {
            th.style.textAlign = block.alignments[column];
          }
          headRow.appendChild(th);
        });
        head.appendChild(headRow);
        table.appendChild(head);
        var body = document.createElement("tbody");
        block.rows.forEach(function (row) {
          var tr = document.createElement("tr");
          row.forEach(function (cell, column) {
            var td = document.createElement("td");
            renderInline(cell, td);
            if (block.alignments && block.alignments[column]) {
              td.style.textAlign = block.alignments[column];
            }
            tr.appendChild(td);
          });
          body.appendChild(tr);
        });
        table.appendChild(body);
        parent.appendChild(table);
        return;
      }
      if (block.type === "hr") {
        parent.appendChild(document.createElement("hr"));
      }
    });
  }

  function renderMarkdown(text) {
    var fragment = document.createDocumentFragment();
    renderBlocks(parseMarkdown(text, 0), fragment);
    return fragment;
  }

  function renderMedia(message) {
    var fragment = document.createDocumentFragment();
    if (!message.media || !message.id) { return fragment; }
    var source = "api/media/" + encodeURIComponent(message.id);
    var name = message.media.name || "media";
    if (message.media.kind === "image") {
      var image = document.createElement("img");
      image.className = "media-image";
      image.src = source;
      image.alt = name;
      fragment.appendChild(image);
    }
    var link = document.createElement("a");
    link.className = "media-link";
    link.href = source;
    link.download = name;
    link.textContent = name;
    fragment.appendChild(link);
    return fragment;
  }

  // A timestamp is rendered in one of two modes, chosen by the server from
  // TOPSAILAI_IM_IM_WEB_TIME_FORMAT. "local" (the default) shows the
  // message's own local time, which is what the page showed before the relative
  // form was introduced. "relative" shows a relative form for the recent past so
  // a chat reads naturally, and falls back to the local form for older messages.
  // A date separator is inserted when the calendar day changes either way.
  function formatTime(ms) {
    if (!ms) { return ""; }
    var date = new Date(ms);
    if (isNaN(date.getTime())) { return ""; }
    if (TIME_FORMAT === "relative") {
      var now = Date.now();
      var delta = now - ms;
      if (delta >= 0 && delta < 60000) { return "just now"; }
      if (delta >= 0 && delta < 3600000) {
        return Math.floor(delta / 60000) + " min ago";
      }
      if (delta >= 0 && delta < 86400000) {
        return Math.floor(delta / 3600000) + " h ago";
      }
    }
    var sameYear = date.getFullYear() === new Date().getFullYear();
    var month = String(date.getMonth() + 1).padStart(2, "0");
    var day = String(date.getDate()).padStart(2, "0");
    var hours = String(date.getHours()).padStart(2, "0");
    var minutes = String(date.getMinutes()).padStart(2, "0");
    var clock = hours + ":" + minutes;
    return sameYear
      ? month + "-" + day + " " + clock
      : date.getFullYear() + "-" + month + "-" + day + " " + clock;
  }

  function dayKey(ms) {
    var date = new Date(ms);
    if (isNaN(date.getTime())) { return ""; }
    return date.getFullYear() + "-" + (date.getMonth() + 1) + "-" + date.getDate();
  }

  function formatDay(ms) {
    var date = new Date(ms);
    if (isNaN(date.getTime())) { return ""; }
    var month = String(date.getMonth() + 1).padStart(2, "0");
    var day = String(date.getDate()).padStart(2, "0");
    return date.getFullYear() + "-" + month + "-" + day;
  }

  // The fallback key names one message by its content when no persisted id is
  // available. A read that carries ids and a read that does not describe the
  // same message, so the two keys must be compared against each other: without
  // this, the same message renders twice, once with its id and once without.
  function messageFallbackKey(message) {
    return [message.timestamp_ms, message.source, message.text].join("|");
  }

  function mergeMessages(incoming, prepend) {
    var knownIds = {};
    var knownFallbacks = {};
    var knownIdlessFallbacks = {};
    messages.forEach(function (message) {
      if (message.id) {
        knownIds[message.id] = true;
        knownFallbacks[messageFallbackKey(message)] = true;
      } else {
        knownIdlessFallbacks[messageFallbackKey(message)] = true;
      }
    });
    var fresh = (incoming || []).filter(function (message) {
      var fallback = messageFallbackKey(message);
      if (message.id) {
        if (knownIds[message.id] || knownIdlessFallbacks[fallback]) { return false; }
        knownIds[message.id] = true;
        knownFallbacks[fallback] = true;
        return true;
      }
      if (knownIdlessFallbacks[fallback] || knownFallbacks[fallback]) { return false; }
      knownIdlessFallbacks[fallback] = true;
      return true;
    });
    messages = prepend ? fresh.concat(messages) : messages.concat(fresh);
    messages.sort(function (left, right) {
      if (left.id && right.id) { return left.id - right.id; }
      return (left.timestamp_ms || 0) - (right.timestamp_ms || 0);
    });
  }

  function quoteParts(text) {
    var match = new RegExp("^\\[Quoted message\\]\\n([\\s\\S]*?)\\n\\[End quote\\]\\n\\n([\\s\\S]*)$").exec(text || "");
    return match ? { quoted: match[1], reply: match[2] } : null;
  }

  function summary(text) {
    var compact = String(text || "").replace(/\s+/g, " ").trim();
    return compact.length > 180 ? compact.slice(0, 177) + "…" : compact;
  }

  function isAtBottom() {
    return messagesBox.scrollHeight - messagesBox.scrollTop - messagesBox.clientHeight < 32;
  }

  function scrollToBottom() {
    messagesBox.scrollTop = messagesBox.scrollHeight;
    hintBox.hidden = true;
  }

  function chooseQuote(message) {
    selectedQuote = message;
    quoteText.textContent = summary(message.text);
    quotePreview.hidden = false;
    if (textBox.focus) { textBox.focus(); }
  }

  // One rendered row is reused across polls by its key, so a poll that adds a
  // message keeps the existing nodes in place: the reader's text selection and
  // focus survive instead of being wiped by a full rebuild.
  var renderedRows = {};

  function messageKey(message) {
    return message.id ? "id:" + message.id : "fb:" + messageFallbackKey(message);
  }

  function buildMessageRow(message) {
    var item = document.createElement("div");
    item.className = "message";
    if (message.delivery === "failed") { item.className += " undelivered"; }
    if (SOURCE_CLASSES[message.source]) { item.className += " " + SOURCE_CLASSES[message.source]; }
    if (USER_KINDS[sourceKindOf(message)]) { item.className += " user-source"; }
    var meta = document.createElement("span");
    meta.className = "meta";
    function appendLabel(name, value, className) {
      var label = document.createElement("span");
      label.className = "label " + className;
      label.textContent = (name ? name + ": " : "") + (value || "unknown");
      meta.appendChild(label);
    }
    if (SHOW_META) {
      if (message.id) { appendLabel("", "#" + message.id, "label-id"); }
      appendLabel("source", message.source, "label-source");
      appendLabel("destination", message.destination, "label-destination");
      appendLabel("kind", message.kind, "label-kind");
      if (message.direction) { appendLabel("direction", message.direction, "label-secondary"); }
      // An inbound record was never delivered anywhere, so its delivery label
      // says nothing; only an outbound record or a failed one carries meaning.
      if (message.delivery && (message.direction !== "in" || message.delivery === "failed")) {
        appendLabel("delivery", message.delivery, "label-secondary");
      }
      // The marker is the business side's own tag, so the page shows it as
      // given and never interprets it.
      if (message.marker) { appendLabel("marker", message.marker, "label-secondary"); }
    }
    var time = document.createElement("span");
    time.className = "time";
    time.textContent = formatTime(message.timestamp_ms);
    meta.appendChild(time);
    var quoteButton = document.createElement("button");
    quoteButton.type = "button";
    quoteButton.className = "quote-action";
    quoteButton.textContent = "Quote";
    quoteButton.addEventListener("click", function () { chooseQuote(message); });
    meta.appendChild(quoteButton);
    var body = document.createElement("div");
    body.className = "body";
    var parts = quoteParts(message.text);
    if (parts) {
      var quoted = document.createElement("div");
      quoted.className = "quoted-summary";
      quoted.textContent = summary(parts.quoted);
      body.appendChild(quoted);
      body.appendChild(renderMarkdown(parts.reply));
    } else {
      body.appendChild(renderMarkdown(message.text || ""));
    }
    body.appendChild(renderMedia(message));
    item.appendChild(meta);
    item.appendChild(body);
    return item;
  }

  function buildDayRow(ms) {
    var row = document.createElement("div");
    row.className = "day-separator";
    row.textContent = formatDay(ms);
    return row;
  }

  function render(current) {
    var key = JSON.stringify(current);
    if (key === lastKey) { return; }
    var first = lastKey === "";
    lastKey = key;
    var follow = first || isAtBottom();
    var previousTop = messagesBox.scrollTop;
    if (!current.length) {
      renderedRows = {};
      messagesBox.textContent = "";
      var empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = sessionActive()
        ? "No message matches this session."
        : (destinationActive()
          ? "No message matches this destination."
          : "No messages yet.");
      messagesBox.appendChild(empty);
      return;
    }
    var wanted = [];
    var seenDays = {};
    current.forEach(function (message) {
      var day = dayKey(message.timestamp_ms);
      if (day && !seenDays[day]) {
        seenDays[day] = true;
        wanted.push({ key: "day:" + day, build: function () { return buildDayRow(message.timestamp_ms); } });
      }
      wanted.push({ key: messageKey(message), build: function () { return buildMessageRow(message); } });
    });
    var nextRows = {};
    var ordered = [];
    wanted.forEach(function (entry) {
      var row = renderedRows[entry.key] || entry.build();
      nextRows[entry.key] = row;
      ordered.push(row);
    });
    // A real browser exposes children as an HTMLCollection, which has no array
    // methods, so copy it before reconciling the rows.
    var existing = Array.prototype.slice.call(messagesBox.children || []);
    var sameOrder = existing.length === ordered.length &&
      ordered.every(function (row, index) { return existing[index] === row; });
    if (!sameOrder) {
      // Reconcile the children in place instead of clearing the box: a poll
      // that appends or prepends a row must not destroy the nodes the reader
      // has selected text in.
      existing.slice().forEach(function (row) {
        if (ordered.indexOf(row) === -1) { messagesBox.removeChild(row); }
      });
      ordered.forEach(function (row, index) {
        var current = messagesBox.children[index];
        if (current === row) { return; }
        if (current) { messagesBox.insertBefore(row, current); }
        else { messagesBox.appendChild(row); }
      });
    }
    renderedRows = nextRows;
    if (follow) { scrollToBottom(); return; }
    messagesBox.scrollTop = previousTop;
    hintBox.hidden = false;
  }

  function cursor(name) {
    if (!messages.length) { return ""; }
    var message = name === "before_id" ? messages[0] : messages[messages.length - 1];
    return message.id ? name + "=" + encodeURIComponent(message.id) : "";
  }

  // The state line names what the page can see and, in its title, what the
  // operator can do about it, so "bridge not logged in" is not a dead end.
  function setState(text, explanation) {
    stateBox.textContent = text;
    stateBox.title = explanation || "";
  }

  function refresh(initial) {
    var suffix = queryString([initial ? "" : cursor("after_id"), sessionQuery(), destinationQuery()]);
    fetch("api/messages" + suffix, { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          setState(payload.error || "bridge unavailable",
            "The im_web channel could not read the bridge; check that the listener is running.");
          return;
        }
        if (payload.durable) {
          setState("listener down — showing stored history",
            "The bridge socket is unreachable, so this is the stored history. Start the listener service to send and receive again.");
        } else if (payload.logged_in === false) {
          setState("bridge not logged in",
            "The WeChat bridge has no active login, so WeChat delivery is disabled. Run scripts/login.sh on the host and scan the QR code, then reload this page.");
        } else {
          setState("connected", "The bridge is reachable and logged in.");
        }
        mergeMessages(payload.messages || [], false);
        render(messages);
      })
      .catch(function (error) {
        setState("im_web channel unreachable: " + error,
          "The page cannot reach the im_web channel; check that the service is running.");
      });
  }

  var loadingOlder = false;

  function loadOlder() {
    if (loadingOlder) { return; }
    var suffix = queryString([cursor("before_id"), sessionQuery(), destinationQuery()]);
    if (!suffix) { return; }
    loadingOlder = true;
    var previousHeight = messagesBox.scrollHeight;
    fetch("api/messages" + suffix, { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) { return; }
        mergeMessages(payload.messages || [], true);
        render(messages);
        messagesBox.scrollTop = messagesBox.scrollHeight - previousHeight;
      })
      .catch(function () {})
      .then(function () { loadingOlder = false; });
  }

  function renderAttachments() {
    attachmentsBox.textContent = "";
    selectedFiles.forEach(function (file, index) {
      var chip = document.createElement("span");
      chip.className = "attachment";
      chip.textContent = file.name + " ";
      var remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "×";
      remove.addEventListener("click", function () {
        selectedFiles.splice(index, 1);
        renderAttachments();
      });
      chip.appendChild(remove);
      attachmentsBox.appendChild(chip);
    });
  }

  function sendFile(file) {
    return fetch("api/media?name=" + encodeURIComponent(file.name), {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-Requested-With": "topsailai-im-web" },
      body: file
    }).then(function (response) { return response.json(); }).then(function (payload) {
      if (!payload.ok) { throw new Error(payload.error || "send failed"); }
    });
  }

  function sendText(text) {
    if (!text.trim()) { return Promise.resolve(); }
    return fetch("api/send", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "topsailai-im-web" },
      body: JSON.stringify({ text: text })
    }).then(function (response) { return response.json(); }).then(function (payload) {
      if (!payload.ok) {
        // The listener can refuse a message after the bridge accepted it, so
        // the refusal reason is shown instead of a blanket success.
        var reason = payload.detail || payload.error || "send failed";
        if (payload.reason) { reason = reason + " (" + payload.reason + ")"; }
        throw new Error(reason);
      }
    });
  }

  textBox.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) { return; }
    event.preventDefault();
    form.requestSubmit();
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    // One send at a time: a second Enter while the first is in flight would
    // post the same text twice.
    if (sending) { return; }
    var text = textBox.value;
    if (selectedQuote && text.trim()) {
      text = "[Quoted message]\n" + selectedQuote.text + "\n[End quote]\n\n" + text;
    }
    if (!text.trim() && !selectedFiles.length) {
      showNotice("Type a message or attach a file first.");
      return;
    }
    sending = true;
    showNotice("sending…", 0);
    var files = selectedFiles.slice();
    var failures = [];
    var chain = Promise.resolve();
    // Every selected file is attempted even when one fails, so a single bad
    // file does not stop the rest of the batch.
    files.forEach(function (file) {
      chain = chain.then(function () {
        return sendFile(file).catch(function (error) {
          failures.push(file.name + ": " + (error && error.message ? error.message : "send failed"));
        });
      });
    });
    chain.then(function () { return sendText(text); }).then(function () {
      textBox.value = "";
      selectedFiles = [];
      selectedQuote = null;
      quotePreview.hidden = true;
      fileBox.value = "";
      renderAttachments();
      if (failures.length) {
        showNotice("not sent: " + failures.join("; "));
      } else {
        showNotice("sent");
      }
      refresh(false);
    }).catch(function (error) {
      var message = error && error.message ? error.message : "send failed";
      showNotice(/send failed/.test(message) ? message : "not sent: " + message);
    }).then(function () { sending = false; });
  });

  fileBox.addEventListener("change", function () {
    selectedFiles = selectedFiles.concat(Array.prototype.slice.call(fileBox.files || []));
    fileBox.value = "";
    renderAttachments();
  });
  quoteClear.addEventListener("click", function () { selectedQuote = null; quotePreview.hidden = true; });
  hintBox.addEventListener("click", scrollToBottom);
  messagesBox.addEventListener("scroll", function () {
    if (messagesBox.scrollTop <= 0) { loadOlder(); }
    if (isAtBottom()) { hintBox.hidden = true; }
  });

  function closeLedgerModal() {
    ledgerModal.hidden = true;
    ledgerModalTitle.textContent = "";
    ledgerDocument.textContent = "";
  }

  function showLedgerDocument(name, content) {
    ledgerModalTitle.textContent = name;
    ledgerDocument.textContent = "";
    ledgerDocument.appendChild(renderMarkdown(content));
    ledgerModal.hidden = false;
    if (ledgerModalClose && ledgerModalClose.focus) { ledgerModalClose.focus(); }
  }

  function showLedgerError(name, message) {
    ledgerModalTitle.textContent = name;
    ledgerDocument.textContent = message;
    ledgerModal.hidden = false;
    if (ledgerModalClose && ledgerModalClose.focus) { ledgerModalClose.focus(); }
  }

  // The filter narrows what is already loaded: a row stays visible when its
  // own label matches or when one of its loaded children matches, so a folder
  // that holds a match is never hidden behind a collapsed parent.
  function ledgerFilterQuery() {
    return ledgerFilter ? String(ledgerFilter.value || "").trim().toLowerCase() : "";
  }

  function filterLedgerRows(container, query) {
    var any = false;
    Array.prototype.slice.call(container.children || []).forEach(function (row) {
      var button = row.children[0];
      var children = row.children[1];
      var label = button ? String(button.textContent || "").toLowerCase() : "";
      var childMatch = children ? filterLedgerRows(children, query) : false;
      var match = !query || label.indexOf(query) >= 0 || childMatch;
      row.hidden = !match;
      if (match) { any = true; }
    });
    return any;
  }

  function applyLedgerFilter() {
    filterLedgerRows(ledgerTree, ledgerFilterQuery());
  }

  function loadLedgerFolder(path, parent) {
    fetch("api/ledger/tree?path=" + encodeURIComponent(path), { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) { parent.textContent = payload.error || "Ledger unavailable"; return; }
        parent.textContent = "";
        (payload.entries || []).forEach(function (entry) {
          var row = document.createElement("div");
          var button = document.createElement("button");
          button.type = "button";
          button.textContent = (entry.folder ? "> " : "") + entry.name;
          var childPath = path === "." ? entry.name : path + "/" + entry.name;
          var children = null;
          button.addEventListener("click", function () {
            if (entry.folder) {
              if (children) {
                children.textContent = "";
                row.removeChild(children);
                children = null;
                delete expandedPaths[childPath];
                return;
              }
              children = document.createElement("div");
              children.className = "ledger-children";
              row.appendChild(children);
              expandedPaths[childPath] = true;
              loadLedgerFolder(childPath, children);
            } else {
              fetch("api/ledger/file?path=" + encodeURIComponent(childPath), { cache: "no-store" })
                .then(function (response) { return response.json(); })
                .then(function (documentPayload) {
                  if (!documentPayload.ok) {
                    showLedgerError(entry.name, documentPayload.error || "Ledger unavailable");
                    return;
                  }
                  showLedgerDocument(entry.name, documentPayload.content);
                });
            }
          });
          row.appendChild(button);
          parent.appendChild(row);
          if (entry.folder && expandedPaths[childPath]) {
            children = document.createElement("div");
            children.className = "ledger-children";
            row.appendChild(children);
            loadLedgerFolder(childPath, children);
          }
        });
        applyLedgerFilter();
      });
  }

  try {
    var savedHeight = localStorage.getItem("topsailai-im-web-composer-height");
    if (savedHeight && textBox.style) { textBox.style.height = savedHeight; }
    textBox.addEventListener("mouseup", function () {
      if (textBox.style && textBox.style.height) { localStorage.setItem("topsailai-im-web-composer-height", textBox.style.height); }
    });
  } catch (ignored) {}
  // Changing the session filter starts a fresh list: the cursor belongs to the
  // previous selection, so it is dropped and the first read has no after_id.
  function applySessionFilter() {
    if (sessionClear) { sessionClear.hidden = !sessionActive(); }
    messages = [];
    lastKey = "";
    messagesBox.textContent = "";
    refresh(true);
  }
  // Changing the destination scope does the same: the cursor belongs to the
  // previous scope, so the list is dropped and the first read has no after_id.
  function applyDestinationFilter() {
    messages = [];
    lastKey = "";
    messagesBox.textContent = "";
    refresh(true);
  }
  if (destinationFilter) {
    destinationFilter.addEventListener("change", applyDestinationFilter);
  }
  if (sessionFilter) {
    sessionFilter.addEventListener("change", applySessionFilter);
    sessionFilter.addEventListener("input", function () {
      if (sessionClear) { sessionClear.hidden = !sessionActive(); }
    });
    sessionFilter.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || event.isComposing) { return; }
      event.preventDefault();
      applySessionFilter();
    });
  }
  if (sessionClear) {
    sessionClear.addEventListener("click", function () {
      sessionFilter.value = "";
      applySessionFilter();
      if (sessionFilter.focus) { sessionFilter.focus(); }
    });
  }
  if (ledgerFilter) {
    ledgerFilter.addEventListener("input", applyLedgerFilter);
  }
  // On a phone the header collapses to one line and the session filter and
  // the Ledger button live in #header-details, which the toggle opens. The
  // desktop layout ignores the class, so the toggle is a phone-only control.
  function setHeaderOpen(open) {
    if (!headerBox) { return; }
    headerBox.className = open ? "open" : "";
    if (!headerToggle) { return; }
    headerToggle.setAttribute("aria-expanded", open ? "true" : "false");
    headerToggle.setAttribute("aria-label", open ? "Hide header details" : "Show header details");
    headerToggle.textContent = open ? "▴" : "▾";
  }
  if (headerToggle) {
    headerToggle.addEventListener("click", function () {
      setHeaderOpen(!(headerBox && headerBox.className === "open"));
    });
  }
  function setLedgerOpen(open) {
    if (!ledgerPanel) { return; }
    ledgerPanel.className = open ? "open" : "";
    if (ledgerToggle) { ledgerToggle.hidden = open; }
  }
  if (ledgerToggle) {
    ledgerToggle.addEventListener("click", function () { setLedgerOpen(true); });
  }
  if (ledgerClose) {
    ledgerClose.addEventListener("click", function () { setLedgerOpen(false); });
  }
  if (ledgerRefresh) {
    ledgerRefresh.addEventListener("click", function () {
      loadLedgerFolder(".", ledgerTree);
    });
  }
  if (ledgerModalClose) {
    ledgerModalClose.addEventListener("click", closeLedgerModal);
  }
  if (ledgerModal) {
    ledgerModal.addEventListener("click", function (event) {
      if (event.target === ledgerModal) { closeLedgerModal(); }
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") { return; }
    if (ledgerModal && !ledgerModal.hidden) { closeLedgerModal(); return; }
    if (ledgerPanel && ledgerPanel.className === "open") { setLedgerOpen(false); }
  });
  if (noticeDismiss) {
    noticeDismiss.addEventListener("click", clearNotice);
  }
  // Expose the internals the unit-test harness drives; the page keeps them
  // private and the harness reads them from this object.
  globalThis.__imweb = __imweb;
  __imweb.showNotice = showNotice;
  __imweb.clearNotice = clearNotice;
  __imweb.expireNotice = expireNotice;
  __imweb.setState = setState;
  __imweb.setHeaderOpen = setHeaderOpen;
  __imweb.refresh = refresh;
  __imweb.render = render;
  __imweb.formatTime = formatTime;
  __imweb.messageRows = function () {
    return Array.prototype.filter.call(messagesBox.children, function (row) {
      return (" " + row.className + " ").indexOf(" message ") >= 0;
    });
  };
  refresh(true);
  loadLedgerFolder(".", ledgerTree);
  setInterval(function () { expireNotice(); refresh(false); }, 2000);
})();
'''
)
