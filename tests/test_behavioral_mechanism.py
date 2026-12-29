import pytest

from worldos_core.behavioral_mechanism import (
    build_mechanism_signature,
    compare_mechanism_signatures,
    mechanism_numeric_metrics,
)
from worldos_core.events import Event


def record(n, kind, actor="a", subjects=("b",), **payload):
    return Event(
        tick=n,
        sequence=n,
        event_id=f"x/{n}",
        timeline_id="x",
        actor_id=actor,
        phase="module",
        event_type=kind,
        subject_ids=subjects,
        payload=payload,
    )


S = record(1, "scarcity.perceived")
P = record(2, "scarcity.purchase")
R = record(3, "rumor.spread")
C = record(4, "decision.evidence", decision="resource_conflict_propensity")
F = record(5, "conflict.resolved")
T = record(6, "trade.completed", "c")
H = record(7, "social.helped", "d")


def signature(history, name="x", **filters):
    return build_mechanism_signature(history, timeline_id=name, **filters)


def test_raw_anchors_and_repeated_stages():
    raw = [S, P, R, C, F, T, H, record(8, "scarcity.perceived")]
    sig = signature(raw)
    assert [s.domain for s in sig.stages] == [
        "scarcity",
        "rumor",
        "conflict",
        "trade",
        "social",
        "scarcity",
    ]
    assert [s.event_count for s in sig.stages] == [2, 1, 2, 1, 1, 1]
    assert sig.stages[0].participants == ("a", "b")
    assert sig.stages[0].participant_count == 2 and sig.stages[0].span == 2
    assert len(sig.transitions) == 5
    for stage in sig.stages:
        for anchor in stage.evidence:
            e = raw[anchor.sequence - 1]
            assert (
                anchor.event_id,
                anchor.tick,
                anchor.event_type,
                anchor.actor_id,
                anchor.subject_ids,
            ) == (e.event_id, e.tick, e.event_type, e.actor_id, e.subject_ids)
    for i, step in enumerate(sig.transitions):
        assert (step.source_index, step.target_index) == (i, i + 1)
        assert step.from_sequence == sig.stages[i].evidence[-1].sequence
        assert step.to_sequence == sig.stages[i + 1].evidence[0].sequence
    assert sig.stages[2].evidence[0].behavior == "resource_conflict_propensity"


def test_filters_preserve_missing_links():
    for filters in [{"domains": ["scarcity", "conflict"]}, {"actor_ids": ["a"]}]:
        sig = signature([S, record(2, "rumor.spread", "d"), F], **filters)
        assert [s.domain for s in sig.stages] == ["scarcity", "conflict"]
        assert not sig.transitions
    assert signature([S, T, H], actor_ids=["b"], from_tick=6, to_tick=6).stages[0].domain == "trade"
    assert not signature([S], actor_ids=[]).stages
    assert not signature([S], domains=[]).stages
    assert not signature([S, P]).transitions
    assert not signature([]).stages
    with pytest.raises(ValueError, match="domain"):
        signature([], domains=["fiction"])
    with pytest.raises(ValueError, match="tick"):
        signature([], from_tick=8, to_tick=2)


def test_identity_determinism_and_labels_do_not_create_differences():
    seq = [S, P, R, C, F, T, H]
    first = signature(seq)
    assert first == signature(reversed(seq)) == signature(seq)
    alternate = signature(
        [
            item.model_copy(update={"event_id": f"other/{i}", "timeline_id": "y", "sequence": 50 + i})
            for i, item in enumerate(seq)
        ],
        "y",
    )
    assert alternate.signature_fingerprint == first.signature_fingerprint
    same = compare_mechanism_signatures(first, alternate)
    assert same.identical and same.first_divergence_index is None
    assert (
        same.comparison_fingerprint == compare_mechanism_signatures(first, first).comparison_fingerprint
    )
    assert not same.divergent_stages and not same.same_endpoint_different_path
    assert compare_mechanism_signatures(signature([]), signature([])).identical


def test_changed_order_participants_activity_onset_extra_missing_and_equal_endpoint():
    t = signature([S, P, R, F, H], "t")
    c = signature([S, record(2, "conflict.resolved", "x"), R, T, H], "c")
    cmp = compare_mechanism_signatures(t, c)
    assert (cmp.first_divergence_tick, cmp.first_divergence_index) == (2, 1)
    assert cmp.same_endpoint_different_path and cmp.transition_order_changed
    assert cmp.divergent_stages[0].treatment_index == 0
    assert cmp.stage_deltas["scarcity"].event_count_delta == 1
    assert cmp.stage_deltas["trade"].presence == "control"
    assert cmp.stage_deltas["conflict"].first_tick_delta == 3
    assert cmp.stage_deltas["conflict"].removed_participants == ("x",)
    assert cmp.stage_deltas["conflict"].added_participants == ("a",)
    assert cmp.transition_deltas["scarcity_to_conflict"].presence == "control"
    assert cmp.transition_deltas["rumor_to_conflict"].presence == "treatment"
    assert cmp.transition_deltas["trade_to_scarcity"].presence == "neither"
    assert compare_mechanism_signatures(t, t).transition_deltas["rumor_to_conflict"].presence == "both"
    metrics = mechanism_numeric_metrics(cmp)
    assert metrics["mechanism.stage.conflict.first_tick_delta"] == 3
    assert metrics["mechanism.transition.scarcity_to_conflict.present_delta"] == -1
    assert compare_mechanism_signatures(signature([S, P]), signature([S])).first_divergence_index == 1


def test_same_domain_and_count_different_decision_and_target():
    assert not compare_mechanism_signatures(
        signature([C]), signature([record(4, "decision.evidence", decision="resource_conflict")])
    ).identical
    assert not compare_mechanism_signatures(
        signature([C]),
        signature(
            [record(4, "decision.evidence", decision="resource_conflict_propensity", target_id="z")]
        ),
    ).identical
    assert not signature([record(4, "decision.evidence", decision="hoard_food")]).stages


def test_hidden_intermediate_domain_breaks_a_run_even_without_a_visible_transition():
    last = record(3, "scarcity.perceived")
    left = signature([S, record(2, "rumor.spread"), last], domains=["scarcity"])
    right = signature([S, last], domains=["scarcity"])
    diff = compare_mechanism_signatures(left, right)
    assert not diff.identical and diff.first_divergence_index == 1
    assert diff.first_divergence_tick == 3
    assert not left.transitions and not right.transitions
