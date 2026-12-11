"""
UI utilities for pyqt-reactor.

Simple formatting and debug utilities used across the forms layer.
"""

import logging
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

from python_introspect import declared_field_label


@dataclass(frozen=True)
class FieldDisplayText:
    """Display strings from a declared label or the parameter field name."""

    display_name: str
    field_label: str
    checkbox_label: str
    group_title: str

    @classmethod
    def from_annotation(cls, name: str, annotation: object) -> "FieldDisplayText":
        label = declared_field_label(annotation)
        if not label:
            return cls.from_field_name(name)
        return cls(
            display_name=label,
            field_label=label,
            checkbox_label=label,
            group_title=label,
        )

    @classmethod
    def from_field_name(cls, name: str) -> "FieldDisplayText":
        # Labels accept both parameter_names and nominal ClassNames.
        words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", name)
        words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", words)
        display_name = " ".join(
            word if word.isupper() else word.title()
            for word in words.replace("_", " ").split(" ")
        )
        return cls(
            display_name=display_name,
            field_label=f"{display_name}:",
            checkbox_label=f"Enable {display_name}",
            group_title=display_name,
        )


def format_field_id(parent: str, param: str) -> str:
    """Generate field ID: 'parent', 'param' -> 'parent_param'"""
    return f"{parent}_{param}"


def debug_param(param_name: str, value: Any, context: str = "") -> None:
    """Simple parameter debug logging"""
    context_str = f" [{context}]" if context else ""
    logging.debug(f"PARAM: {param_name} = {value}{context_str}")


def format_enum_display(enum_value: Enum) -> str:
    """Get enum display text, including nested enum-valued members."""
    if isinstance(enum_value.value, Enum):
        return str(enum_value.value.value)
    if isinstance(enum_value.value, str):
        return enum_value.value
    return enum_value.name.upper()


def format_enum_placeholder(enum_value: Enum, prefix: str = "Pipeline default: ") -> str:
    """Get enum placeholder: Enum.VALUE -> 'Pipeline default: VALUE'"""
    return f"{prefix}{format_enum_display(enum_value)}"
