"""Simultaneous local applications for a finite number of paid shifts."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Any

from .events import NewEvent
from .modules import ModuleContext
from .social import tie_score


@dataclass(frozen=True)
class Interest:
    pressure: int
    effort: int
    reason: str
    favors: frozenset[str]
    creditors: frozenset[str]


@dataclass(frozen=True)
class Proposal:
    choice: str
    reason: str
    target: str | None = None


def _experience(context: ModuleContext, owner: str, place: str) -> tuple[int, set[str]]:
    """Remember setbacks here and successful concessions still to reciprocate."""
    if context.memory is None:
        return 0, set()
    losses = 0
    favors: set[str] = set()
    for record in context.memory.memories(owner, "episodic"):
        if record.tick >= context.tick or record.confidence <= 0:
            continue
        content = record.content
        if (
            content.get("fact_type") != "work.awarded"
            or content.get("observer_id") != owner
        ):
            continue
        award = content["data"]["payload"]
        if award["location_id"] != place:
            continue
        if owner in award["workers"]:
            losses = 0
            favors.update(
                k for k, target in award["yielded"].items() if target == owner
            )
        elif owner in award["contenders"] and context.tick - record.tick <= 8:
            losses += 1
        elif (target := award["yielded"].get(owner)) in award["workers"]:
            favors.discard(target)
    return min(3, losses), favors


def _interest(
    context: ModuleContext,
    owner: str,
    here: str,
    components: dict,
    pay: int,
    regular: dict,
) -> Interest | None:
    """A safer ordinary job and sufficient reserves can make bidding unattractive."""
    traits, drives = components.get("personality", {}), components.get("drives", {})
    needs = components["needs"]
    aim = components.get("aspiration", {})
    goal = aim.get("kind") if aim.get("status") == "active" else None
    debts = context.social.open_obligations_for_debtor(owner) if context.social else []
    due = [debt for debt in debts if debt.resource == "food"]
    food = components.get("inventory", {}).get("food", 0)
    security, wealth = drives.get("security", 50), drives.get("wealth", 50)
    reserve = 3 + security // 30 + (2 if goal == "security" else 0)
    shortage = max(0, reserve + sum(d.quantity for d in due) - food)
    alternative = regular.get("quantity", 0)
    food_job = regular.get("resource") == "food"
    if not shortage or (food_job and alternative >= pay):
        return None

    losses, favors = _experience(context, owner, here)
    pressure = min(100, 12 * shortage + needs["hunger"] // 3)
    opportunity_cost = alternative * (12 if food_job else 5)
    fatigue = needs["fatigue"]
    risk, assertion = traits.get("risk_tolerance", 50), traits.get("assertiveness", 50)
    appetite = (risk + wealth) // 6
    # Some persist after losing a shift. Others prefer the certainty of their own trade.
    response = losses * ((assertion + risk - 100) // 20)
    interest = (
        pressure + pay * 5 + appetite + response - opportunity_cost - fatigue // 2
    )
    if interest < 42:
        return None
    effort = 1 + (assertion + risk + pressure) // 36 - fatigue // 17 + response // 3
    reason = "setback" if response else "need" if food <= 1 or due else "reserve"
    if not response and not due and food > 1 and wealth > security:
        reason = "ambition"
    return Interest(
        pressure,
        max(1, min(9, effort)),
        reason,
        frozenset(favors),
        frozenset(d.creditor_id for d in due),
    )


def _propose(
    context: ModuleContext,
    owner: str,
    interest: Interest,
    applicants: dict[str, Interest],
    staged: dict,
    pay: int,
    regular: dict,
) -> Proposal:
    """Only public interest and visible hunger are available about other applicants."""
    actor = context.world.entities[owner]
    own = staged[owner]
    traits = own.get("personality", {})
    generosity = traits.get("generosity", 50)
    social = context.social
    aspiration = own.get("aspiration", {})
    goal = aspiration.get("kind") if aspiration.get("status") == "active" else None
    reserve = own.get("inventory", {}).get("food", 0)
    alternatives = []
    for other in applicants:
        if other == owner:
            continue
        tie = tie_score(actor, other, social)
        hunger_gap = (
            staged[other]["needs"]["hunger"] // 15 - own["needs"]["hunger"] // 15
        )
        if tie < 0:
            continue
        gratitude = other in interest.favors or other in interest.creditors
        if reserve >= 2 and (hunger_gap > 0 or gratitude):
            sympathy = (
                generosity + tie // 2 + 12 * hunger_gap + (30 if goal == "care" else 0)
            )
            sacrifice = 65 + interest.pressure + traits.get("assertiveness", 50) // 2
            margin = sympathy + (55 if gratitude else 0) - sacrifice
            if margin > 0:
                reason = "reciprocity" if gratitude else "loyalty"
                alternatives.append((-margin, other, "yield", reason))
        # Each resident evaluates a half wage against their own outside option.
        if tie > 0 and (
            regular.get("resource") != "food" or regular["quantity"] < pay // 2
        ):
            willingness = (
                traits.get("sociability", 50)
                + generosity // 2
                + tie
                + (20 if goal == "belonging" else 0)
            )
            margin = willingness - 90 - interest.pressure // 5
            if margin > 0:
                alternatives.append((-margin, other, "team", "trust"))
    if alternatives:

        def preference(option):
            score, other, choice, _ = option
            # Equal mutual preferences get the same draw from either end.
            pair = tuple(sorted((owner, other)))
            lot = (context.world.flags.get("seed"), context.tick, pair, choice)
            return score, hashlib.sha256(repr(lot).encode()).digest(), option

        _, other, choice, reason = min(alternatives, key=preference)
        return Proposal(choice, reason, other)
    if social and any(
        social.bond(owner, other).grievance >= 8
        for other in applicants
        if other != owner
    ):
        return Proposal("compete", "grievance")
    return Proposal("compete", interest.reason)


def _settle(
    context: ModuleContext,
    place: str,
    applicants: dict[str, Interest],
    proposals: dict[str, Proposal],
) -> tuple[dict[str, str], list[tuple[str, ...]], tuple[str, ...]]:
    # A willingness to step aside only becomes a concession for someone who
    # actually bids. Cycles and chains never remove the entire field.
    yielded = {
        key: p.target
        for key, p in proposals.items()
        if p.choice == "yield" and p.target and proposals[p.target].choice != "yield"
    }
    entries = []
    for key, proposal in proposals.items():
        if key in yielded:
            continue
        other = proposal.target
        if (
            proposal.choice == "team"
            and other
            and proposals[other].choice == "team"
            and proposals[other].target == key
        ):
            if key < other:
                entries.append((key, other))
        else:
            entries.append((key,))

    def rank(entry):
        # Joint labor shares the load but cannot earn a second wage.
        effort = sum(applicants[k].effort for k in entry) // len(entry)
        if len(entry) == 2:
            effort += 2
        lot = (context.world.flags.get("seed"), place, context.tick, entry)
        return (-effort, hashlib.sha256(repr(lot).encode()).digest(), entry)

    return yielded, entries, min(entries, key=rank)


def allocate_work(
    context: ModuleContext,
    staged: dict[str, dict[str, Any]],
    eligible: set[str],
    production: dict[str, dict],
) -> tuple[set[str], list[NewEvent]]:
    """Settle on the economy's private tick copy before the ordinary marketplace."""
    busy: set[str] = set()
    events: list[NewEvent] = []
    local: dict[str, list[str]] = defaultdict(list)
    for actor in sorted(staged):
        place = staged[actor].get("position", {}).get("location_id")
        if place:
            local[place].append(actor)

    for place, residents in sorted(local.items()):
        location = context.world.entities.get(place)
        if not location or location.kind != "location" or not location.active:
            continue
        site = location.components.get("work_site")
        if not site or site["shifts"] < 1:
            continue
        pay = site["pay"]
        applicants = {}
        for key in residents:
            if key in eligible:
                stake = _interest(
                    context, key, place, staged[key], pay, production.get(key, {})
                )
                if stake:
                    applicants[key] = stake
        if not applicants:
            continue
        proposals = {
            key: _propose(
                context, key, stake, applicants, staged, pay, production.get(key, {})
            )
            for key, stake in applicants.items()
        }
        for key, proposal in proposals.items():
            if proposal.reason == "grievance":
                assertion = staged[key].get("personality", {}).get("assertiveness", 50)
                effort = applicants[key].effort + (1 if assertion >= 50 else -1)
                applicants[key] = replace(
                    applicants[key], effort=max(1, min(9, effort))
                )
        yielded, entries, workers = _settle(context, place, applicants, proposals)
        contenders = sorted(applicants.keys() - yielded.keys())
        busy.update(contenders)
        common = {"site": site["name"], "location_id": place}
        reference = f"work:{context.tick}:{place}"
        for key, stake in applicants.items():
            proposal = proposals[key]
            if proposal.choice == "yield" and key not in yielded:
                proposal = Proposal("compete", stake.reason)
            person = staged[key]
            before = person["needs"]["fatigue"]
            cost = 0 if key in yielded else stake.effort
            if key in workers:
                cost += 4 // len(workers)
                inventory = person.setdefault("inventory", {})
                inventory["food"] = inventory.get("food", 0) + pay // len(workers)
            after = min(100, before + cost)
            person["survival"]["fatigue"] = person["needs"]["fatigue"] = after
            details = {
                **common,
                "choice": proposal.choice,
                "reason": proposal.reason,
                "fatigue_cost": after - before,
                "pressure": stake.pressure,
                "effort": stake.effort if cost else 0,
            }
            if proposal.target:
                details["target_id"] = proposal.target
            if key in busy and key in production:
                details["forgone"] = {
                    k: production[key][k] for k in ("resource", "quantity")
                }
            events.append(
                NewEvent(
                    tick=context.tick,
                    phase="module",
                    event_type="work.choice",
                    actor_id=key,
                    subject_ids=(key,),
                    correlation_id=reference,
                    payload=details,
                )
            )

        remaining = site["shifts"] - 1
        events.append(
            NewEvent(
                tick=context.tick,
                phase="module",
                event_type="work.awarded",
                actor_id=workers[0],
                subject_ids=tuple(applicants),
                correlation_id=reference,
                metadata={"witness_ids": residents},
                payload={
                    **common,
                    "pay": pay,
                    "remaining": remaining,
                    "workers": list(workers),
                    "contenders": contenders,
                    "yielded": yielded,
                    "contested": len(entries) > 1,
                },
            )
        )
        events.append(
            NewEvent(
                tick=context.tick,
                phase="module",
                event_type="entity.component_set",
                subject_ids=(place,),
                correlation_id=reference,
                payload={
                    "component": "work_site",
                    "value": {**site, "shifts": remaining},
                },
            )
        )
    return busy, events
