---
maintainer: AI
author: DawsonLin
workspace: .
ProjectFolder: .
ProjectRootFolder: .
ProjectCode: TOPSAILAI_WEIXIN
programming_language: python
---

# Project Lessons

- For outbound iLink media, encode `CDNMedia.aes_key` as Base64 of the lowercase hexadecimal AES-key text and require phone-side visibility evidence: the API can return a message identifier for a media item the WeChat client never displays; see `docs/Contract.md` S-05.
- The interactive `agent-cluster-cli watch -t` command cannot run unattended: any keypress ends it, including a command the agent sends to the tmux REPL. For resident state-change notifications, use an out-of-process watcher (the `ClusterStateWatcher` in this project) that polls `agent-cluster-cli list --json` and delivers through the bridge; see `listener/cluster_state_watcher.py`.
- The bridge dispatch table is pinned by `tests/unit/test_skill_document.py`, which asserts exactly eleven actions and requires `skills/topsailai-weixin/SKILL.md` to name every one of them, so adding a bridge action is never a one-file change: it also edits the skill document. A new client that needs no new capability should reuse the existing actions instead; see `docs/Contract.md` S-09.
- A reply cache that only compares against the entries still cached cannot stop a duplicate: once a flush delivers a text and removes the entry, a retry of the same text looks new. Dedupe needs a claim taken before the send (so a concurrent caller or a flush in progress cannot send the same text twice) plus a bounded, time-windowed record of texts a flush already delivered; see `listener/reply_cache.py` and `docs/Contract.md` S-02.
- The im_web channel's unit cannot use systemd `EnvironmentFile`: both env files use `${VAR:-default}`, which systemd does not expand, so the unit sources the gateway `weixin.env` first and `config/im-web.env` second through bash `set -a`. The im_web package must also run as the listener unit's `User=`, because the bridge socket is mode `0600`; see `deploy/topsailai-weixin-im-web.service` and `docs/Deployment.md`.
- The im_web page observes both bounded record directions through the existing `recent` action with opt-in `include_outbound` and `include_meta` parameters; this is not message delivery or a mirror relationship. Outbound records remain in a second bounded buffer on `ListenerState`, carry delivery outcomes, and merge by a local arrival counter because the two directions use different clocks; see `listener/state.py` and `docs/Contract.md` S-09.
- An im_web upload must land inside one of the listener's approved outbound-media roots (`TOPSAILAI_WEIXIN_OUTBOUND_MEDIA_DIRS`, default the agent workspace and `<state>/media`), or the bridge's `send_media` refuses the path; the channel therefore defaults its upload directory to `<state>/media/im-web-uploads` and follows `TOPSAILAI_WEIXIN_MEDIA_DIR` when the operator moved that root. The channel may not import the listener, so it repeats the bridge's extension sets and size caps locally and treats the bridge as the authority: a file the channel accepts and the bridge refuses is reported as the bridge's refusal. The stored upload is deleted once the bridge answers, whether the send succeeded or failed, and a crash leftover is pruned by age; see `endpoints/im_web/im_web_media.py` and `docs/Contract.md` S-09.
- A cached reply is a transport retry buffer, so it also expires: `ReplyCache` stamps each entry and drops entries older than `TOPSAILAI_WEIXIN_FAILED_REPLY_TTL_S` (default 86400 s) on enqueue, read, and snapshot, logging the count and never the text. A non-positive TTL falls back to the default, so a bad configuration can never keep entries forever; see `listener/reply_cache.py` and `docs/Contract.md` S-02.
- A FIFO test reader that returns as soon as it sees the first `EOF\n` closes its descriptor, so the next writer in a burst gets `no_reader` and the test fails only on unlucky timing; `_read_fifo` in `tests/integration/test_listener_flow.py` now waits for the expected number of markers, and the same race existed before the change that exposed it.
