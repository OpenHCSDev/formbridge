"""ObjectState scope, field and code-document projections for the UI bridge."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass, is_dataclass
from enum import Enum

from objectstate import ObjectState, ObjectStateRegistry
from objectstate.inspection import FieldInspection, type_name, type_qualname
from python_introspect import (
    JsonValue,
    project_dataclass,
    to_jsonable,
)

from formbridge.bridge.dto import (
    UiMutationReceipt,
    UiObjectStateFieldMutationRequest,
    UiObjectStateFieldMutationResult,
    UiObjectStateFieldProvenance,
    UiObjectStateFieldSemanticCarrier,
    UiObjectStateFieldSummary,
    UiObjectStateValuePreview,
    UiSemanticAddress,
)
from formbridge.bridge.identities import UiStableWindowIdentityDeclaration
from formbridge.contracts import SCHEMA_VERSION, AgentError
from formbridge.forms.parameter_form_service import ParameterFormService

OBJECT_STATE_SCOPE_PROVIDER_ID = "object_state.scopes"
OBJECT_STATE_SCOPE_CODE_DOCUMENT_ID = "object_state_scope"
OBJECT_STATE_SCOPE_CODE_DOCUMENT_PREFIX = f"{OBJECT_STATE_SCOPE_CODE_DOCUMENT_ID}:"
WINDOW_CODE_DOCUMENT_ID = "window_code_document"
WINDOW_CODE_DOCUMENT_PREFIX = f"{WINDOW_CODE_DOCUMENT_ID}:"
OBJECT_STATE_FIELD_PAGE_LIMIT_MAX = 1000
OBJECT_STATE_FIELD_VALUE_REPR_LIMIT = 500
OBJECT_STATE_FIELD_VALUE_PREVIEW_LIMIT = 160
OBJECT_STATE_FIELD_VALUE_PREVIEW_ITEMS = 4

logger = logging.getLogger(__name__)


def agent_object_state_scope_id(scope_id: str | None) -> str | None:
    """Return the stable agent-facing id for an ObjectState registry scope."""

    if scope_id is None:
        return None
    return UiStableWindowIdentityDeclaration.window_id_for_manager_scope(scope_id)


@dataclass(frozen=True, slots=True)
class ObjectStateFieldSemanticProjection(FieldInspection):
    """One inspected ObjectState field projected onto the bridge's DTOs."""

    @property
    def raw_json_value(self) -> JsonValue:
        return self.json_value(self.raw_value)

    @property
    def resolved_json_value(self) -> JsonValue | None:
        if not self.resolved_value_available:
            return None
        return self.json_value(self.resolved_value)

    @property
    def raw_value_preview(self) -> UiObjectStateValuePreview:
        return self.value_preview(self.raw_value)

    @property
    def resolved_value_preview(self) -> UiObjectStateValuePreview | None:
        if not self.resolved_value_available:
            return None
        return self.value_preview(self.resolved_value)

    def semantic_address(self, *, window_id: str | None = None) -> UiSemanticAddress:
        return UiSemanticAddress(
            object_state_scope_id=self.agent_scope_id,
            field_path=self.field_path,
            window_id=window_id,
        )

    @property
    def agent_scope_id(self) -> str:
        return agent_object_state_scope_id(self.state.scope_id) or self.state.scope_id

    def to_semantic_carrier(
        self,
        *,
        include_values: bool = False,
    ) -> UiObjectStateFieldSemanticCarrier:
        """Project the shared DTO semantics owned by this live field."""

        return UiObjectStateFieldSemanticCarrier(
            dirty=self.dirty,
            signature_diff=self.signature_diff,
            last_changed=self.last_changed,
            semantic_markers=self.semantic_markers,
            raw_value=self.raw_json_value if include_values else None,
            resolved_value=self.resolved_json_value if include_values else None,
            raw_value_preview=self.raw_value_preview,
            resolved_value_preview=self.resolved_value_preview,
            raw_value_is_none=self.raw_value_is_none,
            resolved_value_is_none=self.resolved_value_is_none,
            inherited_value=self.inherited_value,
            provenance=self.provenance_dto,
        )

    def to_field_summary(
        self,
        *,
        include_values: bool = False,
        include_description: bool = False,
    ) -> UiObjectStateFieldSummary:
        parameter_description = None
        if include_description:
            parameter_description = self.state.parameter_descriptions.get(self.field_path)
        return project_dataclass(
            UiObjectStateFieldSummary,
            self.to_semantic_carrier(include_values=include_values),
            schema_version=SCHEMA_VERSION,
            address=self.semantic_address(
                window_id=UiStableWindowIdentityDeclaration.window_id_for_manager_scope(
                    self.state.scope_id
                ),
            ),
            field_name=self.field_name,
            container_path=self.container_path,
            object_state_path_type=self.declaring_type,
            raw_value_type=self.raw_value_type,
            resolved_value_type=self.resolved_value_type,
            parameter_description=parameter_description,
        )

    @property
    def provenance_dto(self) -> UiObjectStateFieldProvenance | None:
        if self.provenance is None:
            return None
        return UiObjectStateFieldProvenance(
            source_scope_id=agent_object_state_scope_id(self.provenance.source_scope_id),
            source_type=type_qualname(self.provenance.source_type),
            source_field_path=self.provenance.source_field_path,
        )

    @staticmethod
    def json_value(value) -> JsonValue:
        try:
            return to_jsonable(value)
        except TypeError:
            value_repr = repr(value)
            if len(value_repr) > OBJECT_STATE_FIELD_VALUE_REPR_LIMIT:
                value_repr = f"{value_repr[:OBJECT_STATE_FIELD_VALUE_REPR_LIMIT]}...<truncated>"
            return value_repr

    @classmethod
    def value_preview(cls, value) -> UiObjectStateValuePreview:
        text, truncated = cls.preview_text(value)
        return UiObjectStateValuePreview(
            type_name=type_name(value),
            is_none=value is None,
            text=text,
            truncated=truncated,
        )

    @classmethod
    def preview_text(cls, value) -> tuple[str, bool]:
        text = cls._preview_text_unbounded(value)
        truncated = len(text) > OBJECT_STATE_FIELD_VALUE_PREVIEW_LIMIT
        if truncated:
            text = f"{text[:OBJECT_STATE_FIELD_VALUE_PREVIEW_LIMIT]}...<truncated>"
        return text, truncated

    @classmethod
    def _preview_text_unbounded(cls, value) -> str:
        if value is None:
            return "None"
        if callable(value):
            return cls._callable_preview_text(value)
        if isinstance(value, Enum):
            return f"{type(value).__name__}.{value.name}"
        if isinstance(value, str):
            return repr(value)
        if isinstance(value, bytes):
            return f"bytes(len={len(value)})"
        if isinstance(value, Mapping):
            keys = tuple(cls._preview_item_text(key) for key in cls._first_items(value.keys()))
            return f"{type(value).__name__}(len={len(value)}, keys={keys!r})"
        if isinstance(value, (Sequence, Set)) and not isinstance(
            value,
            (str, bytes, bytearray),
        ):
            items = tuple(cls._preview_item_text(item) for item in cls._first_items(value))
            return f"{type(value).__name__}(len={len(value)}, items={items!r})"
        if is_dataclass(value) and not isinstance(value, type):
            return repr(value)
        return repr(value)

    @staticmethod
    def _first_items(values) -> tuple[object, ...]:
        items = []
        for item in values:
            items.append(item)
            if len(items) >= OBJECT_STATE_FIELD_VALUE_PREVIEW_ITEMS:
                break
        return tuple(items)

    @staticmethod
    def _preview_item_text(value) -> str:
        if callable(value):
            return ObjectStateFieldSemanticProjection._callable_preview_text(value)
        if isinstance(value, Enum):
            return f"{type(value).__name__}.{value.name}"
        return repr(value)

    @staticmethod
    def _callable_preview_text(value: Callable[..., object]) -> str:
        try:
            payload = to_jsonable(value)
        except TypeError:
            return repr(value)
        if not isinstance(payload, Mapping):
            return repr(value)
        import_path = payload.get("import_path")
        if not isinstance(import_path, str):
            return repr(value)
        return import_path


