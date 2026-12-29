"""Private experiences and voluntary, one-to-one disclosures."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, NamedTuple

from .events import Event, NewEvent
from .memory import MemoryProjection
from .planning import resident_location
from .social import SocialProjection, tie_score
from .world import EntityProjection, WorldProjection


class _Experience(NamedTuple):
    kind: str
    text: str
    sensitivity: int
    source: Event | None = None


def _experience(event: Event) -> _Experience | None:
    """Remember an episode in the past tense, so repayment cannot make it false."""
    p = event.payload
    if event.event_type == "scarcity.perceived" and p.get("food") == 0 and p.get("pressure", 0) >= 55:
        return _Experience("hardship", "我曾经连一份口粮都没剩下。", 40, event)
    if p.get("kind") == "resource_debt" and p.get("debtor_id") == event.actor_id:
        if event.event_type == "obligation.created":
            text = "我曾向人借过粮。" if p.get("resource") == "food" else "我曾向人借过东西。"
            return _Experience("debt", text, 45, event)
        if event.event_type == "obligation.defaulted":
            return _Experience("default", "我曾经有一笔债没能按时还上。", 65, event)
    return None


def _encounters(events: list[Event]) -> dict[str, dict[str, Event]]:
    """Only a direct exchange offers a chance to speak privately."""
    contacts: dict[str, dict[str, Event]] = defaultdict(dict)
    for event in events:
        actor = event.actor_id
        if not actor:
            continue
        if event.event_type in {"social.interacted", "social.helped", "social.repaid"}:
            others = [event.payload.get("target_id")]
        elif event.event_type in {
            "social.promise_kept",
            "social.promise_repaired",
            "social.promise_mediated",
        }:
            others = event.payload["recipient_ids"]
        else:
            continue
        for other in others:
            if other and other != actor and other in event.subject_ids:
                contacts[actor][other] = contacts[other][actor] = event
    return contacts


def _openness(actor: EntityProjection) -> int:
    personality = actor.components.get("personality", {})
    drives = actor.components.get("drives", {})
    return (
        personality.get("sociability", 50)
        + personality.get("risk_tolerance", 50)
        + drives.get("belonging", 50)
        - drives.get("security", 50)
        - drives.get("status", 50)
    ) // 4


def _private_memory(
    memory: MemoryProjection,
    owner: str,
    tick: int,
) -> tuple[set[str], list[dict[str, Any]]]:
    """Retain deduplication after forgetting, but share only a remembered fact."""
    formed: set[str] = set()
    shared: set[str] = set()
    recalled: list[dict[str, Any]] = []
    for record in memory.records_by_owner.get(owner, {}).values():
        if record.kind != "episodic" or record.tick >= tick or record.owner_id != owner:
            continue
        content = record.content
        fact_type = content.get("fact_type")
        if (
            fact_type not in {"confidence.formed", "confidence.shared"}
            or content.get("observer_id") != owner
        ):
            continue
        data = content.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
            continue
        payload = data["payload"]
        # Being trusted with someone else's secret does not grant permission to retell it.
        if data.get("actor_id") != owner or payload.get("owner_id") != owner:
            continue
        if fact_type == "confidence.shared":
            shared.add(payload["secret_id"])
        else:
            formed.add(payload["secret_id"])
            if record.active and record.confidence > 0:
                recalled.append(payload)
    return formed, [fact for fact in recalled if fact["secret_id"] not in shared]


def derive_confidences(
    world: WorldProjection,
    social: SocialProjection,
    memory: MemoryProjection,
    events: list[Event],
    *,
    tick: int,
) -> list[NewEvent]:
    """Record first experiences and let owners confide from their own prior memories."""
    if world.flags.get("character_lives") is not True:
        return []
    current = sorted((e for e in events if e.tick == tick), key=lambda e: e.sequence)
    contacts = _encounters(current)
    experiences: dict[str, list[_Experience]] = defaultdict(list)
    for event in current:
        if event.actor_id and (experience := _experience(event)):
            experiences[event.actor_id].append(experience)

    output = []
    for owner, actor in sorted(world.entities.items()):
        if not actor.active or actor.kind != "character":
            continue
        seeds = actor.components.get("secrets", [])
        if not seeds and owner not in experiences and owner not in contacts:
            continue

        formed, recalled = _private_memory(memory, owner, tick)
        pending = [_Experience("authored", seed["text"], seed["sensitivity"]) for seed in seeds]
        pending.extend(experiences.get(owner, ()))
        for index, (kind, text, sensitivity, source) in enumerate(pending):
            # First exposure per hardship, even under continuous pressure. Authored
            # facts have stable positions within the owner's initial private list.
            key = kind if source else f"authored:{index}"
            secret_id = f"confidence:{owner}:{key}"
            if secret_id in formed:
                continue
            formed.add(secret_id)
            fact: dict[str, Any] = {
                "secret_id": secret_id,
                "owner_id": owner,
                "kind": kind,
                "text": text,
                "sensitivity": sensitivity,
            }
            if source and source.payload.get("creditor_id"):
                fact["creditor_id"] = source.payload["creditor_id"]
            output.append(
                NewEvent(
                    tick=tick,
                    phase="module",
                    event_type="confidence.formed",
                    actor_id=owner,
                    subject_ids=(owner,),
                    correlation_id=secret_id,
                    payload=fact,
                    caused_by=(source.event_id,) if source else (),
                )
            )

        here = resident_location(actor)
        if not recalled or not here or owner not in contacts:
            continue
        willingness = _openness(actor)
        choices = []
        for target, encounter in contacts[owner].items():
            listener = world.entities.get(target)
            if (
                not listener
                or listener.kind != "character"
                or not listener.active
                or resident_location(listener) != here
            ):
                continue
            tie = tie_score(actor, target, social)
            if tie < 10 or social.bond(owner, target).trust < 0:
                continue
            for fact in recalled:
                if target == fact.get("creditor_id"):
                    continue
                margin = tie + willingness - fact["sensitivity"]
                if tie * 2 >= fact["sensitivity"] and margin >= 0:
                    choices.append((-margin, target, fact["secret_id"], fact, encounter))
        if choices:
            # One confidant at most per fact. The listener does not learn the
            # owner's private calculus or the identity of a third-party lender.
            _, target, secret_id, fact, encounter = min(choices, key=lambda choice: choice[:3])
            message = {
                key: fact[key] for key in ("secret_id", "owner_id", "kind", "text", "sensitivity")
            }
            output.append(
                NewEvent(
                    tick=tick,
                    phase="module",
                    event_type="confidence.shared",
                    actor_id=owner,
                    subject_ids=(owner, target),
                    correlation_id=secret_id,
                    caused_by=(encounter.event_id,),
                    payload={**message, "target_id": target},
                )
            )
    return output
