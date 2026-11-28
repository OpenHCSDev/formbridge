"""Tests for hoisted toolkit-neutral OpenHCS flash coordinator and AbstractManager."""

from __future__ import annotations

from collections.abc import Callable, Collection, Coroutine, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

import pytest
from objectstate import GlobalConfigBase, ObjectState, ObjectStateRegistry, set_base_config_type

from formbridge.animation import (
    FADE_IN_PHASE,
    FADE_OUT_PHASE,
    HOLD_PHASE,
    FlashConfig,
    FlashCoordinator,
    FlashRefreshRateProvider,
    FlashSurface,
)
from formbridge.managers.abstract_manager import AbstractManager
from formbridge.managers.action_controller import (
    CodeEditorPayload,
    CodeEditorSurface,
    InteractiveCodeEditorSurface,
)
from formbridge.managers.item_hooks import AttributeItemIdProjection, ManagerItemHooks
from formbridge.managers.scope_visual_tracker import ManagerVisualSurface
from formbridge.managers.selection_controller import (
    ItemIdSelectionPayloadProjection,
    ManagerListSurface,
)
from formbridge.managers.state_binding import ManagerStateBinding
from formbridge.managers.workflows import ManagerDeletionWorkflow
from formbridge.services.host_services import UiHostServices


class FakeRefreshRateProvider(FlashRefreshRateProvider):
    def __init__(self, hz: int) -> None:
        self._hz = hz

    def refresh_rate_hz(self) -> int:
        return self._hz


