'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Store one im_web upload inside an approved outbound-media directory.

The bridge owns the media transaction: it validates the source path against
`TOPSAILAI_WEIXIN_OUTBOUND_MEDIA_DIRS`, checks the kind and the size cap, and
uploads the bytes to WeChat. The channel therefore only has to put the uploaded
bytes somewhere the bridge will accept, and keep them long enough for the page
to show the media it sent.

The channel must not import the listener, so the extension sets and the size
caps are repeated here. The bridge stays the authority: a file this module
accepts and the bridge refuses is reported as the bridge's own refusal, never
as a success.

Every stored file is bounded twice: the per-kind cap refuses an oversized
upload before it is written, and the age prune removes a file older than the
display window, so the directory cannot grow without limit.
'''

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path

# Mirrors the bridge's kind policy (listener/bridge_server.py MEDIA_SUFFIXES).
IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp"})
VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"})
VOICE_SUFFIXES = frozenset(
    {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".amr"}
)
# Mirrors the bridge's caps: image, file and voice share one bound and video has
# its own larger one.
MAX_MEDIA_BYTES = 20 * 1024 * 1024
MAX_VIDEO_BYTES = 64 * 1024 * 1024
# A remote name is attacker-controlled, so it is reduced to one short component.
MAX_NAME_CHARS = 80
# A sent upload is kept for a bounded display window so the page can show the
# media it sent, and a file that outlives that window is pruned by age. The
# count bound keeps the directory small even when every upload is large.
DEFAULT_MAX_AGE_S = 86400.0
MAX_KEPT_UPLOADS = 100
# The index maps one persisted message id to the upload the page may show for
# it. It lives beside the uploads so a restart keeps the mapping.
INDEX_FILENAME = "index.json"
CHUNK_BYTES = 64 * 1024


def kind_for(name: str) -> str:
    """Return the media kind the bridge should be asked to send.

    An unrecognised extension is sent as `file`, which the bridge accepts for
    any safe basename, so an upload is never refused for having an unusual
    suffix.

    Args:
        name (str): The uploaded file name.

    Returns:
        str: One of image, video, voice, or file.
    """
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if suffix in VOICE_SUFFIXES:
        return "voice"
    return "file"


def max_bytes_for(kind: str) -> int:
    """Return the size cap for one media kind.

    Args:
        kind (str): One of image, video, voice, or file.

    Returns:
        int: The largest accepted upload size in bytes.
    """
    return MAX_VIDEO_BYTES if kind == "video" else MAX_MEDIA_BYTES


def safe_name(name: str) -> str:
    """Reduce an uploaded name to one safe path component.

    Directory separators, parent references, control characters and excessive
    length are removed, so a name can neither escape the upload directory nor
    collide with an existing entry.

    Args:
        name (str): The name the page supplied.

    Returns:
        str: A single safe path component, never empty.
    """
    base = os.path.basename(name.replace("\\", "/"))
    cleaned = "".join(
        character
        for character in base
        if character.isprintable() and character not in "/\\"
    )
    cleaned = cleaned.strip().lstrip(".")
    if len(cleaned) > MAX_NAME_CHARS:
        suffix = Path(cleaned).suffix[:16]
        cleaned = cleaned[: MAX_NAME_CHARS - len(suffix)] + suffix
    return cleaned or "upload"


# The content type the media route answers with, so a browser shows an image
# inline instead of downloading it as an opaque file.
CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".flac": "audio/flac",
    ".amr": "audio/amr",
}


def content_type_for(name: str) -> str:
    """Return the content type one stored upload is served with.

    Args:
        name (str): The stored file name.

    Returns:
        str: The content type, or `application/octet-stream` when unknown.
    """
    return CONTENT_TYPES.get(Path(name).suffix.lower(), "application/octet-stream")


class UploadStore:
    """Write, keep, serve and prune the channel's own upload directory."""

    def __init__(
        self,
        directory: str,
        log=None,
        max_age_s: float = DEFAULT_MAX_AGE_S,
        max_kept: int = MAX_KEPT_UPLOADS,
    ):
        """Store the directory, the log sink and the retention bounds.

        Args:
            directory (str): Absolute directory the uploads are written to.
            log: Optional sink exposing `write(text)`.
            max_age_s (float): Age after which a kept upload is deleted.
            max_kept (int): Largest number of uploads kept for display.
        """
        self._directory = Path(directory)
        self._log = log
        self._max_age_s = max_age_s
        self._max_kept = max_kept
        self._index_path = self._directory / INDEX_FILENAME
        self._lock = threading.Lock()
        self._index = self._load_index()
        self._sequence = max(
            (int(entry.get("sequence") or 0) for entry in self._index.values()),
            default=0,
        )

    @property
    def directory(self) -> Path:
        """Return the resolved upload directory.

        Returns:
            Path: The directory the uploads are written to.
        """
        return self._directory

    def _write_log(self, text: str) -> None:
        """Write one line to the log sink when one is configured.

        Args:
            text (str): The line to record.
        """
        if self._log is not None:
            self._log.write("im_web: " + text)

    def _load_index(self) -> dict:
        """Read the persisted message-id index, or start empty.

        A missing or unreadable index is not fatal: the uploads stay on disk
        and the page simply shows no media for them, so a corrupt index never
        stops the channel from serving.

        Returns:
            dict: The index keyed by the string form of the message id.
        """
        try:
            raw = self._index_path.read_text(encoding="utf-8")
        except OSError:
            return {}
        try:
            loaded = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as error:
            self._write_log(f"upload index could not be read: {error}")
            return {}
        if not isinstance(loaded, dict):
            return {}
        return {
            str(key): value
            for key, value in loaded.items()
            if isinstance(value, dict) and isinstance(value.get("file"), str)
        }

    def _save_index(self) -> None:
        """Write the index beside the uploads, atomically and owner-only."""
        try:
            self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = self._index_path.with_suffix(".json.tmp")
            temporary.write_text(
                json.dumps(self._index, ensure_ascii=False), encoding="utf-8"
            )
            temporary.chmod(0o600)
            os.replace(temporary, self._index_path)
        except OSError as error:
            self._write_log(f"upload index could not be written: {error}")

    def save(self, name: str, stream, length: int) -> str:
        """Write one upload to a unique file inside the directory.

        The bytes are streamed in bounded chunks, so one request cannot exhaust
        memory, and the written length is checked against the declared one so a
        short read is reported instead of stored as a truncated file.

        Args:
            name (str): The name the page supplied.
            stream: Object exposing `read(size)`.
            length (int): The declared body length in bytes.

        Returns:
            str: The absolute path of the written file.

        Raises:
            ValueError: When the stream ends before the declared length.
            OSError: When the directory or the file cannot be written.
        """
        self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = int(time.time() * 1000)
        target = self._directory / (
            f"im-web-{stamp}-{secrets.token_hex(4)}-{safe_name(name)}"
        )
        if target.resolve().parent != self._directory.resolve():
            raise ValueError("resolved upload path leaves the upload directory")
        written = 0
        try:
            with open(target, "wb") as handle:
                while written < length:
                    chunk = stream.read(min(CHUNK_BYTES, length - written))
                    if not chunk:
                        break
                    handle.write(chunk)
                    written += len(chunk)
        except OSError:
            self._discard(target)
            raise
        if written != length:
            self._discard(target)
            raise ValueError(
                f"upload ended after {written} of {length} declared bytes"
            )
        target.chmod(0o600)
        self.prune()
        return str(target.resolve())

    def remember(self, message_id, path: str, kind: str, name: str) -> None:
        """Record which upload the page may show for one persisted message.

        The mapping is bounded by the same count and age bounds as the files,
        so a long-running channel cannot accumulate entries without limit.

        Args:
            message_id: The persisted row id the bridge returned, or None.
            path (str): Absolute path of the stored upload.
            kind (str): One of image, video, voice, or file.
            name (str): The name the page supplied.
        """
        if not isinstance(message_id, int) or isinstance(message_id, bool):
            return
        if message_id <= 0:
            return
        entry = {
            "file": Path(path).name,
            "kind": kind,
            "name": safe_name(name),
            "timestamp_ms": int(time.time() * 1000),
        }
        with self._lock:
            self._sequence += 1
            entry["sequence"] = self._sequence
            self._index[str(message_id)] = entry
            self._trim_index()
            self._save_index()

    def lookup(self, message_id) -> dict | None:
        """Return the stored upload one persisted message may show.

        Args:
            message_id: The persisted row id the page asked for.

        Returns:
            dict | None: `path`, `kind`, `name` and `content_type` when the
                upload is still kept, or None when it is unknown or expired.
        """
        try:
            key = str(int(message_id))
        except (TypeError, ValueError):
            return None
        with self._lock:
            entry = self._index.get(key)
        if entry is None:
            return None
        path = self._directory / entry["file"]
        if path.resolve().parent != self._directory.resolve():
            return None
        try:
            if path.stat().st_mtime < time.time() - self._max_age_s:
                return None
        except OSError:
            return None
        return {
            "path": path,
            "kind": entry.get("kind") or "file",
            "name": entry.get("name") or entry["file"],
            "content_type": content_type_for(entry["file"]),
        }

    def _trim_index(self) -> None:
        """Drop index entries whose file is gone and the oldest above the cap.

        Entries are ordered by their insertion sequence, not by the wall clock,
        so two uploads recorded in the same millisecond still have a stable
        oldest-to-newest order and the cap drops the one recorded first.
        """
        kept = {}
        for key, entry in self._index.items():
            if (self._directory / entry["file"]).is_file():
                kept[key] = entry
        if len(kept) > self._max_kept:
            ordered = sorted(
                kept.items(),
                key=lambda item: (
                    item[1].get("sequence") or 0,
                    item[1].get("timestamp_ms") or 0,
                ),
            )
            kept = dict(ordered[len(ordered) - self._max_kept :])
        self._index = kept

    def _discard(self, path: Path) -> None:
        """Delete one file and record the deletion.

        Args:
            path (Path): The file to delete.
        """
        try:
            path.unlink()
        except OSError as error:
            self._write_log(f"could not delete upload {path.name}: {error}")
            return
        self._write_log(f"deleted im_web upload: {path.name}")

    def remove(self, path: str) -> None:
        """Delete one upload and forget the message that named it.

        Args:
            path (str): Absolute path of the upload.
        """
        name = Path(path).name
        with self._lock:
            stale = [
                key for key, entry in self._index.items() if entry["file"] == name
            ]
            for key in stale:
                del self._index[key]
            if stale:
                self._save_index()
        self._discard(Path(path))

    def prune(self) -> None:
        """Delete uploads older than the retention age and above the count cap.

        A file that outlives the display window is removed by age, and the
        oldest files are removed once the count bound is reached, so the
        directory stays bounded even when every upload is large. The index is
        trimmed with the files, so a removed upload is never served again.
        Files are ordered by the index sequence when they are known, so two
        uploads written in the same millisecond still have a stable order and
        the cap drops the one recorded first; a file the index does not know
        yet, such as the one just written, is treated as the newest.
        """
        cutoff = time.time() - self._max_age_s
        try:
            entries = [
                entry
                for entry in self._directory.iterdir()
                if entry.is_file() and entry.name != INDEX_FILENAME
            ]
        except OSError as error:
            self._write_log(f"upload prune could not list the store: {error}")
            return
        fresh = []
        for entry in entries:
            try:
                if entry.stat().st_mtime < cutoff:
                    self._discard(entry)
                else:
                    fresh.append(entry)
            except OSError as error:
                self._write_log(
                    f"upload prune could not inspect {entry.name}: {error}"
                )
        if len(fresh) > self._max_kept:
            sequences = self._file_sequences()
            newest = self._sequence + 1
            fresh.sort(
                key=lambda entry: (
                    sequences.get(entry.name, newest),
                    entry.stat().st_mtime,
                )
            )
            for entry in fresh[: len(fresh) - self._max_kept]:
                self._discard(entry)
        with self._lock:
            self._trim_index()
            self._save_index()

    def _file_sequences(self) -> dict:
        """Map each indexed file name to the sequence it was recorded with.

        Returns:
            dict: File name to insertion sequence; unknown files are absent.
        """
        with self._lock:
            return {
                entry["file"]: int(entry.get("sequence") or 0)
                for entry in self._index.values()
            }