def object_state_for_agent_scope_id(scope_id: str) -> ObjectState | None:
    """The ObjectState an agent-facing scope or window id names."""
    for candidate_scope_id in UiStableWindowIdentityDeclaration.manager_scopes_for_window_id(
        scope_id
    ):
        state = ObjectStateRegistry.get_by_scope(candidate_scope_id)
        if state is not None:
            return state
    return None


def _field_mutation_summary(
    state: ObjectState,
    request: UiObjectStateFieldMutationRequest,
) -> UiObjectStateFieldSummary:
    return ObjectStateFieldSemanticProjection.of(
        state,
        request.field_path,
    ).to_field_summary(include_values=request.include_field_values)


def _converted_field_value(
    state: ObjectState,
    request: UiObjectStateFieldMutationRequest,
) -> object:
    declaration = state.parameter_structure.declarations[request.field_path]
    return ParameterFormService().convert_value_to_type(
        request.value,
        declaration.param_type,
        declaration.name,
    )


def _field_mutation_error_result(
    request: UiObjectStateFieldMutationRequest,
    error: AgentError,
    *,
    before: UiObjectStateFieldSummary | None = None,
) -> UiObjectStateFieldMutationResult:
    return UiObjectStateFieldMutationResult(
        schema_version=SCHEMA_VERSION,
        address=UiSemanticAddress(
            object_state_scope_id=request.object_state_scope_id,
            field_path=request.field_path,
            window_id=request.window_id,
        ),
        mutated=False,
        reset=request.reset,
        receipt=UiMutationReceipt.rejected_for(request.request_token),
        before=before,
        errors=(error,),
    )


def mutate_object_state_field(
    request: UiObjectStateFieldMutationRequest,
    *,
    before_mutation: Callable[[str], None] | None = None,
) -> UiObjectStateFieldMutationResult:
    """Mutate one ObjectState field through ObjectState's own update/reset API."""
    state = object_state_for_agent_scope_id(request.object_state_scope_id)
    if state is None:
        return _field_mutation_error_result(
            request,
            AgentError(
                code="ui_object_state_scope_not_found",
                message=(
                    "ObjectState scope is not registered in the running UI: "
                    f"{request.object_state_scope_id!r}"
                ),
            ),
        )
    if request.field_path not in state.parameters:
        return _field_mutation_error_result(
            request,
            AgentError(
                code="ui_object_state_field_not_found",
                message=(
                    f"ObjectState field is not registered on this scope: {request.field_path!r}"
                ),
            ),
        )

    before = _field_mutation_summary(state, request)
    try:
        if before_mutation is not None:
            before_mutation(request.object_state_scope_id)
        if request.reset:
            state.reset_parameter(request.field_path)
        else:
            state.update_parameter(
                request.field_path,
                _converted_field_value(state, request),
            )
        after = _field_mutation_summary(state, request)
        return UiObjectStateFieldMutationResult(
            schema_version=SCHEMA_VERSION,
            address=after.address,
            mutated=True,
            reset=request.reset,
            receipt=UiMutationReceipt.accepted_for(request.request_token),
            before=before,
            after=after,
        )
    except Exception as exc:
        return _field_mutation_error_result(
            request,
            AgentError.from_exception("ui_object_state_field_mutation_failed", exc),
            before=before,
        )
