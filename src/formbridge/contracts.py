"""Agent-facing result envelopes, errors and CLI request declarations."""

from __future__ import annotations

import argparse
import inspect
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, fields
from functools import cache, cached_property, wraps
from typing import ClassVar, Self, cast, get_type_hints

from python_introspect import (
    JsonObject,
    dataclass_from_mapping,
    to_jsonable,
)

SCHEMA_VERSION = "formbridge.v1"
"""Schema of every formbridge result envelope."""


class RegistryKeyMixin:
    """Shared AutoRegisterMeta registry-key declaration for keyed families."""

    __registry_key__ = "registry_key"
    __skip_if_no_key__ = True

    registry_key: ClassVar[str | None] = None
AGENT_PARAMETER_DESCRIPTION_METADATA_KEY = "agent_parameter_description"
AGENT_PARAMETER_PRODUCER_OUTPUT_CONTRACT_METADATA_KEY = "agent_parameter_producer_output_contract"
AGENT_REQUEST_FACTORY_EXCLUDED_METADATA_KEY = "agent_request_factory_excluded"
"""Field metadata marking an init field the caller never supplies through ``from_fields``."""
AGENT_REQUEST_FACTORY_FLATTENED_METADATA_KEY = "agent_request_factory_flattened"
"""Field metadata marking a nested dataclass field whose own fields are the caller's parameters.

The field's default instance supplies each flattened parameter's default, so a
request states its tool-specific defaults once, as the nested value it starts from.
"""
AGENT_REQUEST_FACTORY_FLATTENED_DEFAULTS_METADATA_KEY = (
    "agent_request_factory_flattened_defaults"
)
"""Per-request defaults for some of a flattened field's parameters.

A request whose tool defaults differ from the nested type's own defaults (a
navigation request that shows the layer, where the options default to leaving
visibility unchanged) declares those parameter defaults here.
"""


