"""Client side of the running-UI bridge: operations, descriptors, gateways and service."""

from __future__ import annotations

import json
import os
import stat
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from os import environ
from pathlib import Path
from typing import ClassVar

from metaclass_registry import AutoRegisterMeta
from objectstate import DottedFieldPath
from python_introspect import (
    JsonObject,
    JsonValue,
    dataclass_from_mapping,
    overlay_dataclass_from_environment,
    project_dataclass,
    to_jsonable,
)
from zmqruntime.config import (
    TransportMode,
)

from formbridge.bridge.application import UiBridgeApplication
from formbridge.bridge.dto import (
    UI_BRIDGE_UNKNOWN_WIDGET,
    UNKNOWN_UI_BRIDGE_OPERATION_ROUTE,
    ActionAccepted,
    ActionUnavailable,
    OperationRunning,
    OperationUnavailable,
    SemanticFields,
    UiActionCatalog,
    UiActionIdentity,
    UiActionInvokeRequest,
    UiActionInvokeResult,
    UiBranchCatalog,
    UiBranchSwitchRequest,
    UiBridgeCatalog,
    UiBridgeConnectionFields,
    UiBridgeConnectionSpec,
    UiBridgeDescriptorFile,
    UiBridgeDescriptorSummary,
    UiBridgeDescriptorWirePayload,
    UiBridgeEndpointIdentity,
    UiBridgeOperationIdentity,
    UiBridgeOperationRef,
    UiBridgeOperationStatus,
    UiBridgeOperationStatusRequest,
    UiBridgeOperationWaitRequest,
    UiBridgeRequestEnvelope,
    UiBridgeResponseEnvelope,
    UiBridgeStatus,
    UiCodeDocument,
    UiCodeDocumentApplyRequest,
    UiCodeDocumentApplyResult,
    UiCodeDocumentCatalog,
    UiCodeDocumentIdentity,
    UiCodeDocumentRequest,
    UiCodeDocumentSummary,
    UiCodeDocumentValidationRequest,
    UiCodeDocumentValidationResult,
    UiMutationReceipt,
    UiMutationRequestToken,
    UiObjectStateFieldListQuery,
    UiObjectStateFieldListResult,
    UiObjectStateFieldMutationRequest,
    UiObjectStateFieldMutationResult,
    UiObjectStateFieldProjection,
    UiObjectStateFieldScopeProjection,
    UiObjectStateFieldSummary,
    UiObjectStateScopeCatalog,
    UiObjectStateScopeListRequest,
    UiSnapshotCatalog,
    UiSnapshotListRequest,
    UiSnapshotRestoreRequest,
    UiSnapshotRestoreResult,
    UiStateSurfaceCatalog,
    UiStateSurfaceDocument,
    UiStateSurfaceIdentity,
    UiStateSurfaceRequest,
    UiStateSurfaceSummary,
    UiTimeTravelHeadRequest,
    UiWidgetActionInvokeRequest,
    UiWidgetActionInvokeResult,
    UiWidgetTreeRequest,
    UiWidgetTreeResult,
    UiWindowCatalog,
    UiWindowCloseRequest,
    UiWindowCloseResult,
    UiWindowFocusRequest,
    UiWindowFocusResult,
    UiWindowNavigateRequest,
    UiWindowNavigateResult,
    UiWindowSnapshotRequest,
    UiWindowSnapshotResult,
)
from formbridge.contracts import SCHEMA_VERSION, AgentError
from formbridge.runtime_platform import AgentRuntimePlatform
from formbridge.selection import AllItems, NamedAutoRegisterFamily, SelectedItems

DEFAULT_UI_BRIDGE_CONNECTION_SPEC = UiBridgeConnectionSpec()
DEFAULT_UI_BRIDGE_TIMEOUT_MS = DEFAULT_UI_BRIDGE_CONNECTION_SPEC.timeout_ms
UI_BRIDGE_CONTROL_TIMEOUT_MAX_MS = DEFAULT_UI_BRIDGE_TIMEOUT_MS
UI_BRIDGE_CONTROL_TIMEOUT_MIN_MS = 1
UNAVAILABLE_UI_CODE_DOCUMENT_TITLE = "Unavailable UI code document"
UNAVAILABLE_UI_STATE_SURFACE_TITLE = "Unavailable UI state surface"


@dataclass(slots=True)
class UiBridgeRequestRejectedError(Exception):
    """A request the client refuses before it reaches the bridge."""

    errors: tuple[AgentError, ...]


class UiBridgeOutputPathPolicy(ABC):
    """Where a bridge client lets the running UI write files it asks for."""

    @abstractmethod
    def writable_directory(self, path: str | Path) -> Path:
        """The resolved directory; raises ``UiBridgeRequestRejectedError`` when not allowed."""


class UiBridgeOperation(NamedAutoRegisterFamily, metaclass=AutoRegisterMeta):
    """One running-UI operation: its request, result and failure answer.

    The class is the operation. Gateways, ``UiBridgeService`` and the MCP
    capabilities are generic over it; the running UI serves it with one
    ``@serves`` method. Operations with a ``name`` cross the wire and are
    registered under it; operations without one are composed on the client.
    """

    named_label = "UI bridge operation"
    __registry__: ClassVar[dict[str, type[UiBridgeOperation]]]
    request_type: ClassVar[type]
    result_type: ClassVar[type]
    bridge_feature: ClassVar[str | None] = None
    success_outcome: ClassVar[str] = "completed"
    failure_error_code: ClassVar[str] = "ui_bridge_operation_failed"

    @classmethod
    def is_authorized(cls, request_token: str | None, expected_token: str) -> bool:
        return request_token == expected_token

    @classmethod
    def for_name(cls, operation_name: str) -> type[UiBridgeOperation]:
        try:
            return cls.__registry__[operation_name]
        except KeyError as exc:
            raise KeyError(f"Unknown UI bridge operation: {operation_name}") from exc

    @classmethod
    def require_name(cls) -> str:
        if cls.name is None:
            raise ValueError(f"UI bridge operation {cls.__qualname__} has no name.")
        return cls.name

    @classmethod
    def supported_operation_names(cls) -> tuple[str, ...]:
        return tuple(cls.__registry__)

    @classmethod
    def supported_bridge_features(cls) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                operation.bridge_feature
                for operation in cls.__registry__.values()
                if operation.bridge_feature is not None
            )
        )

    # -- request on the wire ------------------------------------------------

    @classmethod
    def decode_request(cls, payload: JsonObject):
        return dataclass_from_mapping(cls.request_type, payload)

    @classmethod
    def validate_request(cls, request) -> None:
        if not isinstance(request, cls.request_type):
            raise TypeError(
                f"UI bridge operation {cls.name!r} requires {cls.request_type.__name__} request."
            )

    @classmethod
    def serve(cls, handler: Callable, request):
        """Run the running UI's implementation of this operation."""
        return handler(request)

    @classmethod
    def as_served(cls, result, binding: UiBridgeConnectionSpec):
        """The result as the bridge server answers it."""
        del binding
        return result

    @classmethod
    def accepted(cls, request, bridge_operation: UiBridgeOperationRef):
        """The placeholder a queued mutation answers before it completes."""
        raise NotImplementedError(f"{cls.__name__} is not a queued mutation.")

    @classmethod
    def outcome(cls, result) -> str:
        """The tracker outcome of one completed mutation."""
        del result
        return cls.success_outcome

    # -- client side -------------------------------------------------------

    @classmethod
    def failed(cls, request, errors: tuple[AgentError, ...]):
        """The result reporting that the operation could not run."""
        raise NotImplementedError(f"{cls.__name__} declares no failure answer.")

    @classmethod
    def prepare(cls, service: UiBridgeService, request):
        """Check or rewrite the request before it leaves the client."""
        del service
        return request

    @classmethod
    def call(cls, service: UiBridgeService, connection, request):
        return service.gateway.invoke(connection, cls, request)

    @classmethod
    def respond(cls, service: UiBridgeService, connection, request):
        try:
            request = cls.prepare(service, request)
        except UiBridgeRequestRejectedError as rejected:
            return cls.failed(request, rejected.errors)
        resolution = service.resolve(connection)
        if not resolution.ok:
            return cls.failed(request, resolution.errors)
        try:
            return cls.call(service, resolution, request)
        except Exception as exc:
            return cls.failed(request, ui_bridge_gateway_errors(exc, "ui_bridge_unavailable"))


