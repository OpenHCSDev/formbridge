"""Toolkit-neutral remote FormGen studio service and push observation views.

Lets any FormGen application (``openhcs``, ``arraypipe``, ``personal-model``,
``dqdock``, ``toad``) serve its live ``ObjectState`` configuration, source-code
round-trip, execution lifecycle, and ``TransferPayload`` ND-array frames over
``zmqruntime.remote_access`` (``LocalServiceAccess`` in-process or
``RemoteServiceAccess`` + ``ObservationService`` over HTTPS/Tailnet/WebSocket)
using ``FieldCodec``'s generic MRO-derived encoding, decoding, and JSON Schema.
"""

from __future__ import annotations

import dataclasses
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Generic, TypeVar

from metaclass_registry.mro_dispatch import MroDispatch, handles
from objectstate import ObjectState
from objectstate.config import get_base_config_type, set_base_config_type
from objectstate.inspection import FieldInspection
from python_introspect.choices import AnnotationChoices
from python_introspect.field_label import FieldLabel
from python_introspect.nominal import (
    DeclaredRecord,
    FieldCodec,
    JsonValue,
    MalformedRecord,
    ViewName,
)
from zmqruntime.remote_access import (
    ConcurrentObservationRead,
    InMemoryObservationBackend,
    LocalServiceAccess,
    MutationServiceRequest,
    ObservationReadAnswer,
    ObservationService,
    ReadServiceRequest,
    RemoteCallFailedError,
    SerialObservationRead,
    ServiceAccess,
    ServiceRequest,
    ServiceResultRecord,
)
from zmqruntime.transfer import RemoteStreamTransferPayload, TransferPayload

_ConfigT = TypeVar("_ConfigT")
_EMPTY_METADATA: Mapping[str, JsonValue] = MappingProxyType({})
_EMPTY_CHANNEL_METADATA: Mapping[str, Mapping[str, JsonValue]] = MappingProxyType({})
_EMPTY_METRICS: Mapping[str, float] = MappingProxyType({})


class StudioFormObservationView(ViewName, declared_name="studio.form"):
    """View-scoped push channel for ``StudioFormStateResult`` snapshots."""


class StudioRunObservationView(ViewName, declared_name="studio.run"):
    """View-scoped push channel for ``StudioRunStatusResult`` snapshots."""


class StudioFramesObservationView(ViewName, declared_name="studio.frames"):
    """View-scoped push channel for ``StudioFrameBatchResult`` ND-array stream frames."""


class StudioRunPhase(StrEnum):
    """Execution lifecycle phase for remote or local FormGen runs."""

    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class StudioFieldProjection(DeclaredRecord):
    """Generic ``FieldCodec``-derived schema and value projection of one ``ObjectState`` field."""

    field_path: str
    label: str
    value_schema: dict[str, JsonValue]
    value: JsonValue
    default_value: JsonValue = None
    has_default: bool = False
    dirty: bool = False
    description: str = ""


@dataclass(frozen=True)
class StudioFormStateResult(ServiceResultRecord):
    """Complete snapshot of a FormGen ``ObjectState`` form and its code projection."""

    revision: int
    title: str
    type_qualname: str
    config_wire: dict[str, JsonValue] = field(default_factory=dict)
    fields: tuple[StudioFieldProjection, ...] = ()
    source_code: str = ""
    dirty_paths: tuple[str, ...] = ()
    validation_error: str = ""


@dataclass(frozen=True)
class StudioRunStatusResult(ServiceResultRecord):
    """Execution telemetry and status snapshot for a FormGen studio session."""

    revision: int
    run_id: str = ""
    phase: StudioRunPhase = StudioRunPhase.IDLE
    progress_fraction: float = 0.0
    status_line: str = "Idle"
    metrics: dict[str, float] = field(default_factory=dict)
    log_tail: str = ""
    error_detail: str = ""


@dataclass(frozen=True)
class StudioChannelFrame(DeclaredRecord):
    """One named ND-array ``TransferPayload`` channel inside a live frame batch."""

    channel: str
    transfer: TransferPayload
    metadata: dict[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True)
class StudioFrameBatchResult(ServiceResultRecord):
    """Coalesced batch of named ND-array channels streamed from an active studio run."""

    revision: int
    run_id: str = ""
    step_label: str = ""
    channels: tuple[StudioChannelFrame, ...] = ()


