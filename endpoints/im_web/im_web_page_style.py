'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Hold the self-contained im_web page stylesheet.
'''

PAGE_STYLE = '''
  :root { color-scheme: light dark; }
  body {
    margin: 0;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    display: flex;
    flex-direction: column;
    height: 100vh;
  }
  header {
    padding: 0.6rem 1rem;
    border-bottom: 1px solid #8884;
    display: flex;
    align-items: baseline;
    gap: 0.75rem;
  }
  header h1 { font-size: 1rem; margin: 0; }
  #state { font-size: 0.8rem; opacity: 0.7; }
  .session-filter { margin-left: auto; font-size: 0.8rem; opacity: 0.8; display: flex; align-items: center; gap: 0.25rem; min-width: 0; }
  .session-filter input { font-size: 0.8rem; padding: 0.15rem 0.35rem; width: 8rem; max-width: 100%; min-width: 0; }
  #session-clear { border: 0; background: transparent; padding: 0.1rem 0.3rem; font-size: 0.9rem; cursor: pointer; }
  #session-clear[hidden] { display: none; }
  #messages {
    flex: 1;
    overflow-y: auto;
    padding: 1rem;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }
  .message {
    max-width: min(100%, 52rem);
    width: fit-content;
    box-sizing: border-box;
    padding: 0.5rem 0.75rem;
    border-radius: 0.6rem;
    background: #8883;
    word-break: break-word;
    align-self: flex-start;
  }
  .message.user-source { align-self: flex-end; }
  .message.source-user-wechat { background: #2563eb55; }
  .message.source-im-web { background: #7c3aed55; }
  .message.source-agent { background: #04785755; }
  .message.source-scheduler { background: #b4530955; }
  .message.source-hook { background: #a21caf55; }
  .message.undelivered {
    border: 1px dashed #b91c1c;
  }
  .message .meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.3rem;
    margin-bottom: 0.3rem;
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
  .message .body a { color: #2563eb; }
  .empty { opacity: 0.6; font-size: 0.9rem; }
  form {
    display: flex;
    gap: 0.5rem;
    padding: 0.75rem 1rem;
    border-top: 1px solid #8884;
  }
  #media-form { padding-top: 0; border-top: none; }
  textarea {
    flex: 1;
    resize: vertical;
    min-height: 2.5rem;
    font: inherit;
    padding: 0.4rem;
  }
  input[type="file"] { flex: 1; font: inherit; }
  button { font: inherit; padding: 0.4rem 1rem; }
  #notice { font-size: 0.8rem; padding: 0 1rem 0.5rem; min-height: 1.2rem; }

  main { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(0, 1fr) minmax(18rem, 32%); }
  #chat-panel { min-width: 0; min-height: 0; display: flex; flex-direction: column; }
  #ledger-panel { border-left: 1px solid #8884; padding: 0.75rem; overflow: auto; }
  .ledger-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; margin-bottom: 0.5rem; }
  #ledger-panel h2 { font-size: 0.95rem; margin: 0; }
  #ledger-refresh {
    font-size: 0.8rem;
    padding: 0.15rem 0.5rem;
    border: 1px solid #8886;
    border-radius: 0.25rem;
    background: transparent;
    cursor: pointer;
  }
  #ledger-tree button { border: 0; background: transparent; padding: 0.15rem; text-align: left; }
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
    background: Canvas;
    color: CanvasText;
    border-radius: 0.5rem;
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
    padding: 0.5rem 0.75rem;
    border-bottom: 1px solid #8884;
  }
  .ledger-modal-head h3 { font-size: 0.95rem; margin: 0; word-break: break-word; }
  #ledger-modal-close { border: 0; background: transparent; font-size: 1.1rem; padding: 0.1rem 0.4rem; }
  #ledger-document { padding: 0.75rem; overflow: auto; overflow-wrap: anywhere; }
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
    background: #8882;
    padding: 0.05rem 0.25rem;
    border-radius: 0.25rem;
  }
  #ledger-document pre {
    margin: 0.5rem 0;
    padding: 0.5rem;
    overflow-x: auto;
    background: #8882;
    border-radius: 0.4rem;
  }
  #ledger-document pre code { background: none; padding: 0; }
  #ledger-document blockquote {
    margin: 0.5rem 0;
    padding-left: 0.6rem;
    border-left: 3px solid #8886;
    opacity: 0.85;
  }
  #ledger-document ul, #ledger-document ol { margin: 0.5rem 0; padding-left: 1.4rem; }
  #ledger-document hr { border: none; border-top: 1px solid #8886; margin: 0.75rem 0; }
  #ledger-document a { color: #2563eb; }
  #send-form { display: block; }
  #send-form textarea { width: 100%; box-sizing: border-box; min-height: 7rem; resize: vertical; }
  .composer-actions { display: flex; justify-content: space-between; margin-top: 0.4rem; }
  .file-picker { padding: 0.4rem 1rem; border: 1px solid #8886; border-radius: 0.25rem; cursor: pointer; }
  .file-picker input { display: none; }
  #attachments { display: flex; flex-wrap: wrap; gap: 0.3rem; }
  .attachment { background: #8882; border-radius: 999px; padding: 0.15rem 0.4rem; }
  .attachment button, #quote-clear, .quote-action { border: 0; background: transparent; padding: 0.1rem 0.3rem; }
  #quote-preview { border-left: 3px solid #7c3aed; padding: 0.35rem 0.5rem; margin-bottom: 0.4rem; background: #8881; }
  .quoted-summary { border-left: 3px solid #8886; padding-left: 0.5rem; opacity: 0.75; margin-bottom: 0.4rem; }
  .message.source-system { background: #47556955; }
  .message.source-command { background: #0369a155; }
  @media (max-width: 800px) { main { grid-template-columns: 1fr; } #ledger-panel { display: none; } }
'''
