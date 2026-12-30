from pathlib import Path

import pytest
from pydantic import ValidationError

from worldos_core.runner import WorldRunner
from worldos_core.world import replay_world
from worldos_core.world_creator import (
    WorldCatalog,
    WorldConfig,
    bootstrap_identity,
    compile_bootstrap_events,
    make_world_id,
)


@pytest.mark.parametrize("value", [1, 0, "true", "false", None])
def test_inner_conflicts_requires_a_boolean(value):
    with pytest.raises(ValidationError, match="inner_conflicts"):
        WorldConfig(name="小镇", character_lives=True, inner_conflicts=value)


def test_inner_conflicts_requires_character_lives_even_with_social_dilemmas():
    with pytest.raises(
        ValidationError, match="inner_conflicts requires character_lives"
    ):
        WorldConfig(name="小镇", social_dilemmas=True, inner_conflicts=True)


def test_existing_lives_world_preserves_identity_and_execution_without_opt_in(tmp_path):
    path = Path(__file__).resolve().parents[1] / "examples" / "riverbank.json"
    previous = WorldConfig.model_validate_json(path.read_text(encoding="utf-8"))
    disabled = WorldConfig.model_validate(
        {**previous.identity_payload(), "inner_conflicts": False}
    )
    assert previous.inner_conflicts is False
    assert "inner_conflicts" not in disabled.identity_payload()
    assert make_world_id(disabled) == "world-85f9a5d0"
    assert bootstrap_identity(disabled) == (
        "ad3fb45c2a42908b7aa363e3a80ac612a07824365e6a554b9ffbf8c94eab5719"
    )
    events = compile_bootstrap_events(disabled)
    assert events == compile_bootstrap_events(previous)
    assert "inner_conflicts" not in events[0].payload["flags"]
    town = WorldCatalog(tmp_path).create(disabled)
    with WorldRunner(town.database_path) as runner:
        result = runner.run(16).status
        assert (
            result.world_hash
            == "6783c260c3053fe6413ecdc7784f71e2195597e8d9a8dd6f640d08814122302f"
        )
        assert result.event_count == 2284
        assert not any(
            e.event_type.startswith("choice.") for e in runner.store.read("main")
        )


def test_generated_world_records_opt_in_without_changing_seeded_residents(tmp_path):
    base = WorldConfig(name="小镇", population=5, character_lives=True)
    enabled = WorldConfig.model_validate(
        {**base.identity_payload(), "inner_conflicts": True}
    )
    assert bootstrap_identity(enabled) != bootstrap_identity(base)
    assert compile_bootstrap_events(enabled)[1:] == compile_bootstrap_events(base)[1:]
    town = WorldCatalog(tmp_path).create(enabled)
    with WorldRunner(town.database_path) as runner:
        world = replay_world(runner.store.read("main"))
        assert world.flags["inner_conflicts"] is True
        assert world.flags["character_lives"] is True
        assert "social_dilemmas" not in world.flags
        assert world.flags["bootstrap_identity"] == bootstrap_identity(enabled)
        residents = [
            entity for entity in world.entities.values() if entity.kind == "character"
        ]
        assert len(residents) == base.population
        assert all(
            "personality" in actor.components and "drives" in actor.components
            for actor in residents
        )
