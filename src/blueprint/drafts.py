"""Blueprint drafts the assistant proposed, kept for a while so the review card can fetch the document by id.

A blueprint is ~15k characters. Before this, validating, previewing and showing a proposal made the model write it
three times (a minute of silence for the user); now validate/preview answer a ``draft_id`` and the card loads the
document from here. In memory, in the API process (one process per service, see ``single_process.py``): a draft that
is gone (restart, expiry) is simply proposed again.
"""

import secrets
import threading
import time
from typing import Any, Callable, Dict, Optional

TTL_SECONDS = 2 * 3600
MAX_DRAFTS = 500


class DraftStore:
    def __init__(self, ttl: float = TTL_SECONDS, max_drafts: int = MAX_DRAFTS, clock: Callable[[], float] = time.monotonic):
        self._items: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._ttl = ttl
        self._max = max_drafts
        self._clock = clock

    def put(self, blueprint: Dict[str, Any], user_id: Optional[str], workspace_id: Optional[int] = None) -> str:
        """Remember a validated document for its author; answers the id the review card asks for."""
        draft_id = secrets.token_urlsafe(12)
        with self._lock:
            self._sweep()
            self._items[draft_id] = {"blueprint": blueprint, "user_id": user_id, "workspace_id": workspace_id, "created": self._clock()}
        return draft_id

    def get(self, draft_id: str, user_id: Optional[str], trusted: bool = False) -> Optional[Dict[str, Any]]:
        """The draft, for its author only (a service token sees every draft): None when unknown, expired or someone else's."""
        with self._lock:
            self._sweep()
            item = self._items.get(draft_id)
        if item is None or (not trusted and item["user_id"] != user_id):
            return None
        return {"draft_id": draft_id, "blueprint": item["blueprint"], "workspace_id": item["workspace_id"]}

    def _sweep(self) -> None:
        now = self._clock()
        for key in [k for k, v in self._items.items() if now - v["created"] > self._ttl]:
            del self._items[key]
        while len(self._items) >= self._max:  # oldest first
            del self._items[next(iter(self._items))]


drafts = DraftStore()
