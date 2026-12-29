---
maintainer: AI
author: DawsonLin
workspace: .
ProjectFolder: .
ProjectRootFolder: .
ProjectCode: TOPSAILAI_WEIXIN
programming_language: python
---

# An empty index path writes a stray `.tmp` into the working directory

## Symptom

A full test run leaves an untracked file named `.tmp` in the repository root.
The file holds a JSON document with a `messages` or `sessions` list, and the
listener log carries a line such as:

```text
could not save message index : [Errno 2] No such file or directory: '.tmp' -> ''
```

## Cause

`MessageIndex._save` and `SessionHistory._save` build the temporary path as
`f"{self._path}.tmp"` and then `os.replace` it onto `self._path`. When the
configured path is empty, the temporary path is the relative name `.tmp`, so
the write lands in the process working directory and the replace onto `""`
fails. `ContextStore` already guards its save with `if not self._enabled or not
self._path: return`; the other two stores have no such guard.

The integration fixtures construct `ListenerConfig(state_dir=str(tmp_path), ...)`
without `message_index_path` or `session_history_path`, so those fields stay
empty and every recorded message or session triggers the stray write.

## Impact

A test run or a misconfigured listener writes a file into whatever directory the
process happens to run in, and the file is not covered by `.gitignore` (which
ignores the `.tmp/` directory, not a plain `.tmp` file), so it shows up as an
untracked artifact. The index itself is never persisted, so the failure is
silent apart from the log line.

## Possible resolution

Guard both saves the way `ContextStore` does — return without writing when the
path is empty — and give the integration fixtures explicit index and history
paths under their temporary directory.

## Related

- `listener/message_index.py` `_save`
- `listener/session_history.py` `_save`
- `listener/context_store.py` `_save`
- `tests/integration/test_listener_flow.py`, `tests/integration/test_slash_command_flow.py`
