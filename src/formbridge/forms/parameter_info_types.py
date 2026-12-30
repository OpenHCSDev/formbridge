"""Parameter declarations select their most specific kind through inheritance.

The root is an ordinary value. Nullable and dataclass declarations compose;
inline factories specialize dataclasses without changing their value identity.
"""

from abc import ABCMeta
from collections.abc import Callable
from collections.abc import Sequence as SequenceABC
from dataclasses import dataclass, is_dataclass
from typing import get_args, get_origin

from objectstate.lazy_factory import get_base_type_for_lazy
from python_introspect import (
    MemberFamily,
    optional_member_type,
    resolve_annotated,
    resolve_optional,
)

from formbridge.forms.parameter_value_contracts import ParameterValue

InlineDataclassWidgetFactory = Callable


_INLINE_DATACLASS_WIDGET_FACTORIES: dict[type, InlineDataclassWidgetFactory] = {}


def register_inline_dataclass_widget(
    dataclass_type: type, widget_factory: InlineDataclassWidgetFactory
) -> None:
    """Register the structural editor capability for a dataclass."""
    if not is_dataclass(dataclass_type):
        raise TypeError(
            "Inline dataclass widgets can only be registered for dataclass types; "
            f"got {dataclass_type!r}."
        )
    registered = _INLINE_DATACLASS_WIDGET_FACTORIES.get(dataclass_type)
    if registered is not None and registered is not widget_factory:
        raise ValueError(
            f"{dataclass_type.__qualname__} already has an inline widget factory "
            f"({registered!r}); it cannot also use {widget_factory!r}."
        )
    _INLINE_DATACLASS_WIDGET_FACTORIES[dataclass_type] = widget_factory


def _inline_dataclass_widget_factory(dataclass_type) -> InlineDataclassWidgetFactory | None:
    base_type = get_base_type_for_lazy(dataclass_type)
    root_types = (
        (dataclass_type,)
        if base_type is None or base_type is dataclass_type
        else (dataclass_type, base_type)
    )
    seen: set[type] = set()
    for root_type in root_types:
        for candidate_type in root_type.__mro__:
            if candidate_type is object or candidate_type in seen:
                continue
            seen.add(candidate_type)
            factory = _INLINE_DATACLASS_WIDGET_FACTORIES.get(candidate_type)
            if factory is not None:
                return factory
    return None


class ParameterInfoMeta(ABCMeta):
    """Discover predicates from their declarations, never their import order."""

    _registry: list[type] = []

    def __new__(mcs, name, bases, namespace):
        cls = super().__new__(mcs, name, bases, namespace)
        if "matches" in namespace and callable(cls.matches):
            mcs._registry.append(cls)
        return cls

    @classmethod
    def select(mcs, root: type, annotation: object) -> type:
        matches = [
            kind for kind in mcs._registry if issubclass(kind, root) and kind.matches(annotation)
        ]
        if not matches:
            return root
        specific = [kind for kind in matches if all(issubclass(kind, other) for other in matches)]
        if len(specific) != 1:
            names = ", ".join(sorted(kind.__qualname__ for kind in matches))
            raise TypeError(f"Ambiguous parameter declarations for {annotation!r}: {names}")
        return specific[0]


@dataclass
class ParameterInfo(metaclass=ParameterInfoMeta):
    """An admitted field; ordinary values are the family's concrete default."""

    name: str
    type: type
    current_value: ParameterValue | None
    description: str | None = None
    default_value: ParameterValue | None = None
    is_required: bool = True

    @classmethod
    def create(
        cls,
        name: str,
        param_type: type,
        current_value: ParameterValue | None,
        default_value: ParameterValue | None = None,
        description: str | None = None,
        is_required: bool = True,
    ) -> "ParameterInfo":
        kind = ParameterInfoMeta.select(cls, resolve_annotated(param_type))
        return kind(
            name=name,
            type=param_type,
            current_value=current_value,
            default_value=default_value,
            description=description,
            is_required=is_required,
        )

    def nested_form(self, service, analysis):
        """Ordinary values do not create a nested form."""
        return None


