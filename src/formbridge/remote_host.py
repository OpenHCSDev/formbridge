"""Toolkit-neutral remote host selection, discovery merge, and nominal refusal remediation.

Provides plain-``type``-metaclass behavior parents (``HostRemediationSurface``,
``HostPickerHost``, ``RemoteOnlyHostPickerHost``, ``HostAddressEntry``, ``HostListing``)
so PySide6 widgets (``Shiboken.ObjectType``) and Textual widgets compose them via
TOSEM Paper 1 Rung-5 multiple inheritance without metaclass conflicts, wrapper
forwarding, or regex scraping of shell remediation commands.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import ClassVar

from metaclass_registry.mro_dispatch import MroDispatch, handles
from python_introspect.nominal import FieldCodec, MalformedRecord
from zmqruntime.remote_access import (
    AskedPeerProfile,
    CopyCommandRemediation,
    DiscoveredPeer,
    HeldUiProfiles,
    NamedPeerHost,
    PasteProfileRemediation,
    RemediationAction,
    UiConnectionProfile,
)

from formbridge.services.zmq_server_scan_service import EndpointObservationSnapshot

DEFAULT_PROFILE_FLAG = "--connection-profile"
HOST_SWITCHER_INITIAL_PROMPT = "Open a host · probing peers · Esc returns"


def host_switcher_discovery_prompt(found_count: int) -> str:
    """Status-line text once peer discovery answered with ``found_count`` openable hosts."""
    return f"Open a host · {found_count} found · Esc returns"


def host_switcher_failure_prompt(reason: str) -> str:
    """Status-line text when peer discovery failed."""
    return f"Discovery: {reason} · Esc returns"


@dataclass(frozen=True, slots=True)
class HostMenuAction:
    """Toolkit-neutral context or secondary action offered on a ``HostPickerRow``."""

    title: str
    invoke: Callable[[], object]

    def trigger(self) -> object:
        return self.invoke()


@dataclass(frozen=True, slots=True)
class BoundRemediationOption:
    """Toolkit-neutral remediation button/action bound to a ``HostRemediationSurface``."""

    label: str
    description: str
    invoke: Callable[[], object]

    def trigger(self) -> object:
        return self.invoke()


@dataclass(frozen=True, slots=True)
class HostConnectDecision:
    """Complete presentation payload for a refused or unanswered peer connection attempt."""

    peer_name: str
    summary: str
    options: tuple[BoundRemediationOption, ...]


class PastedProfileOutcome(ABC):
    """Nominal result of validating and storing a user-pasted ``UiConnectionProfile``."""

    @abstractmethod
    def summary(self) -> str:
        """Human-readable outcome description."""


@dataclass(frozen=True, slots=True)
class HeldPastedProfile(PastedProfileOutcome):
    """Pasted profile passed nominal validation, was saved ``0o600``, and opened."""

    path: Path

    def summary(self) -> str:
        return f"Held profile at {self.path}"


@dataclass(frozen=True, slots=True)
class RejectedPastedProfile(PastedProfileOutcome):
    """Pasted text was empty or failed nominal schema/filesystem checks."""

    reason: str

    def summary(self) -> str:
        return self.reason


class HostRemediationSurface:
    """Plain-``type``-metaclass surface handling profile persistence, clipboard, and warnings.

    Decodes pasted ``UiConnectionProfile`` JSON nominally in-memory via ``FieldCodec``
    before touching disk so malformed or untrusted text never creates temporary files.
    """

    def profile_store(self) -> HeldUiProfiles:
        raise NotImplementedError

    def copy_to_clipboard(self, text: str) -> None:
        raise NotImplementedError

    def paste_profile(self, accept_json: Callable[[str], object]) -> None:
        raise NotImplementedError

    def open_held_profile(self, path: Path) -> None:
        raise NotImplementedError

    def show_host_warning(self, message: str, title: str = "Remote Host") -> None:
        raise NotImplementedError

    def hold_pasted_profile_text(
        self,
        raw_json: str,
        *,
        peer_name: str = "",
        peer_address: str = "",
    ) -> PastedProfileOutcome:
        """Validate ``raw_json`` nominally, persist ``0o600``, and open the held profile."""
        stripped = raw_json.strip()
        if not stripped:
            reason = "Nothing to paste — the profile text was empty."
            self.show_host_warning(reason)
            return RejectedPastedProfile(reason=reason)
        try:
            parsed = FieldCodec.parse(stripped.encode("utf-8"))
            profile = FieldCodec.decode(UiConnectionProfile, parsed)
            store = self.profile_store()
            if peer_name and peer_address:
                held_path = store.hold_for_peer(peer_name, peer_address, profile)
            else:
                held_path = store.hold_profile(profile)
        except (MalformedRecord, OSError, ValueError) as error:
            reason = f"Could not hold that profile: {error}"
            self.show_host_warning(reason)
            return RejectedPastedProfile(reason=reason)
        self.open_held_profile(held_path)
        return HeldPastedProfile(path=held_path)


class HostConnectDecisions(MroDispatch):
    """Nominal ``MroDispatch`` binding wire ``RemediationAction`` records to UI callbacks."""

    @handles(CopyCommandRemediation)
    def bind_copy_command(
        self,
        action: CopyCommandRemediation,
        surface: HostRemediationSurface,
        peer_name: str,
        peer_address: str,
    ) -> BoundRemediationOption:
        del peer_name, peer_address
        return BoundRemediationOption(
            label=action.label,
            description=action.description,
            invoke=partial(surface.copy_to_clipboard, action.command),
        )

    @handles(PasteProfileRemediation)
    def bind_paste_profile(
        self,
        action: PasteProfileRemediation,
        surface: HostRemediationSurface,
        peer_name: str,
        peer_address: str,
    ) -> BoundRemediationOption:
        accept = partial(
            surface.hold_pasted_profile_text,
            peer_name=peer_name,
            peer_address=peer_address,
        )
        return BoundRemediationOption(
            label=action.label,
            description=action.description,
            invoke=partial(surface.paste_profile, accept),
        )

    def bind_action(
        self,
        action: RemediationAction,
        surface: HostRemediationSurface,
        *,
        peer_name: str,
        peer_address: str = "",
    ) -> BoundRemediationOption:
        handler = type(self).handler_for(type(action))
        bound: BoundRemediationOption = handler(self, action, surface, peer_name, peer_address)
        return bound

    def decision_for(
        self,
        asked: AskedPeerProfile,
        surface: HostRemediationSurface,
    ) -> HostConnectDecision:
        peer = asked.found.peer
        raw_actions = tuple(
            action
            for reason in asked.refusal_reasons()
            for action in reason.remediation_actions(peer.name)
        )
        effective_actions = raw_actions or (PasteProfileRemediation.for_peer(peer.name),)
        bound_options = tuple(
            self.bind_action(
                action,
                surface,
                peer_name=peer.name,
                peer_address=peer.address,
            )
            for action in effective_actions
        )
        summary = asked.refusal_summary() or f"{peer.name}: could not connect."
        return HostConnectDecision(
            peer_name=peer.name,
            summary=summary,
            options=bound_options,
        )


_HOST_DECISIONS = HostConnectDecisions()


def host_connect_decision(
    asked: AskedPeerProfile,
    surface: HostRemediationSurface,
) -> HostConnectDecision:
    """Bind a peer's nominal refusal or non-answer into a ``HostConnectDecision``."""
    return _HOST_DECISIONS.decision_for(asked, surface)


