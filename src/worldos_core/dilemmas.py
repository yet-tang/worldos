"""Opt-in, local ration promises with material and social consequences."""

from __future__ import annotations

from collections import defaultdict

from .events import Event, NewEvent
from .modules import BaseWorldModule, ModuleContext
from .social import SocialProjection, tie_score
from .world import EntityProjection


def _food(actor: EntityProjection) -> int:
    return int(actor.components.get("inventory", {}).get("food", 0))


def _hunger(actor: EntityProjection) -> int:
    return int(actor.components.get("needs", {}).get("hunger", 0))


def _tie(actor: EntityProjection, other_id: str) -> int:
    return int(actor.components.get("relationships", {}).get(other_id, 0))


def _trait(actor: EntityProjection, name: str) -> int:
    return int(actor.components.get("personality", {}).get(name, 50))


def _commitment(actor: EntityProjection, other: str, social: SocialProjection | None) -> int:
    if social is None:
        return _trait(actor, "generosity") + _tie(actor, other)
    aim = actor.components.get("aspiration", {})
    bias = {"care": 15, "security": -15}.get(aim.get("kind"), 0) if aim.get("status") == "active" else 0
    return _trait(actor, "generosity") + tie_score(actor, other, social) + bias


def _claim(actor: EntityProjection) -> int:
    """A resident signals a level of distress without publishing private inventory."""
    food, hunger = _food(actor), _hunger(actor)
    if food <= 1 and hunger >= 75:
        return 100
    if food <= 1 and hunger >= 45:
        return 70
    if not food:
        return 55
    security = actor.components.get("food_security", {})
    if food < int(security.get("target_reserve", 0)) and int(security.get("pressure", 0)) >= 55:
        return 40
    return 0


def _spare_food(donor: EntityProjection, recipient_need: int) -> int:
    if _hunger(donor) >= 60:
        return 0
    # At the offer the recipient's need was higher. If the giver has since
    # caught up, their own priorities decide whether they dip into reserves.
    own_need = _claim(donor)
    security = int(donor.components.get("drives", {}).get("security", 50))
    if own_need and own_need >= recipient_need and security > _trait(donor, "generosity"):
        return 0
    return max(0, _food(donor) - 1)


