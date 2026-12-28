'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Map one WeChat user to one agent session and one workspace folder.

Multi-user mode gives every WeChat user their own agent session instead of one
shared agent. This module owns the two facts that mapping needs: the bounded
user-to-session registry, and the per-user workspace folder derived from the
configured workspace root.

The registry is bounded because WeChat traffic is unbounded: one entry per
distinct user would grow until the process is killed. The workspace folder is
validated as a single path component, so a user id can never escape the
configured workspace root.
'''

import hashlib
import re
from collections import OrderedDict
from threading import Lock

# The public CLI accepts a session id matching this shape and rejects a dot,
# because session filenames are parsed by splitting on dots. A WeChat user id
# contains `@` and often a dot, so it is never used verbatim as a session id.
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
SESSION_ID_MAX = 128
# A folder name is one path component. These characters would let a user id
# address a parent directory or a nested path, so they are refused.
UNSAFE_FOLDER_CHARS = ("/", "\\", "\0")


def sanitize_session_id(user_id: str) -> str:
    """Derive a CLI-valid session id from one WeChat user id.

    The mapping is deterministic, so a restart resolves the same user to the
    same session id and the session it launched is found again. Characters the
    CLI refuses are replaced, and a short digest suffix keeps two different
    user ids from collapsing onto one session id after replacement.

    Args:
        user_id (str): The WeChat user id.

    Returns:
        str: A session id matching `[A-Za-z0-9_-]{1,128}`.
    """
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:8]
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", user_id).strip("_")
    prefix = "u-"
    room = SESSION_ID_MAX - len(prefix) - len(digest) - 1
    if len(cleaned) > room:
        cleaned = cleaned[:room]
    if not cleaned:
        return f"{prefix}{digest}"
    return f"{prefix}{cleaned}-{digest}"


def is_safe_folder_name(name: str) -> bool:
    """Return whether a name is one safe path component.

    Args:
        name (str): The candidate folder name.

    Returns:
        bool: True when the name is non-empty, is not a relative or parent
            reference, and contains no path separator.
    """
    if not name or name in (".", ".."):
        return False
    if any(char in name for char in UNSAFE_FOLDER_CHARS):
        return False
    return True


def workspace_folder_name(user_id: str) -> str:
    """Return the folder name for one user's workspace.

    The human asked for the folder to be named by the user id. A user id that
    is already one safe path component is used verbatim; one that is not is
    reduced to a safe component with a digest suffix, so a hostile id can never
    address a directory outside the configured workspace root.

    Args:
        user_id (str): The WeChat user id.

    Returns:
        str: One safe path component.
    """
    if is_safe_folder_name(user_id):
        return user_id
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:8]
    cleaned = re.sub(r"[^A-Za-z0-9_.@-]", "_", user_id).strip("._")
    if not cleaned:
        return f"user-{digest}"
    return f"{cleaned}-{digest}"


def user_workspace(workspace_root: str, user_id: str) -> str:
    """Return the workspace folder for one user under the configured root.

    Args:
        workspace_root (str): The configured workspace folder.
        user_id (str): The WeChat user id.

    Returns:
        str: Absolute path of the user's workspace folder.
    """
    return f"{workspace_root.rstrip('/')}/{workspace_folder_name(user_id)}"


class UserSessionRegistry:
    """Bounded map of WeChat user id to agent session id."""

    def __init__(self, max_entries: int = 200) -> None:
        """Store the bound and create the empty map.

        Args:
            max_entries (int): Maximum retained users; the least recently used
                entry is dropped beyond it.
        """
        self._max_entries = max(1, int(max_entries))
        self._sessions: OrderedDict = OrderedDict()
        self._lock = Lock()

    def session_for(self, user_id: str) -> str:
        """Return the session id recorded for one user, or an empty string.

        A successful lookup counts as use, so an active user is not evicted
        while a silent one is.

        Args:
            user_id (str): The WeChat user id.

        Returns:
            str: The session id, or an empty string when none is recorded.
        """
        if not user_id:
            return ""
        with self._lock:
            session_id = self._sessions.get(user_id, "")
            if session_id:
                self._sessions.move_to_end(user_id)
            return session_id

    def register(self, user_id: str, session_id: str) -> None:
        """Record the session id for one user, evicting the oldest beyond the bound.

        Args:
            user_id (str): The WeChat user id.
            session_id (str): The session id that serves this user.
        """
        if not user_id or not session_id:
            return
        with self._lock:
            self._sessions[user_id] = session_id
            self._sessions.move_to_end(user_id)
            while len(self._sessions) > self._max_entries:
                self._sessions.popitem(last=False)

    def forget(self, user_id: str) -> None:
        """Drop one user's session record.

        Args:
            user_id (str): The WeChat user id.
        """
        with self._lock:
            self._sessions.pop(user_id, None)

    def snapshot(self) -> dict:
        """Return a copy of the map, oldest first.

        Returns:
            dict: User id to session id.
        """
        with self._lock:
            return dict(self._sessions)

    def count(self) -> int:
        """Return how many users are recorded.

        Returns:
            int: The number of entries.
        """
        with self._lock:
            return len(self._sessions)
