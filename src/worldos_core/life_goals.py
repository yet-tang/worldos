"""Private, revisable aims. Progress is measured on committed outcomes, never intent."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from typing import Literal

from .events import Event, NewEvent
from .social import SocialProjection, partnership_experience
from .world import EntityProjection, WorldProjection

LifeGoal = Literal["security", "belonging", "care", "discovery", "standing"]
GIFTS = {
    "social.promise_kept",
    "social.promise_broken",
    "social.promise_mediated",
    "social.promise_repaired",
}


def _preferences(actor: EntityProjection, experience: dict[str, int]) -> dict[str, int]:
    drives = actor.components.get("drives", {})
    traits = actor.components.get("personality", {})
    scores = {
        "security": (2 * drives.get("security", 50) + drives.get("wealth", 50)) // 3,
        "belonging": (drives.get("belonging", 50) + traits.get("sociability", 50)) // 2,
        "care": (2 * traits.get("generosity", 50) + drives.get("belonging", 50)) // 3,
        "discovery": (2 * drives.get("curiosity", 50) + traits.get("risk_tolerance", 50)) // 3,
        "standing": (2 * drives.get("status", 50) + traits.get("assertiveness", 50)) // 3,
    }
    return {kind: score + experience.get(kind, 0) for kind, score in scores.items()}


def _measure(actor: EntityProjection, social: SocialProjection, state: dict, locations: set[str]):
    owner = actor.entity_id
    reserved = sum(
        item.quantity
        for item in social.open_obligations_for_debtor(owner)
        if item.kind == "resource_debt" and item.resource == "food"
    )
    food = int(actor.components.get("inventory", {}).get("food", 0))
    friends = sum(
        b.trust >= 6 and b.affinity >= 6 and b.grievance < 8
        for b in social.bonds_by_actor.get(owner, {}).values()
    )
    return {
        "security": (
            max(0, food - reserved),
            6 + actor.components.get("drives", {}).get("security", 50) // 25,
        ),
        "belonging": (friends, 2),
        "care": (state["gifts"], 3),
        "discovery": (len(set(state["visited"]) & locations), len(locations)),
        "standing": (state["kept"], 3),
    }


def _learn(state: dict, owner: str, event: Event) -> bool:
    """An experience can make several aims more attractive. No event dictates a new goal."""
    kind, p = event.event_type, event.payload
    self_action = event.actor_id == owner
    weights = state["experience"]

    def add(key: str, amount: int) -> None:
        weights[key] = min(60, weights.get(key, 0) + amount)

    if kind == "entity.moved" and self_action:
        place = p["to_location_id"]
        if place in state["visited"]:
            return False
        state["visited"] = sorted([*state["visited"], place])
        add("discovery", 5)
    elif kind == "confidence.formed" and p["kind"] in {"debt", "default", "hardship"}:
        add("security", 22)
        if p["kind"] != "hardship":
            add("standing", 10)
    elif kind == "confidence.shared":
        add("belonging", 12)
        if not self_action and p["kind"] in {"debt", "default", "hardship"}:
            add("care", 15)
    elif kind == "partnership.settled":
        result = partnership_experience(event, owner)
        if not result:
            return False
        if result.joint_harvest:
            add("belonging", 4)
        if result.received:
            add("belonging", 7)
        if result.helped:
            state["gifts"] += 1
            add("care", 7)
        if result.denied:
            add("security", 8 * result.denied)
        if result.carried:
            add("standing", 4 * result.carried)
    elif kind == "work.awarded":
        if owner in p["workers"] and len(p["workers"]) > 1:
            add("belonging", 6)
        elif owner in p["contenders"] and owner not in p["workers"]:
            add("security", 6)
            add("standing", 4)
        elif p["yielded"].get(owner) in p["workers"]:
            add("care", 5)
        else:
            return False
    elif kind == "social.promise_broken" and p["promised_id"] == owner:
        add("security", 18)
        add("standing", 6)
    elif kind == "social.confronted":
        add("standing", 10)
    elif kind == "social.repaid" and self_action:
        state["kept"] += 1
        add("standing", 8)
    elif kind == "social.helped" or (kind in GIFTS and p["recipient_ids"]):
        if self_action:
            state["gifts"] += 1
            add("care", 7)
            if kind in {"social.promise_kept", "social.promise_repaired"}:
                state["kept"] += 1
                add("standing", 7)
        elif owner == p.get("target_id") or owner in p.get("recipient_ids", ()):
            add("belonging", 10)
            add("care", 6)
        else:
            return False
    else:
        return False
    return True


def _progress_evidence(kind: str, owner: str, event: Event, social: SocialProjection) -> bool:
    t = event.event_type
    if kind == "security":
        if t == "entity.component_set":
            return event.payload["component"] == "inventory"
        if t.startswith("obligation."):
            item = social.obligations.get(event.payload.get("obligation_id"))
            return bool(
                item
                and item.debtor_id == owner
                and item.kind == "resource_debt"
                and item.resource == "food"
            )
    if kind == "belonging":
        return t in {
            "social.interacted",
            "social.request_resolved",
            "social.confronted",
            "social.repaid",
            "social.helped",
            "obligation.fulfilled",
            "obligation.defaulted",
            "bond.changed",
        }
    if kind == "care" and t == "partnership.settled":
        result = partnership_experience(event, owner)
        return bool(result and result.helped)
    if event.actor_id != owner:
        return False
    if kind == "care":
        return t == "social.helped" or (t in GIFTS and bool(event.payload["recipient_ids"]))
    if kind == "standing":
        return t in {"social.repaid", "social.promise_kept", "social.promise_repaired"}
    return kind == "discovery" and t == "entity.moved"


def derive_aspirations(
    world: WorldProjection,
    social: SocialProjection,
    events: list[Event],
    *,
    tick: int,
    initial: bool = False,
    history: list[Event] | None = None,
) -> list[NewEvent]:
    """Initialize before planning, then reassess using only this turn's personal evidence."""
    if world.flags.get("character_lives") is not True:
        return []
    locations = set(world.flags.get("locations", []))
    personal = defaultdict(list)
    for event in events:
        if event.event_type.startswith(("confidence.", "social.", "obligation.", "bond.")) or (
            event.event_type in {"entity.moved", "work.awarded"}
            or (event.event_type == "partnership.settled" and world.flags.get("partnerships") is True)
            or (
                event.event_type == "entity.component_set" and event.payload["component"] == "inventory"
            )
        ):
            for subject in set(event.subject_ids):
                personal[subject].append(event)
    results = []
    for owner, actor in sorted(world.entities.items()):
        if not actor.active or actor.kind != "character":
            continue
        old = actor.components.get("aspiration")
        if initial and old and old["status"] != "fulfilled":
            continue
        if not initial and not old:
            continue
        here = actor.components.get("position", {}).get("location_id")
        state = (
            deepcopy(old)
            if old
            else {
                "visited": [here] if here else [],
                "gifts": 0,
                "kept": 0,
                "experience": {},
                "completed": [],
            }
        )
        influences = defaultdict(list)
        for e in personal[owner]:
            before = state["experience"].copy()
            if _learn(state, owner, e):
                for key, score in state["experience"].items():
                    if score > before.get(key, 0):
                        influences[key].append(e)
        measures = _measure(actor, social, state, locations)
        scores = _preferences(actor, state["experience"])
        choices = [
            k
            for k, (count, target) in measures.items()
            if count < target and k not in state["completed"]
        ]
        preferred = max(choices, key=lambda k: (scores[k], k), default=None)
        if old is None:
            kind = actor.components.get("initial_life_goal") or preferred or "security"
            event_type = "life.adopted"
        else:
            kind = old["kind"]
            event_type = None
            # Commitment resists drift. A different aim must be materially more
            # compelling, or the old one completed, and something must have happened.
            if (
                preferred
                and kind != preferred
                and (
                    (initial and old["status"] == "fulfilled")
                    or (
                        influences[preferred]
                        and measures[kind][0] < measures[kind][1]
                        and scores[preferred] > scores[kind] + 15
                    )
                )
            ):
                kind = preferred
                event_type = "life.reconsidered"
        count, target = measures[kind]
        if kind in state["completed"]:
            count = target
        done = count >= target
        state.update(
            kind=kind,
            progress=min(count, target),
            target=target,
            status="fulfilled" if done else "active",
        )
        if done and kind not in state["completed"]:
            state["completed"].append(kind)
            if not initial:
                event_type = "life.fulfilled"
        elif old and count != old["progress"] and not event_type:
            event_type = "life.progressed"
        if state == old:
            continue
        sources = personal[owner]
        if event_type in {"life.progressed", "life.fulfilled"}:
            sources = [e for e in sources if _progress_evidence(kind, owner, e, social)]
        elif event_type == "life.reconsidered":
            if initial:
                sources = []
                for prior in reversed(history or []):
                    if prior.actor_id == owner and prior.event_type in {
                        "life.fulfilled",
                        "life.adopted",
                    }:
                        sources.append(prior)
                        break
            else:
                sources = influences[kind]
        causes = tuple(e.event_id for e in sources)
        if event_type:
            payload = {key: state[key] for key in ("kind", "progress", "target", "status")}
            if event_type == "life.reconsidered":
                payload["previous_kind"] = old["kind"]
            results.append(
                NewEvent(
                    tick=tick,
                    phase="module",
                    event_type=event_type,
                    actor_id=owner,
                    subject_ids=(owner,),
                    caused_by=causes,
                    payload=payload,
                )
            )
        results.append(
            NewEvent(
                tick=tick,
                phase="cognition",
                event_type="entity.component_set",
                actor_id=owner,
                subject_ids=(owner,),
                caused_by=tuple(dict.fromkeys([*causes, *(e.event_id for e in personal[owner])])),
                payload={"component": "aspiration", "value": state},
            )
        )
    return results