class DilemmaModule(BaseWorldModule):
    """A single local promise can face a competing claim before delivery.

    The latest public event carries the state of the commitment. A fresh engine or
    an inherited branch can therefore continue the decision without hidden state.
    """

    name = "dilemmas"
    order = 30
    delivery_delay = 2
    response_delay = 2
    cooldown = 8

    def after_actions(self, context: ModuleContext, action_events: tuple[Event, ...]) -> list[NewEvent]:
        if context.world.flags.get("social_dilemmas") is not True:
            return []
        towns: dict[str, dict[str, EntityProjection]] = defaultdict(dict)
        for key, actor in sorted(context.world.entities.items()):
            place = actor.components.get("position", {}).get("location_id")
            if place and actor.active and actor.kind == "character":
                towns[place][key] = actor

        # One bounded pass for all locations. A historical parent event can be the
        # cause of a decision on a child timeline.
        recent: dict[str, Event] = {}
        evidence: dict[str, str] = {}
        confrontations: dict[tuple[str, str], Event] = {}
        for event in reversed(context.history):
            if event.event_type == "tick.started" and event.tick <= context.tick - self.cooldown:
                break
            if event.event_type == "social.confronted" and event.actor_id:
                target = event.payload.get("target_id")
                if isinstance(target, str):
                    confrontations.setdefault((event.actor_id, target), event)
            if event.tick == context.tick and event.event_type in {
                "scarcity.perceived",
                "survival.metabolized",
            }:
                if event.actor_id:
                    evidence.setdefault(event.actor_id, event.event_id)
            if event.metadata.get("module") == self.name and event.event_type.startswith("social."):
                if context.tick - event.tick < self.cooldown:
                    recent.setdefault(event.payload["location_id"], event)

        output: list[NewEvent] = []
        for place in sorted(set(towns) | set(recent)):
            actors = towns[place]
            previous = recent.get(place)
            claims = {key: value for key, actor in actors.items() if (value := _claim(actor))}
            if previous is None:
                offer = self._offer(actors, claims, context.social)
                if offer:
                    giver, promised = offer
                    output.append(
                        NewEvent(
                            tick=context.tick,
                            phase="module",
                            event_type="social.food_promised",
                            actor_id=giver,
                            subject_ids=(giver, promised),
                            metadata={"witness_ids": sorted(actors.keys() - {giver, promised})},
                            correlation_id=f"ration:{context.tick}:{giver}",
                            caused_by=(evidence[promised],) if promised in evidence else (),
                            payload={
                                "giver_id": giver,
                                "promised_id": promised,
                                "target_id": promised,
                                "location_id": place,
                                "resource": "food",
                                "quantity": 0,
                                "recipient_ids": [],
                                "pledged_quantity": 1,
                                "claim": claims[promised],
                                "due_tick": context.tick + self.delivery_delay,
                                "reason": "local_claim",
                            },
                        )
                    )
            elif (
                previous.event_type == "social.food_promised"
                and context.tick >= previous.payload["due_tick"]
            ):
                output.extend(self._resolve(context.tick, actors, claims, previous, evidence, social=context.social))
            elif (
                previous.event_type == "social.promise_broken"
                and context.tick >= previous.payload["response_tick"]
            ):
                pair = (previous.payload["promised_id"], previous.payload["giver_id"])
                argument = confrontations.get(pair)
                if argument is not None and argument.sequence <= previous.sequence:
                    argument = None
                output.extend(self._resolve(context.tick, actors, claims, previous, evidence, argument, social=context.social))
        return output

    @staticmethod
    def _offer(
        actors: dict[str, EntityProjection], claims: dict[str, int], social: SocialProjection | None = None,
    ) -> tuple[str, str] | None:
        # A strong tie can motivate a stingy giver to promise food to an old friend.
        offers = []
        for giver, actor in actors.items():
            if _food(actor) < 2 or _hunger(actor) >= 60:
                continue
            for other, need in claims.items():
                if need <= claims.get(giver, 0):
                    continue
                willingness = _commitment(actor, other, social)
                if willingness >= 45:
                    offers.append((-(need + willingness), giver, other))
        if not offers:
            return None
        _, giver, promised = min(offers)
        return giver, promised

    @staticmethod
    def _mediator(
        actors: dict[str, EntityProjection], breach: Event, social: SocialProjection | None = None,
    ) -> str | None:
        # Knowing a fact and being able to act on it are separate conditions.
        promised = breach.payload["promised_id"]
        parties = {breach.payload["giver_id"], promised, *breach.payload["recipient_ids"]}
        candidates = []
        for key in breach.metadata.get("witness_ids", ()):
            if key in parties or key not in actors:
                continue
            witness = actors[key]
            willingness = _commitment(witness, promised, social)
            if willingness >= 75 and _food(witness) >= 2 and _hunger(witness) < 45:
                candidates.append((-willingness, key))
        return min(candidates)[1] if candidates else None

    def _resolve(
        self,
        tick: int,
        actors: dict[str, EntityProjection],
        claims: dict[str, int],
        previous: Event,
        evidence: dict[str, str],
        argument: Event | None = None,
        *,
        social: SocialProjection | None = None,
    ) -> list[NewEvent]:
        giver = previous.payload["giver_id"]
        promised = previous.payload["promised_id"]
        actor = giver if giver in actors else None
        target = promised
        recipients: list[str] = []
        ties: dict[tuple[str, str], int] = {}
        details = {}
        audit = {}
        causes = [previous.event_id]
        if giver not in actors or promised not in actors:
            event_type, reason = "social.promise_lapsed", "not_together"
        elif previous.event_type == "social.promise_broken":
            if argument:
                causes.append(argument.event_id)
            if _spare_food(actors[giver], claims.get(promised, 0)):
                event_type, reason = "social.promise_repaired", "surplus_restored"
                recipients = [promised]
                ties[promised, giver] = 10
            elif promised in claims and (witness := self._mediator(actors, previous, social)):
                actor = witness
                event_type, reason = "social.promise_mediated", "witness_intervened"
                recipients = [promised]
                details["mediator_id"] = witness
            elif argument:
                # A resident already chose to confront the giver. Close the
                # outstanding promise without applying the action a second time.
                actor, target = promised, giver
                event_type, reason = "social.promise_disputed", "already_confronted"
            else:
                actor, target = promised, giver
                anger = _trait(actors[promised], "assertiveness") - tie_score(actors[promised], giver, social)
                if anger >= 70:
                    event_type, reason = "social.confronted", "broken_promise"
                    ties[promised, giver], ties[giver, promised] = -5, -4
                    details.update(actor_delta=-5, target_delta=-4)
                else:
                    event_type, reason = "social.promise_forgiven", "restraint"
                    ties[promised, giver] = 5
        elif promised not in claims:
            event_type, reason = "social.promise_lapsed", "need_met"
        else:
            donor = actors[giver]
            spare = _spare_food(donor, claims[promised])
            contenders = [k for k in claims if k not in (giver, promised)]
            rival = min(contenders, key=lambda k: (-claims[k], k), default=None)
            # The cost of breaking one's word grows with loyalty. Generous
            # residents give more weight to urgency when only one ration remains.
            cost = 30 - _trait(donor, "generosity") // 4 + max(0, tie_score(donor, promised, social)) // 5
            aim = donor.components.get("aspiration", {})
            if social is not None and aim.get("status") == "active" and aim.get("kind") == "standing":
                cost += 12
            details["claim"] = claims[promised]
            if spare <= 0:
                event_type, reason = "social.promise_broken", "own_need"
                if giver in evidence:
                    causes.append(evidence[giver])
            elif rival and spare == 1 and claims[rival] - claims[promised] > cost:
                event_type, reason = "social.promise_broken", "more_urgent_claim"
                recipients = [rival]
            else:
                event_type, reason = "social.promise_kept", "honor_promise"
                recipients = [promised]
                if rival and spare >= 2:
                    recipients.append(rival)
                    reason = "enough_for_both"
            if rival and spare == 1:
                audit["loyalty_cost"] = cost
            if rival and rival in recipients:
                details.update(competing_id=rival, competing_claim=claims[rival])
                if rival in evidence:
                    causes.append(evidence[rival])
            if event_type == "social.promise_broken":
                ties[promised, giver] = -15 if recipients else -6
                details["response_tick"] = tick + self.response_delay

        # Only direct parties enter the participation counts. Bystanders get
        # observations at the actual location of this post-action exchange.
        subjects = tuple(
            dict.fromkeys(key for key in (actor, giver, promised, *recipients) if key in actors)
        )
        witnesses = actors.keys() - set(subjects)
        if event_type in {"social.promise_lapsed", "social.promise_disputed"}:
            # Closing a record is not a public announcement. A new arrival
            # cannot infer an old promise just because nobody turned up.
            witnesses.intersection_update((*previous.subject_ids, *previous.metadata.get("witness_ids", ())))
        result = [
            NewEvent(
                tick=tick,
                phase="module",
                event_type=event_type,
                actor_id=actor,
                subject_ids=subjects,
                correlation_id=previous.correlation_id,
                metadata={"witness_ids": sorted(witnesses), **audit},
                caused_by=tuple(causes),
                payload={
                    "giver_id": giver,
                    "promised_id": promised,
                    "target_id": target,
                    "location_id": previous.payload["location_id"],
                    "reason": reason,
                    "recipient_ids": recipients,
                    "resource": "food",
                    "quantity": len(recipients),
                    **details,
                },
            )
        ]

        def update(key: str, component: str, value: dict) -> NewEvent:
            return NewEvent(
                tick=tick,
                phase="effects",
                event_type="entity.component_set",
                actor_id=actor,
                subject_ids=(key,),
                correlation_id=previous.correlation_id,
                caused_by=tuple(causes),
                payload={"component": component, "value": value},
            )

        if recipients:
            assert actor is not None
            for key in [actor, *recipients]:
                inventory = dict(actors[key].components.get("inventory", {}))
                inventory["food"] = _food(actors[key]) + (-len(recipients) if key == actor else 1)
                result.append(update(key, "inventory", inventory))
            for key in recipients:
                ties.setdefault((key, actor), 8)
                ties[actor, key] = 5
        changed = {}
        for (source, other), delta in ties.items():
            values = changed.setdefault(
                source, dict(actors[source].components.get("relationships", {}))
            )
            values[other] = max(-100, min(100, _tie(actors[source], other) + delta))
        for key, values in sorted(changed.items()):
            result.append(update(key, "relationships", values))
        return result