@dataclass
class DirectDataclassInfo(ParameterInfo):
    """A dataclass value with the ordinary nested-form presentation."""

    @staticmethod
    def matches(param_type: type) -> bool:
        return is_dataclass(param_type)

    def nested_form(self, service, analysis):
        return service.analyze_nested_parameter(self, analysis)


@dataclass
class MemberFamilyInfo(DirectDataclassInfo):
    """A choice of concrete values, with fields edited by the selected member's view."""

    @staticmethod
    def matches(param_type: type) -> bool:
        if is_dataclass(param_type) and _inline_dataclass_widget_factory(param_type) is not None:
            return False
        return MemberFamily.declared_by(param_type) is not None

    @property
    def member_family(self) -> MemberFamily:
        family = MemberFamily.declared_by(resolve_optional(resolve_annotated(self.type)))
        if family is None:
            raise TypeError(f"{self.type!r} does not declare a member family")
        return family

    def nested_form(self, service, analysis):
        # The member editor owns its live, scoped nested view, including type changes.
        return None


@dataclass
class OptionalDataclassInfo(DirectDataclassInfo):
    """A nullable dataclass composes both declarations through C3 MRO."""

    @staticmethod
    def matches(param_type: type) -> bool:
        inner_type = optional_member_type(resolve_annotated(param_type))
        return inner_type is not None and is_dataclass(resolve_annotated(inner_type))


@dataclass
class OptionalMemberFamilyInfo(OptionalDataclassInfo, MemberFamilyInfo):
    """Nullable membership composes with the same member payload editor."""

    @staticmethod
    def matches(param_type: type) -> bool:
        inner_type = optional_member_type(resolve_annotated(param_type))
        return inner_type is not None and MemberFamilyInfo.matches(resolve_annotated(inner_type))


@dataclass
class InlineDataclassWidgetInfo(DirectDataclassInfo):
    """A dataclass with a structural widget factory.

    A frontend without that factory capability still has the dataclass
    presentation through the parent; it never calls another toolkit's factory.
    """

    @staticmethod
    def matches(param_type: type) -> bool:
        return is_dataclass(param_type) and _inline_dataclass_widget_factory(param_type) is not None

    def nested_form(self, service, analysis):
        # This frontend uses the structural value widget, not a nested manager.
        return None

    def widget_factory(self) -> InlineDataclassWidgetFactory:
        factory = _inline_dataclass_widget_factory(resolve_annotated(self.type))
        if factory is None:
            raise ValueError(f"No inline dataclass widget registered for {self.type!r}")
        return factory


def _sequence_member_entries(
    param_type: object,
) -> tuple[tuple[type[tuple] | type[list], MemberFamily], ...]:
    resolved = resolve_annotated(param_type)
    origin = get_origin(resolved)
    args = get_args(resolved)
    containers: tuple[type[tuple] | type[list], ...] = ()
    if origin is list and len(args) == 1:
        containers = (list,)
    elif (origin is SequenceABC and len(args) == 1) or (
        origin is tuple and len(args) == 2 and args[1] is Ellipsis
    ):
        containers = (tuple,)
    if not containers:
        return ()
    family = MemberFamily.declared_by(resolve_annotated(args[0]))
    return ((containers[0], family),) if family else ()


def sequence_member_spec(
    param_type: object,
) -> tuple[type[tuple] | type[list], MemberFamily]:
    entries = _sequence_member_entries(param_type)
    if not entries:
        raise TypeError(f"{param_type!r} is not a homogeneous MemberFamily sequence")
    return entries[0]


@dataclass
class MemberFamilySequenceInfo(ParameterInfo):
    """Homogeneous ``tuple[MemberFamily, ...]`` or ``list[MemberFamily]`` edited per item."""

    @staticmethod
    def matches(param_type: type) -> bool:
        return bool(_sequence_member_entries(param_type))

    @property
    def container_type(self) -> type[tuple] | type[list]:
        entries = _sequence_member_entries(self.type)
        if not entries:
            raise TypeError(f"{self.type!r} is not a homogeneous MemberFamily sequence")
        return entries[0][0]

    @property
    def member_family(self) -> MemberFamily:
        entries = _sequence_member_entries(self.type)
        if not entries:
            raise TypeError(f"{self.type!r} does not declare a sequence member family")
        return entries[0][1]