@dataclass(frozen=True)
class StudioGetFormReadRequest(ReadServiceRequest[StudioFormStateResult]):
    """Idempotent read of the current FormGen ``ObjectState`` snapshot."""

    include_source: bool = True


@dataclass(frozen=True)
class StudioMutateFieldsRequest(MutationServiceRequest[StudioFormStateResult]):
    """Apply dotted-path field edits to the active FormGen ``ObjectState``."""

    updates: dict[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True)
class StudioResetFieldsRequest(MutationServiceRequest[StudioFormStateResult]):
    """Reset specified ``field_paths`` (or all parameters when empty) on ``ObjectState``."""

    field_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class StudioApplySourceRequest(MutationServiceRequest[StudioFormStateResult]):
    """Parse ``source_code`` into a domain config instance and rebind ``ObjectState``."""

    source_code: str


@dataclass(frozen=True)
class StudioGetRunReadRequest(ReadServiceRequest[StudioRunStatusResult]):
    """Idempotent read of the latest run telemetry snapshot."""

    include_logs: bool = True


@dataclass(frozen=True)
class StudioStartRunRequest(MutationServiceRequest[StudioRunStatusResult]):
    """Start execution using the current validated ``ObjectState`` object."""

    run_label: str = ""


@dataclass(frozen=True)
class StudioCancelRunRequest(MutationServiceRequest[StudioRunStatusResult]):
    """Cancel the active studio run."""

    run_id: str = ""


@dataclass(frozen=True)
class StudioGetFramesReadRequest(ReadServiceRequest[StudioFrameBatchResult]):
    """Idempotent read of the latest streamed ND-array frame batch."""

    channel_filter: tuple[str, ...] = ()


class StudioSourceCodec(ABC, Generic[_ConfigT]):
    """Nominal source-code serializer/parser for a FormGen studio configuration."""

    @abstractmethod
    def render(self, config: _ConfigT) -> str:
        """Render ``config`` into human-editable source text."""

    @abstractmethod
    def parse(self, source_code: str, config_type: type[_ConfigT]) -> _ConfigT:
        """Parse ``source_code`` back into a validated ``_ConfigT`` instance."""


class WireJsonStudioSourceCodec(StudioSourceCodec[_ConfigT]):
    """Default ``FieldCodec`` JSON source projection requiring zero ``exec``."""

    def render(self, config: _ConfigT) -> str:
        return FieldCodec.compact(FieldCodec.encode(config, type(config)))

    def parse(self, source_code: str, config_type: type[_ConfigT]) -> _ConfigT:
        parsed = FieldCodec.parse(source_code.encode("utf-8"))
        return FieldCodec.decode(config_type, parsed)


class StudioRunController(ABC, Generic[_ConfigT]):
    """Nominal execution lifecycle owner driven by ``FormGenRemoteService``."""

    @abstractmethod
    def start(
        self,
        config: _ConfigT,
        service: FormGenRemoteService[_ConfigT],
        *,
        run_label: str = "",
    ) -> StudioRunStatusResult:
        """Launch execution for ``config`` and publish initial run status."""

    @abstractmethod
    def cancel(
        self,
        run_id: str,
        service: FormGenRemoteService[_ConfigT],
    ) -> StudioRunStatusResult:
        """Cancel ``run_id`` (or active run) and publish updated status."""


class IdleStudioRunController(StudioRunController[_ConfigT]):
    """Default read/edit-only run controller when no execution engine is attached."""

    def start(
        self,
        config: _ConfigT,
        service: FormGenRemoteService[_ConfigT],
        *,
        run_label: str = "",
    ) -> StudioRunStatusResult:
        del config, service, run_label
        raise RemoteCallFailedError("This FormGen studio endpoint is configured for form editing only.")

    def cancel(
        self,
        run_id: str,
        service: FormGenRemoteService[_ConfigT],
    ) -> StudioRunStatusResult:
        del run_id
        return service.current_run_status()