class UiBridgeRequestlessOperation(UiBridgeOperation):
    """Operation that takes no request."""

    request_type: ClassVar[None] = None

    @classmethod
    def decode_request(cls, payload: JsonObject) -> None:
        if payload:
            raise ValueError(f"UI bridge operation {cls.name!r} does not accept a payload.")
        return None

    @classmethod
    def validate_request(cls, request) -> None:
        if request is not None:
            raise TypeError(f"UI bridge operation {cls.name!r} does not accept a request.")

    @classmethod
    def serve(cls, handler: Callable, request):
        del request
        return handler()


SERVED_OPERATION_HANDLERS: dict[int, type[UiBridgeOperation]] = {}


def serves(operation: type[UiBridgeOperation]) -> Callable[[Callable], Callable]:
    """Mark the running UI's implementation of one wire operation."""

    def mark(handler: Callable) -> Callable:
        SERVED_OPERATION_HANDLERS[id(handler)] = operation
        return handler

    return mark


# -- operation groups: the status feature tag and shared failure answers -----


class UiCodeDocumentOperation(UiBridgeOperation):
    bridge_feature = "ui_code_documents"


class UiStateSurfaceOperation(UiBridgeOperation):
    bridge_feature = "ui_state_surfaces"


class UiActionOperation(UiBridgeOperation):
    bridge_feature = "ui_actions"


class UiWindowOperation(UiBridgeOperation):
    bridge_feature = "ui_windows"


class UiObjectStateScopeOperation(UiBridgeOperation):
    bridge_feature = "objectstate_scopes"


class UiObjectStateSnapshotOperation(UiBridgeOperation):
    bridge_feature = "objectstate_snapshots"


class UiObjectStateRestoreOperation(UiBridgeOperation):
    """Operations that move the running UI to another ObjectState snapshot."""

    result_type = UiSnapshotRestoreResult

    @classmethod
    def failed(cls, request, errors):
        del request
        return UiSnapshotRestoreResult(
            schema_version=SCHEMA_VERSION,
            restored=False,
            target_snapshot=None,
            current_snapshot=None,
            errors=errors,
        )

    @classmethod
    def accepted(cls, request, bridge_operation):
        del request
        return UiSnapshotRestoreResult(
            schema_version=SCHEMA_VERSION,
            restored=False,
            target_snapshot=None,
            operation_id=bridge_operation.identity.operation_id,
            receipt=UiMutationReceipt.accepted_for(
                UiMutationRequestToken(),
                bridge_operation_id=bridge_operation.identity.operation_id,
            ),
        )

    @classmethod
    def outcome(cls, result) -> str:
        return "restored" if result.restored else "not_restored"


class UiBridgeOperationStatusQuery(UiBridgeOperation):
    """Operations answering with one bridge operation's status."""

    result_type = UiBridgeOperationRef

    @classmethod
    def failed(cls, request, errors):
        return UiBridgeOperationRef(
            schema_version=SCHEMA_VERSION,
            identity=UiBridgeOperationIdentity(
                operation_id=request.operation_id,
                route=UNKNOWN_UI_BRIDGE_OPERATION_ROUTE,
            ),
            status=OperationUnavailable.name,
            started_at_unix=0.0,
            errors=errors,
        )


# -- the operations ----------------------------------------------------------


class UiBridgeStatusOperation(UiBridgeRequestlessOperation):
    name = "status"
    result_type = UiBridgeStatus

    @classmethod
    def is_authorized(cls, request_token: str | None, expected_token: str) -> bool:
        del request_token, expected_token
        return True

    @classmethod
    def as_served(cls, result: UiBridgeStatus, binding: UiBridgeConnectionSpec):
        return replace(
            result,
            auth_required=True,
            bridge_instance_id=binding.bridge_instance_id,
            connection=binding.public_connection(),
            descriptor_file_path=binding.descriptor_file_path,
            supported_operations=UiBridgeOperation.supported_operation_names(),
            provider_catalog_schema_versions=(SCHEMA_VERSION,),
            bridge_features=UiBridgeOperation.supported_bridge_features(),
        )

    @classmethod
    def failed(cls, request, errors):
        del request
        return UiBridgeStatus(schema_version=SCHEMA_VERSION, reachable=False, errors=errors)

    @staticmethod
    def _unreachable(resolution: UiBridgeConnectionResolution) -> UiBridgeStatus:
        return UiBridgeStatus(
            schema_version=SCHEMA_VERSION,
            reachable=False,
            connection=resolution.public_connection(),
            descriptor_file_path=resolution.descriptor_file_path,
            descriptor_status=resolution.descriptor.status,
            descriptors=resolution.descriptor.summaries,
            errors=resolution.errors,
        )

    @classmethod
    def respond(cls, service, connection, request):
        resolution = service.resolve(connection)
        if not resolution.ok:
            return cls._unreachable(resolution)
        try:
            status = cls.call(service, resolution, request)
        except Exception as exc:
            return cls._unreachable(
                UiBridgeConnectionResolution.from_connection(
                    resolution,
                    descriptor=resolution.descriptor,
                    errors=ui_bridge_gateway_errors(exc, "ui_bridge_unreachable"),
                )
            )
        validation_errors = resolution.validate_live_status(status)
        if validation_errors:
            return cls._unreachable(
                UiBridgeConnectionResolution.from_connection(
                    resolution,
                    descriptor=replace(
                        resolution.descriptor,
                        status=validation_errors[0].code,
                    ),
                    errors=validation_errors,
                )
            )
        return resolution.descriptor.project_status(status, connection=resolution)


class UiBridgeListDocumentsOperation(UiBridgeRequestlessOperation, UiCodeDocumentOperation):
    name = "list_documents"
    result_type = UiCodeDocumentCatalog

    @classmethod
    def failed(cls, request, errors):
        return UiCodeDocumentCatalog(schema_version=SCHEMA_VERSION, documents=(), errors=errors)


class UiBridgeListStateSurfacesOperation(UiBridgeRequestlessOperation, UiStateSurfaceOperation):
    name = "list_state_surfaces"
    result_type = UiStateSurfaceCatalog

    @classmethod
    def failed(cls, request, errors):
        return UiStateSurfaceCatalog(schema_version=SCHEMA_VERSION, surfaces=(), errors=errors)