class FakeFlashSurface(FlashSurface):
    def __init__(self, surface_id: int, colors: dict[str, tuple[int, int, int]]) -> None:
        self.surface_id = surface_id
        self.colors = colors
        self.visible_keys: set[str] = set(colors)
        self.frames: list[dict[str, tuple[int, int, int, int]]] = []
        self.tick_interval_ms: int | None = None
        self.tick_running = False

    def visible_recipients(self, keys: Collection[str]) -> set[tuple[int, str]]:
        return {(self.surface_id, key) for key in keys if key in self.visible_keys}

    def color_for_key(self, key: str, default_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
        return self.colors.get(key, default_rgb)

    def on_flash_frame(self, active_rgba: Mapping[str, tuple[int, int, int, int]]) -> None:
        self.frames.append(dict(active_rgba))

    def schedule_tick(self, interval_ms: int, callback: Callable[[], None]) -> None:
        del callback
        self.tick_interval_ms = interval_ms
        self.tick_running = True

    def stop_tick(self) -> None:
        self.tick_running = False


def test_flash_coordinator_cohort_clock_maximum_admission_and_completion() -> None:
    now = [10.0]
    cfg = FlashConfig(
        fade_in_s=0.2,
        hold_s=0.05,
        fade_out_s=0.5,
        max_fps=120,
        refresh_rate_provider=FakeRefreshRateProvider(144),
    )
    assert cfg.frame_ms == int(1000 / 120)

    coordinator = FlashCoordinator(config=cfg, clock=lambda: now[0])
    surface = FakeFlashSurface(1, {"scope::a": (10, 20, 30), "scope::b": (40, 50, 60)})
    coordinator.register_surface(surface)

    cohort = coordinator.queue_flash_batch(("scope::a", "scope::b"))
    assert cohort is not None
    assert surface.tick_running is True
    assert cohort.phase is FADE_IN_PHASE

    # Mid fade-in: both keys share one cohort clock.
    now[0] = 10.1
    frame = coordinator.step()
    assert frame["scope::a"][:3] == (10, 20, 30)
    assert frame["scope::b"][:3] == (40, 50, 60)
    assert frame["scope::a"][3] == frame["scope::b"][3] > 0

    # Reaching maximum alpha stays in FADE_IN until visible recipients acknowledge painting.
    now[0] = 10.25
    frame = coordinator.step()
    assert frame["scope::a"][3] == cfg.flash_alpha
    assert cohort.phase is FADE_IN_PHASE

    coordinator.acknowledge_painted((1, "scope::a"), "scope::a", cfg.flash_alpha, now=10.25)
    assert cohort.phase is FADE_IN_PHASE
    coordinator.acknowledge_painted((1, "scope::b"), "scope::b", cfg.flash_alpha, now=10.25)
    assert cohort.phase is HOLD_PHASE

    # Hold completes -> FADE_OUT -> COMPLETE prunes keys and stops surface tick.
    now[0] = 10.31
    frame = coordinator.step()
    assert cohort.phase is FADE_OUT_PHASE
    assert frame["scope::a"][3] == cfg.flash_alpha

    now[0] = 11.0
    frame = coordinator.step()
    assert frame == {}
    assert coordinator.active_keys() == frozenset()
    assert surface.tick_running is False


@dataclass(frozen=True)
class SampleConfig(GlobalConfigBase):
    name: str = "default"


@dataclass
class SampleItem:
    id: str
    scope: str


class FakeListSurface(ManagerListSurface):
    def __init__(self) -> None:
        self.rows: list[str] = []
        self.selected: list[str] = []
        self.scrolled_to: list[str] = []
        self.emitted: list[Any] = []

    def row_count(self) -> int:
        return len(self.rows)

    def row_item_at(self, index: int) -> Any:
        return self.rows[index]

    def row_item_data(self, row_item: Any) -> Any:
        return row_item

    def selected_row_items(self) -> Sequence[Any]:
        return tuple(self.selected)

    def select_row_item(self, row_item: Any) -> None:
        self.selected = [row_item]

    def scroll_to_row_item(self, row_item: Any) -> None:
        self.scrolled_to.append(row_item)

    def emit_selection(self, payload: Any) -> None:
        self.emitted.append(payload)


class FakeVisualSurface(ManagerVisualSurface):
    def __init__(self, coordinator: FlashCoordinator) -> None:
        self.coordinator = coordinator
        self.pending_flushes: list[Callable[[], None]] = []
        self.updates: list[tuple[str, set[str]]] = []
        self.flashed: list[tuple[str, ...]] = []

    def schedule_flush(self, callback: Callable[[], None]) -> None:
        self.pending_flushes.append(callback)

    def on_scope_visual_update(self, scope_id: str, changed_paths: set[str]) -> None:
        self.updates.append((scope_id, set(changed_paths)))

    def on_flash_batch(self, scope_ids: Sequence[str]) -> None:
        batch = tuple(scope_ids)
        self.flashed.append(batch)
        self.coordinator.queue_flash_batch(batch)


class FakeHostServices(UiHostServices):
    main_window = None

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.infos: list[str] = []

    def get_current_color_scheme(self) -> Any:
        return None

    def show_error_dialog(self, error_message: str, title: str = "Error") -> None:
        del title
        self.errors.append(error_message)

    def show_info_dialog(self, info_message: str, title: str = "Information") -> None:
        del title
        self.infos.append(info_message)

    def execute_async_operation(
        self,
        async_func: Callable[..., Coroutine[Any, Any, Any]],
        *args: Any,
        **kwargs: Any,
    ) -> Future:
        del async_func, args, kwargs
        fut: Future = Future()
        fut.set_result(None)
        return fut


class FakeCodeEditor(InteractiveCodeEditorSurface):
    def __init__(self) -> None:
        self.opened: list[str] = []

    def edit_code(
        self,
        *,
        initial_content: str,
        title: str,
        callback: Callable[[str], None],
        use_external: bool,
        declaration_type: type[Any] | None,
        code_data: dict[str, Any],
    ) -> None:
        del title, callback, use_external, declaration_type, code_data
        self.opened.append(initial_content)


class RemovingDeletionWorkflow(ManagerDeletionWorkflow):
    workflow_key = "test_remove_sample"

    def __init__(self, backing: list[SampleItem]) -> None:
        self._backing = backing

    def validate(self, items: list[Any]) -> bool:
        return bool(items)

    def delete(self, items: list[Any]) -> None:
        ids = {item.id for item in items}
        self._backing[:] = [item for item in self._backing if item.id not in ids]


class FakeManager(AbstractManager):
    ITEM_NAME_SINGULAR = "thread"
    ITEM_NAME_PLURAL = "threads"
    STATE_BINDING = ManagerStateBinding("items", "selected_id", "selection_signal")
    ITEM_HOOKS = ManagerItemHooks(id_projection=AttributeItemIdProjection("id"))
    SELECTION_PAYLOAD_PROJECTION = ItemIdSelectionPayloadProjection()
    CODE_EDITOR_PAYLOAD = CodeEditorPayload(content="x = 1", title="Sample")

    def __init__(self, coordinator: FlashCoordinator) -> None:
        self.items: list[SampleItem] = []
        self.selected_id = ""
        self.selection_signal = None
        self._list = FakeListSurface()
        self._visual = FakeVisualSurface(coordinator)
        self._host = FakeHostServices()
        self._editor = FakeCodeEditor()
        self.statuses: list[str] = []
        self.edited: list[SampleItem] = []
        self.changed_count = 0
        self.DELETION_WORKFLOW = RemovingDeletionWorkflow(self.items)  # type: ignore[misc]
        self._init_manager_core(flash_coordinator=coordinator)

    def list_surface(self) -> ManagerListSurface:
        return self._list

    def visual_surface(self) -> ManagerVisualSurface:
        return self._visual

    def host_services(self) -> UiHostServices:
        return self._host

    def code_editor_surface(self) -> CodeEditorSurface:
        return self._editor

    def _compute_scope_for_item(self, item: Any) -> str:
        return item.scope

    def update_item_list(self) -> None:
        self._list.rows = [item.id for item in self.items]

    def emit_items_changed(self) -> None:
        self.changed_count += 1

    def emit_status(self, message: str) -> None:
        self.statuses.append(message)

    def update_button_states(self) -> None:
        pass

    def show_item_editor(self, item: Any) -> None:
        self.edited.append(item)


def test_abstract_manager_selection_crud_dirty_tracking_and_flash_coalescing() -> None:
    set_base_config_type(SampleConfig)
    coordinator = FlashCoordinator()
    manager = FakeManager(coordinator)
    scope = "project::demo::thread::a"
    state = ObjectState(SampleConfig(), scope_id=scope)
    ObjectStateRegistry.register(state)
    try:
        item_a = SampleItem("a", scope)
        item_b = SampleItem("b", "project::demo::thread::b")
        manager.items.extend([item_a, item_b])
        manager.update_item_list()
        manager.subscribe_scope_visuals(scope)

        # Selection by item id + activation.
        manager.select_item_id("a")
        manager.handle_selection_changed()
        assert manager.selected_id == "a"
        assert manager._list.emitted == ["a"]
        manager.handle_item_activated("a")
        assert manager.edited == [item_a]

        # Dirty tracking + coalesced ObjectState flash routing.
        state.update_parameter("name", "changed")
        assert manager.dirty_fields_for(item_a) == {"name"}
        for flush in list(manager._visual.pending_flushes):
            flush()
        assert (scope,) in manager._visual.flashed
        assert coordinator.is_flashing(scope)

        # CRUD delete workflow + code editor dispatch.
        manager.handle_button_action("code")
        assert manager._editor.opened == ["x = 1"]
        manager.handle_button_action("delete")
        assert [item.id for item in manager.items] == ["b"]
        assert manager.statuses[-1] == "Deleted 1 threads"

        with pytest.raises(ValueError, match="Unknown manager item identity"):
            manager.select_item_id("missing")
    finally:
        manager.dispose_manager()
        ObjectStateRegistry.unregister(state)
