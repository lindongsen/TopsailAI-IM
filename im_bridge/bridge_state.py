'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: The minimal state interface the bridge socket core reads and writes.

The bridge socket core owns request validation, action dispatch, and reply
shapes. It needs only three state operations: record an error, read the recent
message view, and read the status snapshot. A listener supplies an object that
implements this protocol; the core never imports a listener or channel module.
'''

from typing import Any, Protocol


class BridgeState(Protocol):
    """State operations the bridge socket core depends on."""

    def set_error(self, reason: str) -> None:
        """Record a non-fatal error without changing login state."""

    def recent(
        self,
        limit: int,
        include_outbound: bool = False,
        include_meta: bool = False,
    ) -> list[dict[str, Any]]:
        """Return the newest messages, oldest first."""

    def snapshot(self) -> dict[str, Any]:
        """Return the status fields the bridge reports."""