class UiBridgeListActionsOperation(UiBridgeRequestlessOperation, UiActionOperation):
    name = "list_actions"
    result_type = UiActionCatalog

    @classmethod
    def failed(cls, request, errors):
        return UiActionCatalog(schema_version=SCHEMA_VERSION, actions=(), errors=errors)


class UiBridgeListWindowsOperation(UiBridgeRequestlessOperation, UiWindowOperation):
    name = "list_windows"
    result_type = UiWindowCatalog

    @classmethod
    def failed(cls, request, errors):
        return UiWindowCatalog(schema_version=SCHEMA_VERSION, windows=(), errors=errors)


class UiBridgeListObjectStateScopesOperation(UiObjectStateScopeOperation):
    name = "list_object_state_scopes"
    request_type = UiObjectStateScopeListRequest
    result_type = UiObjectStateScopeCatalog

    @classmethod
    def failed(cls, request, errors):
        del request
        return UiObjectStateScopeCatalog(
            schema_version=SCHEMA_VERSION,
            object_state_token=0,
            current_branch="",
            current_snapshot_index=-1,
            active=False,
            scopes=(),
            errors=errors,
        )

    @classmethod
    def respond(cls, service, connection, request):
        return request.filtered_catalog(super().respond(service, connection, request))


class UiBridgeGetObjectStateFieldsOperation(UiObjectStateScopeOperation):
    """Field rows projected on the client from the scope catalog."""

    request_type = UiObjectStateFieldListQuery
    result_type = UiObjectStateFieldListResult

    @classmethod
    def respond(cls, service, connection, request):
        catalog = UiBridgeListObjectStateScopesOperation.respond(
            service, connection, request.scope_list_request()
        )
        return project_object_state_fields(request, catalog)


class UiBridgeMutateObjectStateFieldOperation(UiBridgeOperation):
    name = "mutate_object_state_field"
    request_type = UiObjectStateFieldMutationRequest
    result_type = UiObjectStateFieldMutationResult
    bridge_feature = "objectstate_field_mutation"

    @classmethod
    def failed(cls, request, errors):
        return UiObjectStateFieldMutationResult(
            schema_version=SCHEMA_VERSION,
            address=request.as_address(),
            mutated=False,
            reset=request.reset,
            receipt=UiMutationReceipt.rejected_for(request.request_token),
            errors=errors,
        )

    @classmethod
    def accepted(cls, request, bridge_operation):
        return UiObjectStateFieldMutationResult(
            schema_version=SCHEMA_VERSION,
            address=request.as_address(),
            mutated=False,
            reset=request.reset,
            receipt=UiMutationReceipt.accepted_for(
                request.request_token,
                bridge_operation_id=bridge_operation.identity.operation_id,
            ),
        )

    @classmethod
    def outcome(cls, result) -> str:
        return "mutated" if result.mutated else "not_mutated"


class UiBridgeGetDocumentOperation(UiCodeDocumentOperation):
    name = "get_document"
    request_type = UiCodeDocumentRequest
    result_type = UiCodeDocument

    @classmethod
    def failed(cls, request, errors):
        return UiCodeDocument(
            schema_version=SCHEMA_VERSION,
            summary=UiCodeDocumentSummary(
                schema_version=SCHEMA_VERSION,
                identity=UiCodeDocumentIdentity(document_id=request.document_id),
                title=UNAVAILABLE_UI_CODE_DOCUMENT_TITLE,
                widget_id=UI_BRIDGE_UNKNOWN_WIDGET,
                readable=False,
                writable=False,
            ),
            source="",
            mime_type="text/x-python",
            size_bytes=0,
            sha256="",
            current_revision_token=None,
            current_snapshot=None,
            selection_mode=request.resolved_selection_mode(SelectedItems),
            selected_scope_ids=(),
            errors=errors,
        )


class UiBridgeGetStateSurfaceOperation(UiStateSurfaceOperation):
    name = "get_state_surface"
    request_type = UiStateSurfaceRequest
    result_type = UiStateSurfaceDocument

    @classmethod
    def failed(cls, request, errors):
        return UiStateSurfaceDocument(
            schema_version=SCHEMA_VERSION,
            summary=UiStateSurfaceSummary(
                schema_version=SCHEMA_VERSION,
                identity=UiStateSurfaceIdentity(surface_id=request.surface_id),
                title=UNAVAILABLE_UI_STATE_SURFACE_TITLE,
                widget_id=UI_BRIDGE_UNKNOWN_WIDGET,
                readable=False,
            ),
            payload_schema="formbridge.unavailable_state_surface.v1",
            payload={},
            selection_mode=request.resolved_selection_mode(AllItems),
            selected_scope_ids=(),
            current_revision_token=None,
            current_snapshot=None,
            errors=errors,
        )


class UiBridgeInvokeActionOperation(UiActionOperation):
    name = "invoke_action"
    request_type = UiActionInvokeRequest
    result_type = UiActionInvokeResult

    @classmethod
    def failed(cls, request, errors):
        return UiActionInvokeResult(
            schema_version=SCHEMA_VERSION,
            identity=UiActionIdentity(
                widget_id=request.widget_id,
                action_id=request.action_id,
            ),
            status=ActionUnavailable,
            receipt=UiMutationReceipt.rejected_for(request.request_token),
            errors=errors,
        )

    @classmethod
    def accepted(cls, request, bridge_operation):
        return UiActionInvokeResult(
            schema_version=SCHEMA_VERSION,
            identity=UiActionIdentity(
                widget_id=request.widget_id,
                action_id=request.action_id,
            ),
            status=ActionAccepted,
            receipt=UiMutationReceipt.accepted_for(
                request.request_token,
                bridge_operation_id=bridge_operation.identity.operation_id,
            ),
            target_scope_ids=request.selected_scope_ids,
            selection_revision_token=request.observed_selection_revision_token,
        )

    @classmethod
    def outcome(cls, result) -> str:
        return result.status.name


class UiBridgeFocusWindowOperation(UiWindowOperation):
    name = "focus_window"
    request_type = UiWindowFocusRequest
    result_type = UiWindowFocusResult

    @classmethod
    def failed(cls, request, errors):
        return UiWindowFocusResult(
            schema_version=SCHEMA_VERSION,
            window_id=request.window_id,
            focused=False,
            errors=errors,
        )


class UiBridgeNavigateWindowOperation(UiBridgeOperation):
    name = "navigate_window"
    request_type = UiWindowNavigateRequest
    result_type = UiWindowNavigateResult
    bridge_feature = "ui_window_navigation"
    success_outcome = "navigated"
    failure_error_code = "ui_window_navigation_failed"

    @classmethod
    def failed(cls, request, errors):
        return UiWindowNavigateResult(
            schema_version=SCHEMA_VERSION,
            window_id=request.window_id,
            focused=False,
            navigated=False,
            created=False,
            errors=errors,
        )


class UiBridgeCloseWindowOperation(UiWindowOperation):
    name = "close_window"
    request_type = UiWindowCloseRequest
    result_type = UiWindowCloseResult

    @classmethod
    def failed(cls, request, errors):
        return UiWindowCloseResult(
            schema_version=SCHEMA_VERSION,
            window_id=request.window_id,
            closed=False,
            errors=errors,
        )


