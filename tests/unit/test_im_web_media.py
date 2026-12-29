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


def test_remember_and_lookup_return_the_kept_upload(tmp_path):
    """A sent upload is found again by the message id the bridge returned."""
    store = im_web_media.UploadStore(str(tmp_path / "uploads"))
    path = store.save("shot.png", io.BytesIO(b"png"), 3)

    store.remember(7, path, "image", "shot.png")
    media = store.lookup(7)

    assert media is not None
    assert media["path"] == (tmp_path / "uploads" / os.path.basename(path)).resolve()
    assert media["kind"] == "image"
    assert media["name"] == "shot.png"
    assert media["content_type"] == "image/png"


def test_lookup_of_an_unknown_message_is_none(tmp_path):
    """A message the channel never indexed has no media to show."""
    store = im_web_media.UploadStore(str(tmp_path / "uploads"))

    assert store.lookup(999) is None
    assert store.lookup("not-an-id") is None
    assert store.lookup(None) is None


def test_remember_ignores_a_missing_or_invalid_message_id(tmp_path):
    """Only a positive integer row id may name an upload."""
    store = im_web_media.UploadStore(str(tmp_path / "uploads"))
    path = store.save("shot.png", io.BytesIO(b"png"), 3)

    store.remember(None, path, "image", "shot.png")
    store.remember(0, path, "image", "shot.png")
    store.remember("7", path, "image", "shot.png")
    store.remember(True, path, "image", "shot.png")

    assert store.lookup(0) is None
    assert store.lookup(7) is None


def test_remove_forgets_the_message_that_named_the_upload(tmp_path):
    """A removed upload must not be served for its message any more."""
    store = im_web_media.UploadStore(str(tmp_path / "uploads"))
    path = store.save("shot.png", io.BytesIO(b"png"), 3)
    store.remember(7, path, "image", "shot.png")

    store.remove(path)

    assert store.lookup(7) is None


def test_lookup_refuses_an_upload_older_than_the_display_window(tmp_path):
    """An upload past the display window is not served even if still on disk."""
    store = im_web_media.UploadStore(
        str(tmp_path / "uploads"), max_age_s=60.0
    )
    path = store.save("shot.png", io.BytesIO(b"png"), 3)
    store.remember(7, path, "image", "shot.png")
    stale = time.time() - 3600
    os.utime(path, (stale, stale))

    assert store.lookup(7) is None


def test_the_index_survives_a_new_store_instance(tmp_path):
    """A restart keeps the message-to-upload mapping."""
    directory = str(tmp_path / "uploads")
    first = im_web_media.UploadStore(directory)
    path = first.save("shot.png", io.BytesIO(b"png"), 3)
    first.remember(7, path, "image", "shot.png")

    second = im_web_media.UploadStore(directory)

    media = second.lookup(7)
    assert media is not None
    assert media["name"] == "shot.png"


def test_the_index_is_bounded_by_the_count_cap(tmp_path):
    """The oldest mapping is dropped once the count cap is reached."""
    store = im_web_media.UploadStore(str(tmp_path / "uploads"), max_kept=2)
    for message_id in (1, 2, 3):
        path = store.save(f"shot{message_id}.png", io.BytesIO(b"png"), 3)
        store.remember(message_id, path, "image", f"shot{message_id}.png")

    assert store.lookup(1) is None
    assert store.lookup(2) is not None
    assert store.lookup(3) is not None


def test_prune_drops_the_oldest_uploads_above_the_count_cap(tmp_path):
    """The count bound removes the oldest files and their mappings."""
    store = im_web_media.UploadStore(str(tmp_path / "uploads"), max_kept=3)
    paths = []
    for index in range(3):
        path = store.save(f"shot{index}.png", io.BytesIO(b"png"), 3)
        store.remember(index + 1, path, "image", f"shot{index}.png")
        paths.append(path)
    oldest = time.time() - 3600
    os.utime(paths[0], (oldest, oldest))
    store._max_kept = 2

    store.prune()

    assert not os.path.exists(paths[0])
    assert os.path.exists(paths[1])
    assert os.path.exists(paths[2])
    assert store.lookup(1) is None
    assert store.lookup(2) is not None


def test_prune_leaves_the_index_file_alone(tmp_path):
    """The index is not an upload and must not be pruned as one."""
    store = im_web_media.UploadStore(str(tmp_path / "uploads"))
    path = store.save("shot.png", io.BytesIO(b"png"), 3)
    store.remember(7, path, "image", "shot.png")

    store.prune()

    assert (tmp_path / "uploads" / im_web_media.INDEX_FILENAME).is_file()
    assert store.lookup(7) is not None


def test_a_corrupt_index_is_ignored_rather_than_fatal(tmp_path):
    """A corrupt index must not stop the channel from serving."""
    directory = tmp_path / "uploads"
    directory.mkdir()
    (directory / im_web_media.INDEX_FILENAME).write_text("{not json", encoding="utf-8")
    log = RecordingLog()

    store = im_web_media.UploadStore(str(directory), log=log)

    assert store.lookup(7) is None
    assert any("upload index could not be read" in line for line in log.lines)
