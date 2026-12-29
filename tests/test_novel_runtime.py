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
        (0, "generosity", 80, "social.confronted"),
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