class UiBridgeSnapshotWindowOperation(UiBridgeOperation):
    name = "snapshot_window"
    request_type = UiWindowSnapshotRequest
    result_type = UiWindowSnapshotResult
    bridge_feature = "ui_window_snapshots"
    success_outcome = "captured"
    failure_error_code = "ui_window_snapshot_failed"

    @classmethod
    def failed(cls, request, errors):
        return project_dataclass(
            UiWindowSnapshotResult,
            request,
            schema_version=SCHEMA_VERSION,
            window_id=request.window_id,
            captured=False,
            errors=errors,
        )

    @classmethod
    def prepare(cls, service, request):
        output_dir = service.path_policy.writable_directory(request.output_dir_path)
        return replace(request, output_dir_path=str(output_dir))


class UiBridgeWidgetTreeOperation(UiBridgeOperation):
    name = "widget_tree"
    request_type = UiWidgetTreeRequest
    result_type = UiWidgetTreeResult
    bridge_feature = "widget_tree_projection"

    @classmethod
    def failed(cls, request, errors):
        return UiWidgetTreeResult(
            schema_version=SCHEMA_VERSION,
            window_id=request.window_id,
            projected=False,
            errors=errors,
        )


class UiBridgeGetOperationStatusOperation(UiBridgeOperationStatusQuery):
    name = "get_operation_status"
    request_type = UiBridgeOperationStatusRequest
    bridge_feature = "operation_status"


class UiBridgeWaitForOperationReceiptOperation(UiBridgeOperationStatusQuery):
    """Wait on the client for an operation to reach a terminal status."""

    request_type = UiBridgeOperationWaitRequest

    @classmethod
    def call(cls, service, connection, request):
        deadline = time.monotonic() + request.timeout_seconds
        status_request = UiBridgeOperationStatusRequest(operation_id=request.operation_id)
        while True:
            operation = UiBridgeGetOperationStatusOperation.call(
                service, connection, status_request
            )
            try:
                status = UiBridgeOperationStatus.named(operation.status)
            except ValueError:
                return replace(
                    operation,
                    errors=(
                        *operation.errors,
                        AgentError(
                            code="invalid_ui_bridge_operation_status",
                            message=(
                                f"UI bridge operation {request.operation_id!r} returned "
                                f"unknown status {operation.status!r}."
                            ),
                        ),
                    ),
                )
            if status.is_terminal:
                return operation
            remaining_seconds = deadline - time.monotonic()
            if remaining_seconds <= 0.0:
                return replace(
                    operation,
                    errors=(
                        *operation.errors,
                        AgentError(
                            code="ui_bridge_operation_wait_timeout",
                            message=(
                                f"UI bridge operation {request.operation_id!r} did not "
                                f"reach a terminal status within "
                                f"{request.timeout_seconds:g} seconds."
                            ),
                            hint=(
                                "The bridge mutation receipt remains active; inspect "
                                "it with the get_operation_status operation or wait "
                                "for its receipt again. Receipt "
                                "completion does not establish domain workflow "
                                "completion."
                            ),
                        ),
                    ),
                )
            time.sleep(min(request.poll_interval_seconds, remaining_seconds))


class UiBridgeInvokeWidgetActionOperation(UiBridgeOperation):
    name = "invoke_widget_action"
    request_type = UiWidgetActionInvokeRequest
    result_type = UiWidgetActionInvokeResult
    bridge_feature = "widget_action_invocation"

    @classmethod
    def failed(cls, request, errors):
        return UiWidgetActionInvokeResult(
            schema_version=SCHEMA_VERSION,
            window_id=request.window_id,
            path_id=request.path_id,
            action_kind=request.action_kind,
            invoked=False,
            receipt=UiMutationReceipt.rejected_for(request.request_token),
            errors=errors,
        )

    @classmethod
    def accepted(cls, request, bridge_operation):
        return UiWidgetActionInvokeResult(
            schema_version=SCHEMA_VERSION,
            window_id=request.window_id,
            path_id=request.path_id,
            action_kind=request.action_kind,
            invoked=False,
            receipt=UiMutationReceipt.accepted_for(
                request.request_token,
                bridge_operation_id=bridge_operation.identity.operation_id,
            ),
        )

    @classmethod
    def outcome(cls, result) -> str:
        return result.outcome.value

    @classmethod
    def call(cls, service, connection, request):
        """Return the terminal fact an accepted action receipt stands for."""
        result = super().call(service, connection, request)
        operation_id = result.receipt.bridge_operation_id
        if result.invoked or not result.receipt.accepted or operation_id is None:
            return result
        operation = UiBridgeWaitForOperationReceiptOperation.call(
            service,
            connection,
            UiBridgeOperationWaitRequest(
                operation_id=operation_id,
                timeout_seconds=min(connection.timeout_ms / 1000.0, 120.0),
                poll_interval_seconds=0.05,
            ),
        )
        return result.resolve_operation(operation)


class UiBridgeValidateDocumentOperation(UiCodeDocumentOperation):
    name = "validate_document"
    request_type = UiCodeDocumentValidationRequest
    result_type = UiCodeDocumentValidationResult

    @classmethod
    def failed(cls, request, errors):
        return UiCodeDocumentValidationResult(
            schema_version=SCHEMA_VERSION,
            document_id=request.document_id,
            valid=False,
            errors=errors,
        )


class UiBridgeApplyDocumentOperation(UiCodeDocumentOperation):
    name = "apply_document"
    request_type = UiCodeDocumentApplyRequest
    result_type = UiCodeDocumentApplyResult

    @classmethod
    def failed(cls, request, errors):
        return UiCodeDocumentApplyResult(
            schema_version=SCHEMA_VERSION,
            document_id=request.document_id,
            applied=False,
            base_revision_token=request.base_revision_token,
            receipt=UiMutationReceipt.rejected_for(request.request_token),
            errors=errors,
        )

    @classmethod
    def accepted(cls, request, bridge_operation):
        return UiCodeDocumentApplyResult(
            schema_version=SCHEMA_VERSION,
            document_id=request.document_id,
            applied=False,
            base_revision_token=request.base_revision_token,
            outcome=OperationRunning.name,
            operation_id=bridge_operation.identity.operation_id,
            receipt=UiMutationReceipt.accepted_for(
                request.request_token,
                bridge_operation_id=bridge_operation.identity.operation_id,
            ),
        )

    @classmethod
    def outcome(cls, result) -> str:
        return result.outcome


class UiBridgeListSnapshotsOperation(UiObjectStateSnapshotOperation):
    name = "list_snapshots"
    request_type = UiSnapshotListRequest
    result_type = UiSnapshotCatalog

    @classmethod
    def failed(cls, request, errors):
        del request
        return UiSnapshotCatalog(
            schema_version=SCHEMA_VERSION,
            current_branch="",
            current_snapshot_index=-1,
            object_state_token=0,
            active=False,
            snapshots=(),
            branches=(),
            errors=errors,
        )


