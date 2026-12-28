"""Regression tests for Annotated nested dataclass classification and nested forms (#7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Optional

from formbridge.forms.parameter_form_service import ParameterAnalysisInput, ParameterFormService
from formbridge.forms.parameter_info_types import DirectDataclassInfo, OptionalDataclassInfo


@dataclass
class _InnerSettings:
    threshold: int = 3


@dataclass
class _OuterSettings:
    plain: _InnerSettings = field(default_factory=_InnerSettings)
    labelled: Annotated[_InnerSettings, "Labelled inner"] = field(default_factory=_InnerSettings)
    opt_labelled: Annotated[Optional[_InnerSettings], "Outer annotated optional"] = None
    labelled_opt: Optional[Annotated[_InnerSettings, "Inner annotated optional"]] = None
    double_labelled_opt: Annotated[Optional[Annotated[_InnerSettings, "Inner"]], "Outer"] = None


def test_annotated_and_optional_annotated_dataclasses_produce_nested_forms() -> None:
    service = ParameterFormService()
    analysis_input = ParameterAnalysisInput(
        default_value={
            "plain": _InnerSettings(),
            "labelled": _InnerSettings(),
            "opt_labelled": None,
            "labelled_opt": None,
            "double_labelled_opt": None,
        },
        param_type={
            "plain": _InnerSettings,
            "labelled": Annotated[_InnerSettings, "Labelled inner"],
            "opt_labelled": Annotated[Optional[_InnerSettings], "Outer annotated optional"],
            "labelled_opt": Optional[Annotated[_InnerSettings, "Inner annotated optional"]],
            "double_labelled_opt": Annotated[Optional[Annotated[_InnerSettings, "Inner"]], "Outer"],
        },
        field_id="",
        parent_obj_type=_OuterSettings,
    )
    structure = service.analyze_parameters(analysis_input)
    kinds = {info.name: type(info) for info in structure.parameters}

    assert kinds["plain"] is DirectDataclassInfo
    assert kinds["labelled"] is DirectDataclassInfo
    assert kinds["opt_labelled"] is OptionalDataclassInfo
    assert kinds["labelled_opt"] is OptionalDataclassInfo
    assert kinds["double_labelled_opt"] is OptionalDataclassInfo

    assert set(structure.nested_forms) == {
        "plain",
        "labelled",
        "opt_labelled",
        "labelled_opt",
        "double_labelled_opt",
    }
    for key, nested in structure.nested_forms.items():
        assert [p.name for p in nested.parameters] == ["threshold"], key
