"""Abstract clipboard backend interface."""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from niriflow_protocol import ClipboardData, ClipboardID


class BaseClipboardBackend(ABC):
    """Base interface for platform clipboard backends."""

    @classmethod
    @abstractmethod
    def is_available(cls) -> bool:
        """Return True if the backend's runtime dependencies are available."""

    def select_write_data(self, data: ClipboardData) -> ClipboardData:
        """Return the subset of ClipboardData that `write()` will actually place on the clipboard.

        Used by ClipboardManager to compute echo-suppression hashes before calling `write()`.
        """
        return data

    @abstractmethod
    async def read(self, clipboard_id: ClipboardID) -> ClipboardData | None:
        """Read current content from the specified local clipboard."""

    @abstractmethod
    async def write(self, clipboard_id: ClipboardID, data: ClipboardData) -> bool:
        """Write ClipboardData to the specified local clipboard. Returns True on success."""

    async def watch(
        self,
        clipboard_id: ClipboardID,
        on_change: Callable[[ClipboardID], Awaitable[None]],
    ) -> None:
        """Watch local clipboard changes and invoke `on_change(clipboard_id)`.

        Default implementation is a no-op; backends that do not support event-driven
        watching still synchronize when leaving the screen (`COUT`).
        """
        return None

    async def close(self) -> None:
        """Release any background watcher or helper processes."""
        return None
