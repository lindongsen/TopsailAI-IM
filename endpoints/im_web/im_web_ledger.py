'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Read one configured ledger object through the topsailai-data CLI.
'''

from __future__ import annotations

import json
import os
import posixpath
import shutil
import subprocess

MAX_LEDGER_FILE_BYTES = 256 * 1024
CLI_TIMEOUT_S = 15


class LedgerError(Exception):
    """A safe operator-facing ledger read failure."""


def _safe_path(path: str, allow_root: bool = True) -> str:
    """Normalize one object-relative path and refuse traversal.

    Args:
        path (str): Candidate path from the HTTP request.
        allow_root (bool): Whether the object root is a valid result.

    Returns:
        str: A normalized POSIX path, or `.` for the root.

    Raises:
        LedgerError: When the path is absolute, traverses, or is empty.
    """
    if not isinstance(path, str) or "\x00" in path or path.startswith("/"):
        raise LedgerError("ledger path must be relative")
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise LedgerError("ledger path must not traverse outside the object")
    normalized = posixpath.join(*parts) if parts else "."
    if normalized == "." and not allow_root:
        raise LedgerError("ledger file path must not be empty")
    return normalized


def _natural_key(name: str) -> tuple:
    """Split a name into digit and text runs so `853.` sorts above `100.`.

    Args:
        name (str): One entry name.

    Returns:
        tuple: Alternating text and integer parts, comparable across names.
    """
    parts = []
    digits = ""
    for character in name:
        if character.isdigit():
            digits += character
            continue
        if digits:
            parts.append((1, int(digits), ""))
            digits = ""
        parts.append((0, 0, character))
    if digits:
        parts.append((1, int(digits), ""))
    return tuple(parts)


class LedgerReader:
    """Bounded, read-only access to one topsailai-data object."""

    def __init__(self, object_id: str, executable: str = "topsailai-data") -> None:
        """Store the configured object and resolve the CLI executable.

        Args:
            object_id (str): Ledger object id; empty disables the browser.
            executable (str): CLI command or absolute executable path.
        """
        self._object_id = object_id.strip() if isinstance(object_id, str) else ""
        self._executable = executable

    @property
    def enabled(self) -> bool:
        """Return whether an object id was configured."""
        return bool(self._object_id)

    def _command(self, arguments: list[str]) -> list[str]:
        """Build a CLI command after confirming the executable exists."""
        executable = self._executable
        if not os.path.isabs(executable):
            executable = shutil.which(executable) or ""
        if not executable:
            raise LedgerError("topsailai-data is not installed")
        return [executable, *arguments, "--object", self._object_id]

    def _run(self, arguments: list[str]) -> str:
        """Run one bounded read command and return standard output."""
        if not self.enabled:
            raise LedgerError("ledger object is not configured")
        try:
            result = subprocess.run(
                self._command(arguments),
                capture_output=True,
                text=True,
                timeout=CLI_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise LedgerError(f"ledger CLI failed: {type(error).__name__}: {error}") from error
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "unknown error"
            raise LedgerError(f"ledger CLI refused the read: {detail}")
        return result.stdout

    def list_folder(self, path: str = ".") -> dict:
        """List the immediate entries of one folder.

        Args:
            path (str): Object-relative folder path.

        Returns:
            dict: Normalized folder path and sorted entries with folder flags.
        """
        folder = _safe_path(path)
        raw = self._run(["file", "list-dirs", folder, "--format", "json"])
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as error:
            raise LedgerError("ledger CLI returned invalid folder data") from error
        entries = payload.get(folder) if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            detail = entries if isinstance(entries, str) else "missing folder listing"
            if isinstance(detail, str) and detail.startswith("Error:"):
                raise LedgerError(detail)
            raise LedgerError("ledger CLI returned invalid folder data")
        # A missing folder is reported as an `Error: ...` string inside the
        # folder's entry list, not as a top-level string.
        for entry in entries:
            if isinstance(entry, str) and entry.startswith("Error:"):
                raise LedgerError(entry)
        names = sorted(
            (str(entry) for entry in entries if isinstance(entry, str)),
            key=_natural_key,
            reverse=True,
        )
        files = set()
        if names:
            # `list-dirs` names both files and folders. Ask `file list` for the
            # immediate regular files once, then classify the remaining entries
            # as folders without reading payload bytes.
            list_raw = self._run(["file", "list", folder, "--limit", "0", "--format", "json"])
            try:
                listed = json.loads(list_raw)
            except json.JSONDecodeError as error:
                raise LedgerError("ledger CLI returned invalid file data") from error
            if not isinstance(listed, dict):
                raise LedgerError("ledger CLI returned invalid file data")
            files = set(listed.get("files") or [])
        # The sidebar lists newest first: folders stay above files so the tree
        # stays navigable, and each group is in descending name order.
        folders = [name for name in names if name not in files]
        regular = [name for name in names if name in files]
        return {
            "path": folder,
            "entries": [{"name": name, "folder": True} for name in folders]
            + [{"name": name, "folder": False} for name in regular],
        }

    def read_file(self, path: str) -> dict:
        """Read one bounded Markdown file through the CLI.

        Args:
            path (str): Object-relative file path.

        Returns:
            dict: Normalized path, content, and truncation flag.
        """
        filename = _safe_path(path, allow_root=False)
        if not filename.lower().endswith(".md"):
            raise LedgerError("only Markdown ledger files can be read")
        raw = self._run(
            ["file", "read", filename, "--seek", "0", "--size", str(MAX_LEDGER_FILE_BYTES + 1)]
        )
        encoded = raw.encode("utf-8")
        truncated = len(encoded) > MAX_LEDGER_FILE_BYTES
        if truncated:
            encoded = encoded[:MAX_LEDGER_FILE_BYTES]
            raw = encoded.decode("utf-8", errors="ignore")
        return {"path": filename, "content": raw, "truncated": truncated}