@dataclass(frozen=True)
class CallableStudioRunController(StudioRunController[_ConfigT]):
    """Execution controller delegating start/cancel to application-owned callables."""

    start_fn: Callable[[_ConfigT, FormGenRemoteService[_ConfigT], str], StudioRunStatusResult]
    cancel_fn: Callable[[str, FormGenRemoteService[_ConfigT]], StudioRunStatusResult]

    def start(
        self,
        config: _ConfigT,
        service: FormGenRemoteService[_ConfigT],
        *,
        run_label: str = "",
    ) -> StudioRunStatusResult:
        return self.start_fn(config, service, run_label)

    def cancel(
        self,
        run_id: str,
        service: FormGenRemoteService[_ConfigT],
    ) -> StudioRunStatusResult:
        return self.cancel_fn(run_id, service)


def _ensure_object_state_base(config_type: type) -> None:
    try:
        get_base_config_type()
    except RuntimeError:
        set_base_config_type(config_type)


def _resolve_field_annotation(state: ObjectState, path: str, current_value: object) -> object:
    owner_type = state.type_for_path(path)
    leaf_name = path.rpartition(".")[2] or path
    if owner_type:
        for name, annotation in FieldCodec.field_types(owner_type):
            if name == leaf_name:
                return annotation
    return type(current_value)


def _humanize_field_path(field_path: str) -> str:
    leaf = field_path.rpartition(".")[2] or field_path
    return leaf.replace("_", " ").strip().title()


