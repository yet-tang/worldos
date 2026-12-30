"""Decisions, their real consequences and private recollection across timelines."""

import json
from pathlib import Path

from worldos_core.events import NewEvent
from worldos_core.inspector import WorldInspector
from worldos_core.narrator import NarratorReadAPI
from worldos_core.runner import WorldRunner
from worldos_core.world import replay_world
from worldos_core.world_creator import WorldCatalog, WorldConfig

OWNER, LENDER, NEIGHBOR = "人物-001", "人物-002", "人物-003"


def _town(tmp_path, *, enabled=True, role="protagonist"):
    config = _data()
    config["inner_conflicts"] = enabled
    config["cast"][0]["role"] = role
    return (
        WorldCatalog(tmp_path).create(WorldConfig.model_validate(config)).database_path
    )


def _by(events, kind, tick=None, owner=OWNER):
    return [
        e
        for e in events
        if e.event_type == kind
        and e.actor_id == owner
        and (tick is None or e.tick == tick)
    ]


def _one(events, kind, tick=None):
    (result,) = _by(events, kind, tick)
    return result


def _run(path, ticks=15):
    with WorldRunner(path) as runner:
        runner.run(ticks)
        return runner.store.read("main")


def test_skipping_a_specific_repayment_matters_when_the_same_conflict_returns(tmp_path):
    history = _run(_town(tmp_path))
    first, second = _by(history, "obligation.created")
    choice = _one(history, "choice.weighed", 7)
    assert choice.payload["chosen"]["motivation"] == "security"
    assert (
        choice.payload["alternative"]["obligation_id"] == first.payload["obligation_id"]
    )
    assert (
        choice.correlation_id
        == _one(history, "social.request_resolved", 7).correlation_id
    )
    assert not _by(history, "choice.reflected", 7)
    regret = _one(history, "choice.reflected", 9)
    assert regret.payload["reason"] == "missed_deadline"
    assert regret.payload["feeling"] == "regret"
    assert set(regret.caused_by) == {
        choice.event_id,
        _one(history, "obligation.defaulted", 9).event_id,
    }
    assert "lesson" not in _one(history, "choice.weighed", 10).payload
    later = _one(history, "choice.weighed", 13).payload
    assert later["lesson"]["changed"] is True
    assert later["lesson"]["choice_id"] == choice.payload["choice_id"]
    assert later["chosen"]["priority"] < later["alternative"]["priority"]
    assert (
        _one(history, "social.repaid", 13).payload["obligation_id"]
        == second.payload["obligation_id"]
    )
    assert _one(history, "choice.reflected", 13).payload["feeling"] == "resolve"
    assert len(_by(history, "obligation.defaulted")) == 1
    assert replay_world(history).entities[OWNER].components["inventory"]["food"] == 0

    previous = _run(_town(tmp_path, enabled=False))
    assert not any(e.event_type.startswith("choice.") for e in previous)
    # The added private observations must never reroll the lender's earlier decisions.
    assert [
        (e.tick, e.correlation_id, e.payload, e.metadata)
        for e in _by(history, "social.request_resolved")
    ] == [
        (e.tick, e.correlation_id, e.payload, e.metadata)
        for e in _by(previous, "social.request_resolved")[:2]
    ]
    assert (
        _one(previous, "social.request_resolved", 13).payload["outcome"] == "rejected"
    )
    assert len(_by(previous, "obligation.defaulted")) == 2


def test_reflection_needs_a_real_personal_memory_not_omniscient_history(tmp_path):
    path = _town(tmp_path)
    with WorldRunner(path) as runner:
        runner.run(8)
        runner.branch("sibling")
        runner.run(1)
        runner.branch("forgotten")
        api = NarratorReadAPI(WorldInspector(runner.store))
        me = api.context(perspective_actor_id=OWNER)
        assert (
            _one(me.events, "choice.reflected", 9).payload["reason"]
            == "missed_deadline"
        )
        assert not _by(
            api.context("sibling", perspective_actor_id=OWNER).events,
            "choice.reflected",
        )
        for observer in (LENDER, NEIGHBOR):
            view = api.context(perspective_actor_id=observer)
            assert not _by(view.events, "choice.weighed") and not _by(
                view.events, "choice.reflected"
            )
            assert "missed_deadline" not in view.model_dump_json()
        (record,) = [
            m
            for m in me.memories
            if m.kind == "episodic" and m.content.get("fact_type") == "choice.reflected"
        ]
        runner.store.append_batch(
            "forgotten",
            [
                NewEvent(
                    tick=9,
                    phase="memory",
                    event_type="memory.forgotten",
                    actor_id=OWNER,
                    subject_ids=(OWNER,),
                    payload={"owner_id": OWNER, "memory_id": record.memory_id},
                )
            ],
            expected_sequence=me.through_sequence,
        )
    for timeline, ticks in (("main", 4), ("sibling", 5), ("forgotten", 4)):
        with WorldRunner(path, timeline_id=timeline) as runner:
            runner.run(ticks)
            history = runner.store.read(timeline)
            if timeline == "forgotten":
                assert (
                    _one(history, "social.request_resolved", 13).payload["outcome"]
                    == "rejected"
                )
                assert "lesson" not in _one(history, "choice.weighed", 13).payload
            else:
                assert _one(history, "social.repaid", 13)
                assert _one(history, "choice.weighed", 13).payload["lesson"]["changed"]


