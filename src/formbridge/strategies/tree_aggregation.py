"""Recursive tree aggregation policies."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


class TreeAggregationPolicyABC(ABC):
    """Aggregation policy for a tree node."""

    @abstractmethod
    def aggregate(self, node_percent: float, children: Sequence[float]) -> float:
        """Return aggregated percent for this node."""


@dataclass(frozen=True)
class TreeAggregationPolicyRegistry:
    """Typed policy registry with fail-loud lookups."""

    policies: Mapping[str, TreeAggregationPolicyABC]

    def aggregate(
        self,
        policy_id: str,
        node_percent: float,
        children: Sequence[float],
    ) -> float:
        if policy_id not in self.policies:
            raise ValueError(f"Unknown tree aggregation policy '{policy_id}'")
        return self.policies[policy_id].aggregate(node_percent, children)