class FormGenRemoteService(MroDispatch, InMemoryObservationBackend, Generic[_ConfigT]):
    """Generic Rung-5 remote FormGen service & push ``ObservationBackend`` over ``ObjectState``."""

    def __init__(
        self,
        config_instance: _ConfigT,
        *,
        title: str = "",
        scope_id: str = "studio_root",
        source_codec: StudioSourceCodec[_ConfigT] = WireJsonStudioSourceCodec(),
        run_controller: StudioRunController[_ConfigT] = IdleStudioRunController(),
    ) -> None:
        super().__init__()
        self._lock = threading.RLock()
        self._config_type: type[_ConfigT] = type(config_instance)
        self._title = title or self._config_type.__name__
        _ensure_object_state_base(self._config_type)
        self._object_state = ObjectState(config_instance, scope_id=scope_id)
        self._source_codec = source_codec
        self._run_controller = run_controller
        self._validation_error = ""
        self._form_revision = 0
        self._run_status = StudioRunStatusResult(revision=0)
        self._frame_batch = StudioFrameBatchResult(revision=0)
        self._publish_form_locked()
        self._publish_run_locked(self._run_status)
        self._publish_frames_locked(self._frame_batch)

    @property
    def object_state(self) -> ObjectState:
        return self._object_state

    @property
    def config_type(self) -> type[_ConfigT]:
        return self._config_type

    @property
    def title(self) -> str:
        return self._title

    def current_config(self) -> _ConfigT:
        with self._lock:
            resolved: _ConfigT = self._object_state.to_object()
            return resolved

    def current_run_status(self) -> StudioRunStatusResult:
        with self._lock:
            return self._run_status

    def current_frame_batch(self) -> StudioFrameBatchResult:
        with self._lock:
            return self._frame_batch

    def observation_service(self) -> ObservationService:
        """Create an ``ObservationService`` streaming ``studio.{form,run,frames}`` from this backend."""
        return ObservationService(self)

    def local_access(self) -> LocalServiceAccess:
        """Return a location-transparent ``LocalServiceAccess`` bound to this service."""
        return LocalServiceAccess(self.dispatch_request)

    def dispatch_request(
        self,
        request: ServiceRequest[ServiceResultRecord],
    ) -> ServiceResultRecord:
        handler = type(self).handler_for(type(request))
        result: ServiceResultRecord = handler(self, request)
        return result

    def _project_fields_locked(self) -> tuple[StudioFieldProjection, ...]:
        descriptions = self._object_state.parameter_descriptions
        saved_obj = self._object_state.saved_object
        projections: list[StudioFieldProjection] = []
        for path in sorted(self._object_state.get_current_values()):
            insp = FieldInspection.of(self._object_state, path)
            declared_type = _resolve_field_annotation(self._object_state, path, insp.raw_value)
            has_top_default = "." not in path and hasattr(saved_obj, path)
            default_raw = getattr(saved_obj, path) if has_top_default else insp.raw_value
            projections.append(
                StudioFieldProjection(
                    field_path=path,
                    label=_humanize_field_path(path),
                    value_schema=FieldCodec.value_schema(declared_type),
                    value=FieldCodec.encode(insp.raw_value, declared_type),
                    default_value=FieldCodec.encode(default_raw, declared_type),
                    has_default=has_top_default,
                    dirty=bool(insp.dirty),
                    description=str(descriptions.get(path, "")),
                )
            )
        return tuple(projections)

    def _snapshot_form_locked(self, *, include_source: bool = True) -> StudioFormStateResult:
        current_obj: _ConfigT = self._object_state.to_object()
        wire_dict = FieldCodec.encode_record(current_obj)
        source_text = self._source_codec.render(current_obj) if include_source else ""
        return StudioFormStateResult(
            revision=self._form_revision,
            title=self._title,
            type_qualname=f"{self._config_type.__module__}.{self._config_type.__qualname__}",
            config_wire=wire_dict,
            fields=self._project_fields_locked(),
            source_code=source_text,
            dirty_paths=tuple(sorted(self._object_state.dirty_fields)),
            validation_error=self._validation_error,
        )

    def _publish_form_locked(self) -> StudioFormStateResult:
        self._form_revision += 1
        snap = self._snapshot_form_locked(include_source=True)
        self.publish_view(
            str(StudioFormObservationView.selection_key()),
            FieldCodec.encode_record(snap),
        )
        return snap

    def _publish_run_locked(self, status: StudioRunStatusResult) -> StudioRunStatusResult:
        self._run_status = status
        self.publish_view(
            str(StudioRunObservationView.selection_key()),
            FieldCodec.encode_record(status),
        )
        return status

    def _publish_frames_locked(self, batch: StudioFrameBatchResult) -> StudioFrameBatchResult:
        self._frame_batch = batch
        self.publish_view(
            str(StudioFramesObservationView.selection_key()),
            FieldCodec.encode_record(batch),
        )
        return batch

    def publish_run_status(
        self,
        *,
        run_id: str,
        phase: StudioRunPhase,
        progress_fraction: float = 0.0,
        status_line: str = "",
        metrics: Mapping[str, float] = _EMPTY_METRICS,
        log_tail: str = "",
        error_detail: str = "",
    ) -> StudioRunStatusResult:
        """Publish updated run progress/telemetry to all connected local and remote observers."""
        with self._lock:
            next_rev = self._run_status.revision + 1
            resolved_metrics = dict(metrics) if metrics else dict(self._run_status.metrics)
            status = StudioRunStatusResult(
                revision=next_rev,
                run_id=run_id,
                phase=phase,
                progress_fraction=progress_fraction,
                status_line=status_line or phase.value,
                metrics=resolved_metrics,
                log_tail=log_tail,
                error_detail=error_detail,
            )
            return self._publish_run_locked(status)

    def publish_transfer_channels(
        self,
        channels: Mapping[str, TransferPayload],
        *,
        run_id: str = "",
        step_label: str = "",
        channel_metadata: Mapping[str, Mapping[str, JsonValue]] = _EMPTY_CHANNEL_METADATA,
    ) -> StudioFrameBatchResult:
        """Publish pre-packed ``TransferPayload`` channels (SHM or ``RemoteStreamTransferPayload``)."""
        with self._lock:
            next_rev = self._frame_batch.revision + 1
            entries = tuple(
                StudioChannelFrame(
                    channel=name,
                    transfer=payload,
                    metadata=dict(channel_metadata[name]) if name in channel_metadata else {},
                )
                for name, payload in channels.items()
            )
            batch = StudioFrameBatchResult(
                revision=next_rev,
                run_id=run_id or self._run_status.run_id,
                step_label=step_label,
                channels=entries,
            )
            return self._publish_frames_locked(batch)

    def publish_frames(
        self,
        arrays: Mapping[str, object],
        *,
        run_id: str = "",
        step_label: str = "",
        metadata: Mapping[str, JsonValue] = _EMPTY_METADATA,
    ) -> StudioFrameBatchResult:
        """Compress & frame ND arrays into ``RemoteStreamTransferPayload`` channels and push to observers."""
        packed = {
            name: RemoteStreamTransferPayload.from_array(arr)
            for name, arr in arrays.items()
        }
        meta_by_channel = {name: dict(metadata) for name in packed}
        return self.publish_transfer_channels(
            packed,
            run_id=run_id,
            step_label=step_label,
            channel_metadata=meta_by_channel,
        )

    def _dispatch_rpc_observation_read(
        self,
        request_id: int,
        query_name: str,
        parameters: Mapping[str, JsonValue],
    ) -> ObservationReadAnswer:
        request_cls = ServiceRequest.declared_members()[query_name]
        decoded_req: ServiceRequest[ServiceResultRecord] = FieldCodec.decode(
            request_cls,
            dict(parameters),
        )
        outcome = self.dispatch_request(decoded_req)
        return ObservationReadAnswer(
            request_id=request_id,
            payload=FieldCodec.encode_record(outcome),
        )

    def answer_serial_read(self, request: SerialObservationRead) -> ObservationReadAnswer:
        if request.query_name in ServiceRequest.declared_members():
            return self._dispatch_rpc_observation_read(
                request.request_id,
                request.query_name,
                request.parameters,
            )
        return super().answer_serial_read(request)

    async def answer_concurrent_read(self, request: ConcurrentObservationRead) -> ObservationReadAnswer:
        if request.query_name in ServiceRequest.declared_members():
            return self._dispatch_rpc_observation_read(
                request.request_id,
                request.query_name,
                request.parameters,
            )
        return await super().answer_concurrent_read(request)

    @handles(StudioGetFormReadRequest)
    def handle_get_form(self, request: StudioGetFormReadRequest) -> StudioFormStateResult:
        with self._lock:
            return self._snapshot_form_locked(include_source=request.include_source)

    @handles(StudioMutateFieldsRequest)
    def handle_mutate_fields(self, request: StudioMutateFieldsRequest) -> StudioFormStateResult:
        with self._lock:
            known_fields = self._object_state.get_current_values()
            try:
                for path, wire_val in request.updates.items():
                    if path not in known_fields:
                        raise RemoteCallFailedError(f"Unknown form parameter path: {path!r}")
                    declared_type = _resolve_field_annotation(self._object_state, path, known_fields[path])
                    coerced = FieldCodec.decode(declared_type, wire_val)
                    self._object_state.update_parameter(path, coerced)
                self._object_state.to_object()
                self._validation_error = ""
            except RemoteCallFailedError:
                raise
            except (MalformedRecord, TypeError, ValueError) as exc:
                self._validation_error = str(exc)
                raise RemoteCallFailedError(self._validation_error) from exc
            return self._publish_form_locked()

    @handles(StudioResetFieldsRequest)
    def handle_reset_fields(self, request: StudioResetFieldsRequest) -> StudioFormStateResult:
        with self._lock:
            if request.field_paths:
                for path in request.field_paths:
                    self._object_state.reset_parameter(path)
            else:
                self._object_state.reset_all_parameters()
            self._validation_error = ""
            return self._publish_form_locked()

    @handles(StudioApplySourceRequest)
    def handle_apply_source(self, request: StudioApplySourceRequest) -> StudioFormStateResult:
        with self._lock:
            try:
                parsed_config = self._source_codec.parse(request.source_code, self._config_type)
                self._object_state.update_object_instance(parsed_config)
                self._validation_error = ""
            except (MalformedRecord, TypeError, ValueError, SyntaxError) as exc:
                self._validation_error = str(exc)
                raise RemoteCallFailedError(self._validation_error) from exc
            return self._publish_form_locked()

    @handles(StudioGetRunReadRequest)
    def handle_get_run(self, request: StudioGetRunReadRequest) -> StudioRunStatusResult:
        with self._lock:
            if request.include_logs:
                return self._run_status
            return dataclasses.replace(self._run_status, log_tail="")

    @handles(StudioStartRunRequest)
    def handle_start_run(self, request: StudioStartRunRequest) -> StudioRunStatusResult:
        config_snapshot = self.current_config()
        status = self._run_controller.start(
            config_snapshot,
            self,
            run_label=request.run_label,
        )
        with self._lock:
            return self._publish_run_locked(status)

    @handles(StudioCancelRunRequest)
    def handle_cancel_run(self, request: StudioCancelRunRequest) -> StudioRunStatusResult:
        target_id = request.run_id or self.current_run_status().run_id
        status = self._run_controller.cancel(target_id, self)
        with self._lock:
            return self._publish_run_locked(status)

    @handles(StudioGetFramesReadRequest)
    def handle_get_frames(self, request: StudioGetFramesReadRequest) -> StudioFrameBatchResult:
        with self._lock:
            if not request.channel_filter:
                return self._frame_batch
            allowed = frozenset(request.channel_filter)
            filtered = tuple(ch for ch in self._frame_batch.channels if ch.channel in allowed)
            return dataclasses.replace(self._frame_batch, channels=filtered)


