"""Toolkit-neutral OpenHCS AbstractManager base class shared by Qt and Textual backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from objectstate import patch_lazy_constructors

from formbridge.animation.flash_coordinator import FlashCoordinator
from formbridge.managers.action_controller import (
    NO_CODE_EDITOR,
    CodeEditorPayload,
    CodeEditorSurface,
    ManagerActionController,
    ManagerActionHandler,
    ManagerActionOperations,
    ManagerDynamicActionHandler,
)
from formbridge.managers.item_hooks import ManagerItemHooks
from formbridge.managers.scope_visual_tracker import ManagerScopeVisualTracker, ManagerVisualSurface
from formbridge.managers.selection_controller import (
    ItemSelectionPayloadProjection,
    ManagerListSurface,
    ManagerSelectionController,
    ManagerSelectionOperations,
    SelectionPayloadProjection,
)
from formbridge.managers.state_binding import ManagerStateBinding
from formbridge.managers.workflows import (
    ManagerCodeExecutionWorkflow,
    ManagerDeletionWorkflow,
    NullManagerCodeExecutionWorkflow,
    NullManagerDeletionWorkflow,
)
from formbridge.services.host_services import UiHostServices


class AbstractManager(ABC):
    """Toolkit-neutral item list manager consolidating OpenHCS CRUD, selection,
    ``ObjectState`` dirty/provenance subscriptions, code editing, and cohort flashing.

    Qt subclasses inherit ``(AbstractManager, QWidget)`` and supply Qt list/visual/editor
    surfaces; Textual subclasses inherit ``(AbstractManager, Widget)`` and supply Textual
    surfaces. Every shared workflow runs once here.
    """

    TITLE: ClassVar[str] = "Items"
    ITEM_NAME_SINGULAR: ClassVar[str] = "item"
    ITEM_NAME_PLURAL: ClassVar[str] = "items"
    STATE_BINDING: ClassVar[ManagerStateBinding | None] = None
    ITEM_HOOKS: ClassVar[ManagerItemHooks] = ManagerItemHooks()
    SELECTION_PAYLOAD_PROJECTION: ClassVar[SelectionPayloadProjection] = (
        ItemSelectionPayloadProjection()
    )
    CLEARED_SELECTION_PAYLOAD: ClassVar[Any] = None
    CODE_EDITOR_PAYLOAD: ClassVar[CodeEditorPayload[Any]] = CodeEditorPayload()
    DELETION_WORKFLOW: ClassVar[ManagerDeletionWorkflow] = NullManagerDeletionWorkflow()
    CODE_EXECUTION_WORKFLOW: ClassVar[ManagerCodeExecutionWorkflow] = (
        NullManagerCodeExecutionWorkflow()
    )

    def _init_manager_core(
        self,
        *,
        flash_coordinator: FlashCoordinator | None = None,
    ) -> None:
        self._scope_cache: dict[int, str] = {}
        self._selection_controller = ManagerSelectionController()
        self._action_controller = ManagerActionController()
        self._flash_coordinator = flash_coordinator
        self._visual_tracker = ManagerScopeVisualTracker(self.visual_surface())

    @abstractmethod
    def list_surface(self) -> ManagerListSurface: ...

    @abstractmethod
    def visual_surface(self) -> ManagerVisualSurface: ...

    @abstractmethod
    def host_services(self) -> UiHostServices: ...

    @abstractmethod
    def update_item_list(self) -> None: ...

    @abstractmethod
    def emit_items_changed(self) -> None: ...

    @abstractmethod
    def emit_status(self, message: str) -> None: ...

    @abstractmethod
    def update_button_states(self) -> None: ...

    @abstractmethod
    def show_item_editor(self, item: Any) -> None: ...

    def code_editor_surface(self) -> CodeEditorSurface:
        return NO_CODE_EDITOR

    def action_handlers(self) -> Mapping[str, ManagerActionHandler]:
        return {
            "delete": self.delete_selected,
            "edit": self.edit_selected,
            "code": self.open_code_editor,
        }

    def dynamic_action_handlers(self) -> Mapping[str, ManagerDynamicActionHandler]:
        return {}

    def scope_for_item(self, item: Any) -> str:
        item_key = id(item)
        cached = self._scope_cache.get(item_key)
        if cached is None:
            cached = self._compute_scope_for_item(item) or ""
            self._scope_cache[item_key] = cached
        return cached

    def _compute_scope_for_item(self, item: Any) -> str:
        del item
        return ""

    def clear_scope_cache(self) -> None:
        self._scope_cache.clear()

    def in_time_travel(self) -> bool:
        return False

    def validate_code_action(self) -> bool:
        return True

    def pre_code_execution(self) -> None:
        pass

    def post_code_execution(self) -> None:
        self.update_item_list()
        self.emit_items_changed()

    def _require_state_binding(self) -> ManagerStateBinding:
        binding = self.STATE_BINDING
        if binding is None:
            raise NotImplementedError(f"{type(self).__name__} must declare STATE_BINDING")
        return binding

    @property
    def manager_items(self) -> list[Any]:
        return self._require_state_binding().items(self)

    def _item_from_row_data(self, data: Any) -> Any:
        return self.ITEM_HOOKS.item_from_list_data(data, self.manager_items)

    def _selection_operations(self) -> ManagerSelectionOperations:
        binding = self._require_state_binding()
        return ManagerSelectionOperations(
            surface=self.list_surface(),
            item_from_row_data=self._item_from_row_data,
            item_id=self.ITEM_HOOKS.item_id,
            should_preserve_selection=lambda: self.ITEM_HOOKS.should_preserve_selection(self),
            current_selection_id=lambda: binding.current_selection_id(self),
            set_selection_id=lambda item_id: binding.set_selection_id(self, item_id),
            selected_payload=self.SELECTION_PAYLOAD_PROJECTION.selected,
            cleared_payload=self.CLEARED_SELECTION_PAYLOAD,
            in_time_travel=self.in_time_travel,
            update_button_states=self.update_button_states,
            handle_item_activated=self.show_item_editor,
        )

    def _action_operations(self) -> ManagerActionOperations:
        services = self.host_services()
        return ManagerActionOperations(
            code_editor=self.code_editor_surface(),
            action_handlers=self.action_handlers(),
            dynamic_action_handlers=self.dynamic_action_handlers(),
            run_async=services.execute_async_operation,
            selected_items=self.selected_items,
            item_name_singular=self.ITEM_NAME_SINGULAR,
            item_name_plural=self.ITEM_NAME_PLURAL,
            show_error=services.show_error_dialog,
            validate_delete=self.DELETION_WORKFLOW.validate,
            perform_delete=self.DELETION_WORKFLOW.delete,
            update_item_list=self.update_item_list,
            emit_items_changed=self.emit_items_changed,
            emit_status=self.emit_status,
            show_item_editor=self.show_item_editor,
            validate_code_action=self.validate_code_action,
            code_payload=self.CODE_EDITOR_PAYLOAD,
            pre_code_execution=self.pre_code_execution,
            patch_lazy_constructors=patch_lazy_constructors,
            migrate_code_namespace=lambda code, err, _ns: (
                self.CODE_EXECUTION_WORKFLOW.migration_namespace(code, err)
            ),
            validate_code_namespace=self.CODE_EXECUTION_WORKFLOW.validate_namespace,
            apply_code_namespace=self.CODE_EXECUTION_WORKFLOW.apply_namespace,
            post_code_execution=self.post_code_execution,
        )

    def selected_items(self) -> list[Any]:
        return self._selection_controller.selected_items(self._selection_operations())

    def select_item_id(self, item_id: str) -> None:
        self._selection_controller.select_item_id(self._selection_operations(), item_id)

    def handle_selection_changed(self) -> None:
        self._selection_controller.handle_selection_changed(self._selection_operations())

    def handle_item_activated(self, row_item: Any) -> None:
        self._selection_controller.handle_item_activated(self._selection_operations(), row_item)

    def handle_button_action(self, action: str) -> None:
        self._action_controller.dispatch(self._action_operations(), action)

    def delete_selected(self) -> None:
        self._action_controller.delete_selected(self._action_operations())

    def edit_selected(self) -> None:
        self._action_controller.edit_selected(self._action_operations())

    def open_code_editor(self) -> None:
        self._action_controller.open_code_editor(self._action_operations())

    def subscribe_scope_visuals(self, scope_id: str) -> None:
        self._visual_tracker.subscribe_scope(scope_id)

    def dirty_fields_for(self, item: Any) -> set[Any]:
        return self._visual_tracker.dirty_fields(self.scope_for_item(item))

    def signature_diff_fields_for(self, item: Any) -> set[Any]:
        return self._visual_tracker.signature_diff_fields(self.scope_for_item(item))

    def queue_flash_batch(self, scope_ids: Sequence[str]) -> None:
        if self._flash_coordinator is not None:
            self._flash_coordinator.queue_flash_batch(scope_ids)

    def dispose_manager(self) -> None:
        self._visual_tracker.dispose()
        self.clear_scope_cache()