def test_same_actions_and_cost_can_leave_opposite_impressions(tmp_path):
    data = _data()
    data["cast"][0]["personality"]["assertiveness"] = 65
    path = WorldCatalog(tmp_path).create(WorldConfig.model_validate(data)).database_path
    cautious = _run(path)
    original = _run(_town(tmp_path))
    for kind in (
        "social.request_resolved",
        "social.confronted",
        "eat.resolved",
        "obligation.defaulted",
    ):
        assert [(e.tick, e.payload) for e in _by(original, kind) if e.tick <= 9] == [
            (e.tick, e.payload) for e in _by(cautious, kind) if e.tick <= 9
        ]
    assert _one(cautious, "choice.reflected", 9).payload["feeling"] == "resolve"
    assert _one(original, "choice.reflected", 9).payload["feeling"] == "regret"
    # Both prioritize the same two viable actions equally before recalling their experience.
    assert [e.payload for e in _by(original, "motivation.considered", 13)] == [
        e.payload for e in _by(cautious, "motivation.considered", 13)
    ]
    assert (
        _one(cautious, "choice.weighed", 13).payload["lesson"]["motivation"]
        == "security"
    )
    assert (
        _one(cautious, "social.request_resolved", 13).payload["outcome"] == "rejected"
    )
    assert _one(original, "social.repaid", 13)


def _data():
    return json.loads(
        (Path(__file__).parents[1] / "examples/old_ferry.json").read_text()
    )


def _simulate(tmp_path, data, ticks):
    return _run(
        WorldCatalog(tmp_path).create(WorldConfig.model_validate(data)).database_path,
        ticks,
    )


def test_aid_recognition_follows_this_favor_and_not_a_later_loan_between_the_same_people(
    tmp_path,
):
    data = _data()
    a, b, _ = data["cast"]
    a.update(
        hunger=1, food=8, life_goal="standing", relationships={"石满": 10, "闻秋": 12}
    )
    a["personality"].update(generosity=65, assertiveness=20)
    b.update(hunger=50, food=0)
    b["personality"]["generosity"] = 0
    b["relationships"]["程雁"] = 0
    events = _simulate(tmp_path, data, 12)
    assert len(_by(events, "social.helped")) == 2
    assert len(_by(events, "obligation.fulfilled", owner=LENDER)) == 3
    first = _one(events, "choice.weighed", 1)
    result = _one(events, "choice.reflected")
    assert result.tick == 3 and result.payload["reason"] == "aid_repaid"
    assert result.payload["choice_id"] == first.correlation_id
    assert (
        _by(events, "obligation.fulfilled", 3, LENDER)[0].event_id in result.caused_by
    )
    # Hunger makes the recipient eat the favor instead. The helper has to wait.
    b["hunger"] = 68
    unpaid = _simulate(tmp_path, data, 13)
    reaction = _one(unpaid, "choice.reflected")
    assert reaction.tick == 13 and reaction.payload["reason"] == "aid_unreturned"
    assert reaction.payload["feeling"] == "regret"
    a["personality"]["generosity"] = 100
    a["drives"].update(wealth=10, security=15)
    generous = _simulate(tmp_path, data, 13)
    assert _one(generous, "choice.reflected", 13).payload["feeling"] == "resolve"


def test_actual_conversation_and_disclosure_do_not_copy_the_secret_into_a_lesson(
    tmp_path,
):
    data = _data()
    data.update(location_count=2)
    a, b, _ = data["cast"]
    for item in data["cast"]:
        item["location"] = "农田"
    secret = "我给人做过替身。"
    a.update(
        hunger=1,
        food=4,
        life_goal="standing",
        relationships={"石满": 70, "闻秋": 0},
        secrets=[{"text": secret, "sensitivity": 5}],
    )
    a["personality"].update(assertiveness=10, sociability=50)
    a["drives"].update(belonging=1)
    b.update(relationships={"程雁": 12, "闻秋": 0})
    b["personality"].update(sociability=80, risk_tolerance=60)
    b["drives"].update(belonging=60, curiosity=90)
    events = _simulate(tmp_path, data, 3)
    disclosure = _one(events, "confidence.shared", 3)
    (reflection,) = _by(events, "choice.reflected", owner=LENDER)
    assert reflection.payload["reason"] == "entrusted"
    assert reflection.subject_ids == (LENDER,)
    assert disclosure.event_id in reflection.caused_by
    assert secret not in reflection.model_dump_json()
    a["secrets"] = []
    quiet = _simulate(tmp_path, data, 3)
    assert _by(quiet, "choice.weighed", owner=LENDER)
    assert not _by(quiet, "choice.reflected", owner=LENDER)


