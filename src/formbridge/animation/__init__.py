"""Toolkit-neutral OpenHCS flash animation engine with polymorphic backend surfaces."""

from formbridge.animation.flash_config import (
    COMPLETE_PHASE,
    FADE_IN_PHASE,
    FADE_OUT_PHASE,
    HOLD_PHASE,
    CompletePhase,
    DefaultRefreshRateProvider,
    FadeInPhase,
    FadeOutPhase,
    FlashConfig,
    FlashPhase,
    FlashPlayback,
    FlashRefreshRateProvider,
    HoldPhase,
    TimedFlashPhase,
    get_flash_config,
    set_flash_config,
    set_flash_refresh_rate_provider,
)
from formbridge.animation.flash_coordinator import FlashCoordinator, FlashSurface

__all__ = [
    "COMPLETE_PHASE",
    "CompletePhase",
    "DefaultRefreshRateProvider",
    "FADE_IN_PHASE",
    "FADE_OUT_PHASE",
    "FadeInPhase",
    "FadeOutPhase",
    "FlashConfig",
    "FlashCoordinator",
    "FlashPhase",
    "FlashPlayback",
    "FlashRefreshRateProvider",
    "FlashSurface",
    "HOLD_PHASE",
    "HoldPhase",
    "TimedFlashPhase",
    "get_flash_config",
    "set_flash_config",
    "set_flash_refresh_rate_provider",
]
