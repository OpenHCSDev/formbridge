"""Toolkit-neutral reactive subscription between ``FollowingForm`` views and ``ObjectState``."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import TypeVar, cast

from objectstate import DottedFieldPath, ObjectState

from formbridge.forms.declared_fields import (
    DeclaredField,
    FormPage,
    optional_member_type,
    resolve_annotated,
    resolve_optional,
)
from formbridge.forms.parameter_form_service import ParameterFormService
from formbridge.forms.parameter_info_types import MemberFamilyInfo, MemberFamilySequenceInfo, ParameterInfo
from formbridge.forms.parameter_value_contracts import ParameterValue
from formbridge.forms.value_editing import ValueEditing, migrate_member_instance

_T = TypeVar("_T")


class FollowedFieldView:
    """One element of a ``FollowingForm``: a single ``FollowedValueView`` or a nested group."""

    field: DeclaredField

    @classmethod
    def for_state(
        cls,
        state: ObjectState,
        parent: str = "",
        *,
        page: FormPage | None = None,
    ) -> list[tuple[DeclaredField, ParameterInfo]]:
        """Return ``(DeclaredField, ParameterInfo)`` pairs under ``parent``, optionally filtered to ``page``."""
        pairs = [
            (DeclaredField(state, path), parameter)
            for path, parameter in ParameterFormService().parameters_for_state(state, parent)
        ]
        if not page:
            return pairs
        return [
            (declared, param)
            for declared, param in pairs
            if DeclaredField(state, DottedFieldPath(declared.path.value.split(".", 1)[0])).metadata(FormPage) == page
        ]

    def values(self) -> Iterator[FollowedValueView]:
        raise NotImplementedError

    def filter(self, term: str) -> bool:
        return term in self.field.search_text

    def sync_structure(self, changed_paths: set[str]) -> bool:
        """Synchronize dynamic sub-forms after ``ObjectState`` resolution changes; True if index changed."""
        del changed_paths
        return False

    def close_nested_states(self) -> None:
        """Unsubscribe any nested child ``ObjectState`` instances owned by this view."""

    def finish_nested(self) -> None:
        """Commit pending edits inside any child ``FollowingForm`` instances owned by this view."""


class FollowedValueView(FollowedFieldView):
    """A leaf row editing one scalar, choice, or optional ``DeclaredField``."""

    editor: ValueEditing

    def values(self) -> Iterator[FollowedValueView]:
        yield self

    def mark(self, changed: bool) -> None:
        raise NotImplementedError

    @property
    def refused(self) -> bool:
        return False


class FollowedGroupView(FollowedFieldView):
    """Shared composite group behavior across Qt ``DeclaredGroup`` and Textual ``TextualDeclaredGroup``."""

    parts: Sequence[FollowedFieldView]

    def set_group_visible(self, visible: bool) -> None:
        raise NotImplementedError

    def values(self) -> Iterator[FollowedValueView]:
        for part in self.parts:
            yield from part.values()

    def filter(self, term: str) -> bool:
        if term in self.field.search_text:
            for part in self.parts:
                part.filter("")
            self.set_group_visible(True)
            return True
        shown = [part.filter(term) for part in self.parts]
        visible = any(shown)
        self.set_group_visible(visible)
        return visible

    def sync_structure(self, changed_paths: set[str]) -> bool:
        return any([part.sync_structure(changed_paths) for part in self.parts])

    def close_nested_states(self) -> None:
        for part in self.parts:
            part.close_nested_states()

    def finish_nested(self) -> None:
        for part in self.parts:
            part.finish_nested()


class FollowedMemberGroupView(FollowedGroupView):
    """Shared polymorphic ``MemberFamilyInfo`` group lifecycle across Qt and Textual frontends."""

    _rendered_member_type: type | None

    def member_family_info(self) -> MemberFamilyInfo:
        decl = self.field.declaration
        target_type = resolve_optional(resolve_annotated(self.field.annotation))
        return MemberFamilyInfo(
            name=decl.name,
            type=cast(type, target_type),
            current_value=cast(ParameterValue, self.field.value),
            default_value=decl.default_value,
        )

    def is_nullable_family(self) -> bool:
        return bool(optional_member_type(resolve_annotated(self.field.annotation)))

    def concrete_member_choices(self) -> tuple[tuple[str, type], ...]:
        return tuple((m.__name__, m) for m in self.member_family_info().member_family.members())

    def member_options(self) -> tuple[tuple[str, type | None], ...]:
        choices: tuple[tuple[str, type | None], ...] = self.concrete_member_choices()
        return (("None", None), *choices) if self.is_nullable_family() else choices

    def active_member_type(self) -> type | None:
        val = self.field.value
        return None if type(val) is type(None) else type(val)

    def selector_value_for(self, active: type | None, blank_sentinel: _T) -> type | _T:
        return active or blank_sentinel

    def clear_member(self) -> None:
        self.field.state.update_parameter(self.field.path.value, None)

    def select_member_type(self, member: type) -> object:
        current = self.field.value
        if type(current) is member:
            return current
        migrated = migrate_member_instance(current, member)
        self.field.state.update_parameter(self.field.path.value, migrated)
        return migrated

    def sync_member_selector(self, active: type | None) -> None:
        raise NotImplementedError

    def rebuild_member_parts(self) -> None:
        raise NotImplementedError

    def sync_structure(self, changed_paths: set[str]) -> bool:
        prefix = f"{self.field.path.value}."
        relevant = self.field.path.value in changed_paths or any(
            p.startswith(prefix) for p in changed_paths
        )
        active = self.active_member_type()
        if relevant and active is not self._rendered_member_type:
            self.sync_member_selector(active)
            self.rebuild_member_parts()
            return True
        return super().sync_structure(changed_paths)


class FollowedMemberSequenceView(FollowedGroupView):
    """Shared homogeneous ``MemberFamilySequenceInfo`` per-item sub-form lifecycle across Qt and Textual."""

    item_forms: Sequence[FollowingForm]
    _item_states: list[ObjectState]
    _item_callbacks: list[Callable[[set[str]], None]]

    def sequence_info(self) -> MemberFamilySequenceInfo:
        decl = self.field.declaration
        return MemberFamilySequenceInfo(
            name=decl.name,
            type=cast(type, self.field.annotation),
            current_value=cast(ParameterValue, self.field.value),
            default_value=decl.default_value,
        )

    def member_choices(self) -> tuple[tuple[str, type], ...]:
        return tuple((m.__name__, m) for m in self.sequence_info().member_family.members())

    def sequence_items(self) -> list[object]:
        raw = self.field.value
        return list(cast(Sequence[object], raw)) if raw else []

    def _commit_sequence(self, items: list[object]) -> None:
        container_cls = self.sequence_info().container_type
        self.field.state.update_parameter(self.field.path.value, container_cls(items))

    def append_member(self, member_cls: type) -> object:
        items = self.sequence_items()
        created = member_cls()
        items.append(created)
        self._commit_sequence(items)
        return created

    def remove_item(self, index: int) -> None:
        items = self.sequence_items()
        if 0 <= index < len(items):
            items.pop(index)
            self._commit_sequence(items)

    def move_item(self, index: int, delta: int) -> None:
        items = self.sequence_items()
        target = index + delta
        if 0 <= index < len(items) and 0 <= target < len(items):
            items[index], items[target] = items[target], items[index]
            self._commit_sequence(items)

    def change_item_type(self, index: int, member_cls: type) -> object | None:
        items = self.sequence_items()
        if not (0 <= index < len(items)):
            return None
        if type(items[index]) is member_cls:
            return items[index]
        migrated = migrate_member_instance(items[index], member_cls)
        items[index] = migrated
        self._commit_sequence(items)
        return migrated

    def create_bound_item_state(
        self,
        index: int,
    ) -> tuple[ObjectState, Callable[[set[str]], None]]:
        items = self.sequence_items()
        item_state = ObjectState(items[index])

        def _propagate(_changed: set[str]) -> None:
            latest = self.sequence_items()
            if 0 <= index < len(latest):
                resolved_item = item_state.to_resolved_object()
                if latest[index] != resolved_item:
                    latest[index] = resolved_item
                    self._commit_sequence(latest)

        item_state.on_resolved_changed(_propagate)
        return item_state, _propagate

    def sync_item_states(self, item_states: Sequence[ObjectState]) -> bool:
        items = self.sequence_items()
        if len(items) != len(item_states):
            return True
        return any(type(item) is not type(st.to_resolved_object()) for item, st in zip(items, item_states, strict=True))

    def rebuild_sequence_items(self) -> None:
        raise NotImplementedError

    def detach_sequence_item_states(self) -> None:
        for form in self.item_forms:
            form.leave_state()
        for st, cb in zip(self._item_states, self._item_callbacks, strict=True):
            st.off_resolved_changed(cb)
        self._item_states.clear()
        self._item_callbacks.clear()

    def values(self) -> Iterator[FollowedValueView]:
        return iter(())

    def filter(self, term: str) -> bool:
        for form in self.item_forms:
            form.filter_parts(term)
        visible = (term in self.field.search_text) or bool(self.item_forms)
        self.set_group_visible(visible)
        return visible

    def sync_structure(self, changed_paths: set[str]) -> bool:
        if self.field.path.value not in changed_paths and not self.sync_item_states(self._item_states):
            return False
        if self.sync_item_states(self._item_states):
            self.rebuild_sequence_items()
        return False

    def close_nested_states(self) -> None:
        self.detach_sequence_item_states()

    def finish_nested(self) -> None:
        for form in self.item_forms:
            form.finish()


class FollowingForm:
    """Shared subscription to ObjectState: repaint changed values, mark dirty fields."""

    state: ObjectState
    parts: Sequence[FollowedFieldView]

    def build_index(self) -> None:
        self.values: Mapping[str, FollowedValueView] = {
            view.field.path.value: view
            for part in self.parts
            for view in part.values()
        }

    def follow_state(self) -> None:
        self.state.on_resolved_changed(self.values_changed)
        self.state.on_state_changed(self.marks_changed)

    def leave_state(self) -> None:
        for part in self.parts:
            part.close_nested_states()
        self.state.off_resolved_changed(self.values_changed)
        self.state.off_state_changed(self.marks_changed)

    def refresh_structure(self) -> None:
        self.build_index()
        self.marks_changed(set(self.values.keys()))

    def values_changed(self, paths: set[str]) -> None:
        if any([part.sync_structure(paths) for part in self.parts]):
            self.refresh_structure()
        for path in paths & self.values.keys():
            self.repaint_editor(self.values[path].editor)

    def marks_changed(self, paths: set[str]) -> None:
        differ = self.state.dirty_fields
        for path in paths & self.values.keys():
            self.values[path].mark(path in differ)

    def finish(self) -> None:
        for view in self.values.values():
            view.editor.finish()
        for part in self.parts:
            part.finish_nested()

    @property
    def refused(self) -> bool:
        return any(row.refused for row in self.values.values())

    def filter_parts(self, term: str) -> None:
        for part in self.parts:
            part.filter(term.lower())

    def repaint_editor(self, editor: ValueEditing) -> None:
        """Repaint ``editor`` from its current value when still live/mounted."""
        if editor.is_live():
            editor.paint()