def test_unwritten_background_resident_recognizes_an_actual_first_visit(tmp_path):
    data = json.loads(
        (Path(__file__).parents[1] / "examples/lean_year.json").read_text()
    )
    data.update(character_lives=True, inner_conflicts=True)
    events = _simulate(tmp_path, data, 3)
    (reflection,) = [
        e
        for e in events
        if e.event_type == "choice.reflected" and e.payload["reason"] == "first_visit"
    ]
    actor = reflection.actor_id
    (move,) = _by(events, "entity.moved", reflection.tick, actor)
    assert reflection.payload["chosen"]["location_id"] == move.payload["to_location_id"]
    assert move.event_id in reflection.caused_by
    assert (
        replay_world(events).entities[actor].components["identity"]["role"]
        == "background"
    )


def test_replay_and_roles_leave_the_same_choices(tmp_path):
    baseline = _run(_town(tmp_path))
    assert baseline == _run(_town(tmp_path))
    other = _run(_town(tmp_path, role="background"))
    assert [e for e in baseline if e.tick] == [e for e in other if e.tick]


def test_failed_actions_and_vanished_alternatives_are_not_recorded_as_costs(tmp_path):
    from worldos_core.inner_conflict import completed_choices

    events = _run(_town(tmp_path), 7)
    selection = _one(events, "motivation.selected", 7)
    actual = _one(events, "social.request_resolved", 7)
    assert completed_choices([selection, actual])
    assert not completed_choices([selection])
    assert not completed_choices(
        [selection, actual.model_copy(update={"correlation_id": "another-goal"})]
    )
    moved = actual.model_copy(
        update={
            "event_type": "entity.moved",
            "actor_id": LENDER,
            "correlation_id": "departure",
        }
    )
    assert not completed_choices([selection, moved, actual])


def test_recollection_is_bounded_by_context_recency_and_real_options(tmp_path):
    from worldos_core.inner_conflict import weigh
    from worldos_core.memory import replay_memory
    from worldos_core.motivation import MotivationCandidate

    history = _run(_town(tmp_path), 9)
    memory = replay_memory(history)
    repay = MotivationCandidate(
        OWNER, "reciprocity", "repay_obligation", 68, {"target_id": LENDER}, ""
    )
    ask = MotivationCandidate(
        OWNER, "security", "request_resource", 69, {"target_id": LENDER}, ""
    )
    present = {LENDER: object()}
    assert weigh([ask, repay], present, memory, 13)[0] == repay
    assert weigh([ask, repay], present, memory, 9)[0] == ask
    assert weigh([ask, repay], present, memory, 27)[0] == ask
    assert weigh([ask, repay], {}, memory, 13) == (ask, {})
    assert weigh([ask], present, memory, 13) == (ask, {})
    # Equal, simultaneous but contradictory impressions cancel in either memory ordering.
    (record,) = [
        m
        for m in memory.memories(OWNER, "episodic")
        if m.content.get("fact_type") == "choice.reflected"
    ]
    counter = record.model_copy(deep=True)
    counter.content["data"]["payload"]["lesson"]["motivation"] = "security"
    for pair in ((record, counter), (counter, record)):
        memory.records_by_owner[OWNER] = dict(zip(("a", "b"), pair, strict=True))
        option, decision = weigh([ask, repay], present, memory, 13)
        assert option == ask and "lesson" not in decision


def test_generated_resident_revisits_a_place_instead_of_staying_to_talk(tmp_path):
    data = json.loads(
        (Path(__file__).parents[1] / "examples/waterside.json").read_text()
    )
    assert "cast" not in data
    enabled = _simulate(tmp_path, data, 13)
    data["inner_conflicts"] = False
    disabled = _simulate(tmp_path, data, 13)
    (switch,) = [
        e
        for e in enabled
        if e.event_type == "choice.weighed"
        and e.payload.get("lesson", {}).get("changed")
    ]
    owner = switch.actor_id
    (impression,) = _by(enabled, "choice.reflected", 1, owner)
    assert switch.payload["lesson"]["choice_id"] == impression.payload["choice_id"]
    assert impression.payload["reason"] == "first_visit"
    assert (
        _by(enabled, "entity.moved", switch.tick, owner)[0].payload["to_location_id"]
        == switch.payload["chosen"]["location_id"]
    )
    assert (
        _by(disabled, "social.interacted", switch.tick, owner)[0].payload["target_id"]
        == switch.payload["alternative"]["target_id"]
    )
