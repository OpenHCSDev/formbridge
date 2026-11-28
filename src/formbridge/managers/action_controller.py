"""Toolkit-neutral action dispatch, CRUD templates, and code-editor workflows."""

from __future__ import annotations

import inspect
import logging
import traceback
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, Generic, TypeAlias, TypeVar

from formbridge.managers.reorder_controller import ManagerListOperations
from formbridge.services.window_code_document import use_external_code_editor

logger = logging.getLogger(__name__)

ManagerActionHandler: TypeAlias = Callable[[], Any]
ManagerDynamicActionHandler: TypeAlias = Callable[[], ManagerActionHandler]
DeclarationT = TypeVar("DeclarationT")


class CodeEditorSurface(ABC):
    """Polymorphic backend surface opening a code editor for manager state."""

    @abstractmethod
    def open_for_manager(
        self,
        payload: CodeEditorPayload[Any],
        *,
        on_apply: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None: ...


class InteractiveCodeEditorSurface(CodeEditorSurface):
    """Backend surface backed by a concrete interactive or external code editor."""

    @abstractmethod
    def edit_code(
        self,
        *,
        initial_content: str,
        title: str,
        callback: Callable[[str], None],
        use_external: bool,
        declaration_type: type[Any] | None,
        code_data: dict[str, Any],
    ) -> None: ...

    def open_for_manager(
        self,
        payload: CodeEditorPayload[Any],
        *,
        on_apply: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        del on_error
        self.edit_code(
            initial_content=payload.content,
            title=payload.title,
            callback=on_apply,
            use_external=use_external_code_editor(),
            declaration_type=payload.declaration_type,
            code_data=dict(payload.data),
        )


class NoCodeEditorSurface(CodeEditorSurface):
    """Null backend member when a manager surface configures no code editor."""

    def open_for_manager(
        self,
        payload: CodeEditorPayload[Any],
        *,
        on_apply: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        del payload, on_apply
        on_error("No code editor backend configured")


NO_CODE_EDITOR: CodeEditorSurface = NoCodeEditorSurface()


@dataclass(frozen=True)
class CodeEditorPayload(Generic[DeclarationT]):
    """Declarative payload for the manager code editor template."""

    content: str = ""
    declaration_type: type[DeclarationT] | None = None
    title: str = "Code Editor"
    data: dict[str, Any] = field(default_factory=dict)
    missing_error_message: str = "No valid assignments found in edited code"


@dataclass(frozen=True)
class ManagerActionOperations(ManagerListOperations):
    """Nominal operation port consumed by ``ManagerActionController``."""

    code_editor: CodeEditorSurface
    action_handlers: Mapping[str, ManagerActionHandler]
    dynamic_action_handlers: Mapping[str, ManagerDynamicActionHandler]
    run_async: Callable[[Callable[..., Any]], None]
    selected_items: Callable[[], list[Any]]
    show_error: Callable[[str], None]
    validate_delete: Callable[[list[Any]], bool]
    perform_delete: Callable[[list[Any]], None]
    show_item_editor: Callable[[Any], None]
    validate_code_action: Callable[[], bool]
    code_payload: CodeEditorPayload[Any]
    pre_code_execution: Callable[[], None]
    patch_lazy_constructors: Callable[[], AbstractContextManager[Any]]
    migrate_code_namespace: Callable[[str, Exception, dict[str, Any]], dict[str, Any] | None]
    validate_code_namespace: Callable[[dict[str, Any]], bool]
    apply_code_namespace: Callable[[dict[str, Any]], bool]
    post_code_execution: Callable[[], None]


class ManagerActionController:
    """Owns manager action dispatch, CRUD templates, and edited-code execution."""

    def dispatch(self, operations: ManagerActionOperations, action: str) -> None:
        action_func = self._resolve_action(operations, action)
        if action_func is None:
            logger.warning("Unknown action: %s", action)
            return
        if inspect.iscoroutinefunction(action_func):
            operations.run_async(action_func)
        else:
            action_func()

    def delete_selected(self, operations: ManagerActionOperations) -> None:
        items = operations.selected_items()
        if not items:
            operations.show_error(f"No {operations.item_name_plural} selected")
            return
        if operations.validate_delete(items):
            operations.perform_delete(items)
            operations.update_item_list()
            operations.emit_items_changed()
            operations.emit_status(f"Deleted {len(items)} {operations.item_name_plural}")

    def edit_selected(self, operations: ManagerActionOperations) -> None:
        items = operations.selected_items()
        if not items:
            operations.show_error(f"No {operations.item_name_singular} selected")
            return
        operations.show_item_editor(items[0])

    def open_code_editor(self, operations: ManagerActionOperations) -> None:
        if not operations.validate_code_action():
            return
        payload = operations.code_payload
        if not payload.content:
            operations.show_error("No code to display")
            return
        operations.code_editor.open_for_manager(
            payload,
            on_apply=lambda edited_code: self.apply_edited_code(operations, edited_code),
            on_error=operations.show_error,
        )

    def apply_edited_code(self, operations: ManagerActionOperations, code: str) -> None:
        payload = operations.code_payload
        declaration_type = payload.declaration_type
        declaration_name = "code" if declaration_type is None else declaration_type.__name__
        try:
            namespace = self._execute_code_namespace(
                operations,
                code,
                run_pre_code_execution=True,
            )
            if not operations.apply_code_namespace(namespace):
                raise ValueError(payload.missing_error_message)
            operations.post_code_execution()
        except Exception as error:
            logger.error(
                "Failed to parse edited %s code: %s\nFull traceback:\n%s",
                declaration_name,
                error,
                traceback.format_exc(),
            )
            raise

    def validate_edited_code(
        self,
        operations: ManagerActionOperations,
        code: str,
    ) -> None:
        payload = operations.code_payload
        namespace = self._execute_code_namespace(
            operations,
            code,
            run_pre_code_execution=False,
        )
        if not operations.validate_code_namespace(namespace):
            raise ValueError(payload.missing_error_message)

    def _execute_code_namespace(
        self,
        operations: ManagerActionOperations,
        code: str,
        *,
        run_pre_code_execution: bool,
    ) -> dict[str, Any]:
        if run_pre_code_execution:
            operations.pre_code_execution()
        namespace: dict[str, Any] = {}
        try:
            with operations.patch_lazy_constructors():
                exec(code, namespace)
        except TypeError as error:
            migrated = operations.migrate_code_namespace(code, error, namespace)
            if migrated is None:
                raise
            namespace = migrated
        return namespace

    def _resolve_action(
        self,
        operations: ManagerActionOperations,
        action: str,
    ) -> ManagerActionHandler | None:
        if action in operations.dynamic_action_handlers:
            return operations.dynamic_action_handlers[action]()
        return operations.action_handlers.get(action)
