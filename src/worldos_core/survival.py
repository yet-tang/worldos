from __future__ import annotations

from copy import deepcopy
import hashlib
from typing import Any

from .conflict_propensity import conflict_propensity
from .events import NewEvent
from .modules import BaseWorldModule, ModuleContext
from .partnerships import manage_partnerships
from .work import allocate_work


class SurvivalEconomyModule(BaseWorldModule):
    """Deterministic metabolism, production, scarcity feedback, trade, rumor, and conflict runtime."""

    name = "survival_economy"
    order = 20
    default_hunger_work_limit = 70
    default_fatigue_work_limit = 75

    def before_actions(self, context: ModuleContext) -> list[NewEvent]:
        actors = {
            entity_id: entity
            for entity_id, entity in sorted(context.world.entities.items())
            if entity.active and entity.kind == "character"
        }
        staged = {entity_id: deepcopy(entity.components) for entity_id, entity in actors.items()}
        audit: list[NewEvent] = []
        health_events: list[NewEvent] = []
        resource_modifiers = self._active_resource_shocks(context)
        sites = context.world.flags.get("work_sites") is True and context.world.flags.get("character_lives") is True
        partners = context.world.flags.get("partnerships") is True and context.world.flags.get("character_lives") is True
        eligible: set[str] = set()
        production: dict[str, dict[str, Any]] = {}

        self._consume_information_stimuli(context, staged, audit)

        for actor_id in sorted(staged):
            components = staged[actor_id]
            survival = dict(components.get("survival", {}))
            needs = dict(components.get("needs", {}))
            metabolism = dict(components.get("metabolism", {}))
            hunger = self._clamp(
                needs.get("hunger", survival.get("hunger", 0)) + metabolism.get("hunger_per_tick", 1),
                0,
                100,
            )
            fatigue = self._clamp(
                needs.get("fatigue", survival.get("fatigue", 0)) + metabolism.get("fatigue_per_tick", 1),
                0,
                100,
            )
            needs.update({"hunger": hunger, "fatigue": fatigue})
            survival.update({"hunger": hunger, "fatigue": fatigue})
            components["needs"] = needs
            components["survival"] = survival
            audit.append(self._audit(context.tick, "survival.metabolized", actor_id, {"hunger": hunger, "fatigue": fatigue}))
            if hunger >= 100:
                health_events.append(NewEvent(tick=context.tick, phase="module", event_type="health.changed", actor_id=actor_id, subject_ids=(actor_id,), payload={"delta": -1, "reason": "starvation"}))
            if fatigue >= 100:
                health_events.append(NewEvent(tick=context.tick, phase="module", event_type="health.changed", actor_id=actor_id, subject_ids=(actor_id,), payload={"delta": -1, "reason": "exhaustion"}))

            work_policy = components.get("work_policy", {})
            hunger_limit = self._clamp(work_policy.get("max_hunger", self.default_hunger_work_limit) if isinstance(work_policy, dict) else self.default_hunger_work_limit, 1, 100)
            fatigue_limit = self._clamp(work_policy.get("max_fatigue", self.default_fatigue_work_limit) if isinstance(work_policy, dict) else self.default_fatigue_work_limit, 1, 100)
            can_work = hunger < hunger_limit and fatigue < fatigue_limit
            if can_work:
                eligible.add(actor_id)
            job = components.get("job")
            if can_work and isinstance(job, dict) and job.get("resource") and int(job.get("rate", 0)) > 0:
                resource = str(job["resource"])
                base_quantity = int(job["rate"])
                modifier = resource_modifiers.get(resource, 0.0)
                exact_quantity = base_quantity * max(0.0, 1.0 + modifier)
                carry = dict(components.get("production_carry", {}))
                accumulated = round(float(carry.get(resource, 0.0)) + exact_quantity, 9)
                quantity = max(0, int(accumulated))
                carry[resource] = round(accumulated - quantity, 9)
                production[actor_id] = {
                    "resource": resource, "quantity": quantity, "base_quantity": base_quantity,
                    "stimulus_modifier": modifier, "exact_quantity": exact_quantity, "production_carry": carry[resource],
                }
                if not sites and not partners:
                    # Preserve the historical event order when the feature is off.
                    audit.append(self._audit(context.tick, "resource.produced", actor_id, production[actor_id]))

        busy = set()
        if partners:
            busy, accounts = manage_partnerships(
                context, staged, eligible, production, resource_modifiers.get("food", 0.0)
            )
            audit.extend(accounts)
        if sites:
            applicants, settlement = allocate_work(context, staged, eligible - busy, production)
            busy.update(applicants)
            audit.extend(settlement)
        for actor_id, output in production.items():
            if actor_id in busy:
                continue
            components = staged[actor_id]
            resource = output["resource"]
            components.setdefault("production_carry", {})[resource] = output["production_carry"]
            inventory = components.setdefault("inventory", {})
            inventory[resource] = int(inventory.get(resource, 0)) + output["quantity"]
            if sites or partners:
                audit.append(self._audit(context.tick, "resource.produced", actor_id, output))

        self._update_food_security(context, staged, audit)
        self._scarcity_market(context, staged, audit)
        self._spread_rumors(context, staged, audit)
        self._scarcity_conflicts(context, staged, audit)
        self._process_trades(context, staged, audit)
        self._resolve_conflicts(context, staged, audit, health_events)

        changes: list[NewEvent] = []
        for actor_id in sorted(staged):
            original = actors[actor_id].components
            current = staged[actor_id]
            for component in sorted(set(original) - set(current)):
                changes.append(NewEvent(tick=context.tick, phase="module", event_type="entity.component_removed", actor_id=actor_id, subject_ids=(actor_id,), payload={"component": component}))
            for component, value in sorted(current.items()):
                if original.get(component) != value:
                    changes.append(NewEvent(tick=context.tick, phase="module", event_type="entity.component_set", actor_id=actor_id, subject_ids=(actor_id,), payload={"component": component, "value": value}))

        damage_by_actor: dict[str, int] = {}
        for event in health_events:
            if len(event.subject_ids) == 1:
                target_id = event.subject_ids[0]
                damage_by_actor[target_id] = damage_by_actor.get(target_id, 0) + max(0, -int(event.payload.get("delta", 0)))
        deactivations: list[NewEvent] = []
        for actor_id, damage in sorted(damage_by_actor.items()):
            if actor_id not in actors:
                continue
            health = actors[actor_id].components.get("health", {})
            current_health = int(health.get("current", 100)) if isinstance(health, dict) else 100
            if damage > 0 and current_health - damage <= 0:
                deactivations.append(NewEvent(tick=context.tick, phase="module", event_type="entity.deactivated", actor_id=actor_id, subject_ids=(actor_id,), payload={"reason": "health_depleted"}))
        return changes + health_events + deactivations + audit

    @staticmethod
    def _active_resource_shocks(context: ModuleContext) -> dict[str, float]:
        modifiers: dict[str, float] = {}
        for event in context.history:
            if event.event_type != "world.stimulus.resource_shock":
                continue
            resource = str(event.payload.get("resource") or "").strip()
            if not resource:
                continue
            duration = max(1, int(event.payload.get("duration_ticks", 1)))
            if not (event.tick < context.tick <= event.tick + duration):
                continue
            magnitude = max(-1.0, min(1.0, float(event.payload.get("magnitude", 0.0))))
            modifiers[resource] = max(-1.0, min(1.0, modifiers.get(resource, 0.0) + magnitude))
        return modifiers

    def _consume_information_stimuli(self, context: ModuleContext, staged: dict[str, dict[str, Any]], audit: list[NewEvent]) -> None:
        for event in context.history:
            if event.event_type != "world.stimulus.spread_information":
                continue
            message = str(event.payload.get("message") or "").strip()
            if not message:
                continue
            actor_filter = {str(item) for item in event.payload.get("actor_ids", [])}
            location_filter = str(event.payload.get("location_id") or "").strip()
            for actor_id in sorted(staged):
                if actor_filter and actor_id not in actor_filter:
                    continue
                if location_filter and staged[actor_id].get("position", {}).get("location_id") != location_filter:
                    continue
                rumors = {str(item) for item in staged[actor_id].get("rumors", [])}
                if message in rumors:
                    continue
                rumors.add(message)
                staged[actor_id]["rumors"] = sorted(rumors)
                audit.append(self._audit(context.tick, "rumor.seeded", actor_id, {"rumor": message, "stimulus_event_id": event.event_id}))

    def _update_food_security(self, context: ModuleContext, staged: dict[str, dict[str, Any]], audit: list[NewEvent]) -> None:
        for actor_id in sorted(staged):
            components = staged[actor_id]
            inventory = components.get("inventory", {})
            food = int(inventory.get("food", 0)) if isinstance(inventory, dict) else 0
            needs = components.get("needs", {})
            hunger = int(needs.get("hunger", 0)) if isinstance(needs, dict) else 0
            rumors = [str(item) for item in components.get("rumors", [])]
            rumor_pressure = min(3, len(rumors))
            risk_bias = self._stable_score(context, actor_id, "scarcity-risk") % 4
            strategy = components.get("adaptive_strategy", {})
            reserve_bonus = int(strategy.get("reserve_bonus", 0)) if isinstance(strategy, dict) else 0
            target = 2 + hunger // 25 + rumor_pressure + risk_bias + reserve_bonus
            shortage = max(0, target - food)
            pressure = self._clamp(shortage * 20 + hunger // 2 + rumor_pressure * 10, 0, 100)
            previous = components.get("food_security", {})
            previous_ticks = int(previous.get("scarcity_ticks", 0)) if isinstance(previous, dict) else 0
            scarcity_ticks = previous_ticks + 1 if pressure >= 55 else 0
            current = {"food": food, "target_reserve": target, "shortage": shortage, "pressure": pressure, "rumor_pressure": rumor_pressure, "scarcity_ticks": scarcity_ticks, "adaptive_reserve_bonus": reserve_bonus}
            components["food_security"] = current
            if previous != current:
                audit.append(self._audit(context.tick, "scarcity.perceived", actor_id, current))
            if pressure >= 55:
                rumor = "粮食可能会短缺"
                known = {str(item) for item in components.get("rumors", [])}
                if rumor not in known:
                    components["rumors"] = sorted(known | {rumor})
                    audit.append(self._audit(context.tick, "rumor.generated", actor_id, {"rumor": rumor, "reason": "food_security", "pressure": pressure}))

    def _scarcity_market(self, context: ModuleContext, staged: dict[str, dict[str, Any]], audit: list[NewEvent]) -> None:
        for buyer_id in sorted(staged):
            buyer = staged[buyer_id]
            security = buyer.get("food_security", {})
            shortage = int(security.get("shortage", 0)) if isinstance(security, dict) else 0
            if shortage <= 0 or int(buyer.get("wallet", 0)) <= 0:
                continue
            strategy = buyer.get("adaptive_strategy", {})
            preferred = set(strategy.get("preferred_partners", [])) if isinstance(strategy, dict) else set()
            avoided = set(strategy.get("avoided_partners", [])) if isinstance(strategy, dict) else set()
            candidates: list[tuple[int, int, str]] = []
            for seller_id in sorted(staged):
                if seller_id == buyer_id or seller_id in avoided or not self._same_location(buyer, staged[seller_id]):
                    continue
                seller_inventory = staged[seller_id].get("inventory", {})
                seller_food = int(seller_inventory.get("food", 0)) if isinstance(seller_inventory, dict) else 0
                seller_security = staged[seller_id].get("food_security", {})
                reserve = int(seller_security.get("target_reserve", 2)) if isinstance(seller_security, dict) else 2
                surplus = seller_food - reserve
                if surplus > 0:
                    candidates.append((0 if seller_id in preferred else 1, -surplus, seller_id))
            if not candidates:
                continue
            _, _, seller_id = sorted(candidates)[0]
            seller = staged[seller_id]
            price = 1 + min(4, int(security.get("pressure", 0)) // 25)
            if int(buyer.get("wallet", 0)) < price:
                continue
            seller_inventory = dict(seller.get("inventory", {}))
            buyer_inventory = dict(buyer.get("inventory", {}))
            seller_inventory["food"] = int(seller_inventory.get("food", 0)) - 1
            buyer_inventory["food"] = int(buyer_inventory.get("food", 0)) + 1
            seller["inventory"] = seller_inventory
            buyer["inventory"] = buyer_inventory
            seller["wallet"] = int(seller.get("wallet", 0)) + price
            buyer["wallet"] = int(buyer.get("wallet", 0)) - price
            self._change_relationship(seller, buyer_id, 1)
            self._change_relationship(buyer, seller_id, 1)
            audit.append(NewEvent(tick=context.tick, phase="module", event_type="scarcity.purchase", actor_id=buyer_id, subject_ids=(buyer_id, seller_id), payload={"buyer_id": buyer_id, "seller_id": seller_id, "resource": "food", "quantity": 1, "price": price, "reason": "target_reserve", "pressure": security.get("pressure", 0), "adaptive_preference": seller_id in preferred}))
            audit.append(self._audit(context.tick, "decision.evidence", buyer_id, {"decision": "hoard_food", "because": {"shortage": shortage, "pressure": security.get("pressure", 0), "rumors": list(buyer.get("rumors", [])), "adaptive_strategy": strategy}, "seller_id": seller_id}))

    def _spread_rumors(self, context: ModuleContext, staged: dict[str, dict[str, Any]], audit: list[NewEvent]) -> None:
        actor_ids = sorted(staged)
        for source_id in actor_ids:
            source_rumors = sorted({str(item) for item in staged[source_id].get("rumors", [])})
            if not source_rumors:
                continue
            relationships = staged[source_id].get("relationships", {})
            for target_id in actor_ids:
                if target_id == source_id or not self._same_location(staged[source_id], staged[target_id]):
                    continue
                target_rumors = {str(item) for item in staged[target_id].get("rumors", [])}
                missing = [rumor for rumor in source_rumors if rumor not in target_rumors]
                if not missing:
                    continue
                trust = int(relationships.get(target_id, 0)) if isinstance(relationships, dict) else 0
                target_strategy = staged[target_id].get("adaptive_strategy", {})
                skepticism = int(target_strategy.get("rumor_skepticism", 0)) if isinstance(target_strategy, dict) else 0
                required = -20 + (self._stable_score(context, target_id, "rumor-trust") % 41) + skepticism
                rumor = missing[0]
                if trust < required:
                    audit.append(NewEvent(tick=context.tick, phase="module", event_type="rumor.rejected", actor_id=source_id, subject_ids=(source_id, target_id), payload={"source_id": source_id, "target_id": target_id, "rumor": rumor, "trust": trust, "required_trust": required, "adaptive_skepticism": skepticism}))
                    continue
                staged[target_id]["rumors"] = sorted(target_rumors | {rumor})
                audit.append(NewEvent(tick=context.tick, phase="module", event_type="rumor.spread", actor_id=source_id, subject_ids=(source_id, target_id), payload={"source_id": source_id, "target_id": target_id, "rumor": rumor, "trust": trust, "required_trust": required, "adaptive_skepticism": skepticism}))

    def _scarcity_conflicts(self, context: ModuleContext, staged: dict[str, dict[str, Any]], audit: list[NewEvent]) -> None:
        for aggressor_id in sorted(staged):
            aggressor = staged[aggressor_id]
            security = aggressor.get("food_security", {})
            pressure = int(security.get("pressure", 0)) if isinstance(security, dict) else 0
            scarcity_ticks = int(security.get("scarcity_ticks", 0)) if isinstance(security, dict) else 0
            if pressure < 55 or scarcity_ticks < 2 or isinstance(aggressor.get("conflict"), dict):
                continue

            strategy = aggressor.get("adaptive_strategy", {})
            caution = int(strategy.get("conflict_caution", 0)) if isinstance(strategy, dict) else 0
            avoided = set(strategy.get("avoided_partners", [])) if isinstance(strategy, dict) else set()
            own_inventory = aggressor.get("inventory", {})
            own_food = int(own_inventory.get("food", 0)) if isinstance(own_inventory, dict) else 0
            needs = aggressor.get("needs", {})
            hunger = int(needs.get("hunger", 0)) if isinstance(needs, dict) else 0
            shortage = int(security.get("shortage", 0)) if isinstance(security, dict) else 0
            rumor_pressure = int(security.get("rumor_pressure", 0)) if isinstance(security, dict) else 0

            candidates: list[tuple[int, int, int, str]] = []
            alternative_sellers = 0
            for target_id in sorted(staged):
                if target_id == aggressor_id or not self._same_location(aggressor, staged[target_id]):
                    continue
                target_inventory = staged[target_id].get("inventory", {})
                target_food = int(target_inventory.get("food", 0)) if isinstance(target_inventory, dict) else 0
                target_security = staged[target_id].get("food_security", {})
                target_reserve = int(target_security.get("target_reserve", 2)) if isinstance(target_security, dict) else 2
                relationship = int(aggressor.get("relationships", {}).get(target_id, 0)) if isinstance(aggressor.get("relationships", {}), dict) else 0
                if target_food > target_reserve and target_id not in avoided:
                    alternative_sellers += 1
                if target_food >= 3:
                    candidates.append((0 if target_id in avoided else 1, -target_food, relationship, target_id))
            if not candidates:
                continue

            _, target_food_neg, relationship, target_id = sorted(candidates)[0]
            target_food = -target_food_neg
            propensity = conflict_propensity(
                pressure=pressure,
                hunger=hunger,
                shortage=shortage,
                scarcity_ticks=scarcity_ticks,
                rumor_pressure=rumor_pressure,
                relationship=relationship,
                own_food=own_food,
                target_food=target_food,
                conflict_caution=caution,
                alternative_sellers=alternative_sellers,
                target_avoided=target_id in avoided,
            )
            audit.append(self._audit(context.tick, "decision.evidence", aggressor_id, {
                "decision": "resource_conflict_propensity",
                "because": propensity,
                "target_id": target_id,
            }))
            if not propensity["triggered"]:
                continue

            severity = self._clamp(10 + int(round(float(propensity["score"]) - float(propensity["trigger_score"]))), 10, 60)
            aggressor["conflict"] = {"target_id": target_id, "severity": severity, "reason": "food_scarcity"}
            audit.append(self._audit(context.tick, "decision.evidence", aggressor_id, {
                "decision": "resource_conflict",
                "because": propensity,
                "target_id": target_id,
                "severity": severity,
            }))

    def _process_trades(self, context: ModuleContext, staged: dict[str, dict[str, Any]], audit: list[NewEvent]) -> None:
        for seller_id in sorted(staged):
            offer = staged[seller_id].get("trade_offer")
            if not isinstance(offer, dict):
                continue
            buyer_id = str(offer.get("buyer_id", ""))
            if buyer_id not in staged or not self._same_location(staged[seller_id], staged[buyer_id]):
                continue
            resource = str(offer.get("resource", ""))
            quantity = max(0, int(offer.get("quantity", 0)))
            price = max(0, int(offer.get("price", 0)))
            seller_inventory = dict(staged[seller_id].get("inventory", {}))
            buyer_inventory = dict(staged[buyer_id].get("inventory", {}))
            seller_wallet = int(staged[seller_id].get("wallet", 0))
            buyer_wallet = int(staged[buyer_id].get("wallet", 0))
            if not resource or quantity <= 0 or int(seller_inventory.get(resource, 0)) < quantity or buyer_wallet < price:
                continue
            seller_inventory[resource] = int(seller_inventory.get(resource, 0)) - quantity
            buyer_inventory[resource] = int(buyer_inventory.get(resource, 0)) + quantity
            staged[seller_id]["inventory"] = seller_inventory
            staged[buyer_id]["inventory"] = buyer_inventory
            staged[seller_id]["wallet"] = seller_wallet + price
            staged[buyer_id]["wallet"] = buyer_wallet - price
            staged[seller_id].pop("trade_offer", None)
            self._change_relationship(staged[seller_id], buyer_id, 2)
            self._change_relationship(staged[buyer_id], seller_id, 2)
            audit.append(NewEvent(tick=context.tick, phase="module", event_type="trade.completed", actor_id=buyer_id, subject_ids=(seller_id, buyer_id), payload={"seller_id": seller_id, "buyer_id": buyer_id, "resource": resource, "quantity": quantity, "price": price}))

    def _resolve_conflicts(self, context: ModuleContext, staged: dict[str, dict[str, Any]], audit: list[NewEvent], health_events: list[NewEvent]) -> None:
        for aggressor_id in sorted(staged):
            conflict = staged[aggressor_id].get("conflict")
            if not isinstance(conflict, dict):
                continue
            target_id = str(conflict.get("target_id", ""))
            severity = self._clamp(conflict.get("severity", 1), 1, 100)
            if target_id not in staged or target_id == aggressor_id or not self._same_location(staged[aggressor_id], staged[target_id]):
                continue
            damage = max(1, severity // 20)
            health_events.append(NewEvent(tick=context.tick, phase="module", event_type="health.changed", actor_id=aggressor_id, subject_ids=(target_id,), payload={"delta": -damage, "reason": "conflict", "aggressor_id": aggressor_id}))
            self._change_relationship(staged[aggressor_id], target_id, -severity)
            self._change_relationship(staged[target_id], aggressor_id, -severity)
            staged[aggressor_id].pop("conflict", None)
            audit.append(NewEvent(tick=context.tick, phase="module", event_type="conflict.resolved", actor_id=aggressor_id, subject_ids=(aggressor_id, target_id), payload={"aggressor_id": aggressor_id, "target_id": target_id, "severity": severity, "damage": damage, "reason": conflict.get("reason", "configured_conflict")}))

    @staticmethod
    def _stable_score(context: ModuleContext, actor_id: str, channel: str) -> int:
        seed = str(context.world.flags.get("seed", "worldos"))
        digest = hashlib.sha256(f"{seed}:{actor_id}:{channel}".encode("utf-8")).digest()
        return int.from_bytes(digest[:4], "big")

    @staticmethod
    def _same_location(left: dict[str, Any], right: dict[str, Any]) -> bool:
        return left.get("position", {}).get("location_id") == right.get("position", {}).get("location_id")

    @staticmethod
    def _change_relationship(components: dict[str, Any], other_id: str, delta: int) -> None:
        relationships = dict(components.get("relationships", {}))
        relationships[other_id] = SurvivalEconomyModule._clamp(relationships.get(other_id, 0) + delta, -100, 100)
        components["relationships"] = relationships

    @staticmethod
    def _clamp(value: Any, minimum: int, maximum: int) -> int:
        return max(minimum, min(maximum, int(value)))

    @staticmethod
    def _audit(tick: int, event_type: str, actor_id: str, payload: dict[str, Any]) -> NewEvent:
        return NewEvent(tick=tick, phase="module", event_type=event_type, actor_id=actor_id, subject_ids=(actor_id,), payload=payload)
