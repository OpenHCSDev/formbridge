"""Toolkit-neutral O(k) clock-driven flash coordinator with polymorphic backend surfaces.

Both Qt (`WindowFlashOverlay`) and Textual (`comms-tui` row/overlay renderers) share one
cohort clock, one phase machine, and one O(k) batch color computation per tick.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterable, Mapping

from formbridge.animation.flash_config import (
    FlashConfig,
    FlashPlayback,
    get_flash_config,
)


class FlashSurface(ABC):
    """Polymorphic UI backend surface driven by ``FlashCoordinator``."""

    @abstractmethod
    def visible_recipients(self, keys: Collection[str]) -> set[tuple[int, str]]:
        """Return currently visible ``(surface_id, key)`` recipients for admission tracking."""

    @abstractmethod
    def color_for_key(self, key: str, default_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
        """Resolve the RGB flash base colour for ``key``."""

    @abstractmethod
    def on_flash_frame(self, active_rgba: Mapping[str, tuple[int, int, int, int]]) -> None:
        """Receive the current O(k) RGBA map and request a single surface repaint."""

    @abstractmethod
    def schedule_tick(self, interval_ms: int, callback: Callable[[], None]) -> None:
        """Start or update the periodic tick driving ``callback`` every ``interval_ms``."""

    @abstractmethod
    def stop_tick(self) -> None:
        """Stop the periodic tick when no active flash cohorts remain."""


class FlashCoordinator:
    """Single clock authority for all flashing keys across one or more ``FlashSurface``s."""

    def __init__(
        self,
        *,
        config: FlashConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._clock = clock
        self._surfaces: list[FlashSurface] = []
        self._playbacks: dict[str, FlashPlayback] = {}
        self._ticking = False

    @property
    def config(self) -> FlashConfig:
        return get_flash_config() if self._config is None else self._config

    def register_surface(self, surface: FlashSurface) -> None:
        if surface not in self._surfaces:
            self._surfaces.append(surface)
            if self._playbacks and not self._ticking:
                self._start_ticking()

    def unregister_surface(self, surface: FlashSurface) -> None:
        if surface in self._surfaces:
            surface.stop_tick()
            self._surfaces.remove(surface)
        if not self._surfaces:
            self._ticking = False

    def active_keys(self) -> frozenset[str]:
        return frozenset(self._playbacks)

    def is_flashing(self, key: str) -> bool:
        return key in self._playbacks

    def queue_flash_batch(
        self,
        keys: Iterable[str],
        *,
        now: float | None = None,
    ) -> FlashPlayback | None:
        """Start one shared ``FlashPlayback`` cohort across every non-empty key in ``keys``."""
        unique_keys = tuple(dict.fromkeys(key for key in keys if key))
        if not unique_keys:
            return None
        timestamp = self._clock() if now is None else now
        recipients: set[tuple[int, str]] = set()
        for surface in self._surfaces:
            recipients.update(surface.visible_recipients(unique_keys))
        cohort = FlashPlayback(phase_started_at=timestamp, pending_recipients=recipients)
        for key in unique_keys:
            self._playbacks[key] = cohort
        if self._surfaces and not self._ticking:
            self._start_ticking()
        return cohort

    def acknowledge_painted(
        self,
        recipient: tuple[int, str],
        key: str,
        alpha: int,
        *,
        now: float | None = None,
    ) -> None:
        """Record that ``recipient`` painted ``key`` at ``alpha`` for maximum-paint admission."""
        playback = self._playbacks.get(key)
        if playback is None:
            return
        timestamp = self._clock() if now is None else now
        playback.acknowledge(recipient, alpha, timestamp, self.config)

    def step(self, *, now: float | None = None) -> dict[str, tuple[int, int, int, int]]:
        """Advance all active cohorts once, prune completed keys, and notify surfaces."""
        timestamp = self._clock() if now is None else now
        cfg = self.config

        if self._playbacks and self._surfaces:
            all_keys = tuple(self._playbacks)
            visible: set[tuple[int, str]] = set()
            for surface in self._surfaces:
                visible.update(surface.visible_recipients(all_keys))
            seen_cohorts: set[int] = set()
            for playback in self._playbacks.values():
                if id(playback) not in seen_cohorts:
                    seen_cohorts.add(id(playback))
                    playback.retain_recipients(visible)

        sampled_alpha: dict[int, int] = {}
        completed_keys: list[str] = []
        active_rgba: dict[str, tuple[int, int, int, int]] = {}

        for key, playback in self._playbacks.items():
            cohort_id = id(playback)
            alpha = sampled_alpha.get(cohort_id)
            if alpha is None:
                alpha = playback.sample_alpha(timestamp, cfg)
                sampled_alpha[cohort_id] = alpha
            if playback.is_complete:
                completed_keys.append(key)
                continue
            rgb = self._resolve_rgb(key, cfg.base_color_rgb)
            active_rgba[key] = (rgb[0], rgb[1], rgb[2], alpha)

        for key in completed_keys:
            self._playbacks.pop(key, None)

        for surface in list(self._surfaces):
            surface.on_flash_frame(active_rgba)

        if not self._playbacks and self._ticking:
            self._stop_ticking()

        return active_rgba

    def clear(self) -> None:
        self._playbacks.clear()
        if self._ticking:
            self._stop_ticking()
        for surface in list(self._surfaces):
            surface.on_flash_frame({})

    def _resolve_rgb(self, key: str, default_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
        for surface in self._surfaces:
            rgb = surface.color_for_key(key, default_rgb)
            if rgb != default_rgb:
                return rgb
        return default_rgb

    def _start_ticking(self) -> None:
        interval_ms = self.config.frame_ms or 16
        self._ticking = True
        for surface in list(self._surfaces):
            surface.schedule_tick(interval_ms, self.step)

    def _stop_ticking(self) -> None:
        self._ticking = False
        for surface in list(self._surfaces):
            surface.stop_tick()
