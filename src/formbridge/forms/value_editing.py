"""Shared field editing, selection and construction for every UI backend.

A backend's editor family inherits these parents and supplies native controls,
feedback display and painting. The bodies here are moved from Toad's
``toad.forms.editors`` and owned once; no backend restates them.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterable
from enum import Enum
from typing import Self

from formbridge.forms.declared_fields import (
    DeclaredField,
    DeclaredViews,
    declarations,
)
from formbridge.forms.ui_utils import format_enum_display
from python_introspect import AnnotationChoices, declared_annotation_choices, resolve_annotated
from python_introspect.validation import validate_annotation_value


import inspect
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import fields as dataclass_fields, is_dataclass
from functools import singledispatch
from types import NoneType
from pathlib import Path, PurePath
from typing import cast, get_origin, get_type_hints

from objectstate import ObjectState, semantic_values_equal
from pycodify import Assignment, generate_python_source, parse_python_assignments
from python_introspect import (
    optional_member_type,
    resolve_annotated,
    resolve_optional,
)
from formbridge.forms.parameter_value_contracts import ParameterValue

class ValueEditing(DeclaredViews):
    """Shared editing behavior: selection, value text, send/refuse and finish.

    A native editor composes this with its widget base. The bound field lives
    here; native feedback display is abstract so the original send/refuse bodies
    move unchanged.
    """

    field: DeclaredField

    @classmethod
    def declared_for(cls, field: DeclaredField) -> Self:
        """Select the editor for this field's annotation through the DeclaredViews family."""
        return cls.showing(declarations(field.annotation))(field)

    def value_text(self, value: object) -> str:
        return self.field.placeholder if value is None else str(value)

    def default_note(self) -> str:
        return f"\ndefault: {self.value_text(self.field.default)}" if self.field.has_default else ""

    def send(self, value: object) -> None:
        try:
            self.field.edit(value)
        except (SyntaxError, TypeError, ValueError) as error:
            self.refuse(error)
        else:
            self.clear_feedback()

    def refuse(self, error: Exception) -> None:
        self.display_feedback(str(error))

    def is_live(self) -> bool:
        """Whether this native editor remains mounted/live and safe to repaint."""
        return True

    def finish(self) -> None:
        pass

    def paint(self) -> None:
        pass

    @abstractmethod
    def display_feedback(self, text: str) -> None:
        """Show validation feedback on the native control."""

    @abstractmethod
    def clear_feedback(self) -> None:
        """Clear feedback silently. OptionalEditor uses this when hiding
        the member, so an old member notification cannot overwrite a newer
        parent refusal."""


class ControlConstruction(ValueEditing):
    """Field-only constructor: bind the field, compute control arguments, init the
    native control through the MRO, then bind native events.

    A native editor puts this before its widget base so the field is bound
    before the native constructor runs.
    """

    def __init__(self, field: DeclaredField) -> None:
        self.field = field
        super().__init__(**self.control_arguments())
        self.bind_control()

    def control_arguments(self) -> dict[str, object]:
        return {}

    @abstractmethod
    def bind_control(self) -> None:
        """Connect native control events after initialization."""


@singledispatch
def _format_inline_line_value(value: object) -> str:
    return str(value)


@_format_inline_line_value.register(NoneType)
def _(_value: None) -> str:
    return ""


@_format_inline_line_value.register(tuple)
def _(value: tuple[object, ...]) -> str:
    rendered = generate_python_source(Assignment("_v", value), clean_mode=False).strip()
    lines = [ln for ln in rendered.splitlines() if ln.startswith("_v = ")]
    return lines[-1][5:] if lines else repr(value)


@_format_inline_line_value.register(list)
def _(value: list[object]) -> str:
    rendered = generate_python_source(Assignment("_v", value), clean_mode=False).strip()
    lines = [ln for ln in rendered.splitlines() if ln.startswith("_v = ")]
    return lines[-1][5:] if lines else repr(value)


@singledispatch
def _as_sequence_elements(parsed: object) -> Iterable[object]:
    return (parsed,)


@_as_sequence_elements.register(tuple)
def _(parsed: tuple[object, ...]) -> Iterable[object]:
    return parsed


@_as_sequence_elements.register(list)
def _(parsed: list[object]) -> Iterable[object]:
    return parsed


def _parse_sequence_expression(
    text: str,
    annotation: object,
    container_cls: type[tuple[object, ...]] | type[list[object]],
) -> object:
    stripped = text.strip()
    if not stripped:
        return container_cls()
    parsed_ns = parse_python_assignments(f"_v = {stripped}", constructors=(annotation,))
    return container_cls(_as_sequence_elements(parsed_ns["_v"]))


class BooleanEditing(ValueEditing):
    """Shared boolean checkbox behavior across UI toolkits."""

    @abstractmethod
    def paint_checked(self, checked: bool) -> None:
        """Update the native checkbox state without triggering a change echo."""

    def paint(self) -> None:
        self.paint_checked(bool(self.field.value))


