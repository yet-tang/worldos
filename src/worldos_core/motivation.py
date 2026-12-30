from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any

from .events import NewEvent
from .inner_conflict import weigh
from .memory import MemoryProjection
from .planning import Goal, PlannerProjection, resident_location, witnessed_destination
from .social import SocialProjection, tie_score
from .world import EntityProjection, WorldProjection


@dataclass(frozen=True)
class MotivationCandidate:
    owner_id: str
    motivation: str
    goal_type: str
    priority: int
    parameters: dict[str, Any]
    reason: str


class MotivationEngine:
    """Derive deterministic non-survival goals from character and social context."""

    cadence = 3
    cooldown = 6

    def derive(
        self,
        world: WorldProjection,
        planning: PlannerProjection,
        *,
        tick: int,
        social: SocialProjection | None = None,
        memory: MemoryProjection | None = None,
    ) -> list[NewEvent]:
        events: list[NewEvent] = []
        actors = {
            entity_id: entity
            for entity_id, entity in sorted(world.entities.items())
            if entity.active and entity.kind == "character"
        }
        # Direct encounters expose local needs and surplus. The public map
        # must be independent of who happens to occupy a destination.
        by_place: dict[str, dict[str, EntityProjection]] = {}
        for actor_id, resident in actors.items():
            place = resident_location(resident)
            if place:
                by_place.setdefault(place, {})[actor_id] = resident
        locations = {
            key for key, entity in world.entities.items()
            if entity.kind == "location" and entity.active and key.strip()
        }
        public_map = world.flags.get("locations")
        if isinstance(public_map, (tuple, list)):
            locations.update(place for place in public_map if isinstance(place, str) and place.strip())
        for owner_id, actor in actors.items():
            profile_key = f"{world.flags.get('seed', 'worldos')}:{owner_id}"
            personality = self._profile(actor.components.get("personality"), profile_key)
            drives = self._drives(actor.components.get("drives"), profile_key)
            if "personality" not in actor.components:
                events.append(
                    NewEvent(
                        tick=tick,
                        phase="cognition",
                        event_type="entity.component_set",
                        actor_id=owner_id,
                        subject_ids=(owner_id,),
                        payload={"component": "personality", "value": personality},
                    )
                )
            if "drives" not in actor.components:
                events.append(
                    NewEvent(
                        tick=tick,
                        phase="cognition",
                        event_type="entity.component_set",
                        actor_id=owner_id,
                        subject_ids=(owner_id,),
                        payload={"component": "drives", "value": drives},
                    )
                )

            if not self._due(profile_key, tick) or self._survival_is_urgent(actor):
                continue
            if any(goal.parameters.get("source_motivation") for goal in planning.active_goals(owner_id)):
                continue

            lives = world.flags.get("character_lives") is True
            candidates = self._candidates(
                owner_id,
                actor,
                by_place.get(resident_location(actor) or "", {}),
                personality,
                drives,
                profile_key,
                social,
                tick,
                locations,
                memory,
                planning,
                lives=lives,
            )
            if lives:
                # Consider the next viable goal when the leading action is on cooldown.
                candidates = [
                    self._weigh_aspiration(actor, choice) for choice in candidates
                    if not self._recently_pursued(planning, owner_id, choice.motivation, tick)
                ]
            if (lives or world.flags.get("social_dilemmas") is True) and memory:
                candidates = [
                    choice for choice in candidates
                    if choice.goal_type != "confront_rival" or not self._already_answered(
                        memory, owner_id, choice.parameters["target_id"], tick
                    )
                ]
            if not candidates:
                continue
            candidates.sort(
                key=lambda item: (
                    -item.priority,
                    item.goal_type,
                    json.dumps(item.parameters, ensure_ascii=False, sort_keys=True),
                )
            )
            for candidate in candidates[:4]:
                events.append(
                    NewEvent(
                        tick=tick,
                        phase="cognition",
                        event_type="motivation.considered",
                        actor_id=owner_id,
                        subject_ids=(owner_id,),
                        payload={
                            "motivation": candidate.motivation,
                            "goal_type": candidate.goal_type,
                            "priority": candidate.priority,
                            "parameters": candidate.parameters,
                            "reason": candidate.reason,
                        },
                    )
                )

            selected = candidates[0]
            decision = {}
            if lives and world.flags.get("inner_conflicts") is True:
                selected, decision = weigh(
                    candidates, by_place.get(resident_location(actor) or "", {}), memory, tick,
                )
            if self._recently_pursued(planning, owner_id, selected.motivation, tick):
                continue
            goal = self._goal_for(selected, tick)
            events.extend(
                [
                    NewEvent(
                        tick=tick,
                        phase="cognition",
                        event_type="motivation.selected",
                        actor_id=owner_id,
                        subject_ids=(owner_id,),
                        correlation_id=goal.goal_id,
                        metadata={"tradeoff": decision} if decision else {},
                        payload={
                            "motivation": selected.motivation,
                            "goal_type": selected.goal_type,
                            "priority": selected.priority,
                            "parameters": selected.parameters,
                            "reason": selected.reason,
                        },
                    ),
                    NewEvent(
                        tick=tick,
                        phase="cognition",
                        event_type="goal.created",
                        actor_id=owner_id,
                        subject_ids=(owner_id,),
                        correlation_id=goal.goal_id,
                        payload=goal.model_dump(mode="json"),
                    ),
                ]
            )
        return events

    def _candidates(
        self,
        owner_id: str,
        actor: EntityProjection,
        actors: dict[str, EntityProjection],
        personality: dict[str, int],
        drives: dict[str, int],
        profile_key: str,
        social: SocialProjection | None,
        tick: int,
        locations: set[str],
        memory: MemoryProjection | None,
        planning: PlannerProjection,
        *,
        lives: bool = False,
    ) -> list[MotivationCandidate]:
        components = actor.components
        relationships = components.get("relationships", {})
        if not isinstance(relationships, dict):
            relationships = {}
        aspiration = components.get("aspiration", {}) if lives else {}
        aim = aspiration.get("kind") if aspiration.get("status") == "active" else None
        if lives:
            relationships = {key: tie_score(actor, key, social) for key in actors if key != owner_id}
        needs = components.get("needs", {})
        hunger = int(needs.get("hunger", 0)) if isinstance(needs, dict) else 0
        inventory = components.get("inventory", {})
        if not isinstance(inventory, dict):
            inventory = {}
        food = int(inventory.get("food", 0))

        candidates: list[MotivationCandidate] = []

        if social is not None:
            obligations = social.open_obligations_for_debtor(owner_id)
            for obligation in obligations:
                if obligation.creditor_id not in actors:
                    sighting = witnessed_destination(memory, owner_id, obligation.creditor_id, tick) if memory else None
                    if not sighting or sighting[1] == resident_location(actor) or tick >= obligation.due_tick:
                        continue
                    # A failed visit needs new information before another trip.
                    if any(
                        goal.parameters.get("obligation_id") == obligation.obligation_id
                        and goal.created_tick > sighting[0]
                        for goal in planning.goals_by_owner.get(owner_id, {}).values()
                    ):
                        continue
                available = int(inventory.get(obligation.resource, 0))
                if available >= obligation.quantity and tick > obligation.created_tick:
                    bond = social.bond(owner_id, obligation.creditor_id)
                    remaining = obligation.due_tick - tick
                    deadline_pressure = max(0, 6 - remaining) * 4
                    priority = self._clamp(
                        42
                        + drives["status"] // 7
                        + drives["security"] // 9
                        + max(0, bond.trust) // 10
                        + deadline_pressure
                        - drives["wealth"] // 14,
                        1,
                        76,
                    )
                    candidates.append(
                        MotivationCandidate(
                            owner_id,
                            "reciprocity",
                            "repay_obligation",
                            priority,
                            {
                                "target_id": obligation.creditor_id,
                                "obligation_id": obligation.obligation_id,
                                "resource": obligation.resource,
                                "quantity": obligation.quantity,
                                "due_tick": obligation.due_tick,
                            },
                            f"欠{obligation.creditor_id}一份{obligation.resource}人情，想在约定期限前兑现",
                        )
                    )
                    break

        if hunger >= (30 if aim == "security" else 45) and food <= 1:
            target = self._best_resource_target(
                owner_id, actors, "food", minimum=3,
                ties=relationships if lives else None,
            )
            if target is not None:
                relation = int(relationships.get(target, 0))
                priority = self._clamp(
                    48 + hunger // 3 + drives["security"] // 8 + max(-10, relation // 5),
                    1,
                    69,
                )
                candidates.append(
                    MotivationCandidate(
                        owner_id,
                        "security",
                        "request_resource",
                        priority,
                        {"target_id": target, "resource": "food", "quantity": 1},
                        "食物储备偏低，希望通过社会关系获得食物",
                    )
                )

        care = personality["generosity"] + (20 if aim == "care" else 0)
        if care >= 55 and food >= 3:
            if lives:
                target = self._care_target(owner_id, actors, relationships, memory)
            else:
                target = self._hungriest_other(owner_id, actors, minimum_hunger=50)
            if target is not None:
                target_hunger = int(actors[target].components.get("needs", {}).get("hunger", 0))
                priority = self._clamp(
                    35 + personality["generosity"] // 3 + target_hunger // 5,
                    1,
                    67,
                )
                candidates.append(
                    MotivationCandidate(
                        owner_id,
                        "care",
                        "help_resident",
                        priority,
                        {"target_id": target, "resource": "food", "quantity": 1},
                        "注意到别人缺少食物，愿意主动帮助",
                    )
                )

        if aim == "belonging" or (drives["belonging"] >= 40 and personality["sociability"] >= 35):
            if lives:
                # A familiar face is appealing. Once close, someone else may need attention.
                def interest(key):
                    bond = social.bond(owner_id, key) if social else None
                    established = bond and bond.trust >= 6 and bond.affinity >= 6 and bond.grievance < 8
                    return (bool(established) and aim == "belonging", -relationships[key], key)

                target = min((k for k, v in relationships.items() if v >= -5), key=interest, default=None)
            else:
                target = self._relationship_target(owner_id, actors, relationships, prefer_negative=False)
            if target is not None:
                relation = int(relationships.get(target, 0))
                priority = self._clamp(
                    28 + drives["belonging"] // 3 + personality["sociability"] // 4 - max(0, relation // 3),
                    1,
                    62,
                )
                candidates.append(
                    MotivationCandidate(
                        owner_id,
                        "belonging",
                        "strengthen_relationship",
                        priority,
                        {"target_id": target},
                        "希望建立或改善一段社会关系",
                    )
                )

        if personality["assertiveness"] >= 58 and drives["status"] >= 45:
            target = self._relationship_target(owner_id, actors, relationships, prefer_negative=True)
            relation = int(relationships.get(target, 0)) if target else 0
            if target is not None and relation <= -8:
                priority = self._clamp(
                    30
                    + personality["assertiveness"] // 3
                    + drives["status"] // 4
                    + min(15, abs(relation) // 2),
                    1,
                    65,
                )
                candidates.append(
                    MotivationCandidate(
                        owner_id,
                        "status",
                        "confront_rival",
                        priority,
                        {"target_id": target},
                        "与对方存在负面关系，并希望维护地位或边界",
                    )
                )

        if aim == "discovery" or (drives["curiosity"] >= 58 and personality["risk_tolerance"] >= 38):
            unseen = locations - set(aspiration.get("visited", []))
            destination = self._exploration_target(actor, unseen or locations, profile_key)
            if destination is not None:
                priority = self._clamp(
                    24 + drives["curiosity"] // 3 + personality["risk_tolerance"] // 6,
                    1,
                    58,
                )
                candidates.append(
                    MotivationCandidate(
                        owner_id,
                        "curiosity",
                        "explore_location",
                        priority,
                        {"location_id": destination},
                        "对别处正在发生的事情感到好奇，想去看看",
                    )
                )
        return candidates

    @staticmethod
    def _care_target(owner, actors, ties, memory):
        # A confidence is context, never proof that a person is still in distress.
        entrusted = set()
        for record in memory.memories(owner, "episodic") if memory else ():
            if record.confidence <= 0 or record.content.get("fact_type") != "confidence.shared":
                continue
            fact = record.content["data"]["payload"]
            if fact["target_id"] == owner and fact["kind"] in {"hardship", "default", "debt"}:
                entrusted.add(fact["owner_id"])
        choices = []
        for key, relation in ties.items():
            components = actors[key].components
            hunger = int(components.get("needs", {}).get("hunger", 0))
            food = int(components.get("inventory", {}).get("food", 0))
            if food > 1 or (hunger < 50 and (key not in entrusted or food > 0)):
                continue
            score = hunger + max(-15, min(15, relation // 4)) + (10 if key in entrusted else 0)
            choices.append((-score, key))
        return min(choices)[1] if choices else None

    @staticmethod
    def _weigh_aspiration(actor: EntityProjection, choice: MotivationCandidate) -> MotivationCandidate:
        aim = actor.components.get("aspiration", {})
        if aim.get("status") != "active":
            return choice
        # Only options already possible here and now are eligible.
        priorities = {
            "care": {"care": 22, "status": -5},
            "security": {"care": -24, "security": 12},
            "belonging": {"belonging": 18, "status": -10},
            "discovery": {"curiosity": 24},
            "standing": {"reciprocity": 20, "status": 6},
        }
        delta = priorities[aim["kind"]].get(choice.motivation, 0)
        if not delta:
            return choice
        return replace(
            choice, priority=min(76, max(1, choice.priority + delta)),
            parameters={**choice.parameters, "life_goal": aim["kind"], "life_weight": delta},
        )

    @staticmethod
    def _already_answered(memory: MemoryProjection, owner: str, other: str, tick: int) -> bool:
        """A low relationship score alone cannot restart a settled argument."""
        grievance = answered = -1
        for record in memory.records_by_owner.get(owner, {}).values():
            if not record.active or record.kind != "episodic" or record.confidence <= 0 or record.tick >= tick:
                continue
            if record.content.get("observer_id") != owner:
                continue
            fact = record.content.get("fact_type")
            data = record.content.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
                continue
            payload = data["payload"]
            if (
                fact == "bond.changed"
                and payload.get("reason") in {"work.awarded", "partnership.settled"}
                and payload.get("other_id") == other
                and payload.get("grievance_delta", 0) > 0
            ):
                grievance = max(grievance, record.tick)
            if payload.get("promised_id") == owner and payload.get("giver_id") == other:
                if fact == "social.promise_broken":
                    grievance = max(grievance, record.tick)
                elif fact in {"social.promise_forgiven", "social.promise_repaired"}:
                    answered = max(answered, record.tick)
            if data.get("actor_id") == owner and payload.get("target_id") == other:
                if fact == "social.confronted":
                    answered = max(answered, record.tick)
                elif fact == "social.request_resolved" and payload.get("outcome") == "rejected":
                    grievance = max(grievance, record.tick)
        return answered >= 0 and answered >= grievance

    def _due(self, profile_key: str, tick: int) -> bool:
        digest = hashlib.sha256(profile_key.encode("utf-8")).digest()
        return tick % self.cadence == digest[0] % self.cadence

    @staticmethod
    def _survival_is_urgent(actor: EntityProjection) -> bool:
        needs = actor.components.get("needs", {})
        if not isinstance(needs, dict):
            return False
        return int(needs.get("hunger", 0)) >= 70 or int(needs.get("fatigue", 0)) >= 75

    def _recently_pursued(
        self,
        planning: PlannerProjection,
        owner_id: str,
        motivation: str,
        tick: int,
    ) -> bool:
        if motivation == "reciprocity":
            return False
        return any(
            goal.parameters.get("source_motivation") == motivation
            and tick - goal.created_tick < self.cooldown
            for goal in planning.goals_by_owner.get(owner_id, {}).values()
        )

    @staticmethod
    def _stable_traits(profile_key: str, channel: str, names: tuple[str, ...]) -> dict[str, int]:
        digest = hashlib.sha256(f"{profile_key}:{channel}".encode("utf-8")).digest()
        return {
            name: 25 + digest[index % len(digest)] % 61
            for index, name in enumerate(names)
        }

    @staticmethod
    def _profile(raw: Any, profile_key: str) -> dict[str, int]:
        defaults = MotivationEngine._stable_traits(
            profile_key,
            "personality",
            ("sociability", "generosity", "assertiveness", "risk_tolerance"),
        )
        source = raw if isinstance(raw, dict) else {}
        return {
            key: MotivationEngine._clamp(source.get(key, value), 0, 100)
            for key, value in defaults.items()
        }

    @staticmethod
    def _drives(raw: Any, profile_key: str) -> dict[str, int]:
        defaults = MotivationEngine._stable_traits(
            profile_key,
            "drives",
            ("security", "belonging", "status", "wealth", "curiosity"),
        )
        source = raw if isinstance(raw, dict) else {}
        return {
            key: MotivationEngine._clamp(source.get(key, value), 0, 100)
            for key, value in defaults.items()
        }

    @staticmethod
    def _best_resource_target(
        owner_id: str,
        actors: dict[str, EntityProjection],
        resource: str,
        *,
        minimum: int,
        ties: dict[str, int] | None = None,
    ) -> str | None:
        ranked: list[tuple[int, str]] = []
        for actor_id, actor in actors.items():
            if actor_id == owner_id:
                continue
            inventory = actor.components.get("inventory", {})
            amount = int(inventory.get(resource, 0)) if isinstance(inventory, dict) else 0
            if amount >= minimum:
                score = amount if ties is None else min(amount, 6) * 3 + ties[actor_id]
                ranked.append((-score, actor_id))
        ranked.sort()
        return ranked[0][1] if ranked else None

    @staticmethod
    def _hungriest_other(
        owner_id: str,
        actors: dict[str, EntityProjection],
        *,
        minimum_hunger: int,
    ) -> str | None:
        ranked: list[tuple[int, str]] = []
        for actor_id, actor in actors.items():
            if actor_id == owner_id:
                continue
            needs = actor.components.get("needs", {})
            hunger = int(needs.get("hunger", 0)) if isinstance(needs, dict) else 0
            if hunger >= minimum_hunger:
                ranked.append((-hunger, actor_id))
        ranked.sort()
        return ranked[0][1] if ranked else None

    @staticmethod
    def _relationship_target(
        owner_id: str,
        actors: dict[str, EntityProjection],
        relationships: dict[str, Any],
        *,
        prefer_negative: bool,
    ) -> str | None:
        ranked: list[tuple[int, str]] = []
        for actor_id in actors:
            if actor_id == owner_id:
                continue
            relation = int(relationships.get(actor_id, 0))
            score = relation if prefer_negative else abs(relation)
            ranked.append((score, actor_id))
        ranked.sort()
        return ranked[0][1] if ranked else None

    @staticmethod
    def _exploration_target(
        actor: EntityProjection,
        public_locations: set[str],
        profile_key: str,
    ) -> str | None:
        locations = sorted(public_locations - {resident_location(actor)})
        if not locations:
            return None
        digest = hashlib.sha256(f"{profile_key}:explore".encode("utf-8")).digest()
        return locations[digest[0] % len(locations)]

    @staticmethod
    def _goal_for(candidate: MotivationCandidate, tick: int) -> Goal:
        parameters = dict(candidate.parameters)
        parameters["source_motivation"] = candidate.motivation
        parameters["reason"] = candidate.reason
        canonical = json.dumps(
            {
                "owner_id": candidate.owner_id,
                "motivation": candidate.motivation,
                "goal_type": candidate.goal_type,
                "priority": candidate.priority,
                "parameters": parameters,
                "tick": tick,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
        return Goal(
            goal_id=f"goal_mot_{digest}",
            owner_id=candidate.owner_id,
            goal_type=candidate.goal_type,
            priority=candidate.priority,
            parameters=parameters,
            created_tick=tick,
        )

    @staticmethod
    def _clamp(value: Any, minimum: int, maximum: int) -> int:
        return max(minimum, min(maximum, int(value)))
