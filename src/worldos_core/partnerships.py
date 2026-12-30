"""Joint farming. Only the on-site accounts persist, never a script or future plan."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass

from .events import NewEvent
from .modules import ModuleContext
from .social import tie_score

# Each unguarded ration contributes one twentieth of a ration of spoilage.
STORAGE_LIFE = 20


@dataclass(frozen=True)
class Plan:
    action: str
    reason: str
    request: int = 0
    consent: bool = False
    surplus: bool = False


@dataclass
class Experience:
    teamwork: int = 0
    favors: int = 0
    refusals: int = 0
    separated: bool = False


def _remember(context: ModuleContext, owner: str) -> dict[str, Experience]:
    """Evidence the owner can still recall, including earlier partnerships."""
    known: dict[str, Experience] = defaultdict(Experience)
    if context.memory is None:
        return known
    # The same pair can close their account and then earn a shift or help
    # each other that day. Memory IDs encode perspective, not chronology.
    order = {
        "partnership.dissolved": 0,
        "partnership.settled": 0,
        "work.awarded": 1,
        "social.helped": 2,
        "social.repaid": 2,
    }
    episodes = (
        m
        for m in context.memory.memories(owner, "episodic")
        if m.content.get("fact_type") in order
    )
    for memory in sorted(
        episodes, key=lambda m: (m.tick, order[m.content["fact_type"]])
    ):
        if memory.tick >= context.tick or memory.confidence <= 0:
            continue
        fact = memory.content
        if fact.get("observer_id") != owner:
            continue
        kind = fact.get("fact_type")
        if kind in {"social.helped", "social.repaid"}:
            giver = fact["data"]["actor_id"]
            recipient = fact["data"]["payload"]["target_id"]
            if owner in (giver, recipient):
                other = giver if owner == recipient else recipient
                known[other].separated = False
            continue
        p = fact["data"]["payload"]
        pair = p["workers"] if kind == "work.awarded" else p["members"]
        if len(pair) != 2 or owner not in pair:
            continue
        other = pair[0] if pair[1] == owner else pair[1]
        record = known[other]
        if kind == "partnership.dissolved":
            record.separated = True
            record.teamwork = 0
        elif kind == "work.awarded":
            record.separated = False
            record.teamwork += 1
        else:
            if len(p["workers"]) == 2 and p["harvest"]:
                record.teamwork += 1
            record.favors += int(owner in p["supported"]) - int(other in p["supported"])
            record.refusals += int(owner in p["refused"]) - int(owner in p["supported"])
            record.refusals = max(0, record.refusals)
    return known


def _goal(person: dict) -> str | None:
    aim = person.get("aspiration", {})
    return aim.get("kind") if aim.get("status") == "active" else None


def _debt(context: ModuleContext, owner: str) -> int:
    debts = context.social.open_obligations_for_debtor(owner) if context.social else []
    return sum(item.quantity for item in debts if item.resource == "food")


def _lot(context: ModuleContext, *keys: str) -> bytes:
    ticket = (context.world.flags.get("seed"), context.tick, keys)
    return hashlib.sha256(repr(ticket).encode()).digest()


def _offers(context, staged, group, memories):
    """Each person independently selects at most one prospective co-owner."""
    offers = {}
    for owner in group:
        person = staged[owner]
        traits = person["personality"]
        aim = _goal(person)
        interest = (
            traits["sociability"]
            + traits["risk_tolerance"]
            + person["drives"]["belonging"]
        ) // 3
        interest += {"belonging": 12, "care": 6, "security": 4, "discovery": -8}.get(
            aim, 0
        )
        options = []
        for other in group:
            if owner == other:
                continue
            past = memories[owner].get(other, Experience())
            tie = tie_score(context.world.entities[owner], other, context.social)
            bond = context.social.bond(owner, other) if context.social else None
            # A failed association needs fresh evidence before risking capital again.
            if (
                past.separated
                or tie < 0
                or not (tie or past.teamwork or (bond and bond.trust > 0))
            ):
                continue
            score = interest + tie + min(28, past.teamwork * 14) - past.refusals * 8
            if score >= 55:
                draw = _lot(context, "offer", *sorted((owner, other)))
                reason = "cooperation" if past.teamwork else "trust"
                options.append((-score, draw, other, reason))
        if options:
            _, _, other, reason = min(options)
            offers[owner] = other, reason
    return offers


def _plan(
    context, owner, other, person, account, past, can_work, alternative, modifier
):
    """Use the previous shared books and one's own circumstances, never a partner's plan."""
    traits = person["personality"]
    drives = person["drives"]
    aim = _goal(person)
    tie = tie_score(context.world.entities[owner], other, context.social)
    net = person["inventory"].get("food", 0) - _debt(context, owner)
    reserve = 3 + drives["security"] // 25 + (2 if aim == "security" else 0)
    need = max(0, reserve - net)
    fatigue = person["needs"]["fatigue"]
    # Compare one's net contribution with the other person's, allowing for gifts.
    labor, drawn = account["labor"], account["drawn"]
    burden = labor[owner] - labor[other] + drawn[other] - drawn[owner]
    hurt = (6 + drives["security"] // 12) * min(5, past.refusals)
    loyalty = (
        tie
        + traits["generosity"] // 2
        + 10 * min(2, max(0, past.favors))
        + (15 if aim in {"care", "belonging"} else 0)
    )
    # A reserve one has been denied is worth less as insurance. Compare
    # immediate relief from liquidating one's share with staying together.
    relief = min(need, account["stock"] // 2) if past.refusals else 0
    strain = 9 * max(0, burden) + hurt + traits["assertiveness"] // 4
    strain += relief * (10 if aim == "security" else 5)
    if tie < -10 or (strain > 22 + loyalty and (burden > 0 or hurt)):
        return Plan("leave", "imbalance" if burden > 0 else "distrust")

    request = min(2, need) if (net <= 1 or aim == "security") else min(1, need)
    at_risk = (account["exposure"] + account["stock"]) // STORAGE_LIFE
    # Even with a full pantry, a worker may prefer taking their earnings
    # home to risking the surplus. Preserve the founding reserve and never
    # claim more optional servings than the owner's own labor can justify.
    surplus = False
    if (
        not need
        and at_risk
        and account["stock"] - at_risk >= 4
        and labor[owner] > drawn[owner]
    ):
        claim = drives["wealth"] + drives["security"] + traits["assertiveness"]
        caution = 50 + traits["generosity"] + max(0, tie) // 2
        if aim in {"care", "belonging"}:
            caution += 20
        if claim + 10 * min(2, max(0, burden)) > caution:
            request = 1
            surplus = True
    sympathy = traits["generosity"] + tie // 2 + 20 * min(2, max(0, past.favors))
    if aim == "care":
        sympathy += 24
    consent = sympathy >= 43 + (14 if net <= 1 else 0) + 6 * max(0, burden) + hurt
    if not can_work:
        return Plan("rest", "fatigue", request, consent, surplus)

    # Income from one's normal trade or a competing local shift has a real cost.
    outside = alternative.get("quantity", 0) * (
        18 if alternative.get("resource") == "food" else 6
    )
    location = context.world.entities[account["location_id"]]
    site = location.components.get("work_site")
    if site and site["shifts"] and need:
        outside = max(outside, site["pay"] * (6 + traits["risk_tolerance"] // 20))
    commitment = (
        16
        + 8 * min(4, need)
        + min(20, loyalty // 3)
        + min(9, 3 * past.teamwork)
        + int(24 * modifier)
        - fatigue // 3
        - hurt
        - 4 * max(0, burden)
        - 3 * max(0, account["stock"] - 2)
    )
    if not need and account["stock"] >= reserve and aim == "discovery" and tie < 15:
        return Plan("leave", "independence")
    protection = at_risk * (6 + drives["security"] // 9)
    if modifier <= -1 or commitment + protection < outside:
        return Plan(
            "outside",
            "alternative" if outside else "reserve",
            request,
            consent,
            surplus,
        )
    if commitment < outside:
        reason = "upkeep"
    elif past.favors > 0:
        reason = "reciprocity"
    elif need:
        reason = "need"
    elif aim == "care":
        reason = "care"
    else:
        reason = "solidarity"
    return Plan("work", reason, request, consent, surplus)


def _event(context, kind, book, data, owner=None):
    members = tuple(book["members"])
    common = {k: book[k] for k in ("partnership_id", "location_id", "members")}
    return NewEvent(
        tick=context.tick,
        phase="module",
        event_type="partnership." + kind,
        actor_id=owner or members[0],
        subject_ids=(owner,) if owner else members,
        correlation_id=f"{book['partnership_id']}:{context.tick}",
        payload={**common, **data},
    )


def _choice(context, account, owner, other, plan, cost=0, production=None):
    info = {
        "target_id": other,
        "action": plan.action,
        "reason": plan.reason,
        "request": plan.request,
        "fatigue_cost": cost,
    }
    if plan.surplus:
        info["surplus"] = True
    if production:
        info["forgone"] = {k: production[k] for k in ("resource", "quantity")}
    return _event(context, "choice", account, info, owner)


def _divide(context, book, plans):
    """First servings precede discretionary seconds. Shortage is not a refusal."""
    pair = book["members"]
    payouts = dict.fromkeys(pair, 0)
    refused, supported = [], []
    for serving in (1, 2):
        candidates = [key for key in pair if plans[key].request >= serving]
        candidates.sort(
            key=lambda k: (
                book["drawn"][k] - book["labor"][k],
                _lot(context, book["partnership_id"], k),
            )
        )
        for key in candidates:
            if not book["stock"]:
                break
            other = pair[1] if key == pair[0] else pair[0]
            if serving == 2:
                if not plans[other].consent:
                    refused.append(key)
                    continue
                supported.append(key)
            payouts[key] += 1
            book["stock"] -= 1
    return payouts, refused, supported


def _settle(context, staged, book, plans, production, modifier, busy, events):
    members = book["members"]
    workers = [key for key in members if plans[key].action == "work"]
    spoiled = 0
    if workers:
        # Drying the grain resolves the risk that prompted the visit.
        # Otherwise yesterday's damp stock prompts the very same claim forever.
        book["exposure"] = 0
    else:
        spoiled, book["exposure"] = divmod(
            book["exposure"] + book["stock"], STORAGE_LIFE
        )
        book["spoiled"] += spoiled
        book["stock"] -= spoiled
    if not workers and not spoiled and not any(plan.request for plan in plans.values()):
        return
    for key, other in zip(members, reversed(members), strict=True):
        cost = 0
        if key in workers:
            person = staged[key]
            cost = min(100 - person["needs"]["fatigue"], 4 - len(workers))
            person["needs"]["fatigue"] += cost
            person["survival"]["fatigue"] = person["needs"]["fatigue"]
            busy.add(key)
            book["labor"][key] += 1
        events.append(
            _choice(
                context,
                book,
                key,
                other,
                plans[key],
                cost,
                production.get(key) if key in workers else None,
            )
        )

    # Two workers can operate the field together more efficiently.
    exact = round(book["carry"] + (0, 1, 3)[len(workers)] * (1 + modifier), 9)
    harvest = int(exact)
    book["carry"] = round(exact - harvest, 9)
    book["harvested"] += harvest
    book["stock"] += harvest
    payouts, refused, supported = _divide(context, book, plans)
    if not book["stock"]:
        book["exposure"] = 0
    for key, amount in payouts.items():
        staged[key]["inventory"]["food"] = (
            staged[key]["inventory"].get("food", 0) + amount
        )
        book["drawn"][key] += amount
    events.append(
        _event(
            context,
            "settled",
            book,
            {
                "workers": workers,
                "requests": {k: plans[k].request for k in members},
                "payouts": payouts,
                "refused": refused,
                "supported": supported,
                "harvest": harvest,
                "spoiled": spoiled,
                "stock": book["stock"],
                "labor": book["labor"],
                "drawn": book["drawn"],
            },
        )
    )


def _close(context, staged, book, initiators, estates, events):
    """Equal title. An indivisible remainder goes to the less compensated worker."""
    pair = book["members"]
    shares = dict.fromkeys(pair, book["stock"] // 2)
    if book["stock"] % 2:
        key = min(
            pair,
            key=lambda k: (
                book["drawn"][k] - book["labor"][k],
                _lot(context, book["partnership_id"], k),
            ),
        )
        shares[key] += 1
    for key, amount in shares.items():
        if key in staged:
            inventory = staged[key]["inventory"]
            inventory["food"] = inventory.get("food", 0) + amount
        elif amount:
            estates[key] = estates.get(key, 0) + amount
    events.append(
        _event(
            context,
            "dissolved",
            book,
            {
                "payouts": shares,
                "initiators": initiators,
                "stock": 0,
            },
        )
    )


def _form(context, staged, place, group, memories, books, events):
    offers = _offers(context, staged, group, memories)
    for owner, (other, reason) in offers.items():
        pair = sorted((owner, other))
        book = {
            "members": pair,
            "location_id": place,
            "partnership_id": f"farm:{context.tick}:{place}:{pair[0]}:{pair[1]}",
            "stock": 2,
            "harvested": 0,
            "spoiled": 0,
            "exposure": 0,
            "carry": 0.0,
            "labor": dict.fromkeys(pair, 0),
            "drawn": dict.fromkeys(pair, 0),
        }
        events.append(_choice(context, book, owner, other, Plan("invest", reason)))
        if owner != pair[1] or other not in offers or offers[other][0] != owner:
            continue
        for key in pair:
            staged[key]["inventory"]["food"] -= 1
        books.append(book)
        events.append(_event(context, "formed", book, {"stock": 2}))


def manage_partnerships(
    context: ModuleContext,
    staged: dict,
    eligible: set[str],
    production: dict,
    modifier: float,
) -> tuple[set[str], list[NewEvent]]:
    """Use the economy's working copy. Only farmers forgo other paid labor."""
    locations = {
        key: place
        for key, place in sorted(context.world.entities.items())
        if place.kind == "location"
    }
    occupied = {
        key
        for place in locations.values()
        for book in place.components.get("partnerships", [])
        for key in book["members"]
    }
    busy: set[str] = set()
    events: list[NewEvent] = []
    available = defaultdict(list)
    positions = {}
    memories = {}
    for key, person in sorted(staged.items()):
        positions[key] = person.get("position", {}).get("location_id")
        if key not in occupied:
            if key not in eligible or person.get("inventory", {}).get(
                "food", 0
            ) < 2 + _debt(context, key):
                continue
            if not person.get("personality") or not person.get("drives"):
                continue
            available[positions[key]].append(key)
        memories[key] = _remember(context, key)

    for place, location in locations.items():
        if not location.active:
            continue
        original = location.components.get("partnerships", [])
        estates = dict(location.components.get("partnership_estates", {}))
        books = []
        for book in deepcopy(original):
            pair = book["members"]
            # A trip pauses the local business. No remote work, payout or second membership.
            if any(positions[k] != place for k in pair if k in staged):
                books.append(book)
                continue
            if any(k not in staged for k in pair):
                _close(context, staged, book, [], estates, events)
                continue
            plans = {
                key: _plan(
                    context,
                    key,
                    other,
                    staged[key],
                    book,
                    memories[key].get(other, Experience()),
                    key in eligible,
                    production.get(key, {}),
                    modifier,
                )
                for key, other in zip(pair, reversed(pair), strict=True)
            }
            leaving = [k for k in pair if plans[k].action == "leave"]
            if leaving:
                for key in leaving:
                    other = pair[1] if key == pair[0] else pair[0]
                    events.append(_choice(context, book, key, other, plans[key]))
                _close(context, staged, book, leaving, estates, events)
                continue
            _settle(context, staged, book, plans, production, modifier, busy, events)
            books.append(book)
        _form(context, staged, place, available[place], memories, books, events)
        for name, value, before in (
            ("partnerships", books, original),
            (
                "partnership_estates",
                estates,
                location.components.get("partnership_estates", {}),
            ),
        ):
            if value != before:
                events.append(
                    NewEvent(
                        tick=context.tick,
                        phase="module",
                        event_type="entity.component_set",
                        subject_ids=(place,),
                        payload={"component": name, "value": value},
                    )
                )
    return busy, events