class UiBridgeRestoreSnapshotOperation(
    UiObjectStateRestoreOperation, UiObjectStateSnapshotOperation
):
    name = "restore_snapshot"
    request_type = UiSnapshotRestoreRequest

    @classmethod
    def prepare(cls, service, request):
        del service
        selectors = (request.snapshot_id, request.index, request.branch)
        if sum(selector is not None for selector in selectors) != 1:
            raise UiBridgeRequestRejectedError(
                (
                    AgentError(
                        code="invalid_snapshot_restore_request",
                        message="Exactly one snapshot restore selector is required.",
                    ),
                )
            )
        return request


class UiBridgeTimeTravelHeadOperation(
    UiObjectStateRestoreOperation, UiObjectStateSnapshotOperation
):
    name = "time_travel_head"
    request_type = UiTimeTravelHeadRequest


class UiObjectStateBranchOperation(UiBridgeOperation):
    bridge_feature = "objectstate_branches"


class UiBridgeListBranchesOperation(UiBridgeRequestlessOperation, UiObjectStateBranchOperation):
    name = "list_branches"
    result_type = UiBranchCatalog

    @classmethod
    def failed(cls, request, errors):
        return UiBranchCatalog(schema_version=SCHEMA_VERSION, current_branch="", branches=(), errors=errors)


class UiBridgeSwitchBranchOperation(UiObjectStateRestoreOperation, UiObjectStateBranchOperation):
    name = "switch_branch"
    request_type = UiBranchSwitchRequest


def ui_bridge_descriptor_dirs() -> tuple[Path, ...]:
    """Filesystem location policy for live UI bridge descriptors."""
    application = UiBridgeApplication.current()
    configured = environ.get(application.descriptor_directory_variable)
    if configured:
        return (AgentRuntimePlatform.resolved_path(configured),)

    return AgentRuntimePlatform.current().application_runtime_dirs(
        application.runtime_name,
        "ui-bridge",
    )


def default_ui_bridge_descriptor_dir() -> Path:
    return ui_bridge_descriptor_dirs()[0]


class UiBridgeGatewayErrorABC(ABC):
    """Gateway-originated bridge failure that knows its agent-facing errors."""

    @abstractmethod
    def agent_errors(self, fallback_code: str) -> tuple[AgentError, ...]:
        raise NotImplementedError


@dataclass(slots=True)
class UiBridgeGatewayUnavailableError(ConnectionError, UiBridgeGatewayErrorABC):
    def __str__(self) -> str:
        return "No running UI bridge gateway is configured."

    def agent_errors(self, fallback_code: str) -> tuple[AgentError, ...]:
        del fallback_code
        return (
            AgentError.from_exception(
                "ui_bridge_unavailable",
                self,
                hint=self.discovery_hint(),
            ),
        )

    @staticmethod
    def discovery_hint() -> str:
        searched_dirs = ", ".join(str(path) for path in ui_bridge_descriptor_dirs())
        return (
            "Pass descriptor_file_path, set OPENHCS_UI_BRIDGE_DESCRIPTOR, set "
            "OPENHCS_UI_BRIDGE_DESCRIPTOR_DIR, or restart the UI so its bridge "
            f"descriptor is written to one of the searched directories: {searched_dirs}."
        )


@dataclass(slots=True)
class UiBridgeGatewayResponseError(RuntimeError, UiBridgeGatewayErrorABC):
    errors: tuple[AgentError, ...]

    def __str__(self) -> str:
        if not self.errors:
            return "UI bridge returned an error response."
        return "; ".join(error.message for error in self.errors)

    def agent_errors(self, fallback_code: str) -> tuple[AgentError, ...]:
        del fallback_code
        return tuple(self._with_restart_hint(error) for error in self.errors)

    @staticmethod
    def _with_restart_hint(error: AgentError) -> AgentError:
        if error.code != "unsupported_ui_bridge_operation":
            return error
        if error.hint:
            return error
        return replace(
            error,
            hint=(
                "The running UI bridge does not expose this operation. "
                "Restart the UI or UI bridge process so it imports the current "
                "source, then retry the call."
            ),
        )


@dataclass(slots=True)
class UiBridgeGatewayTimeoutError(TimeoutError, UiBridgeGatewayErrorABC):
    agent_error_code: ClassVar[str] = "ui_bridge_timeout"

    operation: str
    timeout_ms: int

    def __str__(self) -> str:
        return f"UI bridge operation {self.operation!r} timed out after {self.timeout_ms}ms."

    def agent_errors(self, fallback_code: str) -> tuple[AgentError, ...]:
        del fallback_code
        return (
            AgentError(
                code=self.agent_error_code,
                message=str(self),
                hint=(
                    "The running UI may be blocked or busy; retry after the UI "
                    "event loop is responsive."
                ),
                exception_type=type(self).__name__,
            ),
        )


def ui_bridge_gateway_errors(
    exception: Exception,
    fallback_code: str,
) -> tuple[AgentError, ...]:
    """Project a gateway exception into agent-facing errors."""

    if isinstance(exception, UiBridgeGatewayErrorABC):
        return exception.agent_errors(fallback_code)
    return (AgentError.from_exception(fallback_code, exception),)


@dataclass(frozen=True, slots=True)
class UiBridgeDescriptorResolution:
    status: str | None = None
    summaries: tuple[UiBridgeDescriptorSummary, ...] = ()

    def project_status(
        self,
        status_result: UiBridgeStatus,
        *,
        connection: UiBridgeConnectionSpec,
    ) -> UiBridgeStatus:
        descriptor_status = status_result.descriptor_status
        if self.status is not None:
            descriptor_status = self.status
        descriptors = status_result.descriptors
        if self.summaries:
            descriptors = self.summaries
        return replace(
            status_result,
            connection=connection.public_connection(),
            descriptor_status=descriptor_status,
            descriptors=descriptors,
        )


@dataclass(frozen=True, slots=True)
class UiBridgeConnectionResolution(UiBridgeConnectionSpec):
    descriptor: UiBridgeDescriptorResolution = UiBridgeDescriptorResolution()
    errors: tuple[AgentError, ...] = ()

    @classmethod
    def from_connection(
        cls,
        connection: UiBridgeConnectionSpec,
        *,
        descriptor: UiBridgeDescriptorResolution = UiBridgeDescriptorResolution(),
        errors: tuple[AgentError, ...] = (),
    ) -> UiBridgeConnectionResolution:
        return project_dataclass(
            cls,
            connection,
            descriptor=descriptor,
            errors=errors,
        )

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def process_id(self) -> int | None:
        """Return the sole validated UI process identity, when descriptor-backed."""
        if len(self.descriptor.summaries) != 1:
            return None
        return self.descriptor.summaries[0].pid

    def validate_live_status(
        self,
        status_result: UiBridgeStatus,
    ) -> tuple[AgentError, ...]:
        """Validate that a status response still belongs to the resolved descriptor."""
        if len(self.descriptor.summaries) != 1:
            return ()
        expected = self.descriptor.summaries[0]
        if expected.descriptor_file_path is None:
            return self._endpoint_identity_errors(
                "The resolved UI bridge descriptor has no descriptor-file identity."
            )
        reread = _read_bridge_descriptor(Path(expected.descriptor_file_path))
        current = reread.public_summary_for(expected.status)
        if current is None:
            return reread.errors
        if current != expected:
            return self._endpoint_identity_errors(
                "The UI bridge descriptor changed while its status was being checked."
            )
        if UiBridgeEndpointIdentity.from_value(
            status_result
        ) != UiBridgeEndpointIdentity.from_value(expected):
            return self._endpoint_identity_errors(
                "The responding UI bridge does not own the resolved descriptor endpoint."
            )
        return ()

    @staticmethod
    def _endpoint_identity_errors(message: str) -> tuple[AgentError, ...]:
        return (
            AgentError(
                code="ui_bridge_endpoint_identity_mismatch",
                message=message,
                hint="Resolve the live UI bridge again before retrying.",
            ),
        )