class HostPickerRow(ABC):
    """One row in a Qt or Textual host switcher and its polymorphic selection behavior."""

    @abstractmethod
    def label(self) -> str:
        """Single-line display label for this host row."""

    @abstractmethod
    def chosen(self, host: HostPickerHost) -> None:
        """Execute selection of this row on ``host``."""

    def claimed_peer_indices(self, peers: Sequence[DiscoveredPeer]) -> tuple[int, ...]:
        """Indices in ``peers`` already represented by this row (empty by default)."""
        del peers
        return ()

    def with_discovered(self, found: DiscoveredPeer) -> HostPickerRow:
        """Return this row decorated with live discovery metadata."""
        del found
        return self

    def held_actions(self, listing: HostListing) -> tuple[HostMenuAction, ...]:
        """Secondary/context actions available on this row (e.g., forgetting a saved profile)."""
        del listing
        return ()

    def remove(self) -> None:
        """Delete persistent backing state if this row is user-saved."""
        return None

    @staticmethod
    def merge_discovered(
        rows: Sequence[HostPickerRow],
        found: Sequence[DiscoveredPeer],
    ) -> tuple[HostPickerRow, ...]:
        """Merge ``rows`` with discovered openable peers without revoking active sibling grants."""
        openable_peers = tuple(
            candidate for entry in found for candidate in entry.openable()
        )
        matched: set[int] = set()
        upgraded: list[HostPickerRow] = []
        for row in rows:
            hits = row.claimed_peer_indices(openable_peers)
            if hits:
                first_idx = hits[0]
                matched.update(hits)
                upgraded.append(row.with_discovered(openable_peers[first_idx]))
            else:
                upgraded.append(row)
        unmatched = tuple(
            DiscoveredPeerHostRow(peer)
            for idx, peer in enumerate(openable_peers)
            if idx not in matched
        )
        return (*upgraded, *unmatched)


