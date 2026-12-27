'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the im_web channel's upload store.

The store is the only place the channel writes bytes to disk, so the properties
worth pinning are the ones that decide whether an upload can escape its
directory, grow without bound, or be reported as stored when it was truncated:

1. The kind follows the bridge's own extension sets, and an unknown suffix is
   sent as `file` rather than refused.
2. A remote name is reduced to one safe path component.
3. A short read is refused and the partial file is deleted, not kept.
4. A stored file is removed after its send, and a stale file is pruned by age.
5. Every deletion is logged.
'''

import io
import os
import time

import im_web_media


class RecordingLog:
    """A log sink that keeps every line it was given."""

    def __init__(self) -> None:
        """Start with an empty line list."""
        self.lines = []

    def write(self, text: str) -> None:
        """Record one line.

        Args:
            text (str): The line to record.
        """
        self.lines.append(text)


def test_kind_follows_the_bridge_extension_sets():
    """An image, video, voice or unknown suffix maps to the bridge's kind."""
    assert im_web_media.kind_for("shot.PNG") == "image"
    assert im_web_media.kind_for("clip.mp4") == "video"
    assert im_web_media.kind_for("note.m4a") == "voice"
    assert im_web_media.kind_for("report.pdf") == "file"
    assert im_web_media.kind_for("no-extension") == "file"


def test_video_has_its_own_larger_cap():
    """Video is the one kind the bridge allows above the shared cap."""
    assert im_web_media.max_bytes_for("video") == im_web_media.MAX_VIDEO_BYTES
    assert im_web_media.max_bytes_for("image") == im_web_media.MAX_MEDIA_BYTES
    assert im_web_media.max_bytes_for("file") == im_web_media.MAX_MEDIA_BYTES


def test_safe_name_reduces_a_remote_name_to_one_component():
    """A name with separators or parent references must not leave the store."""
    assert im_web_media.safe_name("../../etc/passwd") == "passwd"
    assert im_web_media.safe_name("a/b/c.png") == "c.png"
    assert im_web_media.safe_name("..") == "upload"
    assert im_web_media.safe_name("") == "upload"
    assert "/" not in im_web_media.safe_name("x/y")
    assert len(im_web_media.safe_name("a" * 500 + ".png")) <= im_web_media.MAX_NAME_CHARS


def test_save_writes_the_declared_bytes_inside_the_directory(tmp_path):
    """A stored upload keeps its bytes and stays inside the store."""
    store = im_web_media.UploadStore(str(tmp_path / "uploads"))
    payload = b"hello bytes"

    path = store.save("shot.png", io.BytesIO(payload), len(payload))

    assert os.path.isfile(path)
    assert os.path.dirname(path) == str((tmp_path / "uploads").resolve())
    with open(path, "rb") as handle:
        assert handle.read() == payload
    assert os.stat(path).st_mode & 0o777 == 0o600


def test_short_read_is_refused_and_the_partial_file_is_deleted(tmp_path):
    """A truncated body must not be stored as a successful upload."""
    log = RecordingLog()
    store = im_web_media.UploadStore(str(tmp_path / "uploads"), log=log)

    try:
        store.save("shot.png", io.BytesIO(b"abc"), 10)
    except ValueError as error:
        assert "declared" in str(error)
    else:  # pragma: no cover - the refusal is the point
        raise AssertionError("a short read must be refused")

    assert list((tmp_path / "uploads").iterdir()) == []
    assert any("deleted im_web upload" in line for line in log.lines)


def test_remove_deletes_the_file_and_logs_it(tmp_path):
    """The file lives only for its send, so removal is logged."""
    log = RecordingLog()
    store = im_web_media.UploadStore(str(tmp_path / "uploads"), log=log)
    path = store.save("shot.png", io.BytesIO(b"x"), 1)

    store.remove(path)

    assert not os.path.exists(path)
    assert any("deleted im_web upload" in line for line in log.lines)


def test_prune_deletes_only_files_older_than_the_retention_age(tmp_path):
    """A crash leftover is removed by age; a fresh file is left alone."""
    log = RecordingLog()
    store = im_web_media.UploadStore(
        str(tmp_path / "uploads"), log=log, max_age_s=60.0
    )
    old = store.save("old.png", io.BytesIO(b"x"), 1)
    fresh = store.save("fresh.png", io.BytesIO(b"y"), 1)
    stale = time.time() - 3600
    os.utime(old, (stale, stale))

    store.prune()

    assert not os.path.exists(old)
    assert os.path.exists(fresh)
    assert any("old.png" in line for line in log.lines)


def test_save_creates_the_directory_with_owner_only_mode(tmp_path):
    """The upload directory is private to the channel's account."""
    directory = tmp_path / "nested" / "uploads"
    store = im_web_media.UploadStore(str(directory))

    store.save("shot.png", io.BytesIO(b"x"), 1)

    assert directory.is_dir()
    assert os.stat(directory).st_mode & 0o777 == 0o700
