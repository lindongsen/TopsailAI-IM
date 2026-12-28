---
maintainer: AI
author: DawsonLin
workspace: .
ProjectFolder: .
ProjectRootFolder: .
ProjectCode: TOPSAILAI_WEIXIN
programming_language: python
---

# MessageIndex with an empty path writes a `.tmp` file into the working directory

## Symptom

Running `tests/integration/test_listener_flow.py` leaves a file named `.tmp`
in the repository root. Its content is a JSON message index, for example:

```json
{"messages": [{"msg_id": "1001", "text": "/confirm wjcjtp", "kind": "text", "recorded_at_ms": 1798492242046}]}
```

The file is untracked and not covered by `.gitignore`, which ignores `.tmp/`
as a directory only, so it shows up as a stray change in `git status`.

## Cause

`ListenerConfig.message_index_path` defaults to `""`. The integration tests
build `ListenerConfig(...)` without that field, so `MessageIndex("")` is
constructed. `MessageIndex._save` computes `temporary = f"{self._path}.tmp"`,
which for an empty path is the relative name `.tmp`, and `os.replace` then
moves it onto the empty path, which fails and leaves the temporary file behind.

## Impact

Every run of the listener integration tests pollutes the working directory with
a file that holds conversation text. It is owner-only (`0600`) and small, but it
is an unexpected artifact in the repository root and it can be mistaken for a
real change by a later `git add -A`.

## Why it was not fixed in this change

The defect is pre-existing and unrelated to the im_web-only delivery work. The
stray file was deleted before staging, and the fix belongs to the listener
configuration default rather than to this unit.

## Possible resolution

Give `MessageIndex` an explicit disabled state when the path is empty, or make
`ListenerConfig.message_index_path` default to a path under the state
directory, so an empty path never reaches the filesystem.

## Related

- `listener/message_index.py` `_save`.
- `listener/config.py` `message_index_path`.