@dataclass(frozen=True, slots=True)
class UiBridgeDescriptorReadResult:
    descriptor: UiBridgeDescriptorFile | None
    path: Path
    errors: tuple[AgentError, ...] = ()
    stale_process_descriptor: bool = False

    @property
    def ok(self) -> bool:
        return self.descriptor is not None and not self.errors

    def valid_descriptor(self) -> UiBridgeDescriptorFile | None:
        if not self.ok or self.descriptor is None:
            return None
        return self.descriptor

    def public_summary_for(self, status: str) -> UiBridgeDescriptorSummary | None:
        descriptor = self.valid_descriptor()
        if descriptor is None:
            return None
        return descriptor.public_summary(status)


@dataclass(slots=True)
class UiBridgeDescriptorProcessGoneError(ValueError):
    pid: int

    def __str__(self) -> str:
        return f"UI bridge process is not running: {self.pid}"


@dataclass(slots=True)
class UiBridgeDescriptorProcessIdentityError(ValueError):
    pid: int
    descriptor_started_at_unix: float
    process_started_at_unix: float

    def __str__(self) -> str:
        return (
            f"UI bridge descriptor process identity is stale for PID {self.pid}: "
            f"the current process started at {self.process_started_at_unix}, "
            f"after the descriptor timestamp {self.descriptor_started_at_unix}"
        )


_PROC_ROOT = Path("/proc")


