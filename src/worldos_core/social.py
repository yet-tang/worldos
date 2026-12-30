from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from .events import Event, NewEvent
from .world import EntityProjection, WorldProjection

ObligationKind = Literal["resource_debt", "favor"]
ObligationStatus = Literal["open", "fulfilled", "defaulted"]


class SocialBond(BaseModel):
    actor_id: str
    other_id: str
    affinity: int = 0
    trust: int = 0
    grievance: int = 0
    interactions: int = 0
    helps_received: int = 0
    obligations_fulfilled: int = 0
    obligations_defaulted: int = 0

    def label(self) -> str:
        if self.grievance >= 24 or self.affinity <= -35:
            return "enemy"
        if self.grievance >= 8 or self.affinity <= -12:
            return "rival"
        if self.trust >= 28 and self.affinity >= 16:
            return "ally"
        if self.affinity >= 20 and self.trust >= 10:
            return "friend"
        if self.interactions >= 2:
            return "acquaintance"
        return "stranger"


class SocialObligation(BaseModel):
    obligation_id: str
    debtor_id: str
    creditor_id: str
    kind: ObligationKind
    resource: str = "food"
    quantity: int = 1
    created_tick: int
    due_tick: int
    status: ObligationStatus = "open"
    resolved_tick: int | None = None
    source_correlation_id: str | None = None


class SocialProjection(BaseModel):
    bonds_by_actor: dict[str, dict[str, SocialBond]] = Field(default_factory=dict)
    obligations: dict[str, SocialObligation] = Field(default_factory=dict)
    applied_event_ids: list[str] = Field(default_factory=list)

    def bond(self, actor_id: str, other_id: str) -> SocialBond:
        return self.bonds_by_actor.get(actor_id, {}).get(
            other_id,
            SocialBond(actor_id=actor_id, other_id=other_id),
        )

    def open_obligations_for_debtor(self, actor_id: str) -> list[SocialObligation]:
        return sorted(
            [
                item
                for item in self.obligations.values()
                if item.debtor_id == actor_id and item.status == "open"
            ],
            key=lambda item: (item.due_tick, item.created_tick, item.obligation_id),
        )

    def open_obligations_for_creditor(self, actor_id: str) -> list[SocialObligation]:
        return sorted(
            [
                item
                for item in self.obligations.values()
                if item.creditor_id == actor_id and item.status == "open"
            ],
            key=lambda item: (item.due_tick, item.created_tick, item.obligation_id),
        )