class FormGenRemoteClient:
    """Location-transparent thin client driving any ``FormGenRemoteService`` over ``ServiceAccess``."""

    def __init__(self, access: ServiceAccess) -> None:
        self._access = access

    @property
    def access(self) -> ServiceAccess:
        return self._access

    def get_form(self, *, include_source: bool = True) -> StudioFormStateResult:
        return self._access.call(StudioGetFormReadRequest(include_source=include_source))

    def mutate_fields(self, updates: Mapping[str, JsonValue]) -> StudioFormStateResult:
        return self._access.call(StudioMutateFieldsRequest(updates=dict(updates)))

    def reset_fields(self, field_paths: tuple[str, ...] = ()) -> StudioFormStateResult:
        return self._access.call(StudioResetFieldsRequest(field_paths=field_paths))

    def apply_source(self, source_code: str) -> StudioFormStateResult:
        return self._access.call(StudioApplySourceRequest(source_code=source_code))

    def get_run(self, *, include_logs: bool = True) -> StudioRunStatusResult:
        return self._access.call(StudioGetRunReadRequest(include_logs=include_logs))

    def start_run(self, *, run_label: str = "") -> StudioRunStatusResult:
        return self._access.call(StudioStartRunRequest(run_label=run_label))

    def cancel_run(self, *, run_id: str = "") -> StudioRunStatusResult:
        return self._access.call(StudioCancelRunRequest(run_id=run_id))

    def get_frames(self, *, channel_filter: tuple[str, ...] = ()) -> StudioFrameBatchResult:
        return self._access.call(StudioGetFramesReadRequest(channel_filter=channel_filter))

    def decode_typed_config(
        self,
        config_type: type[_ConfigT],
        snapshot: StudioFormStateResult,
    ) -> _ConfigT:
        return FieldCodec.decode(config_type, snapshot.config_wire)

    def fetch_typed_config(self, config_type: type[_ConfigT]) -> _ConfigT:
        return self.decode_typed_config(config_type, self.get_form(include_source=False))

    def bind_typed_object_state(
        self,
        config_type: type[_ConfigT],
        *,
        scope_id: str = "remote_typed_studio",
    ) -> tuple[ObjectState, StudioFormStateResult]:
        """Materialize a local ``ObjectState`` wrapping the shared domain ``config_type``."""
        snap = self.get_form(include_source=True)
        decoded = self.decode_typed_config(config_type, snap)
        _ensure_object_state_base(config_type)
        return (ObjectState(decoded, scope_id=scope_id), snap)




