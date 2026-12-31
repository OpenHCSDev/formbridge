"""Toolkit-neutral tests for FollowedMemberGroupView, LineEditing, and type[Registered]."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from metaclass_registry import AutoRegisterMeta
from objectstate import ObjectState, set_base_config_type
from python_introspect import AnnotationChoices

from formbridge.forms.declared_fields import DeclaredField, declarations
from formbridge.forms.form_following import FollowedMemberGroupView, FollowedMemberSequenceView
from formbridge.forms.value_editing import LineEditing


class HydModel(ABC):
    @abstractmethod
    def kind(self) -> str: ...


@dataclass(frozen=True)
class CoupledHyd(HydModel):
    entropy: float = 0.35
    cutoff: float = 3.6

    def kind(self) -> str:
        return "coupled"


@dataclass(frozen=True)
class ForliHyd(HydModel):
    entropy: float = 0.20
    bond_len: float = 1.85

    def kind(self) -> str:
        return "forli"


class RegMetric(metaclass=AutoRegisterMeta):
    __registry_key__ = "key"


class FastMetric(RegMetric):
    key = "fast"


@dataclass
class NeutralCfg:
    hyd: HydModel = CoupledHyd(entropy=0.77)
    metric: type[RegMetric] = FastMetric
    coords: tuple[float, float, float] = (1.0, 2.0, 3.0)
    models: tuple[HydModel, ...] = (CoupledHyd(),)
    out_dir: Path = Path("/tmp/a")


class _GroupProbe(FollowedMemberGroupView):
    def __init__(self, field: DeclaredField) -> None:
        self.field = field


class _SeqProbe(LineEditing):
    def __init__(self, field: DeclaredField) -> None:
        self.field = field
        self.feedback = ""

    def display_feedback(self, text: str) -> None:
        self.feedback = text

    def clear_feedback(self) -> None:
        self.feedback = ""


class _PathProbe(LineEditing):
    def __init__(self, field: DeclaredField) -> None:
        self.field = field
        self.feedback = ""

    def display_feedback(self, text: str) -> None:
        self.feedback = text

    def clear_feedback(self) -> None:
        self.feedback = ""


def test_toolkit_neutral_polymorphic_and_sequence_editing() -> None:
    set_base_config_type(NeutralCfg)
    st = ObjectState(NeutralCfg())
    assert AnnotationChoices in tuple(declarations(type[RegMetric]))

    probe = _GroupProbe(DeclaredField(st, st.parameter_structure.path("hyd")))
    swapped = probe.select_member_type(ForliHyd)
    assert isinstance(swapped, ForliHyd)
    assert swapped.entropy == 0.77

    seq_probe = _SeqProbe(DeclaredField(st, st.parameter_structure.path("models")))
    parsed = seq_probe.read("(ForliHyd(bond_len=2.1), CoupledHyd(cutoff=4.0))")
    assert parsed == (ForliHyd(bond_len=2.1), CoupledHyd(cutoff=4.0))

    path_probe = _PathProbe(DeclaredField(st, st.parameter_structure.path("out_dir")))
    assert path_probe.read("/tmp/new_dir") == Path("/tmp/new_dir")


@dataclass(frozen=True)
class PipelineWithSequence:
    stages: tuple[HydModel, ...] = ()


def test_member_family_sequence_editing_add_edit_migrate_reorder_remove() -> None:
    from formbridge.forms.form_following import FollowedMemberSequenceView
    from objectstate import DottedFieldPath

    set_base_config_type(PipelineWithSequence)
    state = ObjectState(PipelineWithSequence())
    field = DeclaredField(state, DottedFieldPath("stages"))

    class DummySeqEditor(FollowedMemberSequenceView):
        def __init__(self, f: DeclaredField) -> None:
            self.field = f

    seq_ed = DummySeqEditor(field)

    assert len(seq_ed.member_choices()) == 2
    seq_ed.append_member(CoupledHyd)
    seq_ed.append_member(ForliHyd)
    assert len(state.to_resolved_object().stages) == 2

    st0, cb0 = seq_ed.create_bound_item_state(0)
    st0.update_parameter("entropy", 0.55)
    assert state.to_resolved_object().stages[0] == CoupledHyd(entropy=0.55, cutoff=3.6)
    st0.off_resolved_changed(cb0)

    seq_ed.change_item_type(0, ForliHyd)
    assert state.to_resolved_object().stages[0] == ForliHyd(entropy=0.55, bond_len=1.85)

    seq_ed.move_item(0, 1)
    assert isinstance(state.to_resolved_object().stages[0], ForliHyd)
    seq_ed.remove_item(0)
    assert len(state.to_resolved_object().stages) == 1