@dataclass(frozen=True, slots=True)
class CliArgument:
    """The CLI spelling of one request field, declared on the field itself."""

    help: str | None = None
    positional: bool = False
    flags: tuple[str, ...] = ()
    nargs: str | int | None = None
    action: str | type[argparse.Action] | None = None

    def for_field(self, field_name: str) -> AgentCliArgumentSpec:
        return AgentCliArgumentSpec(
            field_name=field_name,
            flags=self.flags,
            positional=self.positional,
            nargs=self.nargs,
            action=self.action,
            help=self.help,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentCliArgumentSpec(CliArgument):
    """CLI argument shape declared by agent request DTOs."""

    field_name: str


AGENT_CLI_ARGUMENT_METADATA_KEY = "agent_cli_argument"
"""Field metadata holding a :class:`CliArgument`: how one field is spelled on the CLI."""


class AgentCliRequest(ABC):
    """Nominal request DTO that declares generated CLI argument projection."""

    @classmethod
    @abstractmethod
    def from_fields(cls, **kwargs) -> Self:
        raise NotImplementedError

    @classmethod
    def agent_cli_factory(cls):
        return cls.from_fields

    @classmethod
    def agent_cli_argument_specs(cls) -> tuple[AgentCliArgumentSpec, ...]:
        return ()

    @abstractmethod
    def as_tool_arguments(self) -> JsonObject:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class _FlattenedRequestField:
    """One nested dataclass field whose fields a request's caller supplies directly."""

    name: str
    nested_type: type
    default: object
    parameter_defaults: Mapping[str, object]

    @classmethod
    def of(cls, owner: type, declared_field) -> _FlattenedRequestField:
        nested_type = get_type_hints(owner)[declared_field.name]
        if declared_field.default is not MISSING:
            default = declared_field.default
        elif declared_field.default_factory is not MISSING:
            default = declared_field.default_factory()
        else:
            default = None
        parameter_defaults = dict(
            declared_field.metadata.get(
                AGENT_REQUEST_FACTORY_FLATTENED_DEFAULTS_METADATA_KEY, {}
            )
        )
        unknown = sorted(
            set(parameter_defaults) - {nested.name for nested in fields(nested_type)}
        )
        if unknown:
            raise TypeError(
                f"{owner.__qualname__}.{declared_field.name} declares defaults for "
                f"fields {nested_type.__qualname__} does not have: {unknown}."
            )
        return cls(declared_field.name, nested_type, default, parameter_defaults)

    def parameter_default(self, nested_field) -> object:
        """The request's default value for one nested field, or none when required."""
        if nested_field.name in self.parameter_defaults:
            return self.parameter_defaults[nested_field.name]
        if self.default is not None:
            return getattr(self.default, nested_field.name)
        if nested_field.default is not MISSING:
            return nested_field.default
        if nested_field.default_factory is not MISSING:
            return nested_field.default_factory()
        return inspect.Parameter.empty

    def parameters(self) -> tuple[inspect.Parameter, ...]:
        annotations = get_type_hints(self.nested_type, include_extras=True)
        return tuple(
            inspect.Parameter(
                nested_field.name,
                inspect.Parameter.KEYWORD_ONLY,
                default=self.parameter_default(nested_field),
                annotation=annotations[nested_field.name],
            )
            for nested_field in fields(self.nested_type)
            if nested_field.init
        )

    def collect(self, values: dict[str, object]) -> object:
        """Pop this field's parameters from ``values`` and build its nested value."""
        supplied = {
            parameter.name: values.pop(parameter.name)
            for parameter in self.parameters()
            if parameter.name in values
        }
        return dataclass_from_mapping(
            self.nested_type,
            {
                **{
                    parameter.name: parameter.default
                    for parameter in self.parameters()
                    if parameter.default is not inspect.Parameter.empty
                },
                **supplied,
            },
        )

    def spread(self, payload: dict[str, object]) -> None:
        """Replace this field's nested JSON object in ``payload`` by its fields."""
        payload.update(payload.pop(self.name))


class _BoundRequestFactory:
    """One owner's ``from_fields``; its signature is read when someone asks."""

    def __init__(self, owner: type, build) -> None:
        self._owner = owner
        self._build = build
        self.__qualname__ = f"{owner.__qualname__}.from_fields"
        self.__name__ = "from_fields"

    def __call__(self, **kwargs):
        return self._build(self._owner, **kwargs)

    @cached_property
    def __signature__(self) -> inspect.Signature:
        return inspect.Signature(
            self._owner.request_factory_parameters(),
            return_annotation=self._owner,
        )

    @cached_property
    def __annotations__(self) -> dict[str, object]:
        return {
            parameter.name: parameter.annotation
            for parameter in self.__signature__.parameters.values()
        }


class _DataclassRequestFactory:
    """Class-level ``from_fields`` that exposes its owner's declared parameters.

    Callers read a request's tool and CLI surface from ``from_fields``'s
    signature and type hints, so each owning class gets one bound factory whose
    signature is its ``request_factory_parameters``. The signature is computed
    on first read, after ``@dataclass`` has run.
    """

    __slots__ = ("_build", "_bound")

    def __init__(self, build) -> None:
        self._build = build
        self._bound: dict[type, _BoundRequestFactory] = {}

    def __get__(self, instance: object, owner: type) -> _BoundRequestFactory:
        bound = self._bound.get(owner)
        if bound is None:
            self._bound[owner] = bound = _BoundRequestFactory(owner, self._build)
        return bound


class AgentDataclassCliRequest(AgentCliRequest):
    """CLI capability of a DTO whose declared fields are its tool input shape.

    Constructor reflection owns the signature; existing boundary codecs own
    nested reconstruction, constraints and JSON projection. Custom flattened
    request factories remain on their actual request owners.
    """

    @classmethod
    def request_factory_excluded_names(cls) -> frozenset[str]:
        """Init fields the caller never supplies, so tool arguments never carry them."""
        return frozenset(
            declared_field.name
            for declared_field in fields(cls)
            if declared_field.metadata.get(AGENT_REQUEST_FACTORY_EXCLUDED_METADATA_KEY)
        )

    @classmethod
    def request_factory_parameters(cls) -> tuple[inspect.Parameter, ...]:
        """The keyword parameters ``from_fields`` accepts: the DTO's init fields."""
        annotations = get_type_hints(cls, include_extras=True)
        excluded = cls.request_factory_excluded_names()
        default_factories = {
            declared_field.name: declared_field.default_factory
            for declared_field in fields(cls)
            if declared_field.default_factory is not MISSING
        }
        flattened = {
            flattened_field.name: flattened_field
            for flattened_field in cls.flattened_request_fields()
        }
        parameters: list[inspect.Parameter] = []
        for parameter in inspect.signature(cls).parameters.values():
            if parameter.name in excluded:
                continue
            if parameter.name in flattened:
                parameters.extend(flattened[parameter.name].parameters())
                continue
            parameters.append(
                parameter.replace(
                    kind=inspect.Parameter.KEYWORD_ONLY,
                    annotation=annotations[parameter.name],
                    default=default_factories[parameter.name]()
                    if parameter.name in default_factories
                    else parameter.default,
                )
            )
        return tuple(parameters)

    @classmethod
    def flattened_request_fields(cls) -> tuple[_FlattenedRequestField, ...]:
        return tuple(
            _FlattenedRequestField.of(cls, declared_field)
            for declared_field in fields(cls)
            if declared_field.metadata.get(AGENT_REQUEST_FACTORY_FLATTENED_METADATA_KEY)
        )

    @_DataclassRequestFactory
    def from_fields(cls, **kwargs) -> Self:
        values = dict(kwargs)
        for flattened_field in cls.flattened_request_fields():
            values[flattened_field.name] = flattened_field.collect(values)
        return dataclass_from_mapping(cls, values)

    @classmethod
    def agent_cli_factory(cls):
        factory = cls.from_fields
        parameters = inspect.signature(cls).parameters

        @wraps(factory, updated=())
        def from_cli_fields(**kwargs):
            # Keep Python's constructor marker out of the typed wire codec.
            # Omitting that field lets its actual declared factory run once.
            for declared_field in fields(cls):
                if (
                    declared_field.init
                    and declared_field.default_factory is not MISSING
                    and declared_field.name in kwargs
                    and kwargs[declared_field.name] is parameters[declared_field.name].default
                ):
                    kwargs.pop(declared_field.name)
            return factory(**kwargs)

        return from_cli_fields

    @classmethod
    def agent_cli_argument_specs(cls) -> tuple[AgentCliArgumentSpec, ...]:
        """Declared argument specs, plus ``--x/--no-x`` for undeclared bool fields."""
        declared = (
            *super().agent_cli_argument_specs(),
            *(
                cli_argument.for_field(declared_field.name)
                for owner in (
                    cls,
                    *(flattened.nested_type for flattened in cls.flattened_request_fields()),
                )
                for declared_field in fields(owner)
                if (cli_argument := declared_field.metadata.get(AGENT_CLI_ARGUMENT_METADATA_KEY))
                is not None
            ),
        )
        declared_names = {spec.field_name for spec in declared}
        return (
            *declared,
            *(
                AgentCliArgumentSpec(
                    field_name=parameter.name,
                    action=argparse.BooleanOptionalAction,
                )
                for parameter in cls.request_factory_parameters()
                if parameter.annotation is bool and parameter.name not in declared_names
            ),
        )

    def as_tool_arguments(self) -> JsonObject:
        payload = cast(dict[str, object], to_jsonable(self))
        for excluded_name in self.request_factory_excluded_names():
            del payload[excluded_name]
        for flattened_field in self.flattened_request_fields():
            flattened_field.spread(payload)
        return cast(JsonObject, payload)


@dataclass(frozen=True, slots=True)
class AgentWarning:
    code: str
    message: str
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class AgentError(AgentWarning):
    exception_type: str | None = None
    path: str | None = None

    @classmethod
    def code_from_serialized_mapping(cls, value: Mapping[str, object]) -> str | None:
        """Project the error code through this DTO's declared field descriptor."""

        code = value.get(cls.code.__name__)
        return code if isinstance(code, str) else None

    @classmethod
    def from_exception(
        cls,
        code: str,
        exception: Exception,
        *,
        hint: str | None = None,
        path: str | None = None,
    ) -> AgentError:
        return cls(
            code=code,
            message=str(exception),
            hint=hint,
            exception_type=type(exception).__name__,
            path=path,
        )


@dataclass(frozen=True, kw_only=True)
class AgentResultEnvelope:
    schema_version: str
    errors: tuple[AgentError, ...] = ()
    warnings: tuple[AgentWarning, ...] = ()

    @classmethod
    @cache
    def serialized_errors_field_name(cls) -> str:
        """Derive the error-list wire field from the owning dataclass declaration."""

        type_hints = get_type_hints(cls)
        matching_fields = tuple(
            field.name for field in fields(cls) if type_hints[field.name] == tuple[AgentError, ...]
        )
        if len(matching_fields) != 1:
            raise TypeError(f"{cls.__name__} must declare exactly one AgentError tuple field.")
        return matching_fields[0]

    @classmethod
    def error_items_from_serialized_mapping(
        cls,
        value: Mapping[str, object],
    ) -> list[object] | None:
        """Return the serialized error list through the declared envelope field."""

        errors = value.get(cls.serialized_errors_field_name())
        return errors if isinstance(errors, list) else None


@dataclass(frozen=True, kw_only=True)
class AgentTimedStatusEnvelope(AgentResultEnvelope):
    status: str
    started_at_unix: float


@dataclass(frozen=True, slots=True)
class AgentResourceRef:
    uri: str
    title: str
    mime_type: str = "application/json"
    path: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
