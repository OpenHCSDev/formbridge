"""Typed ZMQ endpoint connection shared by servers and their lightweight clients."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Self

from python_introspect import (
    JsonObject,
    project_dataclass,
    validate_annotated_dataclass,
)
from zmqruntime.config import NonBlankString, SocketPort, TransportMode
from zmqruntime.execution.config import ExecutionTransportConfig
from zmqruntime.transport import EndpointConnectionTarget, TransportEndpoint

from formbridge.contracts import AgentDataclassCliRequest


@dataclass(frozen=True, slots=True)
class EndpointConnectionSpec(AgentDataclassCliRequest):
    host: NonBlankString = "localhost"
    """Host of the endpoint in TCP mode; IPC endpoints are local."""
    port: SocketPort | None = None
    """Data port of the endpoint."""
    transport_mode: TransportMode | None = None
    """TCP or IPC; ``None`` uses the transport's platform preference."""
    persistent: bool = True
    """Advertise connections as reusable across successive client requests."""

    def __post_init__(self) -> None:
        validate_annotated_dataclass(self)

    @classmethod
    def matches_type(cls, candidate: object) -> bool:
        return candidate is cls

    @classmethod
    def coerce_optional(cls, candidate: object) -> EndpointConnectionSpec | None:
        return candidate if isinstance(candidate, cls) else None

    def studio_transport_endpoint(
        self,
        *,
        default_host: str,
        default_port: int,
    ) -> TransportEndpoint:
        clean_host = str(self.host).strip() or default_host
        resolved_port = int(self.port or default_port)
        mode = self.transport_mode
        if not mode:
            is_local = TransportMode.TCP.declaration.endpoint_is_local(clean_host, resolved_port)
            mode = TransportMode.IPC if is_local else TransportMode.TCP
        return TransportEndpoint(
            host=clean_host,
            port=resolved_port,
            transport_mode=mode,
        )

    def require_port(self, purpose: str) -> int:
        if self.port is None:
            raise ValueError(f"{purpose} requires an explicit port.")
        return self.port

    def transport_mode_value(self) -> str | None:
        return TransportMode.optional_to_text(self.transport_mode)

    def runtime_arguments(self) -> dict[str, object]:
        """Project exact typed constructor arguments for this connection."""

        return asdict(self.public_connection())

    def specified_runtime_arguments(self) -> dict[str, object]:
        """Project typed constructor arguments while omitting unset optionals."""

        return {
            name: value for name, value in self.runtime_arguments().items() if value is not None
        }

    def tool_arguments(self) -> JsonObject:
        """Project the canonical JSON-compatible tool argument fields."""

        arguments = self.runtime_arguments()
        arguments["transport_mode"] = self.transport_mode_value()
        return arguments

    def to_connection_target(
        self,
        *,
        timeout_ms: int = 5000,
        purpose: str = "ZMQ transport endpoint",
    ) -> EndpointConnectionTarget:
        """Project this connection specification into a nominal ``EndpointConnectionTarget``."""

        return EndpointConnectionTarget(
            host=self.host,
            port=self.require_port(purpose),
            transport_mode=self.transport_mode,
            persistent=self.persistent,
            timeout_ms=timeout_ms,
        )

    @classmethod
    def from_connection_target(cls, target: EndpointConnectionTarget) -> Self:
        """Construct an ``EndpointConnectionSpec`` from an ``EndpointConnectionTarget``."""

        return cls(
            host=target.host,
            port=target.port,
            transport_mode=target.transport_mode,
            persistent=target.persistent,
        )

    def public_connection(self) -> EndpointConnectionSpec:
        """Return the credential-free base connection declaration."""

        return project_dataclass(EndpointConnectionSpec, self)

    def zmq_data_url(self, config: ExecutionTransportConfig) -> str:
        return self.transport_endpoint(config, purpose="ZMQ data URL").data_url(config)

    def zmq_control_port(self, config: ExecutionTransportConfig) -> int:
        return self.transport_endpoint(config, purpose="ZMQ control port").control_port(config)

    def zmq_control_url(self, config: ExecutionTransportConfig) -> str:
        return self.transport_endpoint(config, purpose="ZMQ control URL").control_url(config)

    def transport_endpoint(
        self,
        config: ExecutionTransportConfig,
        *,
        purpose: str = "ZMQ transport endpoint",
    ) -> TransportEndpoint:
        """Project the exact route using the supplied transport config."""

        return config.client_endpoint(
            self.require_port(purpose),
            host=self.host,
            transport_mode=self.transport_mode,
        )

    def resolved(self, config: ExecutionTransportConfig) -> EndpointConnectionSpec:
        """Retain effective routing in the public nominal connection."""

        return replace(
            self.public_connection(),
            transport_mode=self.transport_endpoint(config).transport_mode,
        )

    def for_connection_from_runtime(self, owner, auth_token: str, bridge_instance_id: str, descriptor_file_path: Path):
        """Handle connection presence for UiBridgeServerBinding.from_runtime."""
        if self.port is None:
            raise ValueError('UI bridge binding requires a resolved data port.')
        return project_dataclass(owner, self, auth_token=auth_token, descriptor_file_path=str(descriptor_file_path), bridge_instance_id=bridge_instance_id)


@dataclass(frozen=True, kw_only=True)
class EndpointConnectionFields:
    """A request or result that carries one endpoint connection."""

    connection: EndpointConnectionSpec = field(default_factory=EndpointConnectionSpec)