class HostChoiceRow(HostPickerRow):
    """Immediately openable host row (local machine or unexpired held profile)."""

    def chosen(self, host: HostPickerHost) -> None:
        host.open_host(self)

    def rewrite_arguments(
        self,
        argv: Sequence[str],
        *,
        profile_flag: str = DEFAULT_PROFILE_FLAG,
    ) -> tuple[str, ...]:
        """Return ``argv`` rewritten so a relaunch opens this host choice."""
        stripped = self.strip_profile_flag(argv, profile_flag)
        return self._append_selection_arguments(stripped, profile_flag)

    @staticmethod
    def strip_profile_flag(argv: Sequence[str], profile_flag: str) -> tuple[str, ...]:
        remaining = list(argv)
        while profile_flag in remaining:
            index = remaining.index(profile_flag)
            del remaining[index : index + 2]
        return tuple(remaining)

    @abstractmethod
    def _append_selection_arguments(
        self,
        base_argv: tuple[str, ...],
        profile_flag: str,
    ) -> tuple[str, ...]:
        """Append any CLI flags needed to select this host."""


@dataclass(frozen=True, slots=True)
class LocalHostRow(HostChoiceRow):
    """This machine's local runtime, optionally summarizing live local ZMQ servers."""

    title: str = "This machine"
    detail: str = ""

    @classmethod
    def from_endpoint_snapshot(
        cls,
        snapshot: EndpointObservationSnapshot,
        *,
        title: str = "This machine",
        unit_label: str = "live servers",
    ) -> LocalHostRow:
        """Harmonize ``EndpointObservationSnapshot`` live local heartbeats with ``HostListing``."""
        live_count = len(snapshot.responses)
        detail = f"{live_count} {unit_label}" if live_count > 0 else ""
        return cls(title=title, detail=detail)

    def label(self) -> str:
        return f"{self.title} · {self.detail}" if self.detail else self.title

    def _append_selection_arguments(
        self,
        base_argv: tuple[str, ...],
        profile_flag: str,
    ) -> tuple[str, ...]:
        del profile_flag
        return base_argv


@dataclass(frozen=True, slots=True)
class HeldHostRow(HostChoiceRow):
    """Remote host backed by a locally persisted, unexpired ``0o600`` ``UiConnectionProfile``."""

    path: Path
    profile: UiConnectionProfile
    default_label: str
    live_label: str = ""

    def label(self) -> str:
        return self.live_label or self.default_label

    def claimed_peer_indices(self, peers: Sequence[DiscoveredPeer]) -> tuple[int, ...]:
        return tuple(
            idx
            for idx, candidate in enumerate(peers)
            if self.profile.route.reaches(candidate.peer.address)
        )

    def with_discovered(self, found: DiscoveredPeer) -> HeldHostRow:
        return HeldHostRow(
            path=self.path,
            profile=self.profile,
            default_label=self.default_label,
            live_label=found.label(),
        )

    def _append_selection_arguments(
        self,
        base_argv: tuple[str, ...],
        profile_flag: str,
    ) -> tuple[str, ...]:
        return (*base_argv, profile_flag, str(self.path))

    def held_actions(self, listing: HostListing) -> tuple[HostMenuAction, ...]:
        return (HostMenuAction("Forget this host", partial(listing.forget, self)),)

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class DiscoveredPeerHostRow(HostPickerRow):
    """Discovered remote peer without a held profile yet; selecting requests a profile offer."""

    found: DiscoveredPeer

    def label(self) -> str:
        return self.found.label()

    def chosen(self, host: HostPickerHost) -> None:
        host.ask_peer_for_profile(self.found)


