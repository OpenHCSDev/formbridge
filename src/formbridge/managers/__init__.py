"""Toolkit-neutral OpenHCS manager workflows and polymorphic surfaces."""

from formbridge.managers.abstract_manager import AbstractManager
from formbridge.managers.action_controller import (
    NO_CODE_EDITOR,
    CodeEditorPayload,
    CodeEditorSurface,
    InteractiveCodeEditorSurface,
    ManagerActionController,
    ManagerActionHandler,
    ManagerActionOperations,
    ManagerDynamicActionHandler,
    NoCodeEditorSurface,
)
from formbridge.managers.item_hooks import ManagerItemHooks
from formbridge.managers.preview_formatting import ManagerPreviewFieldFormatter
from formbridge.managers.reorder_controller import (
    ManagerListOperations,
    ManagerReorderController,
    ManagerReorderOperations,
)
from formbridge.managers.scope_visual_tracker import (
    ManagerScopeVisualTracker,
    ManagerVisualSurface,
)
from formbridge.managers.selection_controller import (
    ItemIdSelectionPayloadProjection,
    ItemSelectionPayloadProjection,
    ManagerListSurface,
    ManagerSelectionController,
    ManagerSelectionOperations,
    SelectionPayloadProjection,
)
from formbridge.managers.state_binding import ManagerStateBinding
from formbridge.managers.time_travel_binding import ManagerTimeTravelBinding
from formbridge.managers.workflows import (
    ManagerCodeExecutionWorkflow,
    ManagerDeletionWorkflow,
    NullManagerCodeExecutionWorkflow,
    NullManagerDeletionWorkflow,
)

__all__ = [
    "AbstractManager",
    "CodeEditorPayload",
    "CodeEditorSurface",
    "InteractiveCodeEditorSurface",
    "ItemIdSelectionPayloadProjection",
    "ItemSelectionPayloadProjection",
    "ManagerActionController",
    "ManagerActionHandler",
    "ManagerActionOperations",
    "ManagerCodeExecutionWorkflow",
    "ManagerDeletionWorkflow",
    "ManagerDynamicActionHandler",
    "ManagerItemHooks",
    "ManagerListOperations",
    "ManagerListSurface",
    "ManagerPreviewFieldFormatter",
    "ManagerReorderController",
    "ManagerReorderOperations",
    "ManagerScopeVisualTracker",
    "ManagerSelectionController",
    "ManagerSelectionOperations",
    "ManagerStateBinding",
    "ManagerTimeTravelBinding",
    "ManagerVisualSurface",
    "NO_CODE_EDITOR",
    "NoCodeEditorSurface",
    "NullManagerCodeExecutionWorkflow",
    "NullManagerDeletionWorkflow",
    "SelectionPayloadProjection",
]
