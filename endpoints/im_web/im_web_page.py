'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Render the single self-contained page served by im_web.
'''

from __future__ import annotations

import json

from im_web_config import DEFAULT_TIME_FORMAT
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
<header id="header"><h1>__TITLE__</h1><span id="state" role="status" aria-live="polite">connecting…</span><button type="button" id="header-toggle" aria-expanded="false" aria-controls="header-details" aria-label="Show header details">▾</button><div id="header-details"><label class="session-filter">Session <input id="session-filter" type="text" placeholder="all sessions" aria-label="Filter by session"></label><button type="button" id="session-clear" hidden aria-label="Clear session filter">×</button><label class="destination-filter">Destination <select id="destination-filter" aria-label="Filter by destination"><option value="all">all destinations</option><option value="im_web">im_web</option><option value="user_wechat">user_wechat</option><option value="agent">agent</option></select></label><button type="button" id="ledger-toggle" aria-label="Show task ledger">Ledger</button></div></header>
<main>
  <section id="chat-panel" aria-label="Chat">
    <div class="messages-wrap">
      <div id="messages" role="log" aria-live="polite" aria-label="Messages"><p class="empty">No messages yet.</p></div>
      <button type="button" id="scroll-hint" hidden>New messages below</button>
    </div>
    <form id="send-form" aria-label="Send a message">
      <div id="quote-preview" hidden><span id="quote-text"></span><button type="button" id="quote-clear" aria-label="Clear quote">×</button></div>
      <textarea id="text" placeholder="Type a message; Enter sends, Shift+Enter adds a newline" rows="2" aria-label="Message"></textarea>
      <div id="attachments"></div>
      <div class="composer-actions"><label class="file-picker" for="file">Attach<input type="file" id="file" multiple aria-label="Attach files"></label><button type="submit" aria-label="Send message">Send</button></div>
    </form>
    <div id="notice-row"><span id="notice" role="status" aria-live="polite"></span><button type="button" id="notice-dismiss" hidden aria-label="Dismiss notice">×</button></div>
  </section>
  <aside id="ledger-panel" aria-label="Task ledger">
    <div class="ledger-head"><h2>Task ledger</h2><button type="button" id="ledger-refresh">Refresh</button><button type="button" id="ledger-close" aria-label="Close task ledger">×</button></div>
    <input id="ledger-filter" type="search" placeholder="Filter ledger" aria-label="Filter ledger entries">
    <div id="ledger-tree"></div>
  </aside>
</main>
<div id="ledger-modal" hidden role="dialog" aria-modal="true" aria-labelledby="ledger-modal-title">
  <div class="ledger-modal-box">
    <div class="ledger-modal-head"><h3 id="ledger-modal-title"></h3><button type="button" id="ledger-modal-close" aria-label="Close">×</button></div>
    <article id="ledger-document"></article>
  </div>
</div>
</body>
</html>
'''

def render_page(show_meta: bool = False, time_format: str = DEFAULT_TIME_FORMAT) -> str:
    """Return the complete self-contained HTML document.

    Args:
        show_meta (bool): Whether the page shows the small message metadata
            line. Off by default, because the bubble colour already names the
            source.
        time_format (str): How a message timestamp is rendered, one of
            `TIME_FORMATS`. The default `local` shows the message's own local
            time; `relative` shows "1 min ago".
    """
    script = (
        PAGE_SCRIPT.replace("__SHOW_META__", "true" if show_meta else "false")
        .replace("__TIME_FORMAT__", json.dumps(time_format))
    )
    return (
        PAGE_BODY.replace("__TITLE__", PAGE_TITLE)
        .replace("</head>", f"<style>{PAGE_STYLE}</style></head>")
        .replace("</body>", f"<script>{script}</script></body>")
    )
