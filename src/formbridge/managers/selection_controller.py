"""Toolkit-neutral selection and item-activation workflow for manager widgets."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from metaclass_registry import AutoRegisterMeta

from formbridge.bridge.contracts import UiBridgeRegistryKeyMixin


class SelectionPayloadProjection(UiBridgeRegistryKeyMixin, ABC, metaclass=AutoRegisterMeta):
    """Projects the payload emitted by a manager selection change."""

    @abstractmethod
    def selected(self, item: Any, item_id: str) -> Any: ...


@dataclass(frozen=True, slots=True)
class ItemSelectionPayloadProjection(SelectionPayloadProjection):
    """Emit the selected backing item."""

    registry_key = "item"

    def selected(self, item: Any, item_id: str) -> Any:
        del item_id
        return item


@dataclass(frozen=True, slots=True)
class ItemIdSelectionPayloadProjection(SelectionPayloadProjection):
    """Emit the selected backing item id."""

    registry_key = "item_id"

    def selected(self, item: Any, item_id: str) -> Any:
        del item
        return item_id


class ManagerListSurface(ABC):
    """Polymorphic list-view backend implemented by Qt (`QListWidget`) and Textual (`ListView`)."""

    @abstractmethod
    def row_count(self) -> int: ...

    @abstractmethod
    def row_item_at(self, index: int) -> Any: ...

    @abstractmethod
    def row_item_data(self, row_item: Any) -> Any: ...

    @abstractmethod
    def selected_row_items(self) -> Sequence[Any]: ...

    @abstractmethod
    def select_row_item(self, row_item: Any) -> None: ...

    @abstractmethod
    def scroll_to_row_item(self, row_item: Any) -> None: ...

    @abstractmethod
    def emit_selection(self, payload: Any) -> None: ...


@dataclass(frozen=True)
class ManagerSelectionOperations:
    """Nominal operation port consumed by ``ManagerSelectionController``."""

    surface: ManagerListSurface
    item_from_row_data: Callable[[Any], Any]
    item_id: Callable[[Any], str]
    should_preserve_selection: Callable[[], bool]
    current_selection_id: Callable[[], str]
    set_selection_id: Callable[[str], None]
    selected_payload: Callable[[Any, str], Any]
    cleared_payload: Any
    in_time_travel: Callable[[], bool]
    update_button_states: Callable[[], None]
    handle_item_activated: Callable[[Any], None]


class ManagerSelectionController:
    """Owns toolkit-neutral selection mutation, preservation, and activation."""

    def row_item_for_id(
        self,
        operations: ManagerSelectionOperations,
        item_id: str,
    ) -> Any | None:
        """Resolve an exact backing-item identity without interpreting display text."""
        surface = operations.surface
        for row in range(surface.row_count()):
            row_item = surface.row_item_at(row)
            item = operations.item_from_row_data(surface.row_item_data(row_item))
            if item is not None and operations.item_id(item) == item_id:
                return row_item
        return None

    def select_item_id(
        self,
        operations: ManagerSelectionOperations,
        item_id: str,
    ) -> None:
        """Select one existing item through the surface's ordinary selection lifecycle."""
        row_item = self.row_item_for_id(operations, item_id)
        if row_item is None:
            raise ValueError(f"Unknown manager item identity: {item_id!r}")
        operations.surface.select_row_item(row_item)
        operations.surface.scroll_to_row_item(row_item)

    def selected_items(self, operations: ManagerSelectionOperations) -> list[Any]:
        surface = operations.surface
        items: list[Any] = []
        for row_item in surface.selected_row_items():
            item = operations.item_from_row_data(surface.row_item_data(row_item))
            if item is not None:
                items.append(item)
        return items

    def handle_selection_changed(self, operations: ManagerSelectionOperations) -> None:
        items = self.selected_items(operations)
        if items:
            self._select_first(operations, items)
        elif operations.should_preserve_selection():
            previous_id = operations.current_selection_id()
            if previous_id:
                previous_row = self.row_item_for_id(operations, previous_id)
                if previous_row is not None:
                    operations.surface.select_row_item(previous_row)
                    operations.update_button_states()
                    return
            self._clear_selection(operations)
        else:
            self._clear_selection(operations)
        operations.update_button_states()

    def handle_item_activated(
        self,
        operations: ManagerSelectionOperations,
        row_item: Any,
    ) -> None:
        item = operations.item_from_row_data(operations.surface.row_item_data(row_item))
        if item is not None:
            operations.handle_item_activated(item)

    def _select_first(
        self,
        operations: ManagerSelectionOperations,
        items: list[Any],
    ) -> None:
        item = items[0]
        item_id = operations.item_id(item)
        operations.set_selection_id(item_id)
        if not operations.in_time_travel():
            operations.surface.emit_selection(operations.selected_payload(item, item_id))

    def _clear_selection(self, operations: ManagerSelectionOperations) -> None:
        operations.set_selection_id("")
        if not operations.in_time_travel():
            operations.surface.emit_selection(operations.cleared_payload)