class LineEditing(ValueEditing):
    """Shared line-editor behavior across ``str``, ``int``, ``float``, ``PurePath``, ``tuple``, and ``list`` fields."""

    def target_type(self) -> object:
        base = resolve_annotated(resolve_optional(resolve_annotated(self.field.annotation)))
        return get_origin(base) or base

    def value_text(self, value: object) -> str:
        return _format_inline_line_value(value) or self.field.placeholder

    def editable_text(self) -> str:
        """Current field value formatted for an editable single-line control (empty when unset)."""
        return _format_inline_line_value(self.field.value)

    def read_text(self) -> str:
        """Return current raw string from the native line control."""
        raise NotImplementedError

    def read(self, text: str) -> object:
        """Parse ``text`` according to ``self.target_type()`` without per-type widget subclasses."""
        target = self.target_type()
        if target is int:
            return int(text.strip())
        if target is float:
            return float(text.strip())
        if target is tuple:
            return _parse_sequence_expression(text, self.field.annotation, tuple)
        if target is list:
            return _parse_sequence_expression(text, self.field.annotation, list)
        if inspect.isclass(target) and issubclass(target, PurePath):
            return Path(text.strip())
        return text

    def finish(self) -> None:
        """Commit pending line text if modified; revert and surface refusal on invalid syntax/bounds."""
        text = self.read_text()
        if text == self.value_text(self.field.value):
            return
        try:
            parsed = self.read(text)
        except (SyntaxError, TypeError, ValueError) as error:
            self.refuse(error)
            self.paint()
        else:
            self.send(parsed)

    def acceptable(self, text: str) -> bool:
        """Whether ``text`` parses and satisfies declared annotation constraints."""
        try:
            validate_annotation_value(
                self.field.annotation, self.read(text), path=self.field.label
            )
        except (SyntaxError, TypeError, ValueError):
            return False
        return True

class SelectEditing(ValueEditing):
    """Shared select behavior: option list, value-in-list check, label lookup."""

    @abstractmethod
    def options(self) -> Iterable[tuple[str, object]]:
        """Each offered value with its display label."""

    @abstractmethod
    def displayed_options(self) -> Iterable[tuple[str, object]]:
        """The currently installed native options. Native selects read this."""

    def lists(self, value: object) -> bool:
        """Whether the current option list contains this value."""
        return any(value == choice for _, choice in self.displayed_options())

    def value_text(self, value: object) -> str:
        for label, choice in self.displayed_options():
            if value == choice:
                return label
        return super().value_text(value)


class ChoicesEditing(SelectEditing):
    """Shared choices behavior: read AnnotationChoices from the field's annotation."""

    @property
    def choices(self) -> AnnotationChoices:
        choices = declared_annotation_choices(self.field.annotation)
        assert choices is not None
        return choices

    def options(self) -> Iterable[tuple[str, object]]:
        return self.choices.labelled_choices()


class EnumEditing(SelectEditing):
    """Shared enum behavior: iterate enum members as labelled options."""

    def options(self) -> Iterable[tuple[str, object]]:
        members: type[Enum] = resolve_annotated(self.field.annotation)  # type: ignore[assignment]
        return ((format_enum_display(member), member) for member in members)


class MultilineEditing(ValueEditing):
    """Shared multiline behavior: suppress default note (too long for help text)."""

    def default_note(self) -> str:
        return ""


@singledispatch
def _paint_optional_state(_value: object, editor: OptionalEditing) -> None:
    editor.paint_held(True)
    editor.set_member_shown(True)
    editor.member_editor.paint()


@_paint_optional_state.register(NoneType)
def _(_value: None, editor: OptionalEditing) -> None:
    editor.paint_held(False)
    editor.set_member_shown(False)


class OptionalEditing(ValueEditing):
    """Shared optional behavior: held/member state, toggle, finish delegation.

    Native controls create the checkbox and member editor. The shared
    algorithm owns the held-value semantics: unchecking sends None,
    checking restores the member editor, finish delegates to the member.
    """

    def paint(self) -> None:
        _paint_optional_state(self.field.value, self)

    @property
    @abstractmethod
    def member_editor(self) -> ValueEditing:
        """The member editor, created by native bind_control."""

    @abstractmethod
    def set_member_shown(self, held: bool) -> None:
        """Show or hide the member editor natively."""

    @abstractmethod
    def paint_held(self, held: bool) -> None:
        """Update the native checkbox without triggering a change echo."""

    def change_held(self, held: bool) -> None:
        """Called by native checkbox change. The shared algorithm."""
        self.set_member_shown(held)
        if not held:
            self.clear_feedback()
            self.send(None)

    def finish(self) -> None:
        self.member_editor.finish()

    def value_text(self, value: object) -> str:
        return "not set" if value is None else self.member_editor.value_text(value)



def _member_type_hints(member: type) -> dict[str, object]:
    globalns = vars(sys.modules[member.__module__]) if member.__module__ in sys.modules else {}
    try:
        return get_type_hints(member, globalns=globalns, include_extras=True)
    except (NameError, TypeError, ValueError):
        return {f.name: f.type for f in dataclass_fields(member)}


def _is_dataclass_instance(value: object) -> bool:
    cls = type(value)
    return cls is not type and is_dataclass(cls)


def migrate_member_instance(current: object, member: type) -> object:
    """Instantiate ``member``, carrying over any identically named and valid init fields from ``current``."""
    if not (_is_dataclass_instance(current) and is_dataclass(member)):
        return member()
    hints = _member_type_hints(member)
    current_names = {f.name for f in dataclass_fields(current)}  # type: ignore[arg-type]
    carried: dict[str, object] = {}
    for target_field in dataclass_fields(member):
        if not target_field.init or target_field.name not in current_names:
            continue
        candidate_val = getattr(current, target_field.name)
        target_ann = hints.get(target_field.name, target_field.type)
        try:
            validate_annotation_value(target_ann, candidate_val, path=target_field.name)
        except (SyntaxError, TypeError, ValueError):
            continue
        carried[target_field.name] = candidate_val
    return member(**carried)


