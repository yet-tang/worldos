import pytest

from worldos_core.behavioral_mechanism import (
    build_mechanism_signature,
    compare_mechanism_signatures,
)
from worldos_core.events import Event
from worldos_core.experiment_campaign import (
    build_campaign_plan,
    summarize_campaign,
    trial_result_from_causal_report,
)


def comparison():
    event = Event(
        tick=8,
        sequence=1,
        phase="social",
        event_type="social.helped",
        actor_id="a",
        event_id="e1",
        timeline_id="t",
    )
    left = build_mechanism_signature([event], timeline_id="t")
    right = build_mechanism_signature([], timeline_id="c")
    return compare_mechanism_signatures(left, right).model_dump(mode="json")


def trial(trial_plan, verified=True, treatment="retain", **extra):
    return trial_result_from_causal_report(
        trial_id=trial_plan.trial_id,
        seed=trial_plan.seed,
        causal_report={
            "protocol": {
                "treatment": {"timeline_id": "t", "intervention": {"mode": treatment}},
                "control": {"timeline_id": "c", "intervention": {"mode": "suppress"}},
            },
            "attribution": {"eligible": verified},
            "pre_treatment_equivalence": {
                "attestation_verified": verified,
                "attestation_digest": "att",
            },
            "selected_outcomes": {"food": 4},
        },
        **extra,
    )


def test_replicate_only_verified_compatible_and_intact_mechanisms():
    plan = build_campaign_plan(
        campaign_name="replication",
        base_seed="town",
        trial_count=5,
        protocol_template={"treatment": {"mode": "retain"}},
    )
    rows = [
        trial(
            t,
            verified=i != 1,
            treatment="other" if i == 2 else "retain",
            behavioral_outcomes={"phenotype.social.event_count_delta": 1},
            mechanism_comparison=comparison(),
        )
        for i, t in enumerate(plan.trials)
    ]
    key = "mechanism.stage.social.event_count_delta"
    rows[3].behavioral_outcomes[key] = 99
    result = summarize_campaign(plan, rows)
    assert result.eligible_trial_count == 2 and result.rejected_trial_count == 3
    assert result.behavioral_metrics[key].values == (1.0, 1.0)
    assert result.behavioral_metrics["phenotype.social.event_count_delta"].values == (1.0, 1.0)
    assert result == summarize_campaign(plan, list(reversed(rows)))


def test_reject_inconsistent_mechanism_and_nonfinite_metrics():
    plan = build_campaign_plan(campaign_name="x", base_seed="y", trial_count=2)
    item = plan.trials[0]
    cmp = comparison()
    cmp["stage_deltas"]["social"]["event_count_delta"] = 99
    with pytest.raises(ValueError):
        trial(item, mechanism_comparison=cmp)
    with pytest.raises(ValueError):
        trial(item, behavioral_outcomes={"mechanism.any": float("nan")})
    cmp = comparison()
    cmp["control"]["timeline_id"] = "other"
    with pytest.raises(ValueError, match="timeline"):
        trial(item, mechanism_comparison=cmp)