def _read_bridge_descriptor(path: Path) -> UiBridgeDescriptorReadResult:
    """Read, parse, and validate one UI bridge descriptor file."""
    resolved_path = path.expanduser().resolve(strict=False)
    try:
        _validate_descriptor_file_path(resolved_path)
        payload = json.loads(resolved_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("UI bridge descriptor must be a JSON object.")
        descriptor = project_dataclass(
            UiBridgeDescriptorFile,
            dataclass_from_mapping(UiBridgeDescriptorWirePayload, payload),
            descriptor_file_path=str(resolved_path),
        )
        _validate_descriptor_process(descriptor)
        _validate_descriptor_compatibility(descriptor)
    except Exception as exc:
        return UiBridgeDescriptorReadResult(
            descriptor=None,
            path=resolved_path,
            errors=(AgentError.from_exception("stale_ui_bridge_descriptor", exc),),
            stale_process_descriptor=isinstance(
                exc,
                (
                    UiBridgeDescriptorProcessGoneError,
                    UiBridgeDescriptorProcessIdentityError,
                ),
            ),
        )
    return UiBridgeDescriptorReadResult(descriptor=descriptor, path=resolved_path)


def _validate_descriptor_compatibility(descriptor: UiBridgeDescriptorFile) -> None:
    application = UiBridgeApplication.current()
    if descriptor.bridge_protocol_version != application.protocol_version:
        raise ValueError(
            f"Unsupported UI bridge protocol version: {descriptor.bridge_protocol_version}"
        )
    application.endpoint_application.compatibility_with(descriptor.application).require_match()


def _validate_descriptor_file_path(path: Path) -> None:
    stat_result = path.stat()
    if not stat.S_ISREG(stat_result.st_mode):
        raise PermissionError("UI bridge descriptor must be a regular file.")
    platform_authority = AgentRuntimePlatform.current()
    if not platform_authority.supports_posix_permissions():
        return
    uid = platform_authority.current_user_id()
    if uid is None:
        return
    if stat_result.st_uid != uid:
        raise PermissionError("UI bridge descriptor is not owned by the current user.")
    if stat_result.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError("UI bridge descriptor must not be group/world accessible.")
    parent_mode = path.parent.stat().st_mode
    parent_is_sticky = bool(parent_mode & stat.S_ISVTX)
    if parent_mode & (stat.S_IWGRP | stat.S_IWOTH) and not parent_is_sticky:
        raise PermissionError(
            "UI bridge descriptor parent directory is writable by other users."
        )


def _validate_descriptor_process(descriptor: UiBridgeDescriptorFile) -> None:
    process_started_at_unix = AgentRuntimePlatform.process_started_at_unix(descriptor.pid)
    if process_started_at_unix is None:
        raise UiBridgeDescriptorProcessGoneError(descriptor.pid)
    if process_started_at_unix > descriptor.started_at_unix:
        raise UiBridgeDescriptorProcessIdentityError(
            pid=descriptor.pid,
            descriptor_started_at_unix=descriptor.started_at_unix,
            process_started_at_unix=process_started_at_unix,
        )


def _selected_descriptor_path() -> Path | None:
    configured = environ.get(UiBridgeApplication.current().descriptor_file_variable)
    if not configured:
        return None
    return AgentRuntimePlatform.resolved_path(configured)


def _process_advertised_descriptor_paths() -> tuple[Path, ...]:
    try:
        process_dirs = tuple(path for path in _PROC_ROOT.iterdir() if path.name.isdigit())
    except (FileNotFoundError, PermissionError, OSError):
        return ()
    prefix = f"{UiBridgeApplication.current().descriptor_file_variable}=".encode()
    paths: list[Path] = []
    for process_dir in process_dirs:
        try:
            payload = (process_dir / "environ").read_bytes()
        except (FileNotFoundError, PermissionError, ProcessLookupError, OSError):
            continue
        for entry in payload.split(b"\0"):
            if entry.startswith(prefix):
                value = entry.removeprefix(prefix)
                if value:
                    paths.append(Path(os.fsdecode(value)))
                break
    return tuple(dict.fromkeys(paths))


def _read_descriptor_results() -> tuple[UiBridgeDescriptorReadResult, ...]:
    selected_path = _selected_descriptor_path()
    if selected_path is not None:
        return (_read_bridge_descriptor(selected_path),)

    descriptor_paths: list[Path] = []
    for directory in ui_bridge_descriptor_dirs():
        if directory.exists():
            descriptor_paths.extend(sorted(directory.glob("ui_bridge_*.json")))
    descriptor_paths.extend(_process_advertised_descriptor_paths())

    results: list[UiBridgeDescriptorReadResult] = []
    for path in dict.fromkeys(
        AgentRuntimePlatform.resolved_path(path) for path in descriptor_paths
    ):
        result = _read_bridge_descriptor(path)
        if result.stale_process_descriptor:
            try:
                result.path.unlink()
            except OSError:
                pass
            continue
        results.append(result)
    return tuple(results)


def _live_descriptors() -> tuple[UiBridgeDescriptorFile, ...]:
    return tuple(
        result.descriptor
        for result in _read_descriptor_results()
        if result.descriptor and not result.errors
    )


def _descriptor_catalog() -> UiBridgeCatalog:
    descriptors: list[UiBridgeDescriptorSummary] = []
    errors: list[AgentError] = []
    for result in _read_descriptor_results():
        if result.descriptor and not result.errors:
            descriptors.append(result.descriptor.public_summary("live"))
            continue
        errors.extend(result.errors)
    return UiBridgeCatalog(
        schema_version=SCHEMA_VERSION,
        bridges=tuple(descriptors),
        errors=tuple(errors),
    )


def _connection_from_descriptor(
    descriptor: UiBridgeDescriptorFile,
    connection: UiBridgeConnectionSpec,
    status: str,
) -> UiBridgeConnectionResolution:
    return UiBridgeConnectionResolution.from_connection(
        descriptor.resolve_connection(connection),
        descriptor=UiBridgeDescriptorResolution(
            status=status,
            summaries=(descriptor.public_summary(status),),
        ),
    )


def _resolve_explicit_descriptor_file(
    path: Path,
    connection: UiBridgeConnectionSpec,
) -> UiBridgeConnectionResolution:
    result = _read_bridge_descriptor(path)
    descriptor = result.valid_descriptor()
    if descriptor is None:
        return UiBridgeConnectionResolution.from_connection(
            replace(connection, descriptor_file_path=str(result.path)),
            descriptor=UiBridgeDescriptorResolution(
                status="stale_ui_bridge_descriptor",
            ),
            errors=result.errors,
        )
    return _connection_from_descriptor(descriptor, connection, "ok")


def _resolve_descriptor_instance(
    bridge_instance_id: str,
    connection: UiBridgeConnectionSpec,
) -> UiBridgeConnectionResolution:
    live_descriptors = _live_descriptors()
    matches = tuple(
        descriptor
        for descriptor in live_descriptors
        if descriptor.bridge_instance_id == bridge_instance_id
    )
    if not matches:
        return UiBridgeConnectionResolution.from_connection(
            connection,
            descriptor=UiBridgeDescriptorResolution(
                status="ui_bridge_descriptor_not_found",
                summaries=tuple(
                    descriptor.public_summary("live") for descriptor in live_descriptors
                ),
            ),
            errors=(
                AgentError(
                    code="ui_bridge_descriptor_not_found",
                    message=f"No live UI bridge descriptor matches {bridge_instance_id!r}.",
                    hint=(
                        "Use one of the returned descriptors' bridge_instance_id "
                        "values, pass descriptor_file_path, or omit both when "
                        "exactly one live bridge is available."
                    ),
                ),
            ),
        )
    return _connection_from_descriptor(matches[0], connection, "ok")


def resolve_ui_bridge_connection(
    connection: UiBridgeConnectionSpec,
) -> UiBridgeConnectionResolution:
    """Resolve UI bridge descriptors without widening the general path policy."""
    if connection.descriptor_file_path is not None:
        return _resolve_explicit_descriptor_file(
            AgentRuntimePlatform.resolved_path(connection.descriptor_file_path),
            connection,
        )

    selected_descriptor_path = _selected_descriptor_path()
    if selected_descriptor_path is not None:
        return _resolve_explicit_descriptor_file(selected_descriptor_path, connection)

    if connection.bridge_instance_id is not None:
        return _resolve_descriptor_instance(connection.bridge_instance_id, connection)

    descriptors = _live_descriptors()
    if not descriptors:
        return UiBridgeConnectionResolution.from_connection(
            UiBridgeConnectionSpec.from_fields(
                overlay_dataclass_from_environment(
                    UiBridgeApplication.current().connection_environment()
                ),
                defaults=connection,
            ),
            descriptor=UiBridgeDescriptorResolution(),
        )
    if len(descriptors) == 1:
        return _connection_from_descriptor(descriptors[0], connection, "ok")
    return UiBridgeConnectionResolution.from_connection(
        connection,
        descriptor=UiBridgeDescriptorResolution(
            status="ambiguous_ui_bridge",
            summaries=tuple(descriptor.public_summary("live") for descriptor in descriptors),
        ),
        errors=(
            AgentError(
                code="ambiguous_ui_bridge",
                message="Multiple running UI bridge descriptors were found.",
                hint="Provide descriptor_file_path or bridge_instance_id.",
            ),
        ),
    )


def project_object_state_fields(
    query: UiObjectStateFieldListQuery,
    catalog: UiObjectStateScopeCatalog,
) -> UiObjectStateFieldListResult:
    """Project scope catalogs through an ObjectState field query."""
    matched_scopes: list[UiObjectStateFieldScopeProjection] = []
    matched_field_count = 0
    returned_field_count = 0
    source_truncated = False
    remaining_offset = query.field_offset
    requested_field_paths = set(query.field_paths)
    requested_scope_ids = set(query.scope_ids)
    contains_terms = query.contains_terms

    for scope in catalog.scopes:
        scope_id = scope.identity.object_state_scope_id
        if requested_scope_ids and scope_id not in requested_scope_ids:
            continue
        if scope.field_page and scope.field_page.truncated:
            source_truncated = True
        field_paths = tuple(field.address.field_path for field in scope.fields)
        container_field_paths = frozenset(
            fp
            for fp in field_paths
            if any(
                DottedFieldPath(fp).contains_path(other_path)
                for other_path in field_paths
                if other_path != fp
            )
        )
        fields: list[UiObjectStateFieldProjection] = []
        for field in scope.fields:
            field_path = field.address.field_path
            exact_field_match = field_path in requested_field_paths
            if requested_field_paths and not exact_field_match:
                continue
            if contains_terms and not any(
                term in field_path.lower() for term in contains_terms
            ):
                continue
            if _is_excluded_container_field(query, field_path, exact_field_match, container_field_paths):
                continue
            if not query.include_clean_fields and not SemanticFields.matches(field):
                continue
            if not query.field_filter.matches(field):
                continue
            matched_field_count += 1
            if remaining_offset:
                remaining_offset -= 1
                continue
            if query.return_limit and returned_field_count >= query.return_limit:
                continue
            fields.append(_project_field(query, field))
            returned_field_count += 1
        if fields:
            matched_scopes.append(
                UiObjectStateFieldScopeProjection(
                    scope_id=scope_id,
                    object_type=scope.object_type,
                    dirty_field_count=scope.dirty_field_count,
                    signature_diff_field_count=scope.signature_diff_field_count,
                    has_unsaved_changes=scope.has_unsaved_changes,
                    has_default_overrides=scope.has_default_overrides,
                    fields=tuple(fields),
                )
            )

    next_offset = None
    if matched_field_count > query.field_offset + returned_field_count:
        next_offset = query.field_offset + returned_field_count

    return UiObjectStateFieldListResult(
        schema_version=SCHEMA_VERSION,
        object_state_token=catalog.object_state_token,
        current_branch=catalog.current_branch,
        current_snapshot_index=catalog.current_snapshot_index,
        requested_scope_ids=query.scope_ids,
        field_paths=query.field_paths,
        field_path_contains=query.field_path_contains,
        field_filter=query.field_filter,
        include_container_fields=query.include_container_fields,
        matched_scope_count=len(matched_scopes),
        matched_field_count=matched_field_count,
        returned_field_count=returned_field_count,
        field_limit=query.field_limit,
        field_offset=query.field_offset,
        next_offset=next_offset,
        truncated=(
            source_truncated or matched_field_count > query.field_offset + returned_field_count
        ),
        scopes=tuple(matched_scopes),
        errors=catalog.errors,
        warnings=catalog.warnings,
    )


def _is_excluded_container_field(
    query: UiObjectStateFieldListQuery,
    field_path: str,
    exact_field_match: bool,
    container_field_paths: set[str] | frozenset[str],
) -> bool:
    if query.include_container_fields or exact_field_match:
        return False
    return field_path in container_field_paths


def _project_field(
    query: UiObjectStateFieldListQuery,
    field: UiObjectStateFieldSummary,
) -> UiObjectStateFieldProjection:
    return project_dataclass(
        UiObjectStateFieldProjection,
        field,
        field_path=field.address.field_path,
        raw_value=_compact_value(query, field.raw_value),
        resolved_value=_compact_value(query, field.resolved_value),
    )


def _compact_value(
    query: UiObjectStateFieldListQuery,
    value: JsonValue | None,
) -> JsonValue | None:
    if isinstance(value, str) and len(value) > query.max_value_chars:
        return {
            "type": "str",
            "length": len(value),
            "truncated": True,
            "preview": value[: query.max_value_chars],
        }
    if isinstance(value, (list, tuple)) and len(value) > query.max_value_items:
        return {
            "type": "sequence",
            "length": len(value),
            "truncated": True,
            "preview": tuple(value[: query.max_value_items]),
        }
    if isinstance(value, Mapping) and len(value) > query.max_value_items:
        preview = tuple(value.items())[: query.max_value_items]
        return {
            "type": "mapping",
            "length": len(value),
            "truncated": True,
            "preview": {str(key): item for key, item in preview},
        }
    return value


class ZMQUiBridgeGateway:
    """Gateway that connects agent services to a running UI bridge over ZMQ."""

    def invoke(
        self,
        connection: UiBridgeConnectionSpec,
        operation: type[UiBridgeOperation],
        request,
    ):
        return dataclass_from_mapping(
            operation.result_type,
            self._request(connection, operation, request),
        )

    def _request(
        self,
        connection: UiBridgeConnectionSpec,
        operation: type[UiBridgeOperation],
        request=None,
    ) -> JsonObject:
        if not connection.port:
            raise UiBridgeGatewayUnavailableError
        operation.validate_request(request)

        envelope = UiBridgeRequestEnvelope(
            schema_version=SCHEMA_VERSION,
            bridge_protocol_version=UiBridgeApplication.current().protocol_version,
            application=UiBridgeApplication.current().endpoint_application,
            request_id=str(uuid.uuid4()),
            operation=operation.require_name(),
            auth_token=connection.auth_token,
            payload=self._payload_object(request),
        )
        response_payload = self._send(connection, self._payload_object(envelope))
        response = dataclass_from_mapping(
            UiBridgeResponseEnvelope,
            response_payload,
        )
        self._validate_response(envelope, response)
        if not response.ok:
            raise UiBridgeGatewayResponseError(response.errors)
        return response.payload

    def _send(
        self,
        connection: UiBridgeConnectionSpec,
        request_payload: JsonObject,
    ) -> JsonObject:
        import zmq

        context = zmq.Context.instance()
        socket = context.socket(zmq.REQ)
        timeout_ms = min(
            max(connection.timeout_ms, UI_BRIDGE_CONTROL_TIMEOUT_MIN_MS),
            UI_BRIDGE_CONTROL_TIMEOUT_MAX_MS,
        )
        request_operation = self._request_operation(request_payload)
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.RCVTIMEO, timeout_ms)
        socket.setsockopt(zmq.SNDTIMEO, timeout_ms)
        try:
            socket.connect(connection.zmq_data_url(UiBridgeApplication.current().transport_config))
            socket.send_json(request_payload)
            response = socket.recv_json()
        except zmq.Again as exc:
            raise UiBridgeGatewayTimeoutError(
                operation=request_operation,
                timeout_ms=timeout_ms,
            ) from exc
        finally:
            socket.close(linger=0)
        if not isinstance(response, Mapping):
            raise TypeError(
                f"UI bridge response must be a JSON object, got {type(response).__name__}"
            )
        return dict(response)

    @staticmethod
    def _request_operation(request_payload: JsonObject) -> str:
        if "operation" not in request_payload:
            raise ValueError("UI bridge request payload missing required field 'operation'.")
        operation = request_payload["operation"]
        if not isinstance(operation, str):
            raise TypeError("UI bridge request payload field 'operation' must be a string.")
        return operation

    @staticmethod
    def _payload_object(payload) -> JsonObject:
        if payload is None:
            return {}
        json_payload = to_jsonable(payload)
        if not isinstance(json_payload, Mapping):
            raise TypeError(
                f"UI bridge request payload must serialize to a JSON object, "
                f"got {type(json_payload).__name__}"
            )
        return json_payload

    @staticmethod
    def _validate_response(
        request: UiBridgeRequestEnvelope,
        response: UiBridgeResponseEnvelope,
    ) -> None:
        if response.schema_version != SCHEMA_VERSION:
            raise ValueError(f"Unsupported agent schema version: {response.schema_version}")
        application = UiBridgeApplication.current()
        if response.bridge_protocol_version != application.protocol_version:
            raise ValueError(
                f"Unsupported UI bridge protocol version: {response.bridge_protocol_version}"
            )
        application.endpoint_application.compatibility_with(response.application).require_match()
        if response.request_id != request.request_id:
            raise ValueError("UI bridge response request_id does not match request.")


