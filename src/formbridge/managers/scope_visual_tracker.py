"""Toolkit-neutral ObjectState subscription, dirty tracking, and coalesced flash routing."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from typing import Any

from objectstate import ObjectStateRegistry

logger = logging.getLogger(__name__)


class ManagerVisualSurface(ABC):
    """Polymorphic visual-update surface implemented by Qt and Textual managers."""

    @abstractmethod
    def schedule_flush(self, callback: Callable[[], None]) -> None:
        """Schedule ``callback`` once on the UI event loop (e.g. QTimer.singleShot / call_later)."""

    @abstractmethod
    def on_scope_visual_update(self, scope_id: str, changed_paths: set[str]) -> None:
        """Refresh one row's visual badges/previews for ``scope_id``."""

    @abstractmethod
    def on_flash_batch(self, scope_ids: Sequence[str]) -> None:
        """Start one shared flash cohort across ``scope_ids``."""


class ManagerScopeVisualTracker:
    """Owns ObjectState registry listeners, dirty-field reads, and coalesced flash batches."""

    def __init__(self, surface: ManagerVisualSurface) -> None:
        self._surface = surface
        self._subscribed_scopes: set[str] = set()
        self._dirty_subscriptions: dict[str, tuple[Any, Callable[[set[str]], None]]] = {}
        self._pending_flash_scopes: set[str] = set()
        self._pending_changed_scope_paths: dict[str, set[str]] = {}
        self._flush_scheduled = False
        ObjectStateRegistry.add_register_callback(self._on_registry_registered)
        ObjectStateRegistry.add_resolved_changed_callback(self._on_registry_resolved_changed)

    @property
    def has_subscribed_scopes(self) -> bool:
        return bool(self._subscribed_scopes)

    def subscribed_scope_ids(self) -> frozenset[str]:
        return frozenset(self._subscribed_scopes)

    def subscribe_scope(self, scope_id: str) -> None:
        """Subscribe to dirty/resolved updates for ``scope_id`` and drain pending flashes."""
        if not scope_id:
            return
        self._subscribed_scopes.add(scope_id)
        state = ObjectStateRegistry.get_by_scope(scope_id)
        if state is not None and scope_id not in self._dirty_subscriptions:
            def on_state_changed(changed_paths: set[str]) -> None:
                self._surface.on_scope_visual_update(scope_id, changed_paths)

            state.on_state_changed(on_state_changed)
            self._dirty_subscriptions[scope_id] = (state, on_state_changed)

        if scope_id in self._pending_flash_scopes:
            self._pending_flash_scopes.remove(scope_id)
            self._surface.on_flash_batch((scope_id,))

    def dirty_fields(self, scope_id: str) -> set[Any]:
        state = ObjectStateRegistry.get_by_scope(scope_id) if scope_id else None
        return set(state.dirty_fields) if state is not None else set()

    def signature_diff_fields(self, scope_id: str) -> set[Any]:
        state = ObjectStateRegistry.get_by_scope(scope_id) if scope_id else None
        return set(state.signature_diff_fields) if state is not None else set()

    def cleanup(self) -> None:
        for state, callback in list(self._dirty_subscriptions.values()):
            try:
                state.off_state_changed(callback)
            except Exception as error:
                logger.debug("Ignoring state unsubscribe failure during cleanup: %s", error)
        self._dirty_subscriptions.clear()
        self._subscribed_scopes.clear()

    def reset_context(self) -> None:
        self.cleanup()
        self._pending_flash_scopes.clear()
        self._pending_changed_scope_paths.clear()
        self._flush_scheduled = False

    def dispose(self) -> None:
        ObjectStateRegistry.remove_register_callback(self._on_registry_registered)
        ObjectStateRegistry.remove_resolved_changed_callback(self._on_registry_resolved_changed)
        self.reset_context()

    def _on_registry_registered(self, scope_id: str, _state: Any) -> None:
        if not scope_id:
            return
        if scope_id in self._subscribed_scopes:
            self._surface.on_flash_batch((scope_id,))
            return
        self._pending_flash_scopes.add(scope_id)

    def _on_registry_resolved_changed(self, scope_id: str, changed_paths: set[str]) -> None:
        if not scope_id:
            return
        if scope_id in self._subscribed_scopes:
            self._pending_changed_scope_paths.setdefault(scope_id, set()).update(changed_paths)
            if not self._flush_scheduled:
                self._flush_scheduled = True
                self._surface.schedule_flush(self.flush_scope_changes)
            return
        self._pending_flash_scopes.add(scope_id)

    def flush_scope_changes(self) -> None:
        pending = dict(self._pending_changed_scope_paths)
        self._pending_changed_scope_paths.clear()
        self._flush_scheduled = False
        if not pending:
            return
        visible_scopes = [scope_id for scope_id in pending if scope_id in self._subscribed_scopes]
        if not visible_scopes:
            return
        self._surface.on_flash_batch(visible_scopes)
        for scope_id in visible_scopes:
            self._surface.on_scope_visual_update(scope_id, pending[scope_id])