def test_real_memory_forks_repeat_across_catalog_ids_and_seeds(tmp_path):
    from worldos_core.agent_services import WorldReadService
    from worldos_core.experiment_protocol import (
        ExperimentArm,
        ExperimentProtocol,
        attest_pre_treatment,
        causal_report,
        verify_pre_treatment_attestation,
    )
    from worldos_core.experimental_state import capture_experimental_checkpoint
    from worldos_core.memory_interventions import (
        MemoryIntervention,
        build_memory_intervention_event,
    )
    from worldos_core.runner import WorldRunner
    from worldos_core.timeline_lineage import timeline_lineage
    from worldos_core.world import replay_world
    from worldos_core.world_creator import WorldCatalog, WorldConfig

    catalog = WorldCatalog(tmp_path)
    reader = WorldReadService(tmp_path / "world.db")
    names = ("retain", "suppress")
    modes = [
        MemoryIntervention(mode=n, selector={"experience_types": ["scarcity.perceived"]}) for n in names
    ]
    arms = [ExperimentArm(n, n, mode.model_dump(mode="json")) for n, mode in zip(names, modes)]
    plan = build_campaign_plan(
        campaign_name="local",
        base_seed="L",
        trial_count=2,
        protocol_template={
            "treatment": arms[0].declared_intervention,
            "control": arms[1].declared_intervention,
            "outcome_names": ["average_hunger"],
        },
    )

    def run(t):
        town = catalog.create(WorldConfig(name="local", seed=t.seed, location_count=1, population=3))
        with WorldRunner(town.database_path, world_seed=t.seed) as runner:
            runner.run(3)
            root = runner.store.read("main")
            cp = capture_experimental_checkpoint(
                replay_world(root), timeline_id="main", source_sequence=len(root)
            )
            protocol = ExperimentProtocol(cp.physical_state_digest, *arms)
            for n in names:
                runner.branch(n)
                assert runner.store.read(n) == root
                assert timeline_lineage(runner.store, n)["lineage"][-1][
                    "parent_through_sequence"
                ] == len(root)
            att = attest_pre_treatment(
                protocol,
                *[replay_world(runner.store.read(n)) for n in names],
                treatment_event_count=len(root),
                control_event_count=len(root),
            )
            assert att.valid_for_causal_run
            for n, mode in zip(names, modes):
                runner.store.append_batch(
                    n, [build_memory_intervention_event(mode, tick=3)], expected_sequence=len(root)
                )

        histories = []
        for n in names:
            with WorldRunner(town.database_path, timeline_id=n, world_seed=t.seed) as branch:
                assert branch.run(2).status.last_completed_tick == 5
                histories.append(tuple(branch.store.read(n)))
                assert branch.store.read("main") == root
        pre = verify_pre_treatment_attestation(
            protocol, att, treatment_history=histories[0], control_history=histories[1]
        )
        assert pre["attestation_verified"]
        probes = [reader.probe_world(town.world_id, timeline=n) for n in names]
        report = causal_report(
            protocol,
            pre_treatment=pre,
            treatment_probe=probes[0],
            control_probe=probes[1],
            outcome_names=["average_hunger"],
        )
        signatures = [
            build_mechanism_signature(h, timeline_id=n, from_tick=4, to_tick=5)
            for h, n in zip(histories, names)
        ]
        cmp = compare_mechanism_signatures(*signatures)
        assert all(s.stages for s in signatures)
        row = trial_result_from_causal_report(
            trial_id=t.trial_id,
            seed=t.seed,
            causal_report=report,
            mechanism_comparison=cmp.model_dump(mode="json"),
        )
        return town.world_id, cmp.comparison_fingerprint, row

    a, b = [run(t) for t in plan.trials]
    repeat = run(plan.trials[0])
    assert a[0] != repeat[0] and a[1:] == repeat[1:]
    report = summarize_campaign(plan, [a[2], b[2]])
    assert report.eligible_trial_count == 2
    assert report.behavioral_metrics["mechanism.diverged"].sample_count == 2
    assert report == summarize_campaign(plan, [b[2], a[2]])


def test_must_supply_intact_raw_anchors_for_mechanism_metrics():
    item = build_campaign_plan(campaign_name="x", base_seed="y", trial_count=2).trials[0]
    for field, value in (("event_id", "changed"), ("event_type", "rumor.spread"), ("sequence", 37)):
        cmp = comparison()
        cmp["treatment"]["stages"][0]["evidence"][0][field] = value
        with pytest.raises(ValueError):
            trial(item, mechanism_comparison=cmp)
    with pytest.raises(ValueError):
        trial(item, behavioral_outcomes={"mechanism.diverged": 1})


def test_attested_seed_must_match_scheduled_seed_and_nonfinite_features_fail():
    plan = build_campaign_plan(campaign_name="x", base_seed="y", trial_count=2)
    item = plan.trials[0]
    report = {
        "attribution": {"eligible": True},
        "pre_treatment_equivalence": {
            "attestation_verified": True,
            "attestation_digest": "abc",
            "treatment_seed": "other",
            "control_seed": "other",
        },
    }
    row = trial_result_from_causal_report(
        trial_id=item.trial_id, seed=item.seed, causal_report=report, mechanism_comparison=comparison()
    )
    assert not row.attestation_verified
    assert summarize_campaign(plan, [row]).eligible_trial_count == 0
    cmp = comparison()
    cmp["stage_deltas"]["social"]["event_count_delta"] = float("inf")
    with pytest.raises(ValueError):
        trial(item, mechanism_comparison=cmp)
