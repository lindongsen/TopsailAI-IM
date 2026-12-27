'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Store one im_web upload inside an approved outbound-media directory.

The bridge owns the media transaction: it validates the source path against
`TOPSAILAI_WEIXIN_OUTBOUND_MEDIA_DIRS`, checks the kind and the size cap, and
uploads the bytes to WeChat. The channel therefore only has to put the uploaded
bytes somewhere the bridge will accept, and remove them again once the send is
over.

The channel must not import the listener, so the extension sets and the size
caps are repeated here. The bridge stays the authority: a file this module
accepts and the bridge refuses is reported as the bridge's own refusal, never
as a success.

Every stored file is bounded twice: the per-kind cap refuses an oversized
upload before it is written, and the age prune removes a file a crashed send
left behind, so the directory cannot grow without limit.
'''

from __future__ import annotations

import os
import secrets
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
# A file that outlives its send is a crash leftover, not a queue entry: the
# channel deletes every upload right after the bridge answers.
DEFAULT_MAX_AGE_S = 3600.0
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


class UploadStore:
    """Write, remove and prune the channel's own upload directory."""

    def __init__(self, directory: str, log=None, max_age_s: float = DEFAULT_MAX_AGE_S):
        """Store the directory, the log sink and the retention age.

        Args:
            directory (str): Absolute directory the uploads are written to.
            log: Optional sink exposing `write(text)`.
            max_age_s (float): Age after which a leftover upload is deleted.
        """
        self._directory = Path(directory)
        self._log = log
        self._max_age_s = max_age_s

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
        """Delete one upload once its send is over.

        Args:
            path (str): Absolute path of the upload.
        """
        self._discard(Path(path))

    def prune(self) -> None:
        """Delete uploads older than the retention age.

        A file that outlives its send is a crash leftover. The prune keeps the
        directory bounded across restarts without touching a file a send is
        still using, because a send deletes its own file immediately.
        """
        cutoff = time.time() - self._max_age_s
        try:
            entries = list(self._directory.iterdir())
        except OSError as error:
            self._write_log(f"upload prune could not list the store: {error}")
            return
        for entry in entries:
            if not entry.is_file():
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    self._discard(entry)
            except OSError as error:
                self._write_log(f"upload prune could not inspect {entry.name}: {error}")
