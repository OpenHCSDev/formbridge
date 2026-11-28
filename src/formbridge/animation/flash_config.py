"""Toolkit-neutral declarative configuration and playback state for flash animations."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import ClassVar

logger = logging.getLogger(__name__)


class FlashRefreshRateProvider(ABC):
    """Polymorphic backend hook supplying display refresh rate in Hz."""

    @abstractmethod
    def refresh_rate_hz(self) -> int:
        """Return display refresh rate in Hz (e.g. 60, 120, 144)."""


class DefaultRefreshRateProvider(FlashRefreshRateProvider):
    """Toolkit-neutral fallback refresh rate (60 Hz)."""

    def refresh_rate_hz(self) -> int:
        return 60


class FlashPhase(ABC):
    """Nominal presentation phase; timing starts at admission/paint acknowledgement."""

    is_complete: ClassVar[bool] = False

    @abstractmethod
    def duration(self, config: FlashConfig) -> float: ...

    @abstractmethod
    def opacity(self, progress: float) -> float: ...

    @abstractmethod
    def next_phase(self) -> FlashPhase: ...

    def alpha(self, progress: float, maximum: int) -> int:
        return int(maximum * self.opacity(progress))

    def advance_if_ready(
        self,
        playback: FlashPlayback,
        now: float,
        config: FlashConfig,
    ) -> FlashPhase:
        del playback, now, config
        return self

    def acknowledge(
        self,
        playback: FlashPlayback,
        recipient: tuple[int, str],
        alpha: int,
        now: float,
        config: FlashConfig,
    ) -> None:
        del playback, recipient, alpha, now, config

    @classmethod
    def sequence(cls, start: FlashPhase) -> tuple[FlashPhase, ...]:
        """Derive the ordered phase chain by walking ``next_phase()`` to its fixed point."""
        ordered: list[FlashPhase] = []
        current = start
        while True:
            ordered.append(current)
            nxt = current.next_phase()
            if nxt is current:
                return tuple(ordered)
            current = nxt


class TimedFlashPhase(FlashPhase):
    """Phase that advances on wall-clock elapsed time once its duration expires."""

    def advance_if_ready(
        self,
        playback: FlashPlayback,
        now: float,
        config: FlashConfig,
    ) -> FlashPhase:
        duration = self.duration(config)
        elapsed = max(0.0, now - playback.phase_started_at)
        if elapsed >= duration:
            return playback.advance(now)
        return self


class FadeInPhase(FlashPhase):
    """Fade-in phase held at maximum opacity until every visible recipient paints it."""

    def duration(self, config: FlashConfig) -> float:
        return config.fade_in_s

    def opacity(self, progress: float) -> float:
        return progress * (2 - progress)

    def next_phase(self) -> FlashPhase:
        return HOLD_PHASE

    def acknowledge(
        self,
        playback: FlashPlayback,
        recipient: tuple[int, str],
        alpha: int,
        now: float,
        config: FlashConfig,
    ) -> None:
        if alpha == config.flash_alpha:
            playback.pending_recipients.discard(recipient)
            if not playback.pending_recipients:
                playback.advance(now)


class HoldPhase(TimedFlashPhase):
    """Hold phase maintaining full opacity for ``config.hold_s``."""

    def duration(self, config: FlashConfig) -> float:
        return config.hold_s

    def opacity(self, progress: float) -> float:
        del progress
        return 1.0

    def next_phase(self) -> FlashPhase:
        return FADE_OUT_PHASE


class FadeOutPhase(TimedFlashPhase):
    """Cubic ease-in-out fade-out phase over ``config.fade_out_s``."""

    def duration(self, config: FlashConfig) -> float:
        return config.fade_out_s

    def opacity(self, progress: float) -> float:
        return 1 - (4 * progress**3 if progress < 0.5 else 1 - (-2 * progress + 2) ** 3 / 2)

    def next_phase(self) -> FlashPhase:
        return COMPLETE_PHASE


class CompletePhase(FlashPhase):
    """Terminal phase; cohort is pruned on the next coordinator step."""

    is_complete: ClassVar[bool] = True

    def duration(self, config: FlashConfig) -> float:
        del config
        return 0.0

    def opacity(self, progress: float) -> float:
        del progress
        return 0.0

    def next_phase(self) -> FlashPhase:
        return self


FADE_IN_PHASE: FlashPhase = FadeInPhase()
HOLD_PHASE: FlashPhase = HoldPhase()
FADE_OUT_PHASE: FlashPhase = FadeOutPhase()
COMPLETE_PHASE: FlashPhase = CompletePhase()


@dataclass(eq=False)
class FlashPlayback:
    """One phase/clock authority, including genuine maximum-paint admission.

    UI stalls can extend wall time without consuming an unpresented maximum or the
    declared hold interval. Several independently addressable keys can share one
    ``FlashPlayback`` cohort without copying its clock.
    """

    phase_started_at: float
    pending_recipients: set[tuple[int, str]] = field(default_factory=set)
    phase: FlashPhase = field(default_factory=lambda: FADE_IN_PHASE)

    @property
    def is_complete(self) -> bool:
        return self.phase.is_complete

    def advance(self, now: float) -> FlashPhase:
        self.phase = self.phase.next_phase()
        self.phase_started_at = now
        return self.phase

    def sample_alpha(self, now: float, config: FlashConfig) -> int:
        active = self.phase.advance_if_ready(self, now, config)
        duration = active.duration(config)
        elapsed = max(0.0, now - self.phase_started_at)
        progress = min(1.0, elapsed / duration) if duration > 0 else 1.0
        return active.alpha(progress, config.flash_alpha)

    def acknowledge(
        self,
        recipient: tuple[int, str],
        alpha: int,
        now: float,
        config: FlashConfig,
    ) -> None:
        self.phase.acknowledge(self, recipient, alpha, now, config)

    def retain_recipients(self, visible: set[tuple[int, str]]) -> None:
        self.pending_recipients.intersection_update(visible)


@dataclass
class FlashConfig:
    """Flash animation tuning knobs with polymorphic refresh-rate detection."""

    base_color_rgb: tuple[int, int, int] = (255, 255, 255)
    flash_alpha: int = 255
    label_mask_padding_px: int = 2
    fade_in_s: float = 0.200
    hold_s: float = 0.050
    fade_out_s: float = 0.600
    frame_ms: int | None = None
    use_opengl: bool = False
    target_fps: int | None = None
    max_fps: int | None = 60
    refresh_rate_provider: FlashRefreshRateProvider = field(
        default_factory=DefaultRefreshRateProvider, repr=False
    )

    @property
    def total_duration_s(self) -> float:
        """Full configured animation interval, including both fades and hold."""
        return sum(phase.duration(self) for phase in FlashPhase.sequence(FADE_IN_PHASE))

    def __post_init__(self) -> None:
        if self.frame_ms is not None:
            return
        fps = self.target_fps
        if fps is None:
            detected = self.refresh_rate_provider.refresh_rate_hz()
            fps = detected if 30 <= detected <= 500 else 60
        if self.max_fps is not None and fps > self.max_fps:
            fps = self.max_fps
        self.frame_ms = max(1, int(1000 / fps))


_refresh_rate_provider: FlashRefreshRateProvider = DefaultRefreshRateProvider()
_config: FlashConfig | None = None


def set_flash_refresh_rate_provider(provider: FlashRefreshRateProvider) -> None:
    """Register the toolkit-specific refresh rate provider and reset cached config."""
    global _refresh_rate_provider, _config
    _refresh_rate_provider = provider
    _config = None


def get_flash_config() -> FlashConfig:
    """Return process-wide flash config using the active refresh-rate provider."""
    global _config
    if _config is None:
        _config = FlashConfig(refresh_rate_provider=_refresh_rate_provider)
    return _config


def set_flash_config(config: FlashConfig | None) -> None:
    """Replace or reset the process-wide flash config."""
    global _config
    _config = config