def tie_score(actor: EntityProjection, other_id: str, social: SocialProjection | None) -> int:
    """Combine familiarity with the resident's own experience of the other."""
    ties = actor.components.get("relationships", {})
    base = int(ties.get(other_id, 0)) if isinstance(ties, dict) else 0
    if social is None:
        return _clamp(base)
    bond = social.bond(actor.entity_id, other_id)
    # Liking someone is less reassuring than knowing they keep their word.
    return _clamp(base + (2 * bond.trust + bond.affinity) // 4 - bond.grievance)


SOCIAL_EVENT_TYPES = {
    "bond.changed",
    "social.interacted",
    "social.helped",
    "social.request_resolved",
    "social.confronted",
    "social.repaid",
    "obligation.created",
    "obligation.fulfilled",
    "obligation.defaulted",
}


def reduce_social(state: SocialProjection, event: Event) -> SocialProjection:
    if event.event_type not in SOCIAL_EVENT_TYPES:
        return state

    next_state = state.model_copy(deep=False)
    next_state.bonds_by_actor = dict(state.bonds_by_actor)
    next_state.obligations = state.obligations
    next_state.applied_event_ids = [*state.applied_event_ids, event.event_id]

    if event.event_type == "bond.changed":
        if not event.actor_id or event.subject_ids != (event.actor_id,):
            raise ValueError("a bond change must be private to its owner")
        _adjust_bond(
            next_state,
            event.actor_id,
            event.payload["other_id"],
            trust=event.payload["trust_delta"],
            affinity=event.payload["affinity_delta"],
            grievance=event.payload["grievance_delta"],
        )
        return next_state

    if event.event_type == "obligation.created":
        obligation = SocialObligation(**event.payload)
        if obligation.obligation_id in state.obligations:
            return state
        obligations = dict(state.obligations)
        obligations[obligation.obligation_id] = obligation
        next_state.obligations = obligations
        return next_state

    if event.event_type in {"obligation.fulfilled", "obligation.defaulted"}:
        obligation_id = str(event.payload["obligation_id"])
        current = state.obligations.get(obligation_id)
        if current is None or current.status != "open":
            return state
        status: ObligationStatus = "fulfilled" if event.event_type == "obligation.fulfilled" else "defaulted"
        obligations = dict(state.obligations)
        obligations[obligation_id] = current.model_copy(
            update={"status": status, "resolved_tick": event.tick}
        )
        next_state.obligations = obligations
        if status == "fulfilled":
            _adjust_bond(next_state, current.creditor_id, current.debtor_id, trust=4, affinity=2, fulfilled=1)
            _adjust_bond(next_state, current.debtor_id, current.creditor_id, trust=8, affinity=3, fulfilled=1)
        elif current.kind == "favor":
            # A voluntary favor creates a social expectation, not a legally hard debt.
            # Missing reciprocity should cool trust, not instantly create an enemy.
            _adjust_bond(next_state, current.creditor_id, current.debtor_id, trust=-4, affinity=-2, grievance=3, defaulted=1)
            _adjust_bond(next_state, current.debtor_id, current.creditor_id, trust=-1, affinity=-1, grievance=1, defaulted=1)
        else:
            # Explicitly borrowed resources carry a materially stronger default cost.
            _adjust_bond(next_state, current.creditor_id, current.debtor_id, trust=-16, affinity=-6, grievance=12, defaulted=1)
            _adjust_bond(next_state, current.debtor_id, current.creditor_id, trust=-5, affinity=-3, grievance=4, defaulted=1)
        return next_state

    actor_id = event.actor_id or (event.subject_ids[0] if event.subject_ids else None)
    target_id = str(event.payload.get("target_id") or (event.subject_ids[1] if len(event.subject_ids) > 1 else ""))
    if not actor_id or not target_id:
        return next_state

    if event.event_type == "social.interacted":
        _adjust_bond(next_state, actor_id, target_id, affinity=3, trust=1, interactions=1)
        _adjust_bond(next_state, target_id, actor_id, affinity=3, trust=1, interactions=1)
    elif event.event_type == "social.helped":
        _adjust_bond(next_state, actor_id, target_id, affinity=3, trust=2, interactions=1)
        _adjust_bond(next_state, target_id, actor_id, affinity=6, trust=9, interactions=1, helps_received=1)
    elif event.event_type == "social.request_resolved":
        accepted = event.payload.get("outcome") == "accepted"
        if accepted:
            _adjust_bond(next_state, actor_id, target_id, affinity=2, trust=4, interactions=1)
            _adjust_bond(next_state, target_id, actor_id, affinity=1, trust=2, interactions=1)
        else:
            _adjust_bond(next_state, actor_id, target_id, affinity=-2, trust=-2, grievance=2, interactions=1)
            _adjust_bond(next_state, target_id, actor_id, affinity=-1, interactions=1)
    elif event.event_type == "social.confronted":
        _adjust_bond(next_state, actor_id, target_id, affinity=-6, trust=-5, grievance=7, interactions=1)
        _adjust_bond(next_state, target_id, actor_id, affinity=-5, trust=-4, grievance=6, interactions=1)
    elif event.event_type == "social.repaid":
        _adjust_bond(next_state, actor_id, target_id, affinity=4, trust=7, interactions=1)
        _adjust_bond(next_state, target_id, actor_id, affinity=5, trust=10, interactions=1)
    return next_state


def replay_social(events: list[Event], initial: SocialProjection | None = None) -> SocialProjection:
    state = initial.model_copy(deep=True) if initial else SocialProjection()
    for event in events:
        state = reduce_social(state, event)
    return state


@dataclass(frozen=True)
class PartnershipExperience:
    other_id: str
    joint_harvest: bool
    received: bool
    helped: bool
    denied: int
    carried: int


def partnership_experience(source: Event, owner: str) -> PartnershipExperience | None:
    """Read the same settlement from either partner's side of the account."""
    p = source.payload
    members = p["members"]
    if (
        len(members) != 2 or members[0] == members[1] or owner not in members
        or tuple(members) != source.subject_ids or source.actor_id != members[0]
    ):
        return None
    other = members[1] if members[0] == owner else members[0]
    requests, payouts = p["requests"], p["payouts"]
    workers = set(p["workers"])

    def received(key: str) -> bool:
        return key in p["supported"] and requests[key] == 2 and payouts[key] == 2

    # A lean harvest alone is no evidence the other person withheld consent.
    denied = 0
    if owner in p["refused"] and requests[owner] == 2:
        denied = max(0, requests[owner] - payouts[owner])
    helped = received(other)
    carried = payouts[other] if workers == {owner} and not helped else 0
    return PartnershipExperience(
        other, workers == set(members) and p["harvest"] > 0,
        received(owner), helped, denied, carried,
    )


def _partnership_deltas(
    actor: EntityProjection, experience: PartnershipExperience, tie: int,
) -> tuple[int, int, int]:
    """Someone can value working together and still resent the way food was split."""
    joint = int(experience.joint_harvest)
    support = int(experience.received)
    trust = 2 * joint + 3 * support
    affinity = joint + 3 * support
    if not (experience.denied or experience.carried):
        return trust, affinity, -joint - 3 * support

    traits = actor.components.get("personality", {})
    drives = actor.components.get("drives", {})
    aim = actor.components.get("aspiration", {})
    goal = aim.get("kind") if aim.get("status") == "active" else None
    stakes = drives.get("security" if experience.denied else "status", 50)
    concern = (stakes + traits.get("assertiveness", 50)) // 2
    concern += {"security": 15, "standing": 12, "care": -20, "belonging": -10}.get(goal, 0)
    concern -= traits.get("generosity", 50) // 2 + tie // 2
    impact = 2 * experience.denied + experience.carried
    hurt = min(8, max(0, concern * impact + 12) // 25)
    return trust - hurt // 2, affinity - hurt // 3, hurt


def _bond_responses(source: Event) -> Iterator[tuple[str, str, str | PartnershipExperience]]:
    """Yield direct experiences as (resident, other, experience).

    A witness can observe food changing hands without receiving it. In
    particular, another neighbor's generosity cannot repair the donor's debt.
    """
    p = source.payload
    actor = source.actor_id
    if not actor:
        return
    if source.event_type == "social.promise_broken":
        yield p["promised_id"], actor, "disappointed"
    if source.event_type in {
        "social.promise_broken", "social.promise_kept",
        "social.promise_mediated", "social.promise_repaired",
    }:
        for recipient in sorted(set(p["recipient_ids"])):
            honored = recipient == p["promised_id"] and actor == p["giver_id"]
            yield recipient, actor, "honored" if honored else "received"
    elif source.event_type == "social.promise_forgiven":
        yield actor, p["giver_id"], "forgave"
    elif source.event_type == "confidence.shared" and p["owner_id"] == actor:
        yield p["target_id"], actor, "confided"
    elif source.event_type in {"social.helped", "social.repaid"}:
        # The ordinary reducer already credits trust and affection for these.
        yield p["target_id"], actor, "relief"
    elif source.event_type == "partnership.settled":
        for owner in source.subject_ids:
            experience = partnership_experience(source, owner)
            if experience:
                yield owner, experience.other_id, experience
    elif source.event_type == "work.awarded":
        workers = set(p["workers"])
        contenders = set(p["contenders"])
        if len(workers) not in (1, 2) or actor not in workers or not workers <= contenders:
            return
        if len(workers) == 2:
            first, second = sorted(workers)
            yield first, second, "coworker"
            yield second, first, "coworker"
        for giver, beneficiary in sorted(p["yielded"].items()):
            if beneficiary in workers and giver not in contenders:
                yield beneficiary, giver, "received"
        if p["contested"]:
            for loser in sorted(contenders - workers):
                for worker in sorted(workers):
                    yield loser, worker, "outbid"


def _response_deltas(
    actor: EntityProjection, bond: SocialBond, experience: str, *, tie: int = 0,
) -> tuple[int, int, int]:
    """Trust, affinity and grievance can change independently."""
    traits = actor.components.get("personality", {})
    security = actor.components.get("drives", {}).get("security", 50)
    generosity = traits.get("generosity", 50)
    if experience == "disappointed":
        # Reliance raises the cost of a broken promise. Compassion moderates
        # resentment without making the promise more reliable.
        loss = 7 + security // 20 + max(0, bond.trust) // 15
        return -loss, -2, 11 - generosity // 15
    if experience == "confided":
        # Disclosure is evidence of openness, not of a kept promise.
        return 1, 2 + traits.get("sociability", 50) // 20, 0
    if experience == "outbid":
        # An unsuccessful bid can sting without implying that the winner cheated.
        status = actor.components.get("drives", {}).get("status", 50)
        stakes = (security + status + traits.get("assertiveness", 50)) // 3
        resentment = stakes - generosity // 2 - tie // 2
        return 0, 0, max(0, min(6, (resentment + 9) // 15))
    relief = 2 + generosity // 25
    if experience == "coworker":
        return 3, 2, -relief
    if experience == "honored":
        return 7, 3, -relief
    if experience == "received":
        return 3, 5, -relief
    # Forgiving, accepting care or receiving repayment can let an old
    # grievance soften. A single gesture need not restore lost trust.
    return 0, 0, -relief


def derive_bond_events(
    world: WorldProjection, social: SocialProjection, events: list[Event], *, tick: int,
) -> list[NewEvent]:
    """Record private responses to this tick's actual exchanges in event order.

    The caller has already projected ordinary actions. Stage only the extra
    responses here so consecutive gestures cannot spend the same grievance.
    """
    if world.flags.get("character_lives") is not True:
        return []
    staged = social.model_copy(update={"bonds_by_actor": dict(social.bonds_by_actor)})
    # A single award may involve several partners or competitors per resident.
    seen = {
        (
            event.actor_id,
            cause,
            event.payload["other_id"] if event.payload.get("reason") == "work.awarded" else None,
        )
        for event in events if event.event_type == "bond.changed"
        for cause in event.caused_by
    }
    changes: list[NewEvent] = []
    for source in sorted(events, key=lambda event: event.sequence):
        if source.tick != tick:
            continue
        award = source.event_type == "work.awarded"
        if award and world.flags.get("work_sites") is not True:
            continue
        if source.event_type == "partnership.settled" and world.flags.get("partnerships") is not True:
            continue
        for owner, other, experience in _bond_responses(source):
            key = (owner, source.event_id, other if award else None)
            if owner == other or key in seen:
                continue
            if owner not in source.subject_ids or other not in source.subject_ids:
                continue
            resident = world.entities.get(owner)
            if resident is None or resident.kind != "character" or not resident.active:
                continue
            seen.add(key)
            before = staged.bond(owner, other)
            if isinstance(experience, PartnershipExperience):
                trust, affinity, grievance = _partnership_deltas(
                    resident, experience, tie_score(resident, other, staged),
                )
            else:
                tie = tie_score(resident, other, staged) if experience == "outbid" else 0
                trust, affinity, grievance = _response_deltas(resident, before, experience, tie=tie)
            _adjust_bond(
                staged, owner, other, trust=trust, affinity=affinity, grievance=grievance,
            )
            after = staged.bond(owner, other)
            if before == after:
                continue
            changes.append(NewEvent(
                tick=tick,
                phase="module",
                event_type="bond.changed",
                actor_id=owner,
                subject_ids=(owner,),
                caused_by=(source.event_id,),
                payload={
                    "other_id": other,
                    "reason": source.event_type,
                    "trust_delta": after.trust - before.trust,
                    "affinity_delta": after.affinity - before.affinity,
                    "grievance_delta": after.grievance - before.grievance,
                },
            ))
    return changes


class SocialStructureEngine:
    """Creates reciprocity obligations and turns broken ones into durable consequences."""

    resource_debt_due = 8
    favor_due = 12

    def derive_after_actions(
        self,
        social: SocialProjection,
        source_events: list[Event],
        *,
        tick: int,
    ) -> list[NewEvent]:
        events: list[NewEvent] = []
        known = set(social.obligations)
        for source in source_events:
            if source.event_type == "social.helped":
                creditor_id = source.actor_id or str(source.payload.get("helper_id", ""))
                debtor_id = str(source.payload.get("target_id", ""))
                kind: ObligationKind = "favor"
                due_tick = tick + self.favor_due
            elif source.event_type == "social.request_resolved" and source.payload.get("outcome") == "accepted":
                debtor_id = source.actor_id or (source.subject_ids[0] if source.subject_ids else "")
                creditor_id = str(source.payload.get("target_id", ""))
                kind = "resource_debt"
                due_tick = tick + self.resource_debt_due
            else:
                continue
            if not debtor_id or not creditor_id or debtor_id == creditor_id:
                continue
            resource = str(source.payload.get("resource", "food"))
            quantity = max(1, int(source.payload.get("quantity", 1)))
            obligation_id = self._obligation_id(source, debtor_id, creditor_id, resource, quantity)
            if obligation_id in known:
                continue
            known.add(obligation_id)
            events.append(
                NewEvent(
                    tick=tick,
                    phase="social",
                    event_type="obligation.created",
                    actor_id=debtor_id,
                    subject_ids=(debtor_id, creditor_id),
                    correlation_id=source.correlation_id or obligation_id,
                    caused_by=(source.event_id,),
                    payload={
                        "obligation_id": obligation_id,
                        "debtor_id": debtor_id,
                        "creditor_id": creditor_id,
                        "kind": kind,
                        "resource": resource,
                        "quantity": quantity,
                        "created_tick": tick,
                        "due_tick": due_tick,
                        "status": "open",
                        "source_correlation_id": source.correlation_id,
                    },
                )
            )
        return events

    def derive_deadlines(
        self,
        social: SocialProjection,
        world: WorldProjection,
        *,
        tick: int,
    ) -> list[NewEvent]:
        events: list[NewEvent] = []
        for obligation in sorted(social.obligations.values(), key=lambda item: item.obligation_id):
            if obligation.status != "open" or tick < obligation.due_tick:
                continue
            events.append(
                NewEvent(
                    tick=tick,
                    phase="social",
                    event_type="obligation.defaulted",
                    actor_id=obligation.debtor_id,
                    subject_ids=(obligation.debtor_id, obligation.creditor_id),
                    correlation_id=obligation.source_correlation_id or obligation.obligation_id,
                    payload={
                        "obligation_id": obligation.obligation_id,
                        "debtor_id": obligation.debtor_id,
                        "creditor_id": obligation.creditor_id,
                        "kind": obligation.kind,
                        "reason": "unfulfilled_by_due_tick",
                    },
                )
            )
            debtor = world.entities.get(obligation.debtor_id)
            creditor = world.entities.get(obligation.creditor_id)
            if obligation.kind == "favor":
                debtor_delta, creditor_delta = -1, -3
            else:
                debtor_delta, creditor_delta = -5, -10
            if debtor is not None:
                events.append(
                    _relationship_effect(
                        debtor,
                        obligation.creditor_id,
                        debtor_delta,
                        tick=tick,
                        actor_id=obligation.debtor_id,
                        correlation_id=obligation.obligation_id,
                    )
                )
            if creditor is not None:
                events.append(
                    _relationship_effect(
                        creditor,
                        obligation.debtor_id,
                        creditor_delta,
                        tick=tick,
                        actor_id=obligation.creditor_id,
                        correlation_id=obligation.obligation_id,
                    )
                )
        return events

    @staticmethod
    def _obligation_id(
        source: Event,
        debtor_id: str,
        creditor_id: str,
        resource: str,
        quantity: int,
    ) -> str:
        base = source.correlation_id or source.event_id
        digest = hashlib.sha256(
            f"{base}:{debtor_id}:{creditor_id}:{resource}:{quantity}".encode("utf-8")
        ).hexdigest()[:20]
        return f"obl_{digest}"


def _adjust_bond(
    state: SocialProjection,
    actor_id: str,
    other_id: str,
    *,
    affinity: int = 0,
    trust: int = 0,
    grievance: int = 0,
    interactions: int = 0,
    helps_received: int = 0,
    fulfilled: int = 0,
    defaulted: int = 0,
) -> None:
    actor_bonds = dict(state.bonds_by_actor.get(actor_id, {}))
    current = actor_bonds.get(other_id, SocialBond(actor_id=actor_id, other_id=other_id))
    actor_bonds[other_id] = current.model_copy(
        update={
            "affinity": _clamp(current.affinity + affinity),
            "trust": _clamp(current.trust + trust),
            "grievance": max(0, min(100, current.grievance + grievance)),
            "interactions": current.interactions + interactions,
            "helps_received": current.helps_received + helps_received,
            "obligations_fulfilled": current.obligations_fulfilled + fulfilled,
            "obligations_defaulted": current.obligations_defaulted + defaulted,
        }
    )
    state.bonds_by_actor[actor_id] = actor_bonds


def _relationship_effect(
    entity: EntityProjection,
    other_id: str,
    delta: int,
    *,
    tick: int,
    actor_id: str,
    correlation_id: str,
) -> NewEvent:
    raw = entity.components.get("relationships", {})
    relationships = dict(raw) if isinstance(raw, dict) else {}
    relationships[other_id] = _clamp(int(relationships.get(other_id, 0)) + delta)
    return NewEvent(
        tick=tick,
        phase="effects",
        event_type="entity.component_set",
        actor_id=actor_id,
        subject_ids=(entity.entity_id,),
        correlation_id=correlation_id,
        payload={"component": "relationships", "value": relationships},
    )


def _clamp(value: int) -> int:
    return max(-100, min(100, int(value)))
