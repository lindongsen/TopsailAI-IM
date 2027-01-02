'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Hold the self-contained im_web page stylesheet.
'''

PAGE_STYLE = '''
  :root {
    color-scheme: light dark;
    --bg: #f4f5f7;
    --surface: #ffffff;
    --surface-2: #eceff3;
    --border: #d9dde4;
    --text: #1a1d23;
    --muted: #6b7280;
    --placeholder: #5b6472;
    --accent: #2563eb;
    --accent-hover: #1d4ed8;
    --accent-text: #ffffff;
    --bubble-radius: 14px;
    --control-radius: 10px;
    --pill-radius: 999px;
    --shadow: 0 1px 2px rgba(16, 24, 40, 0.06), 0 1px 3px rgba(16, 24, 40, 0.1);
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #0f1115;
      --surface: #171a21;
      --surface-2: #1f2430;
      --border: #2a3040;
      --text: #e8eaed;
      --muted: #9aa3b2;
      --placeholder: #9aa3b2;
      --accent: #3b82f6;
      --accent-hover: #60a5fa;
      --accent-text: #ffffff;
      --shadow: 0 1px 2px rgba(0, 0, 0, 0.4);
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    display: flex;
    flex-direction: column;
    height: 100vh;
    background: var(--bg);
    color: var(--text);
  }
  button, input, textarea { font: inherit; color: inherit; }
  input::placeholder, textarea::placeholder { color: var(--placeholder); opacity: 1; }
  button { cursor: pointer; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  header {
    padding: 0.6rem 1rem;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: center;
    gap: 0.75rem;
    flex-wrap: wrap;
  }
  header h1 { font-size: 1.05rem; margin: 0; font-weight: 650; }
  #state { font-size: 0.85rem; color: var(--muted); }
  /* The header details are a plain group on a desktop: `display: contents`
     keeps the session filter and the Ledger button as direct flex items of the
     header, so the desktop row is unchanged. The toggle exists only for the
     phone layout below. */
  #header-details { display: contents; }
  #header-toggle { display: none; }
  .session-filter {
    margin-left: auto;
    font-size: 0.8rem;
    color: var(--muted);
    display: flex;
    align-items: center;
    gap: 0.35rem;
    min-width: 0;
  }
  .session-filter input {
    font-size: 0.8rem;
    padding: 0.3rem 0.55rem;
    width: 9rem;
    max-width: 100%;
    min-width: 0;
    border: 1px solid var(--border);
    border-radius: var(--control-radius);
    background: var(--surface-2);
  }
  .destination-filter {
    font-size: 0.8rem;
    color: var(--muted);
    display: flex;
    align-items: center;
    gap: 0.35rem;
    min-width: 0;
  }
  .destination-filter select {
    font-size: 0.8rem;
    padding: 0.3rem 0.55rem;
    max-width: 100%;
    min-width: 0;
    border: 1px solid var(--border);
    border-radius: var(--control-radius);
    background: var(--surface-2);
    color: var(--text);
  }
  #session-clear {
    border: 0;
    background: transparent;
    padding: 0.1rem 0.35rem;
    font-size: 0.9rem;
    border-radius: var(--pill-radius);
    color: var(--muted);
  }
  #session-clear:hover { background: var(--surface-2); color: var(--text); }
  #session-clear[hidden] { display: none; }
  .messages-wrap { position: relative; flex: 1; min-height: 0; display: flex; }
  #messages {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: 1rem 1.25rem;
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
  }
  .message {
    max-width: min(100%, 52rem);
    width: fit-content;
    box-sizing: border-box;
    padding: 0.55rem 0.85rem;
    border-radius: var(--bubble-radius);
    background: #8883;
    word-break: break-word;
    align-self: flex-start;
    box-shadow: var(--shadow);
  }
  .message.user-source { align-self: flex-end; }
  .message.source-user-wechat { background: #2563eb55; }
  .message.source-im-web { background: #7c3aed55; }
  .message.source-agent { background: #04785755; }
  .message.source-scheduler { background: #b4530955; }
  .message.source-hook { background: #a21caf55; }
  .message.source-system { background: #47556955; }
  .message.source-command { background: #0369a155; }
  .message.undelivered {
    border: 1px dashed #b91c1c;
  }
  .message .meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.3rem;
    margin-bottom: 0.35rem;
    font-size: 0.7rem;
  }
  .message .label {
    padding: 0.08rem 0.35rem;
    border-radius: 999px;
    font-weight: 600;
  }
  .message .label-source { color: inherit; background: transparent; }
  .message .label-destination { color: inherit; background: transparent; }
  .message .label-kind { color: inherit; background: transparent; }
  .message .label-id { color: inherit; background: transparent; }
  .message .label-secondary { color: inherit; background: transparent; }
  .message .time { opacity: 0.65; }
  .message .quote-action {
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
    border-radius: var(--pill-radius);
    padding: 0.15rem 0.6rem;
    font-size: 0.75rem;
    font-weight: 600;
    line-height: 1.4;
    cursor: pointer;
  }
  .message .quote-action:hover { border-color: var(--accent); color: var(--accent); }
  .message .quote-action:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .message .body > :first-child { margin-top: 0; }
  .message .body > :last-child { margin-bottom: 0; }
  .message .body p { margin: 0.4rem 0; }
  .message .body h1, .message .body h2, .message .body h3,
  .message .body h4, .message .body h5, .message .body h6 {
    font-size: 1rem;
    margin: 0.5rem 0 0.3rem;
  }
  .message .body h1 { font-size: 1.2rem; }
  .message .body h2 { font-size: 1.1rem; }
  .message .body code {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 0.9em;
    background: #8882;
    padding: 0.05rem 0.25rem;
    border-radius: 0.25rem;
  }
  .message .body pre {
    margin: 0.4rem 0;
    padding: 0.5rem;
    overflow-x: auto;
    background: #8882;
    border-radius: 0.4rem;
  }
  .message .body pre code { background: none; padding: 0; }
  .message .body blockquote {
    margin: 0.4rem 0;
    padding-left: 0.6rem;
    border-left: 3px solid #8886;
    opacity: 0.85;
  }
  .message .body ul, .message .body ol { margin: 0.4rem 0; padding-left: 1.4rem; }
  .message .body hr { border: none; border-top: 1px solid #8886; margin: 0.6rem 0; }
  .message .body a { color: var(--accent); }
  .message .body table {
    border-collapse: collapse;
    margin: 0.4rem 0;
    display: block;
    max-width: 100%;
    overflow-x: auto;
  }
  .message .body th, .message .body td {
    border: 1px solid #8886;
    padding: 0.2rem 0.45rem;
    text-align: left;
  }
  .message .body th { font-weight: 650; background: #8882; }
  .day-separator {
    align-self: center;
    font-size: 0.75rem;
    color: var(--muted);
    background: var(--surface-2);
    border-radius: var(--pill-radius);
    padding: 0.1rem 0.6rem;
    margin: 0.2rem 0;
  }
  .message .body .media-image { display: block; max-width: 100%; max-height: 24rem; margin: 0.4rem 0; border-radius: 0.25rem; }
  .message .body .media-link { display: inline-block; margin: 0.2rem 0; font-size: 0.85rem; }
  .empty { color: var(--muted); font-size: 0.9rem; text-align: center; margin: 2rem 0; }
  #scroll-hint {
    position: absolute;
    left: 50%;
    bottom: 0.75rem;
    transform: translateX(-50%);
    border: 0;
    border-radius: var(--pill-radius);
    padding: 0.4rem 0.9rem;
    font-size: 0.8rem;
    background: var(--accent);
    color: var(--accent-text);
    box-shadow: var(--shadow);
    z-index: 2;
  }
  #scroll-hint[hidden] { display: none; }  form {
    display: flex;
    gap: 0.5rem;
    padding: 0.75rem 1rem;
    border-top: 1px solid var(--border);
    background: var(--surface);
  }
  #media-form { padding-top: 0; border-top: none; }
  textarea {
    flex: 1;
    resize: vertical;
    min-height: 3.25rem;
    max-height: 12rem;
    font: inherit;
    padding: 0.55rem 0.7rem;
    border: 1px solid var(--border);
    border-radius: var(--control-radius);
    background: var(--surface-2);
  }
  input[type="file"] { flex: 1; font: inherit; }
  button { font: inherit; padding: 0.4rem 1rem; }
  #notice-row {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    padding: 0 1rem 0.5rem;
    min-height: 1.6rem;
  }
  #notice { font-size: 0.85rem; color: var(--muted); flex: 1; min-width: 0; }
  #notice-dismiss {
    border: 0;
    background: transparent;
    color: var(--muted);
    padding: 0.1rem 0.4rem;
    border-radius: var(--pill-radius);
    font-size: 0.9rem;
  }
  #notice-dismiss:hover { background: var(--surface-2); color: var(--text); }
  #notice-dismiss[hidden] { display: none; }

  main { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(0, 1fr) minmax(18rem, 32%); }
  #chat-panel { min-width: 0; min-height: 0; display: flex; flex-direction: column; }
  #ledger-panel {
    border-left: 1px solid var(--border);
    background: var(--surface);
    padding: 0.75rem;
    overflow: auto;
  }
  .ledger-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; margin-bottom: 0.5rem; }
  #ledger-panel h2 { font-size: 0.95rem; margin: 0; font-weight: 650; }
  #ledger-filter {
    width: 100%;
    font-size: 0.8rem;
    padding: 0.3rem 0.55rem;
    margin-bottom: 0.5rem;
    border: 1px solid var(--border);
    border-radius: var(--control-radius);
    background: var(--surface-2);
  }
  #ledger-tree > div[hidden] { display: none; }
  #ledger-refresh {
    font-size: 0.8rem;
    padding: 0.25rem 0.6rem;
    border: 1px solid var(--border);
    border-radius: var(--control-radius);
    background: var(--surface-2);
    cursor: pointer;
  }
  #ledger-refresh:hover { border-color: var(--accent); color: var(--accent); }
  #ledger-tree button {
    display: block;
    width: 100%;
    border: 0;
    background: transparent;
    padding: 0.3rem 0.5rem;
    text-align: left;
    border-radius: 6px;
    cursor: pointer;
  }
  #ledger-tree button:hover { background: var(--surface-2); }
  .ledger-children { margin-left: 1rem; }
  #ledger-modal {
    position: fixed;
    inset: 0;
    background: #0008;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 1rem;
    z-index: 10;
  }
  #ledger-modal[hidden] { display: none; }
  .ledger-modal-box {
    background: var(--surface);
    color: var(--text);
    border-radius: 0.75rem;
    width: min(100%, 48rem);
    max-height: 100%;
    display: flex;
    flex-direction: column;
    box-shadow: 0 0.5rem 2rem #0006;
  }
  .ledger-modal-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    padding: 0.6rem 0.9rem;
    border-bottom: 1px solid var(--border);
  }
  .ledger-modal-head h3 { font-size: 0.95rem; margin: 0; word-break: break-word; }
  #ledger-modal-close {
    border: 0;
    background: transparent;
    font-size: 1.1rem;
    padding: 0.1rem 0.45rem;
    border-radius: var(--pill-radius);
  }
  #ledger-modal-close:hover { background: var(--surface-2); }
  #ledger-document { padding: 0.9rem; overflow: auto; overflow-wrap: anywhere; }
  #ledger-document > :first-child { margin-top: 0; }
  #ledger-document > :last-child { margin-bottom: 0; }
  #ledger-document p { margin: 0.5rem 0; }
  #ledger-document h1, #ledger-document h2, #ledger-document h3,
  #ledger-document h4, #ledger-document h5, #ledger-document h6 {
    font-size: 1rem;
    margin: 0.75rem 0 0.4rem;
  }
  #ledger-document h1 { font-size: 1.3rem; }
  #ledger-document h2 { font-size: 1.15rem; }
  #ledger-document code {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 0.9em;
    background: var(--surface-2);
    padding: 0.05rem 0.25rem;
    border-radius: 0.25rem;
  }
  #ledger-document pre {
    margin: 0.5rem 0;
    padding: 0.5rem;
    overflow-x: auto;
    background: var(--surface-2);
    border-radius: 0.4rem;
  }
  #ledger-document pre code { background: none; padding: 0; }
  #ledger-document blockquote {
    margin: 0.5rem 0;
    padding-left: 0.6rem;
    border-left: 3px solid var(--border);
    opacity: 0.85;
  }
  #ledger-document ul, #ledger-document ol { margin: 0.5rem 0; padding-left: 1.4rem; }
  #ledger-document hr { border: none; border-top: 1px solid var(--border); margin: 0.75rem 0; }
  #ledger-document a { color: var(--accent); }
  #send-form { display: block; }
  #send-form textarea { width: 100%; min-height: 3.25rem; resize: vertical; }
  .composer-actions { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; margin-top: 0.5rem; }
  .file-picker {
    padding: 0.45rem 0.9rem;
    border: 1px solid var(--border);
    border-radius: var(--pill-radius);
    background: var(--surface-2);
    cursor: pointer;
    font-size: 0.85rem;
  }
  .file-picker:hover { border-color: var(--accent); color: var(--accent); }
  .file-picker input { display: none; }
  #send-form button[type="submit"] {
    border: 0;
    border-radius: var(--pill-radius);
    padding: 0.5rem 1.4rem;
    background: var(--accent);
    color: var(--accent-text);
    font-weight: 600;
  }
  #send-form button[type="submit"]:hover { background: var(--accent-hover); }
  #attachments { display: flex; flex-wrap: wrap; gap: 0.3rem; margin-top: 0.4rem; }
  .attachment {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--pill-radius);
    padding: 0.15rem 0.5rem;
    font-size: 0.8rem;
  }
  .attachment button, #quote-clear, .quote-action { border: 0; background: transparent; padding: 0.1rem 0.3rem; }
  #quote-preview {
    border-left: 3px solid var(--accent);
    padding: 0.4rem 0.6rem;
    margin-bottom: 0.5rem;
    background: var(--surface-2);
    border-radius: 0 6px 6px 0;
    font-size: 0.85rem;
  }
  .quoted-summary {
    border-left: 3px solid #8886;
    padding-left: 0.5rem;
    opacity: 0.75;
    margin-bottom: 0.4rem;
  }
  #ledger-toggle, #ledger-close { display: none; }
  #ledger-toggle {
    border: 1px solid var(--border);
    border-radius: var(--control-radius);
    background: var(--surface-2);
    font-size: 0.8rem;
    padding: 0.3rem 0.7rem;
  }
  #ledger-toggle:hover { border-color: var(--accent); color: var(--accent); }
  #ledger-toggle[hidden] { display: none; }
  #ledger-close {
    border: 0;
    background: transparent;
    padding: 0.1rem 0.35rem;
    font-size: 0.9rem;
    border-radius: var(--pill-radius);
    color: var(--muted);
  }
  #ledger-close:hover { background: var(--surface-2); color: var(--text); }
  @media (max-width: 800px) {
    main { grid-template-columns: 1fr; }
    /* A phone has little vertical room, so the header collapses to one line:
       the title, the state and the toggle. The session filter and the Ledger
       button live in #header-details and appear only when the operator taps
       the toggle; the expanded row is the same row the page showed before. */
    #header-toggle {
      display: inline-block;
      margin-left: auto;
      border: 1px solid var(--border);
      border-radius: var(--control-radius);
      background: var(--surface-2);
      font-size: 0.8rem;
      padding: 0.3rem 0.6rem;
      line-height: 1.2;
    }
    #header-toggle:hover { border-color: var(--accent); color: var(--accent); }
    #header-details { display: none; }
    header.open #header-details {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.75rem;
      width: 100%;
    }
    #ledger-toggle { display: inline-block; }
    #ledger-panel { display: none; }
    #ledger-panel.open {
      display: block;
      position: fixed;
      inset: 0;
      z-index: 20;
      border-left: 0;
      overflow: auto;
    }
    #ledger-panel.open #ledger-close { display: inline-block; }
    .message { max-width: min(100%, 88%); }
  }
'''
