"""Agent-facing result envelopes, errors and CLI request declarations."""

from __future__ import annotations

import argparse
import inspect
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, fields
from functools import cache, cached_property, wraps
from typing import Self, cast, get_type_hints

from python_introspect import (
    JsonObject,
    dataclass_from_mapping,
    to_jsonable,
)

SCHEMA_VERSION = "formbridge.v1"
"""Schema of every formbridge result envelope."""
AGENT_PARAMETER_DESCRIPTION_METADATA_KEY = "agent_parameter_description"
AGENT_PARAMETER_PRODUCER_OUTPUT_CONTRACT_METADATA_KEY = "agent_parameter_producer_output_contract"
AGENT_REQUEST_FACTORY_EXCLUDED_METADATA_KEY = "agent_request_factory_excluded"
"""Field metadata marking an init field the caller never supplies through ``from_fields``."""


@dataclass(frozen=True, slots=True)
class AgentCliArgumentSpec:
    """CLI argument shape declared by agent request DTOs."""

    field_name: str
    flags: tuple[str, ...] = ()
    positional: bool = False
    nargs: str | int | None = None
    action: str | type[argparse.Action] | None = None
    help: str | None = None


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
    def request_factory_parameters(cls) -> tuple[inspect.Parameter, ...]:
        """The keyword parameters ``from_fields`` accepts: the DTO's init fields."""
        annotations = get_type_hints(cls, include_extras=True)
        excluded = {
            declared_field.name
            for declared_field in fields(cls)
            if declared_field.metadata.get(AGENT_REQUEST_FACTORY_EXCLUDED_METADATA_KEY)
        }
        return tuple(
            parameter.replace(
                kind=inspect.Parameter.KEYWORD_ONLY,
                annotation=annotations[parameter.name],
            )
            for parameter in inspect.signature(cls).parameters.values()
            if parameter.name not in excluded
        )

    @_DataclassRequestFactory
    def from_fields(cls, **kwargs) -> Self:
        return dataclass_from_mapping(cls, kwargs)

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
        return (
            *super().agent_cli_argument_specs(),
            *(
                AgentCliArgumentSpec(
                    field_name=parameter.name,
                    action=argparse.BooleanOptionalAction,
                )
                for parameter in cls.request_factory_parameters()
                if parameter.annotation is bool
            ),
        )

    def as_tool_arguments(self) -> JsonObject:
        return cast(JsonObject, to_jsonable(self))


@dataclass(frozen=True, slots=True)
class AgentWarning:
    code: str
    message: str
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class AgentError:
    code: str
    message: str
    hint: str | None = None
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