@dataclass(frozen=True)
class SchemaEnumChoices(AnnotationChoices):
    """Finite string choice set projected from a remote JSON Schema ``enum``."""

    values: tuple[str, ...]

    def choices(self) -> tuple[object, ...]:
        return self.values


@dataclass(frozen=True)
class UnpairedStudioPlaceholder(DeclaredRecord):
    """Minimal placeholder record displayed before a thin client pairs with a remote Studio host."""

    remote_status: str = "Select or paste a remote Studio host profile above."


def _display_label_for_projection(proj: StudioFieldProjection) -> str:
    if "." not in proj.field_path:
        return proj.label
    prefix = proj.field_path.rpartition(".")[0].replace(".", " / ").replace("_", " ").strip().title()
    return f"{prefix} · {proj.label}" if prefix else proj.label


def _unwrap_nullable_schema(schema: Mapping[str, JsonValue]) -> tuple[Mapping[str, JsonValue], bool]:
    for key in ("anyOf", "oneOf"):
        alts = schema.get(key)
        if not isinstance(alts, list) or len(alts) != 2:
            continue
        dict_alts = [a for a in alts if isinstance(a, dict)]
        if len(dict_alts) != 2:
            continue
        null_branches = [a for a in dict_alts if a.get("type") == "null"]
        non_null = [a for a in dict_alts if a.get("type") != "null"]
        if len(null_branches) == 1 and len(non_null) == 1:
            return (non_null[0], True)
    return (schema, False)


