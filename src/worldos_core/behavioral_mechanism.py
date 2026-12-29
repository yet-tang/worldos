"""Read-only behavioral paths. Adjacency is evidence of order, never attribution."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from itertools import permutations, zip_longest
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from .behavioral_phenotype import (
    PHENOTYPE_EVENT_TYPES,
    behavioral_event_type,
    matches_phenotype,
)
from .behavioral_trajectory import (
    TrajectoryMilestone,
    _canonical_hash,
    build_behavioral_trajectory,
)
from .events import Event


class Evidence(TrajectoryMilestone):
    event_id: str
    behavior: str
    target_id: str | None = None
    recipients: tuple[str, ...] = ()

    def key(self) -> tuple[Any, ...]:
        return self.behavior, self.actor_id, self.subject_ids, self.target_id, self.recipients


class Stage(BaseModel):
    domain: str
    event_count: int
    participants: tuple[str, ...]
    participant_count: int
    first_tick: int
    last_tick: int
    span: int
    evidence: tuple[Evidence, ...]

    def key(self) -> tuple[Any, ...]:
        return self.domain, tuple((e.tick, e.key()) for e in self.evidence)


class Transition(BaseModel):
    source_index: int
    target_index: int
    from_sequence: int
    to_sequence: int


class MechanismSignature(BaseModel):
    timeline_id: str
    domains: tuple[str, ...]
    stages: tuple[Stage, ...]
    transitions: tuple[Transition, ...]
    signature_fingerprint: str
    evidence_digest: str


Presence = Literal["treatment", "control", "both", "neither"]


class TransitionDelta(BaseModel):
    presence: Presence
    present_delta: int
    count_delta: int


class StageDelta(BaseModel):
    presence: Presence
    stage_count_delta: int
    event_count_delta: int
    participant_count_delta: int
    added_participants: tuple[str, ...]
    removed_participants: tuple[str, ...]
    first_tick_delta: int | None
    last_tick_delta: int | None
    span_delta: int


class StageDifference(BaseModel):
    treatment_index: int | None
    control_index: int | None


class MechanismComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")
    treatment: MechanismSignature
    control: MechanismSignature
    identical: bool
    first_divergence_index: int | None
    first_divergence_tick: int | None
    divergent_stages: tuple[StageDifference, ...]
    stage_deltas: dict[str, StageDelta]
    transition_deltas: dict[str, TransitionDelta]
    transition_order_changed: bool
    same_endpoint_different_path: bool
    comparison_fingerprint: str


def _stage(domain: str, evidence: list[Evidence]) -> Stage:
    actors = {p for e in evidence for p in (e.actor_id, *e.subject_ids) if p}
    start, end = min(e.tick for e in evidence), max(e.tick for e in evidence)
    return Stage(
        domain=domain,
        participants=tuple(sorted(actors)),
        participant_count=len(actors),
        event_count=len(evidence),
        evidence=tuple(evidence),
        first_tick=start,
        last_tick=end,
        span=end - start + 1,
    )


def _signature_key(domains, stages, transitions) -> str:
    return _canonical_hash(
        {
            "domains": domains,
            "stages": [s.key() for s in stages],
            "edges": [(edge.source_index, edge.target_index) for edge in transitions],
        }
    )


def _evidence_digest(stages: Iterable[Stage]) -> str:
    # This separate audit digest intentionally binds storage-specific coordinates.
    return _canonical_hash([a.model_dump(mode="json") for stage in stages for a in stage.evidence])


def build_mechanism_signature(
    events: Iterable[Event],
    *,
    timeline_id: str,
    domains: Iterable[str] | None = None,
    actor_ids: Iterable[str] | None = None,
    from_tick: int | None = None,
    to_tick: int | None = None,
) -> MechanismSignature:
    """Group adjacent observations. A hidden behavioral event is a boundary, not a bridge."""
    names = tuple(sorted(PHENOTYPE_EVENT_TYPES if domains is None else set(domains)))
    unknown = set(names).difference(PHENOTYPE_EVENT_TYPES)
    if unknown:
        raise ValueError(f"unknown mechanism domain: {sorted(unknown)}")
    if from_tick is not None and to_tick is not None and from_tick > to_tick:
        raise ValueError("from_tick must not exceed to_tick")
    actors = set(actor_ids) if actor_ids is not None else None
    sources: dict[int, tuple[Event, str, str]] = {}
    for event in events:
        behavior = behavioral_event_type(event)
        domain = next((n for n in PHENOTYPE_EVENT_TYPES if matches_phenotype(n, behavior)), None)
        if domain is not None:
            if event.sequence in sources:
                raise ValueError("ambiguous behavioral sequence in timeline")
            sources[event.sequence] = event, behavior, domain

    path = build_behavioral_trajectory(
        (entry[0] for entry in sources.values()),
        timeline_id=timeline_id,
        max_sequence_events=max(1, len(sources)),
    )
    groups: list[tuple[str, list[Evidence]]] = []
    transitions: list[Transition] = []
    adjacent = False
    for point in path.event_sequence:
        raw, behavior, domain = sources[point.sequence]
        if (
            domain not in names
            or (actors is not None and actors.isdisjoint((point.actor_id, *point.subject_ids)))
            or (from_tick is not None and point.tick < from_tick)
            or (to_tick is not None and point.tick > to_tick)
        ):
            adjacent = False
            continue
        target = raw.payload.get("target_id")
        recipients = raw.payload.get("recipient_ids")
        anchor = Evidence(
            **point.model_dump(),
            event_id=raw.event_id,
            behavior=behavior,
            target_id=target if isinstance(target, str) else None,
            recipients=tuple(x for x in recipients if isinstance(x, str))
            if isinstance(recipients, (list, tuple))
            else (),
        )
        if not adjacent or groups[-1][0] != domain:
            if adjacent:
                transitions.append(
                    Transition(
                        source_index=len(groups) - 1,
                        target_index=len(groups),
                        from_sequence=groups[-1][1][-1].sequence,
                        to_sequence=anchor.sequence,
                    )
                )
            groups.append((domain, []))
        groups[-1][1].append(anchor)
        adjacent = True
    stages = tuple(_stage(domain, anchors) for domain, anchors in groups)
    return MechanismSignature(
        timeline_id=timeline_id,
        domains=names,
        stages=stages,
        transitions=tuple(transitions),
        signature_fingerprint=_signature_key(names, stages, transitions),
        evidence_digest=_evidence_digest(stages),
    )


def _presence(left: int, right: int) -> Presence:
    if left and right:
        return "both"
    if left:
        return "treatment"
    return "control" if right else "neither"


def _domain_delta(left: list[Stage], right: list[Stage]) -> StageDelta:
    a = {actor for s in left for actor in s.participants}
    b = {actor for s in right for actor in s.participants}
    return StageDelta(
        presence=_presence(len(left), len(right)),
        stage_count_delta=len(left) - len(right),
        event_count_delta=sum(s.event_count for s in left) - sum(s.event_count for s in right),
        participant_count_delta=len(a) - len(b),
        added_participants=tuple(sorted(a - b)),
        removed_participants=tuple(sorted(b - a)),
        first_tick_delta=left[0].first_tick - right[0].first_tick if left and right else None,
        last_tick_delta=left[-1].last_tick - right[-1].last_tick if left and right else None,
        span_delta=sum(s.span for s in left) - sum(s.span for s in right),
    )


def _edges(sig: MechanismSignature) -> list[tuple[str, str]]:
    return [
        (sig.stages[e.source_index].domain, sig.stages[e.target_index].domain) for e in sig.transitions
    ]


def _path(sig: MechanismSignature) -> list[tuple[tuple[Any, ...], int]]:
    connected = {e.target_index for e in sig.transitions}
    return [
        ((s.domain, e.key(), j == 0, j == 0 and i in connected), e.tick)
        for i, s in enumerate(sig.stages)
        for j, e in enumerate(s.evidence)
    ]


def compare_mechanism_signatures(
    treatment: MechanismSignature, control: MechanismSignature
) -> MechanismComparison:
    """Compare ordered evidence and all directed pairs, including absent links."""
    if treatment.domains != control.domains:
        raise ValueError("mechanism domains must match")
    ts, cs = treatment.stages, control.stages
    left, right = _path(treatment), _path(control)
    first_index = first_tick = None
    for index, (a, b) in enumerate(zip_longest(left, right)):
        if a != b:
            first_index = index
            first_tick = min(item[1] for item in (a, b) if item is not None)
            break

    te, ce = _edges(treatment), _edges(control)
    tc, cc = Counter(te), Counter(ce)
    pairs = {}
    for x, y in permutations(treatment.domains, 2):
        ta, ca = tc[x, y], cc[x, y]
        pairs[f"{x}_to_{y}"] = TransitionDelta(
            presence=_presence(ta, ca),
            present_delta=int(bool(ta)) - int(bool(ca)),
            count_delta=ta - ca,
        )
    t_connected = {e.target_index for e in treatment.transitions}
    c_connected = {e.target_index for e in control.transitions}
    changes = tuple(
        StageDifference(treatment_index=i if t else None, control_index=i if c else None)
        for i, (t, c) in enumerate(zip_longest(ts, cs))
        if t is None
        or c is None
        or t.key() != c.key()
        or (i > 0 and ((i in t_connected) != (i in c_connected)))
    )
    deltas = {
        d: _domain_delta([s for s in ts if s.domain == d], [s for s in cs if s.domain == d])
        for d in treatment.domains
    }
    same_end = bool(left and right and ts[-1].evidence[-1].key() == cs[-1].evidence[-1].key())
    return MechanismComparison(
        treatment=treatment,
        control=control,
        identical=first_index is None,
        first_divergence_index=first_index,
        first_divergence_tick=first_tick,
        divergent_stages=changes,
        stage_deltas=deltas,
        transition_deltas=pairs,
        transition_order_changed=te != ce,
        same_endpoint_different_path=same_end and first_index is not None,
        comparison_fingerprint=_canonical_hash(
            [treatment.signature_fingerprint, control.signature_fingerprint]
        ),
    )


def mechanism_numeric_metrics(comparison: MechanismComparison) -> dict[str, float]:
    result = {
        "mechanism.diverged": float(not comparison.identical),
        "mechanism.same_endpoint_different_path": float(comparison.same_endpoint_different_path),
        "mechanism.transition_order_changed": float(comparison.transition_order_changed),
    }
    for field in ("first_divergence_tick", "first_divergence_index"):
        value = getattr(comparison, field)
        if value is not None:
            result[f"mechanism.{field}"] = float(value)
    for section, entries in (
        ("stage", comparison.stage_deltas),
        ("transition", comparison.transition_deltas),
    ):
        for name, delta in entries.items():
            for field, value in delta.model_dump().items():
                if field.endswith("_delta") and value is not None:
                    result[f"mechanism.{section}.{name}.{field}"] = float(value)
    return result


def checked_mechanism_metrics(raw: dict[str, Any], protocol: dict[str, Any]) -> dict[str, float]:
    """Validate submitted projections. Only Phase I may attest an experiment."""
    comparison = MechanismComparison.model_validate(raw)
    for side, sig in (("treatment", comparison.treatment), ("control", comparison.control)):
        expected = (protocol.get(side) or {}).get("timeline_id")
        if expected is not None and expected != sig.timeline_id:
            raise ValueError(f"{side} mechanism timeline mismatch")
        if tuple(sorted(set(sig.domains))) != sig.domains or set(sig.domains).difference(
            PHENOTYPE_EVENT_TYPES
        ):
            raise ValueError("invalid mechanism domains")
        previous = None
        for stage in sig.stages:
            if (
                stage.domain not in sig.domains
                or not stage.evidence
                or _stage(stage.domain, list(stage.evidence)) != stage
            ):
                raise ValueError("inconsistent mechanism stage")
            for event in stage.evidence:
                if event.event_type != event.behavior and not (
                    event.event_type == "decision.evidence"
                    and event.behavior in {"resource_conflict_propensity", "decision.resource_conflict"}
                ):
                    raise ValueError("mismatched raw event type")
                if not matches_phenotype(stage.domain, event.behavior):
                    raise ValueError("inconsistent mechanism evidence")
                if previous is not None and event.sequence <= previous:
                    raise ValueError("mechanism evidence out of sequence")
                previous = event.sequence
        last = -1
        for edge in sig.transitions:
            i, j = edge.source_index, edge.target_index
            if (
                i <= last
                or j != i + 1
                or j >= len(sig.stages)
                or sig.stages[i].domain == sig.stages[j].domain
                or sig.stages[i].evidence[-1].sequence != edge.from_sequence
                or sig.stages[j].evidence[0].sequence != edge.to_sequence
            ):
                raise ValueError("inconsistent mechanism transition")
            last = i
        if sig.evidence_digest != _evidence_digest(sig.stages):
            raise ValueError("mechanism evidence digest mismatch")
        if sig.signature_fingerprint != _signature_key(sig.domains, sig.stages, sig.transitions):
            raise ValueError("mechanism signature fingerprint mismatch")
    if comparison != compare_mechanism_signatures(comparison.treatment, comparison.control):
        raise ValueError("mechanism comparison mismatch")
    return mechanism_numeric_metrics(comparison)
