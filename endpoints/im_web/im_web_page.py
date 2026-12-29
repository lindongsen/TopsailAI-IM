'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Render the single self-contained page served by im_web.
'''

from __future__ import annotations

from im_web_page_script import PAGE_SCRIPT
from im_web_page_style import PAGE_STYLE

PAGE_TITLE = "TopsailAI IM"

PAGE_BODY = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
</head>
<body>
<header><h1>__TITLE__</h1><span id="state">connecting…</span><label class="session-filter">Session <input id="session-filter" type="text" placeholder="all sessions"></label></header>
<main>
  <section id="chat-panel">
    <div id="messages"><p class="empty">No messages yet.</p></div>
    <button type="button" id="scroll-hint" hidden>New messages below</button>
    <form id="send-form">
      <div id="quote-preview" hidden><span id="quote-text"></span><button type="button" id="quote-clear">×</button></div>
      <textarea id="text" placeholder="Type a message; Enter sends, Shift+Enter adds a newline" rows="5"></textarea>
      <div id="attachments"></div>
      <div class="composer-actions"><label class="file-picker">Attach<input type="file" id="file" multiple></label><button type="submit">Send</button></div>
    </form>
    <div id="notice"></div>
  </section>
  <aside id="ledger-panel">
    <h2>Task ledger</h2>
    <div id="ledger-tree"></div>
    <article id="ledger-document"><p class="empty">Select a ledger file.</p></article>
  </aside>
</main>
</body>
</html>
'''


def render_page() -> str:
    """Return the complete self-contained HTML document."""
    return (
        PAGE_BODY.replace("__TITLE__", PAGE_TITLE)
        .replace("</head>", f"<style>{PAGE_STYLE}</style></head>")
        .replace("</body>", f"<script>{PAGE_SCRIPT}</script></body>")
    )