class UiBridgeService:
    """Run UI-bridge operations against the running UI an agent names."""

    def __init__(
        self,
        gateway: ZMQUiBridgeGateway | None = None,
        path_policy: UiBridgeOutputPathPolicy | None = None,
    ) -> None:
        if gateway is None:
            gateway = ZMQUiBridgeGateway()
        self.gateway = gateway
        self.path_policy = path_policy or UiBridgeApplication.current().output_path_policy()

    def invoke(
        self,
        operation: type[UiBridgeOperation],
        request=None,
        connection: UiBridgeConnectionSpec = DEFAULT_UI_BRIDGE_CONNECTION_SPEC,
    ):
        """Run one operation; failures come back as the operation's own result."""
        return operation.respond(self, connection, request)

    def resolve(self, connection: UiBridgeConnectionSpec) -> UiBridgeConnectionResolution:
        return resolve_ui_bridge_connection(connection)

    def connection_from_args(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        transport_mode: TransportMode | None = None,
        timeout_ms: int | None = None,
        auth_token: str | None = None,
        descriptor_file_path: str | None = None,
        bridge_instance_id: str | None = None,
        persistent: bool | None = None,
    ) -> UiBridgeConnectionSpec:
        return self.connection_from_fields(
            UiBridgeConnectionFields(
                host=host,
                port=port,
                transport_mode=transport_mode,
                persistent=persistent,
                timeout_ms=timeout_ms,
                auth_token=auth_token,
                descriptor_file_path=descriptor_file_path,
                bridge_instance_id=bridge_instance_id,
            )
        )

    def connection_from_fields(
        self,
        fields: UiBridgeConnectionFields,
    ) -> UiBridgeConnectionSpec:
        return UiBridgeConnectionSpec.from_fields(
            fields,
            defaults=DEFAULT_UI_BRIDGE_CONNECTION_SPEC,
        )

    def list_bridges(self) -> UiBridgeCatalog:
        return _descriptor_catalog()
