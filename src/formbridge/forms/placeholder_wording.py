"""How a field that holds no value of its own words the value it inherits."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from objectstate import LazyDefaultPlaceholderService, ObjectState

from formbridge.forms.parameter_form_constants import CONSTANTS


class PlaceholderWording(ABC):
    """How a form words where a field's value comes from: the text an unset field shows for
    the value it resolves to, and a line naming the value's source. A member may read the
    source from `ObjectState.get_provenance`; the form only asks."""

    @abstractmethod
    def text(self, state: ObjectState, path: str, value: Any) -> str | None:
        """The placeholder for ``path`` in ``state``, resolved to ``value``; None shows none."""

    def source(self, state: ObjectState, path: str) -> str | None:
        """The line under the field's label naming where its value comes from; None shows
        no line."""
        return None

    def tooltip(self, state: ObjectState, path: str) -> str | None:
        """Optional hover tooltip naming where the field's value comes from."""
        return None


@dataclass(frozen=True)
class PrefixWording(PlaceholderWording):
    """One prefix for every inherited value, whatever supplies it."""

    prefix: str

    def text(self, state: ObjectState, path: str, value: Any) -> str | None:
        return LazyDefaultPlaceholderService._format_placeholder_text(value, self.prefix)


DEFAULT_WORDING = PrefixWording(CONSTANTS.DEFAULT_PLACEHOLDER_PREFIX)
"""What a form words an inherited value with when its host names no wording."""
