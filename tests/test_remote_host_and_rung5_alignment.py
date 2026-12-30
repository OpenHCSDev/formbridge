"""Tests for Wave 3A remote_host Rung-5 contracts, connection targets, and P65/P66/P68 alignment."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from metaclass_registry.declared_family import DeclaredFamily
from objectstate import ObjectState
from python_introspect.nominal import DeclaredRecord, FieldCodec
from zmqruntime import (
    AuthenticatedEndpointTarget,
    EndpointConnectionTarget,
    TransportMode,
)
from zmqruntime.messages import PongResponse, ServerRole
from zmqruntime.remote_access import (
    BearerSecret,
    EndpointUnreachable,
    GrantUnauthorized,
    HeldUiProfiles,
    HttpsEndpoint,
    PeerAnsweredNothing,
    PeerHoldsService,
    PeerNode,
    PeerOffline,
    PeerRefusedProfile,
    ReachedRoute,
    RecordedIssue,
    ResolvedRoute,
    ServiceDaemonStopped,
    TailnetServeUnconfigured,
    UiConnectionProfile,
    UiCredential,
)

from formbridge.bridge.dto import UiBridgeConnectionSpec
from formbridge.connection import EndpointConnectionSpec
from formbridge.forms.parameter_form_service import ParameterFormService
from formbridge.forms.parameter_info_types import MemberFamilyInfo, ParameterInfo
from formbridge.remote_host import (
    DiscoveryUnanswered,
    HeldPastedProfile,
    HostAddressEntry,
    HostChoiceRow,
    HostListing,
    HostPickerHost,
    HostPickerRow,
    LocalHostRow,
    PeersFoundAnswer,
    RejectedPastedProfile,
    RemoteOnlyHostPickerHost,
    host_connect_decision,
    host_switcher_discovery_prompt,
    host_switcher_failure_prompt,
)
from formbridge.services.zmq_server_scan_service import EndpointObservationSnapshot


def _make_profile(
    url: str = "https://ts-gaming.tail553874.ts.net:10000/mcp",
    *,
    address: str = "",
    expires_at: float = 2_000_000_000.0,
) -> UiConnectionProfile:
    route = ReachedRoute(address=address) if address else ResolvedRoute()
    return UiConnectionProfile(
        endpoint=HttpsEndpoint.from_url_text(url),
        credential=UiCredential(
            grant_id="grant-wave3",
            namespace="openhcs",
            expires_at=expires_at,
            issued=RecordedIssue(issued_at=1_900_000_000.0),
            token=BearerSecret("tok_wave3_ABC123"),
        ),
        route=route,
    )


def test_connection_spec_and_ui_bridge_spec_roundtrip_with_zmqruntime_targets() -> None:
    spec = EndpointConnectionSpec(
        host="127.0.0.1",
        port=5555,
        transport_mode=TransportMode.TCP,
        persistent=False,
    )
    target = spec.to_connection_target(timeout_ms=3500)
    assert target == EndpointConnectionTarget(
        host="127.0.0.1",
        port=5555,
        transport_mode=TransportMode.TCP,
        persistent=False,
        timeout_ms=3500,
    )
    assert EndpointConnectionSpec.from_connection_target(target) == spec

    bridge_spec = UiBridgeConnectionSpec(
        host="127.0.0.1",
        port=7777,
        transport_mode=TransportMode.TCP,
        persistent=True,
        timeout_ms=4000,
        auth_token="bridge-secret",
        descriptor_file_path="/tmp/ui.json",
    )
    auth_target = bridge_spec.to_authenticated_target(bridge_instance_id="ui-01")
    assert auth_target == AuthenticatedEndpointTarget(
        host="127.0.0.1",
        port=7777,
        transport_mode=TransportMode.TCP,
        persistent=True,
        timeout_ms=4000,
        auth_token="bridge-secret",
        bridge_instance_id="ui-01",
    )
    restored = UiBridgeConnectionSpec.from_authenticated_target(
        auth_target,
        descriptor_file_path="/tmp/ui.json",
    )
    assert restored == bridge_spec


def test_local_host_row_harmonizes_with_endpoint_observation_snapshot() -> None:
    pong = PongResponse(
        port=5555,
        control_port=6555,
        ready=True,
        server="ExecutionServer",
        server_role=ServerRole.EXECUTION,
    )
    snapshot = EndpointObservationSnapshot.from_responses((pong,))
    row = LocalHostRow(detail=snapshot.live_detail())
    assert row.label() == "This machine · 1 live servers"
    assert row.rewrite_arguments(("openhcs", "--connection-profile", "/old.json")) == ("openhcs",)


class _FakeHostApp(HostPickerHost):
    def __init__(self, store: HeldUiProfiles) -> None:
        self._store = store
        self.opened: list[HostChoiceRow] = []
        self.asked: list[object] = []
        self.copied: list[str] = []
        self.opened_paths: list[Path] = []
        self.warnings: list[str] = []
        self.next_paste_text: str = ""

    def profile_store(self) -> HeldUiProfiles:
        return self._store

    def open_host(self, choice: HostChoiceRow) -> None:
        self.opened.append(choice)

    def ask_peer_for_profile(self, found: object) -> None:
        self.asked.append(found)

    def copy_to_clipboard(self, text: str) -> None:
        self.copied.append(text)

    def paste_profile(self, accept_json: Callable[[str], object]) -> None:
        accept_json(self.next_paste_text)

    def open_held_profile(self, path: Path) -> None:
        self.opened_paths.append(path)

    def show_host_warning(self, message: str, title: str = "Remote Host") -> None:
        del title
        self.warnings.append(message)


class _FakeListing(HostListing):
    def __init__(self, host: _FakeHostApp) -> None:
        self._host = host
        self.rendered: tuple[HostPickerRow, ...] = ()
        self.status: str = self.initial_prompt

    def picker_host(self) -> HostPickerHost:
        return self._host

    def show_rows(self, rows: tuple[HostPickerRow, ...]) -> None:
        self.rendered = rows

    def say_discovery(self, found_count: int) -> None:
        self.status = host_switcher_discovery_prompt(found_count)

    def say_failure(self, reason: str) -> None:
        self.status = host_switcher_failure_prompt(reason)


class _FakeAddressBox(HostAddressEntry):
    def __init__(self, text: str = "") -> None:
        self.value = text

    def typed_address(self) -> str:
        return self.value

    def clear_address(self) -> None:
        self.value = ""


class _FakeRemoteOnlyApp(RemoteOnlyHostPickerHost, _FakeHostApp):
    pass


def test_host_listing_merge_forget_address_and_nominal_remediation(tmp_path: Path) -> None:
    # Verify plain-type metaclass on Rung-5 behavior parents (Qt Shiboken & Textual safe)
    for parent in (HostListing, HostAddressEntry, HostPickerHost, RemoteOnlyHostPickerHost):
        assert type(parent) is type

    store = HeldUiProfiles(service_namespace="openhcs", state_root=tmp_path / "state")
    held_gaming = _make_profile(address="100.64.0.10")
    store.hold_for_peer("ts-gaming", "100.64.0.10", held_gaming)

    app = _FakeHostApp(store)
    listing = _FakeListing(app)
    listing.relist()
    assert len(listing.rendered) == 2
    assert listing.rendered[0].label() == "This machine"

    peer_gaming = PeerHoldsService(
        peer=PeerNode(name="ts-gaming", address="100.64.0.10", online=True),
        unit_count=4,
        unit_label="pipelines",
    )
    peer_colab = PeerHoldsService(
        peer=PeerNode(name="colab-350m", address="100.64.0.22", online=True),
        unit_count=1,
        unit_label="runs",
    )
    peer_off = PeerOffline(peer=PeerNode(name="laptop-off", address="100.64.0.99", online=False))

    app.found_peers = (peer_gaming, peer_colab, peer_off)
    PeersFoundAnswer(app.found_peers).shown_in(listing)

    # ts-gaming upgraded HeldHostRow in-place; colab added; offline skipped
    assert [row.label() for row in listing.rendered] == [
        "This machine",
        "ts-gaming · 4 pipelines",
        "colab-350m · 1 runs",
    ]
    assert listing.status == "Open a host · 2 found · Esc returns"

    # Selecting upgraded HeldHostRow opens the existing profile instead of re-asking peer
    held_row = listing.rendered[1]
    assert held_row.label() == "ts-gaming · 4 pipelines"
    held_row.chosen(app)
    assert len(app.opened) == 1
    assert app.asked == []

    remote_app = _FakeRemoteOnlyApp(store)
    assert len(remote_app.offered_hosts(1000.0)) == 1

    # Selecting DiscoveredPeerHostRow asks peer for profile
    listing.rendered[2].chosen(app)
    assert app.asked == [peer_colab]

    # Forgetting saved host removes its 0o600 profile file and relists it as DiscoveredPeerHostRow
    actions = held_row.held_actions(listing)
    assert len(actions) == 1
    actions[0].trigger()
    assert store.openable(now=1000.0) == ()
    assert [row.label() for row in listing.rendered] == [
        "This machine",
        "ts-gaming · 4 pipelines",
        "colab-350m · 1 runs",
    ]

    # Manual SSH/host entry submits NamedPeerHost and clears input
    addr = _FakeAddressBox("  root@vast.example:22022  ")
    addr.submit_address(app)
    assert addr.value == ""
    assert len(app.asked) == 2

    DiscoveryUnanswered("tailscale offline").shown_in(listing)
    assert listing.status == "Discovery: tailscale offline · Esc returns"

    # Test nominal zero-regex HostConnectDecisions across all PeerRefusalReason variants
    for reason in (
        TailnetServeUnconfigured(local_port=8766, suggested_https_port=10000),
        ServiceDaemonStopped(service_name="openhcs", start_command="openhcs serve"),
        GrantUnauthorized(grant_command="openhcs grant-ui", detail="funnel"),
    ):
        decision = host_connect_decision(
            PeerRefusedProfile(found=peer_colab, reason=reason),
            app,
        )
        assert decision.peer_name == "colab-350m"
        assert len(decision.options) == 2
        decision.options[0].trigger()
        assert len(app.copied) >= 1

    # Test paste-profile remediation flow (valid JSON vs invalid JSON)
    unreach_decision = host_connect_decision(
        PeerAnsweredNothing(found=peer_colab, reason=EndpointUnreachable(detail="timeout")),
        app,
    )
    assert len(unreach_decision.options) == 1
    app.next_paste_text = "{bad-json"
    unreach_decision.options[0].trigger()
    assert len(app.warnings) == 1
    assert app.opened_paths == []

    rejected = app.hold_pasted_profile_text("   ")
    assert isinstance(rejected, RejectedPastedProfile)
    assert "empty" in rejected.summary()

    minted = _make_profile("https://colab.tail553874.ts.net:10000/mcp")
    app.next_paste_text = FieldCodec.compact(FieldCodec.encode(minted, UiConnectionProfile))
    unreach_decision.options[0].trigger()
    assert len(app.opened_paths) == 1
    assert app.opened_paths[0].is_file()

    minted2 = _make_profile("https://vast.tail553874.ts.net:10000/mcp")
    held_out = app.hold_pasted_profile_text(
        FieldCodec.compact(FieldCodec.encode(minted2, UiConnectionProfile))
    )
    assert isinstance(held_out, HeldPastedProfile)
    assert held_out.path.is_file()


class _SamplePolicy(DeclaredFamily, affix="Policy"):
    """Sample Rung-5 DeclaredFamily policy hierarchy testing P65/P66/P68 alignment."""


@dataclass(frozen=True)
class _WarmupPolicy(_SamplePolicy):
    warmup_steps: int = 100


@dataclass(frozen=True)
class _CosinePolicy(_SamplePolicy):
    min_lr: float = 1e-5
    cycles: int = 2


@dataclass(frozen=True)
class _TrainerSpec(DeclaredRecord):
    policy: _SamplePolicy = _WarmupPolicy()
    policy_cls: type[_SamplePolicy] = _WarmupPolicy


def test_rung5_declared_family_roundtrip_p65_p66_p68() -> None:
    spec = _TrainerSpec()
    state = ObjectState(spec)

    # P68: initial member exposes policy.warmup_steps; switching member retires warmup_steps
    assert "policy.warmup_steps" in state.parameters
    state.update_parameter("policy", _CosinePolicy(min_lr=2e-5, cycles=3))
    assert "policy.warmup_steps" not in state.parameters
    assert state.parameters["policy.min_lr"] == 2e-5
    assert state.parameters["policy.cycles"] == 3

    # P65 & P66: registered class annotation & concrete policy subtype pass form service
    reconstructed = state.to_object()
    assert isinstance(reconstructed, _TrainerSpec)
    assert reconstructed.policy == _CosinePolicy(min_lr=2e-5, cycles=3)
    service = ParameterFormService()
    assert (
        service.resolve_declared_field_path("policy", _CosinePolicy, _TrainerSpec)
        is _CosinePolicy
    )
    policy_info = ParameterInfo.create("policy", _SamplePolicy, reconstructed.policy)
    assert isinstance(policy_info, MemberFamilyInfo)
    cls_info = ParameterInfo.create("policy_cls", type[_SamplePolicy], reconstructed.policy_cls)
    assert cls_info.current_value is _WarmupPolicy



@dataclass(frozen=True)
class _SampleRemoteStudioConfig(DeclaredRecord):
    learning_rate: float = 1e-3
    batch_size: int = 32
    use_amp: bool = True
    optimizer: str = "adamw"


def test_formgen_remote_service_and_thin_client_roundtrip_and_observation() -> None:
    from arraybridge.wire_frame import ArrayWireFrame, ArrayWireHeader, ZlibArrayWireCompression
    from zmqruntime.transfer import RemoteStreamTransferPayload

    from formbridge.remote_studio import (
        CallableStudioRunController,
        FormGenRemoteClient,
        FormGenRemoteService,
        StudioFramesObservationView,
        StudioRunPhase,
        StudioRunStatusResult,
    )

    def _start_run(
        cfg: _SampleRemoteStudioConfig,
        svc: FormGenRemoteService[_SampleRemoteStudioConfig],
        label: str,
    ) -> StudioRunStatusResult:
        return svc.publish_run_status(
            run_id=label or "run-001",
            phase=StudioRunPhase.RUNNING,
            progress_fraction=0.25,
            status_line=f"Training batch={cfg.batch_size} lr={cfg.learning_rate}",
            metrics={"loss": 0.42},
        )

    def _cancel_run(
        run_id: str,
        svc: FormGenRemoteService[_SampleRemoteStudioConfig],
    ) -> StudioRunStatusResult:
        return svc.publish_run_status(
            run_id=run_id,
            phase=StudioRunPhase.CANCELLED,
            progress_fraction=0.25,
            status_line="Cancelled by user",
        )

    service = FormGenRemoteService(
        _SampleRemoteStudioConfig(),
        title="Personal Model Remote Studio",
        run_controller=CallableStudioRunController(start_fn=_start_run, cancel_fn=_cancel_run),
    )
    client = FormGenRemoteClient(service.local_access())

    # 1. FieldCodec-derived StudioFieldProjection schema & typed ObjectState binding
    typed_state, initial_form = client.bind_typed_object_state(_SampleRemoteStudioConfig)
    assert initial_form.title == "Personal Model Remote Studio"
    assert typed_state.get_current_values()["batch_size"] == 32
    by_path = {proj.field_path: proj for proj in initial_form.fields}
    assert by_path["batch_size"].value_schema == {"type": "integer"}
    assert by_path["use_amp"].value_schema == {"type": "boolean"}

    # 2. Mutate fields & verify typed ObjectState + source roundtrip
    mutated = client.mutate_fields({"batch_size": 64, "learning_rate": 0.0025})
    assert "batch_size" in mutated.dirty_paths
    typed_cfg = client.decode_typed_config(_SampleRemoteStudioConfig, mutated)
    assert typed_cfg.batch_size == 64
    assert typed_cfg.learning_rate == 0.0025

    restored = client.apply_source('{"learning_rate": 0.0005, "batch_size": 16, "use_amp": false, "optimizer": "sgd"}')
    typed_restored = client.decode_typed_config(_SampleRemoteStudioConfig, restored)
    assert typed_restored.batch_size == 16
    assert typed_restored.use_amp is False
    assert typed_restored.optimizer == "sgd"

    # 3. Run lifecycle + pure-Python ArrayWireFrame push streaming (zero NumPy required to read raw_bytes)
    started = client.start_run(run_label="exp-42")
    assert started.run_id == "exp-42"
    assert started.phase is StudioRunPhase.RUNNING
    assert started.metrics["loss"] == 0.42

    hdr = ArrayWireHeader(
        shape=(4, 4),
        dtype="|u1",
        itemsize=1,
        compression=ZlibArrayWireCompression,
    )
    raw_pixels = bytes(range(16))
    wire_frame = ArrayWireFrame(
        header=hdr,
        payload=ZlibArrayWireCompression.encode_bytes(raw_pixels),
    )
    service.publish_transfer_channels(
        {"preview_rgb": RemoteStreamTransferPayload.from_wire_frame(wire_frame)},
        step_label="step-100",
    )
    frames_batch = client.get_frames()
    assert frames_batch.step_label == "step-100"
    assert len(frames_batch.channels) == 1
    assert frames_batch.channels[0].channel == "preview_rgb"
    assert frames_batch.channels[0].transfer.shape_tuple() == (4, 4)
    assert frames_batch.channels[0].transfer.raw_bytes() == raw_pixels

    cancelled = client.cancel_run()
    assert cancelled.phase is StudioRunPhase.CANCELLED

    # 4. Verify ObservationService pushes StudioFramesObservationView snapshots
    rev = service.current_revision()
    assert str(StudioFramesObservationView.selection_key()) in rev.snapshots


_ANDROID_BLOCKED: frozenset[str] = frozenset(
    {"_posixshmem", "_multiprocessing", "zmq", "psutil", "portalocker", "numpy", "torch", "PySide6", "textual"}
)


class _FormbridgeAndroidBlocker:
    def find_spec(self, fullname: str, path: object = None, target: object = None) -> None:
        del path, target
        top = fullname.split(".")[0]
        if fullname in _ANDROID_BLOCKED or top in _ANDROID_BLOCKED:
            raise ModuleNotFoundError(f"Blocked on Android thin client: {fullname}")
        return None


def _run_formbridge_android_sandbox_probe() -> int:
    import importlib
    import sys

    for loaded in tuple(sys.modules):
        if loaded in _ANDROID_BLOCKED or loaded.split(".")[0] in _ANDROID_BLOCKED:
            del sys.modules[loaded]
    sys.meta_path.insert(0, _FormbridgeAndroidBlocker())  # type: ignore[arg-type]

    for mod_name in (
        "formbridge",
        "formbridge.connection",
        "formbridge.remote_host",
        "formbridge.remote_studio",
    ):
        importlib.import_module(mod_name)
    return 0


def test_formbridge_remote_modules_import_under_android_thin_client_blocker() -> None:
    import subprocess
    import sys

    proc = subprocess.run(
        (sys.executable, "-B", __file__, "--formbridge-android-probe"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"formbridge Android sandbox import failed:\n{proc.stderr or proc.stdout}"


if __name__ == "__main__":
    import sys as _sys

    if "--formbridge-android-probe" in _sys.argv[1:]:
        raise SystemExit(_run_formbridge_android_sandbox_probe())