class HostPickerHost(HostRemediationSurface):
    """Plain-``type``-metaclass desktop application capability opening local and remote hosts."""

    found_peers: tuple[DiscoveredPeer, ...] = ()
    local_host_title: str = "This machine"
    profile_flag: str = DEFAULT_PROFILE_FLAG

    def local_host_row(self) -> LocalHostRow:
        return LocalHostRow(title=self.local_host_title)

    def held_host_rows(self, now: float) -> tuple[HeldHostRow, ...]:
        return tuple(
            HeldHostRow(
                path=entry.path,
                profile=profile,
                default_label=entry.label(),
            )
            for entry in self.profile_store().held(now)
            for profile in entry.openable_profiles()
        )

    def offered_hosts(self, now: float) -> tuple[HostChoiceRow, ...]:
        return (self.local_host_row(), *self.held_host_rows(now))

    def open_host(self, choice: HostChoiceRow) -> None:
        raise NotImplementedError

    def ask_peer_for_profile(self, found: DiscoveredPeer) -> None:
        raise NotImplementedError

    def ask_typed_host(self, typed: str) -> None:
        if address := typed.strip():
            self.ask_peer_for_profile(NamedPeerHost.typed(address))


class RemoteOnlyHostPickerHost(HostPickerHost):
    """Plain-``type``-metaclass mobile/thin-client host capability without a local daemon."""

    def offered_hosts(self, now: float) -> tuple[HostChoiceRow, ...]:
        return self.held_host_rows(now)


class HostAddressEntry:
    """Plain-``type`` manual host entry shared by Qt ``QLineEdit`` and Textual ``Input``."""

    address_placeholder: ClassVar[str] = "Add a machine by name, IP, or user@host:port"

    def typed_address(self) -> str:
        raise NotImplementedError

    def clear_address(self) -> None:
        raise NotImplementedError

    def submit_address(self, host: HostPickerHost) -> None:
        host.ask_typed_host(self.typed_address())
        self.clear_address()


class HostListing:
    """Plain-``type``-metaclass host listing shared by Qt ``QFrame`` and Textual ``Widget``."""

    hosts_title: ClassVar[str] = "Hosts"
    initial_prompt: ClassVar[str] = HOST_SWITCHER_INITIAL_PROMPT

    def picker_host(self) -> HostPickerHost:
        raise NotImplementedError

    def held_rows(self) -> tuple[HostPickerRow, ...]:
        return self.picker_host().offered_hosts(time.time())

    def show_rows(self, rows: tuple[HostPickerRow, ...]) -> None:
        raise NotImplementedError

    def listed(self) -> tuple[HostPickerRow, ...]:
        return HostPickerRow.merge_discovered(self.held_rows(), self.picker_host().found_peers)

    def relist(self) -> None:
        self.show_rows(self.listed())

    def forget(self, row: HostPickerRow) -> None:
        row.remove()
        self.relist()

    def say_discovery(self, found_count: int) -> None:
        del found_count

    def say_failure(self, reason: str) -> None:
        del reason


class DiscoveryAnswer(ABC):
    """Nominal outcome of peer discovery broadcast to active ``HostListing`` views."""

    @abstractmethod
    def shown_in(self, listing: HostListing) -> None:
        """Apply this discovery update to ``listing``."""


@dataclass(frozen=True, slots=True)
class PeersFoundAnswer(DiscoveryAnswer):
    """Peer discovery completed; ``host.found_peers`` holds the latest ``found`` tuple."""

    found: tuple[DiscoveredPeer, ...]

    def shown_in(self, listing: HostListing) -> None:
        listing.relist()
        openable_count = sum(len(entry.openable()) for entry in self.found)
        listing.say_discovery(openable_count)


@dataclass(frozen=True, slots=True)
class DiscoveryUnanswered(DiscoveryAnswer):
    """Peer discovery transport failed; previously listed rows stay intact."""

    reason: str

    def shown_in(self, listing: HostListing) -> None:
        listing.say_failure(self.reason)