def _schema_scalar_type_and_default(
    proj: StudioFieldProjection,
) -> tuple[object, object] | None:
    """Map a scalar/enum ``StudioFieldProjection`` to ``(python_annotation, coerced_value)``."""
    from typing import Annotated

    core_schema, allows_none = _unwrap_nullable_schema(proj.value_schema)
    raw_val = proj.value
    label = FieldLabel(_display_label_for_projection(proj))

    enum_vals = core_schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals and all(isinstance(x, str) for x in enum_vals):
        choices = SchemaEnumChoices(tuple(enum_vals))
        if allows_none:
            coerced_opt = raw_val if isinstance(raw_val, str) and raw_val in enum_vals else None
            return (Annotated[str | None, label, choices], coerced_opt)
        coerced = raw_val if isinstance(raw_val, str) and raw_val in enum_vals else enum_vals[0]
        return (Annotated[str, label, choices], coerced)

    kind = core_schema.get("type")
    if kind == "boolean":
        if allows_none:
            val_b = raw_val if isinstance(raw_val, bool) else None
            return (Annotated[bool | None, label], val_b)
        return (Annotated[bool, label], bool(raw_val))
    if kind == "integer":
        if allows_none and raw_val is None:
            return (Annotated[int | None, label], None)
        val_i = int(raw_val) if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool) else 0
        return (Annotated[int | None, label] if allows_none else Annotated[int, label], val_i)
    if kind == "number":
        if allows_none and raw_val is None:
            return (Annotated[float | None, label], None)
        val_f = float(raw_val) if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool) else 0.0
        return (Annotated[float | None, label] if allows_none else Annotated[float, label], val_f)
    if kind == "string":
        if allows_none and raw_val is None:
            return (Annotated[str | None, label], None)
        val_s = str(raw_val) if raw_val is not None else ""
        return (Annotated[str | None, label] if allows_none else Annotated[str, label], val_s)
    return None


def synthesize_schema_config(
    snapshot: StudioFormStateResult,
) -> tuple[type[DeclaredRecord], DeclaredRecord, dict[str, str]]:
    """Synthesize a nominal ``DeclaredRecord`` dataclass from a remote ``StudioFormStateResult``."""
    from dataclasses import field as dc_field, make_dataclass

    spec_fields: list[tuple[str, object, object]] = []
    attr_to_path: dict[str, str] = {}
    values: dict[str, object] = {}

    for idx, proj in enumerate(snapshot.fields):
        mapped = _schema_scalar_type_and_default(proj)
        if mapped is None:
            continue
        ann, coerced = mapped
        clean = "".join(ch if ch.isalnum() else "_" for ch in proj.field_path).strip("_")
        attr_name = (
            clean
            if clean and clean[0].isalpha() and clean not in attr_to_path
            else f"param_{idx}_{clean or 'field'}"
        )
        attr_to_path[attr_name] = proj.field_path
        spec_fields.append((attr_name, ann, dc_field(default=coerced)))
        values[attr_name] = coerced

    if not spec_fields:
        placeholder = UnpairedStudioPlaceholder()
        return (UnpairedStudioPlaceholder, placeholder, {})

    cls_name = f"RemoteProjected_{snapshot.revision}_{len(spec_fields)}"
    dyn_cls = make_dataclass(
        cls_name,
        spec_fields,
        bases=(DeclaredRecord,),
        frozen=True,
    )
    instance: DeclaredRecord = dyn_cls(**values)
    return (dyn_cls, instance, attr_to_path)


__all__ = [
    "SchemaEnumChoices",
    "UnpairedStudioPlaceholder",
    "synthesize_schema_config",
    "CallableStudioRunController",
    "FormGenRemoteClient",
    "FormGenRemoteService",
    "IdleStudioRunController",
    "StudioApplySourceRequest",
    "StudioCancelRunRequest",
    "StudioChannelFrame",
    "StudioFieldProjection",
    "StudioFormObservationView",
    "StudioFormStateResult",
    "StudioFrameBatchResult",
    "StudioFramesObservationView",
    "StudioGetFormReadRequest",
    "StudioGetFramesReadRequest",
    "StudioGetRunReadRequest",
    "StudioMutateFieldsRequest",
    "StudioResetFieldsRequest",
    "StudioRunController",
    "StudioRunObservationView",
    "StudioRunPhase",
    "StudioRunStatusResult",
    "StudioSourceCodec",
    "StudioStartRunRequest",
    "WireJsonStudioSourceCodec",
]
