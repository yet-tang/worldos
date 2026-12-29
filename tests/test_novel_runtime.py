import json
from pathlib import Path

import pytest

from worldos_core.inspector import WorldInspector
from worldos_core.narrator import NarratorReadAPI
from worldos_core.runner import WorldRunner
from worldos_core.world_creator import WorldCatalog, WorldConfig

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "one_bowl.json"


@pytest.mark.parametrize(
    "member,trait,value,outcome",
    [
        (0, "generosity", 80, "social.promise_disputed"),
        (0, "generosity", 20, "social.promise_kept"),
        (1, "assertiveness", 5, "social.promise_forgiven"),
        (3, "generosity", 85, "social.promise_mediated"),
    ],
)
def test_personality_changes_outcomes_across_restart_and_branch(
    tmp_path, member, trait, value, outcome
):
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    data["cast"][member]["personality"][trait] = value
    town = WorldCatalog(tmp_path).create(WorldConfig.model_validate(data))
    with WorldRunner(town.database_path) as runner:
        runner.run(2)
        runner.branch("alternate")
        base = runner.store.read("main")
        assert any(e.event_type == "social.food_promised" for e in base)
    with WorldRunner(town.database_path, timeline_id="alternate") as runner:
        before = runner.run(3).status
        actual = [
            e
            for e in runner.store.read("alternate")
            if e.metadata.get("module") == "dilemmas" and e.event_type.startswith("social.")
        ]
        assert actual[-1].event_type == outcome
        assert actual[0].event_id in actual[1].caused_by
        assert actual[1].payload["recipient_ids"] == [
            "人物-002" if outcome == "social.promise_kept" else "人物-003"
        ]
        if outcome == "social.promise_mediated":
            assert actual[-1].actor_id == "人物-004"
        view = NarratorReadAPI(WorldInspector(runner.store)).context(
            "alternate", perspective_actor_id="人物-004"
        )
        assert {e.event_id for e in actual}.issubset(e.event_id for e in view.events)
        after = runner.status()
        assert before.world_hash == after.world_hash and before.event_count == after.event_count
        assert runner.store.read("main") == base


def test_spontaneous_confrontation_is_not_charged_again(tmp_path):
    config = WorldConfig.model_validate_json(EXAMPLE.read_text(encoding="utf-8"))
    town = WorldCatalog(tmp_path).create(config)
    with WorldRunner(town.database_path) as runner:
        runner.run(5)
        history = runner.store.read("main")
        arguments = [e for e in history if e.event_type == "social.confronted" and e.actor_id == "人物-002"]
        assert len(arguments) == 1
        response = next(e for e in history if e.event_type == "social.promise_disputed")
        assert arguments[0].event_id in response.caused_by
        assert WorldInspector(runner.store).entity("人物-002").components["relationships"]["人物-001"] == -15


def test_story_preview_follows_viewpoint_and_does_not_persist_overrides(tmp_path):
    import os
    import subprocess
    import sys

    def preview(*args):
        return subprocess.run(
            [sys.executable, str(EXAMPLE.with_suffix(".py")), *args],
            cwd=tmp_path, check=True, capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONPATH": str(EXAMPLE.parents[1] / "src")},
        ).stdout

    text = preview("--actor", "陈渡", "--trait", "何婶", "generosity", "85")
    assert "陈渡所见" in text and "何婶拿出了自己的粮" in text
    assert text.count("当面质问") == 1
    assert "沈砚所见" in preview()
    config = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    config["cast"][3]["location"] = "农田"
    path = tmp_path / "remote.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    assert "尚未目睹" in preview("--config", str(path), "--actor", "何婶", "--ticks", "1")
    assert list(tmp_path.iterdir()) == [path]


def test_memory_stops_an_old_quarrel_until_there_is_a_fresh_grievance(tmp_path):
    from worldos_core.memory import replay_memory
    from worldos_core.motivation import MotivationEngine
    from worldos_core.planning import PlannerProjection
    from worldos_core.world import replay_world

    config = WorldConfig.model_validate_json(EXAMPLE.read_text(encoding="utf-8"))
    town = WorldCatalog(tmp_path).create(config)
    with WorldRunner(town.database_path) as runner:
        runner.run(18)
        history = runner.store.read("main")
        assert [e.tick for e in history if e.event_type == "social.confronted"] == [5]
        # A new grievance remembered by the same person can reopen the dispute.
        world = replay_world(history)
        memory = replay_memory(history)
        person, other = "人物-002", "人物-001"
        engine = MotivationEngine()
        tick = next(i for i in range(20, 24) if engine._due("ferry-01:人物-002", i))

        def will_confront():
            return any(
                e.event_type == "motivation.considered" and e.actor_id == person
                and e.payload["goal_type"] == "confront_rival"
                for e in engine.derive(world, PlannerProjection(), memory=memory, tick=tick)
            )

        assert not will_confront()
        old = next(
            record for record in memory.memories(person, "episodic")
            if record.content.get("fact_type") == "social.promise_broken"
        )
        assert old.content["data"]["actor_id"] == other
        memory.records_by_owner[person]["fresh"] = old.model_copy(
            update={"memory_id": "fresh", "tick": tick - 1}
        )
        assert will_confront()
