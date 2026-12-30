"""A resident can reconsider a close call after experiencing its consequences."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from .events import Event, NewEvent
from .knowledge import KnowledgeProjection
from .memory import MemoryProjection, MemoryRecord
from .social import SocialProjection
from .world import WorldProjection

if TYPE_CHECKING:
    from .motivation import MotivationCandidate

# Priorities use the planner's existing 1..76 scale. A lesson breaks a close
# contest only. It never creates an option, bypasses cooldown or changes an intent.
MIN_PRIORITY = 40
MAX_GAP = 16
ACTIONS = {
    "security": "social.request_resolved",
    "care": "social.helped",
    "reciprocity": "social.repaid",
    "belonging": "social.interacted",
    "status": "social.confronted",
    "curiosity": "entity.moved",
}


def _remembered(
    memory: MemoryProjection,
    owner: str,
    fact: str,
    tick: int,
) -> Iterator[tuple[MemoryRecord, dict]]:
    for record in memory.records_by_owner.get(owner, {}).values():
        if (
            record.kind != "episodic"
            or not record.active
            or record.confidence <= 0
            or record.tick >= tick
            or record.owner_id != owner
        ):
            continue
        content = record.content
        if content.get("observer_id") != owner or content.get("fact_type") != fact:
            continue
        data = content.get("data")
        if (
            isinstance(data, dict)
            and data.get("actor_id") == owner
            and isinstance(data.get("payload"), dict)
        ):
            yield record, data["payload"]


def _option(candidate: MotivationCandidate) -> dict[str, Any]:
    return {
        "motivation": candidate.motivation,
        "priority": candidate.priority,
        **{
            k: candidate.parameters[k]
            for k in ("target_id", "location_id", "obligation_id", "due_tick")
            if k in candidate.parameters
        },
    }


def weigh(
    candidates: list[MotivationCandidate],
    present: dict,
    memory: MemoryProjection | None,
    tick: int,
) -> tuple[MotivationCandidate, dict]:
    """Use the strongest two eligible options after normal aspiration weighting."""
    first = candidates[0]
    if len(candidates) < 2 or candidates[1].priority < MIN_PRIORITY:
        return first, {}
    second = candidates[1]
    gap = first.priority - second.priority
    motives = {first.motivation, second.motivation}
    if gap > MAX_GAP or len(motives) != 2 or not motives <= ACTIONS.keys():
        return first, {}
    # A lead about a distant creditor is not an opportunity to repay here.
    if any(
        c.parameters.get("target_id") not in present
        for c in (first, second)
        if "target_id" in c.parameters
    ):
        return first, {}

    decision = {
        "choice_tick": tick,
        "chosen": _option(first),
        "alternative": _option(second),
    }
    if not memory:
        return first, decision
    relevant = []
    for record, experience in _remembered(
        memory, first.owner_id, "choice.reflected", tick
    ):
        old = experience["chosen"]
        if {old["motivation"], experience["alternative"]["motivation"]} != motives:
            continue
        # Trust in a particular borrower or lender does not transfer to strangers.
        if old["motivation"] in {"care", "security", "belonging"} and (
            experience["reason"] != "missed_deadline"
            or experience["feeling"] == "resolve"
        ):
            current = first if first.motivation == old["motivation"] else second
            if current.parameters.get("target_id") != old.get("target_id"):
                continue
        lesson = experience["lesson"]
        relevant.append((record.tick, lesson["bonus"], lesson))
    if not relevant:
        return first, decision
    # Use a single recent experience. One point fades every six ticks.
    when, strength = max((when, strength) for when, strength, _ in relevant)
    strongest = [item for t, value, item in relevant if (t, value) == (when, strength)]
    if len({item["motivation"] for item in strongest}) > 1:
        return first, decision
    lesson = min(strongest, key=lambda item: (item["choice_id"], item["reason"]))
    bonus = strength - (tick - when) // 6
    if bonus <= 0:
        return first, decision
    changed = lesson["motivation"] == second.motivation and bonus > gap
    decision["lesson"] = {**lesson, "bonus": bonus, "changed": changed}
    if changed:
        decision["chosen"], decision["alternative"] = (
            decision["alternative"],
            decision["chosen"],
        )
    return second if changed else first, decision


def completed_choices(events: list[Event]) -> list[NewEvent]:
    """Publish a private choice only when its matching action actually happened."""
    selected = {}
    moved = set()
    results = []
    for action in events:
        if action.event_type == "motivation.selected" and "tradeoff" in action.metadata:
            selected[action.correlation_id] = action
            continue
        if action.event_type == "entity.moved":
            moved.add(action.actor_id)
        source = selected.get(action.correlation_id)
        if not source or not action.actor_id or action.actor_id != source.actor_id:
            continue
        decision = source.metadata["tradeoff"]
        chosen = decision["chosen"]
        if action.event_type != ACTIONS[chosen["motivation"]]:
            continue
        if (
            action.payload.get("target_id") != chosen.get("target_id")
            or action.payload.get("obligation_id") != chosen.get("obligation_id")
            or action.payload.get("to_location_id") != chosen.get("location_id")
        ):
            continue
        # The other person's turn may have taken them away before this actor acted.
        if decision["alternative"].get("target_id") in moved:
            continue
        if chosen["motivation"] == "security":
            decision = {
                **decision,
                "chosen": {**chosen, "outcome": action.payload["outcome"]},
            }
        results.append(
            NewEvent(
                tick=action.tick,
                phase="module",
                event_type="choice.weighed",
                actor_id=action.actor_id,
                subject_ids=(action.actor_id,),
                correlation_id=action.correlation_id,
                caused_by=(source.event_id, action.event_id),
                payload={"choice_id": action.correlation_id, **decision},
            )
        )
    return results


def _interpret(
    traits: dict, drives: dict, chosen: dict, reason: str
) -> tuple[bool, int]:
    """Weigh actual gains against losses. A returned favor and a missed
    deadline may say different things about the very same act of help.
    """
    standing = (2 * drives.get("status", 50) + traits.get("assertiveness", 50)) // 3
    care = (2 * traits.get("generosity", 50) + drives.get("belonging", 50)) // 3
    safety = drives.get("security", 50)
    # A rejected request protected no reserves. A successful one did.
    gain = 0
    if chosen["motivation"] == "security" and chosen.get("outcome") == "accepted":
        gain = safety
    elif chosen["motivation"] == "care":
        gain = care
    if reason == "request_rejected":
        balance = -(100 - traits.get("assertiveness", 50))
    elif reason == "missed_deadline":
        balance = gain - standing
    elif reason == "aid_unreturned":
        balance = gain - (safety + drives.get("wealth", 50)) // 2
    elif reason == "first_visit":
        balance = drives.get("curiosity", 50)
    elif reason == "entrusted":
        balance = drives.get("belonging", 50)
    else:
        balance = care if reason == "aid_repaid" else standing
    return balance > 0, (3 + abs(balance) // 12 if balance else 0)


def derive_reflections(
    world: WorldProjection,
    social: SocialProjection,
    memory: MemoryProjection,
    knowledge: KnowledgeProjection,
    events: list[Event],
    *,
    tick: int,
) -> list[NewEvent]:
    """Match personal outcomes to actual choices, including favors settled much later."""
    decisions = {
        e.actor_id: e
        for e in events
        if e.event_type == "choice.weighed" and e.tick == tick
    }
    current = {owner: (e.event_id, e.payload) for owner, e in decisions.items()}
    results = []

    def reflect(owner, choice, outcome, reason):
        actor = world.entities.get(owner)
        if not actor or not actor.active:
            return
        source_id, data = choice
        affirmed, bonus = _interpret(
            actor.components.get("personality", {}),
            actor.components.get("drives", {}),
            data["chosen"],
            reason,
        )
        if not bonus:
            # Ambivalence leaves the choice in memory without a verdict.
            return
        preferred = data["chosen" if affirmed else "alternative"]
        results.append(
            NewEvent(
                tick=tick,
                phase="module",
                event_type="choice.reflected",
                actor_id=owner,
                subject_ids=(owner,),
                correlation_id=data["choice_id"],
                caused_by=(source_id, outcome.event_id),
                payload={
                    **data,
                    "reason": reason,
                    "feeling": "resolve" if affirmed else "regret",
                    "lesson": {
                        "motivation": preferred["motivation"],
                        "bonus": bonus,
                        "reason": reason,
                        "tick": tick,
                        "choice_id": data["choice_id"],
                    },
                },
            )
        )

    def experiences(owner):
        if owner in current:
            yield current[owner]
        for record, data in _remembered(memory, owner, "choice.weighed", tick):
            observation = knowledge.observations.get(
                record.content["source_observation_id"]
            )
            if observation and observation.observer_id == owner:
                yield observation.source_event_id, data

    for event in events:
        if event.tick != tick:
            continue
        p = event.payload
        if event.event_type == "entity.moved" and event.actor_id in decisions:
            decision = decisions[event.actor_id]
            aim = world.entities[event.actor_id].components.get("aspiration", {})
            if (
                decision.payload["chosen"]["motivation"] == "curiosity"
                and event.event_id in decision.caused_by
                and aim.get("kind") == "discovery"
                and aim["status"] == "active"
                and p["to_location_id"] not in aim["visited"]
            ):
                reflect(event.actor_id, current[event.actor_id], event, "first_visit")
            continue
        if event.event_type == "confidence.shared" and p["target_id"] in decisions:
            decision = decisions[p["target_id"]]
            chosen = decision.payload["chosen"]
            if (
                chosen["motivation"] == "belonging"
                and chosen["target_id"] == event.actor_id
                and set(event.caused_by).intersection(decision.caused_by)
            ):
                # The encounter may matter to the listener. Never copy the confidence.
                reflect(p["target_id"], current[p["target_id"]], event, "entrusted")
            continue
        if event.event_type == "social.request_resolved" and p["outcome"] == "rejected":
            choice = current.get(event.actor_id)
            if (
                choice
                and choice[1]["choice_id"] == event.correlation_id
                and choice[1]["chosen"]["motivation"] == "security"
            ):
                reflect(event.actor_id, choice, event, "request_rejected")
            continue
        if event.event_type not in {"obligation.fulfilled", "obligation.defaulted"}:
            continue
        obligation = social.obligations.get(p["obligation_id"])
        honored = event.event_type == "obligation.fulfilled"
        if (
            not obligation
            or obligation.resolved_tick != tick
            or obligation.status != ("fulfilled" if honored else "defaulted")
            or obligation.debtor_id != p["debtor_id"]
            or obligation.creditor_id != p["creditor_id"]
            or event.actor_id != obligation.debtor_id
        ):
            continue
        debtor, creditor = obligation.debtor_id, obligation.creditor_id
        if honored:
            choice = current.get(debtor)
            if (
                choice
                and choice[1]["chosen"].get("obligation_id") == obligation.obligation_id
                and choice[1]["choice_id"] == event.correlation_id
            ):
                reflect(debtor, choice, event, "debt_honored")
        else:
            # Count the last actual opportunity only, even if the same debt was postponed twice.
            skipped = max(
                (
                    entry
                    for entry in experiences(debtor)
                    if entry[1]["alternative"].get("obligation_id")
                    == obligation.obligation_id
                ),
                key=lambda entry: entry[1]["choice_tick"],
                default=None,
            )
            if skipped:
                reflect(debtor, skipped, event, "missed_deadline")
        if obligation.kind == "favor":
            for choice in experiences(creditor):
                data = choice[1]
                if (
                    data["choice_id"] == obligation.source_correlation_id
                    and data["chosen"]["motivation"] == "care"
                    and data["chosen"]["target_id"] == debtor
                ):
                    reflect(
                        creditor,
                        choice,
                        event,
                        "aid_repaid" if honored else "aid_unreturned",
                    )
                    break
    return results
