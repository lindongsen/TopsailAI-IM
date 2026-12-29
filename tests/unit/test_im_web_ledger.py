'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Unit tests for the CLI-backed ledger reader used by the im_web sidebar.

The reader is the only place that turns a configured topsailai-data object into
a folder tree and file content, so the properties worth asserting are the ones
that decide whether the sidebar is safe and bounded:

1. The object id is configuration; an empty id disables the reader.
2. Reads go through the topsailai-data CLI, never the filesystem.
3. Unsafe paths, non-Markdown files, CLI failures, and invalid JSON are refused.
4. File reads are capped and report truncation.
5. A missing folder reported inside the `list-dirs` array becomes an error.

A fake CLI executable is written to a temporary directory, so no production
object is ever touched.
'''

import json
import os
import sys

import pytest

import im_web_ledger


def _write_cli(tmp_path, body):
    """Write a fake topsailai-data executable and return its path.

    Args:
        tmp_path: The pytest temporary directory.
        body (str): Python source for the fake CLI.

    Returns:
        str: Absolute path of the executable.
    """
    script = tmp_path / "fake-topsailai-data"
    script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    os.chmod(script, 0o755)
    return str(script)


def _reader(tmp_path, body, object_id="ledger--object"):
    """Build a LedgerReader backed by a fake CLI.

    Args:
        tmp_path: The pytest temporary directory.
        body (str): Python source for the fake CLI.
        object_id (str): Configured object id.

    Returns:
        im_web_ledger.LedgerReader: The reader under test.
    """
    return im_web_ledger.LedgerReader(object_id, executable=_write_cli(tmp_path, body))


LISTING_CLI = '''
import json
import sys

args = sys.argv[1:]
if args[:2] == ["file", "list-dirs"]:
    folder = args[2]
    if folder == ".":
        print(json.dumps({".": ["ledger.md", "2026"]}))
    elif folder == "2026":
        print(json.dumps({"2026": ["done", "working"]}))
    else:
        print(json.dumps({folder: ["Error: objectfs: folder does not exist"]}))
elif args[:2] == ["file", "list"]:
    folder = args[2]
    if folder == ".":
        print(json.dumps({"folder": ".", "files": ["ledger.md"], "total": 1}))
    else:
        print(json.dumps({"folder": folder, "files": [], "total": 0}))
else:
    sys.exit(2)
'''


def test_empty_object_id_disables_the_reader(tmp_path):
    """An empty object id means the sidebar is disabled."""
    reader = im_web_ledger.LedgerReader("", executable=_write_cli(tmp_path, LISTING_CLI))
    assert reader.enabled is False
    with pytest.raises(im_web_ledger.LedgerError):
        reader.list_folder(".")


def test_list_folder_classifies_files_and_folders(tmp_path):
    """`list-dirs` names both kinds; `file list` marks the regular files."""
    reader = _reader(tmp_path, LISTING_CLI)
    result = reader.list_folder(".")
    assert result["path"] == "."
    assert result["entries"] == [
        {"name": "2026", "folder": True},
        {"name": "ledger.md", "folder": False},
    ]


def test_list_folder_reads_a_nested_folder(tmp_path):
    """A nested folder is listed with its own path, newest name first."""
    reader = _reader(tmp_path, LISTING_CLI)
    result = reader.list_folder("2026")
    assert result["path"] == "2026"
    assert result["entries"] == [
        {"name": "working", "folder": True},
        {"name": "done", "folder": True},
    ]


def test_list_folder_reports_a_missing_folder_error_entry(tmp_path):
    """A missing folder arrives as an `Error:` string inside the entry list."""
    reader = _reader(tmp_path, LISTING_CLI)
    with pytest.raises(im_web_ledger.LedgerError) as caught:
        reader.list_folder("missing")
    assert "does not exist" in str(caught.value)


@pytest.mark.parametrize("path", ["/etc/passwd", "../secret", "a/../../b", "a\x00b"])
def test_unsafe_paths_are_refused(tmp_path, path):
    """Absolute paths, traversal, and NUL bytes never reach the CLI."""
    reader = _reader(tmp_path, LISTING_CLI)
    with pytest.raises(im_web_ledger.LedgerError):
        reader.list_folder(path)


def test_empty_file_path_is_refused(tmp_path):
    """A file read must name a file."""
    reader = _reader(tmp_path, LISTING_CLI)
    with pytest.raises(im_web_ledger.LedgerError):
        reader.read_file("")


def test_non_markdown_file_is_refused(tmp_path):
    """Only Markdown ledger files can be read."""
    reader = _reader(tmp_path, LISTING_CLI)
    with pytest.raises(im_web_ledger.LedgerError):
        reader.read_file("2026/done/781.tar.gz")


def test_read_file_returns_content(tmp_path):
    """A Markdown file is read through the CLI and returned as text."""
    body = '''
import sys

args = sys.argv[1:]
if args[:2] == ["file", "read"]:
    print("# Ledger\\n\\n- item 781")
else:
    sys.exit(2)
'''
    reader = _reader(tmp_path, body)
    result = reader.read_file("2026/done/781.demo.md")
    assert result["path"] == "2026/done/781.demo.md"
    assert result["content"] == "# Ledger\n\n- item 781\n"
    assert result["truncated"] is False


def test_read_file_reports_truncation(tmp_path):
    """A file larger than the cap is cut and flagged."""
    body = '''
import sys

args = sys.argv[1:]
if args[:2] == ["file", "read"]:
    sys.stdout.write("x" * (256 * 1024 + 10))
else:
    sys.exit(2)
'''
    reader = _reader(tmp_path, body)
    result = reader.read_file("ledger.md")
    assert result["truncated"] is True
    assert len(result["content"].encode("utf-8")) <= im_web_ledger.MAX_LEDGER_FILE_BYTES


def test_cli_failure_becomes_a_ledger_error(tmp_path):
    """A non-zero exit is reported as a safe operator-facing error."""
    body = '''
import sys

sys.stderr.write("object not found\\n")
sys.exit(3)
'''
    reader = _reader(tmp_path, body)
    with pytest.raises(im_web_ledger.LedgerError) as caught:
        reader.list_folder(".")
    assert "object not found" in str(caught.value)


def test_invalid_json_becomes_a_ledger_error(tmp_path):
    """Malformed CLI output is refused rather than parsed loosely."""
    body = '''
print("not json")
'''
    reader = _reader(tmp_path, body)
    with pytest.raises(im_web_ledger.LedgerError):
        reader.list_folder(".")


def test_missing_executable_becomes_a_ledger_error(tmp_path):
    """A missing CLI is reported instead of raising OSError."""
    reader = im_web_ledger.LedgerReader("ledger--object", executable=str(tmp_path / "missing"))
    with pytest.raises(im_web_ledger.LedgerError):
        reader.list_folder(".")
