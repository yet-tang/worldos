from worldos_core.behavioral_phenotype import build_behavioral_phenotype, compare_behavioral_phenotypes
from worldos_core.behavioral_trajectory import build_behavioral_trajectory, compare_behavioral_trajectories
from worldos_core.events import Event
from worldos_core.modules import ModuleContext
from worldos_core.survival import SurvivalEconomyModule
from worldos_core.world import WorldProjection


def event(n, kind="social.helped", tick=1):
    return Event(sequence=n, tick=tick, phase="module", event_id=f"ev-{n}", timeline_id="a",
                 event_type=kind, actor_id="donor", subject_ids=("recipient",))


def test_branch_labels_and_unselected_event_offsets_do_not_change_equality():
    for left in ([], [event(1)]):
        right = [e.model_copy(update={"event_id": "b:3", "sequence": 3, "timeline_id": "b"}) for e in left]
        a, b = [build_behavioral_trajectory(h, timeline_id=t) for t, h in [('a', left), ('b', right)]]
        assert compare_behavioral_trajectories(a, b).identical
        p, q = [build_behavioral_phenotype(h, timeline_id=t, name='social') for t, h in [('a', left), ('b', right)]]
        assert compare_behavioral_phenotypes(p, q).identical


def test_real_conflict_evidence_keeps_assessments_decisions_and_results_distinct():
    staged = {
        "a": {"position": {"location_id": "x"}, "inventory": {"food": 0}, "needs": {"hunger": 95},
              "food_security": {"pressure": 100, "shortage": 8, "scarcity_ticks": 10, "rumor_pressure": 3},
              "relationships": {"b": -80}},
        "b": {"position": {"location_id": "x"}, "inventory": {"food": 12}},
    }
    raw = []
    SurvivalEconomyModule()._scarcity_conflicts(ModuleContext("a", 1, WorldProjection(), ()), staged, raw)
    assert [item.payload["decision"] for item in raw] == ["resource_conflict_propensity", "resource_conflict"]
    history = [Event(**item.model_dump(), sequence=n, event_id=f"d{n}", timeline_id="a")
               for n, item in enumerate(raw, 1)]
    history += [event(3, "decision.evidence"), event(4, "conflict.resolved")]
    result = build_behavioral_phenotype(history, timeline_id="a", name="conflict")
    assert result.event_counts == {"resource_conflict_propensity": 1, "decision.resource_conflict": 1,
                                   "conflict.resolved": 1}
    assert history[0].event_type == "decision.evidence"
    only = build_behavioral_phenotype(history[:1], timeline_id="a", name="conflict")
    assert only.event_counts == {"resource_conflict_propensity": 1}


def test_full_history_counts_and_identity_survive_display_cap():
    base = [event(n) for n in range(1, 5001)]
    left = base + [event(5001, tick=9)]
    right = base + [event(5001, tick=10)]
    p = build_behavioral_phenotype(left, timeline_id="a", name="social")
    assert p.last_tick == 9 and p.selected_event_count == 5001
    t, u = [build_behavioral_trajectory(seq, timeline_id="a") for seq in (left, right)]
    assert len(t.event_sequence) == 5000
    assert not compare_behavioral_trajectories(t, u).identical
    full = build_behavioral_trajectory(left, timeline_id="b", max_sequence_events=5100)
    delta = compare_behavioral_trajectories(t, full)
    assert delta.identical and delta.first_divergence_tick is None
