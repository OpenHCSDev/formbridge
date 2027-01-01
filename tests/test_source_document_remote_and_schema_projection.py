"""Tests for SourceDocumentController.to_remote_service and synthesize_schema_config."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum

from pycodify import SourceDocument
from python_introspect import declared_annotation_choices

from formbridge.forms.source_document_studio import SourceDocumentController
from formbridge.remote_studio import (
    FormGenRemoteClient,
    SchemaEnumChoices,
    synthesize_schema_config,
)


class _SearchMode(Enum):
    FAST = "fast"
    EXACT = "exact"


@dataclass(frozen=True)
class _SolvationModel(ABC):
    @abstractmethod
    def scale(self) -> float: ...


@dataclass(frozen=True)
class _CoupledSolvation(_SolvationModel):
    water_weight: float = 0.5

    def scale(self) -> float:
        return self.water_weight


@dataclass(frozen=True)
class _SampleWorkflowDoc(SourceDocument):
    project_name: str = "alpha"
    max_steps: int = 12
    step_scale: float = 0.5
    enable_cache: bool = True
    seed: int | None = None
    mode: _SearchMode = _SearchMode.FAST
    solvation: _SolvationModel = _CoupledSolvation(0.65)


def test_source_document_controller_to_remote_service_and_schema_projection() -> None:
    ctrl = SourceDocumentController(_SampleWorkflowDoc)
    service = ctrl.to_remote_service(title="Sample Studio")
    client = FormGenRemoteClient(service.local_access())

    snap = client.get_form(include_source=True)
    assert snap.title == "Sample Studio"

    dyn_cls, dyn_inst, path_map = synthesize_schema_config(snap)
    assert {
        "project_name",
        "max_steps",
        "step_scale",
        "enable_cache",
        "seed",
        "mode",
        "solvation.water_weight",
    }.issubset(set(path_map.values()))

    mode_attr = next(k for k, v in path_map.items() if v == "mode")
    mode_ann = dyn_cls.__annotations__[mode_attr]
    choices = declared_annotation_choices(mode_ann)
    assert isinstance(choices, SchemaEnumChoices)
    assert choices.choices() == ("fast", "exact")

    solv_attr = next(k for k, v in path_map.items() if v == "solvation.water_weight")
    assert getattr(dyn_inst, solv_attr) == 0.65

    mutated = client.mutate_fields({"solvation.water_weight": 0.9, "seed": 7})
    assert service.current_config().seed == 7
    _, dyn_inst_m, _ = synthesize_schema_config(mutated)
    assert getattr(dyn_inst_m, solv_attr) == 0.9

    updated = client.apply_source("project_name = 'beta'\nmax_steps = 42\n")
    _, dyn_inst2, path_map2 = synthesize_schema_config(updated)
    assert getattr(dyn_inst2, next(k for k, v in path_map2.items() if v == "project_name")) == "beta"
    assert getattr(dyn_inst2, next(k for k, v in path_map2.items() if v == "max_steps")) == 42
