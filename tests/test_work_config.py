"""Finite jobs belong to places. No winner or cast is required at creation."""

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

SITE = {"name": "晒盐", "shifts": 1, "pay": 2}


def test_no_sites_preserves_preexisting_world_identity_and_history(tmp_path):
    path = Path(__file__).parents[1] / "examples/old_ferry.json"
    cfg = WorldConfig.model_validate_json(path.read_text(encoding="utf-8"))
    empty = WorldConfig(**cfg.identity_payload(), work_sites=[])
    assert "work_sites" not in empty.identity_payload()
    assert make_world_id(empty) == "world-6b4fa10f"
    assert bootstrap_identity(empty) == (
        "2be24a34bcc85f7e7c29449b6547d8895580c7980b171455550b050222a82741"
    )
    assert compile_bootstrap_events(cfg) == compile_bootstrap_events(empty)
    town = WorldCatalog(tmp_path).create(empty)
    with WorldRunner(town.database_path) as runner:
        status = runner.run(15).status
        assert status.event_count == 2860
        assert status.world_hash == (
            "ed39cc1bdcc79119ae0efb823e2194f9d537d53f95ff8dd5285a5b866e337dbd"
        )


def test_work_sites_are_local_and_canonical_without_reseeding_people(tmp_path):
    base = WorldConfig(name="潮汐", world_type="island_survival", character_lives=True)
    data = base.identity_payload()
    camp = {"name": "修屋", "location": "营地", "shifts": 1000, "pay": 20}
    implicit = WorldConfig(**data, work_sites=[SITE, camp])
    explicit = WorldConfig(**data, work_sites=[camp, {**SITE, "location": " 海滩 "}])
    assert make_world_id(implicit) == make_world_id(explicit)
    assert bootstrap_identity(implicit) == bootstrap_identity(explicit)
    assert bootstrap_identity(base) != bootstrap_identity(implicit)
    events = compile_bootstrap_events(implicit)
    assert events == compile_bootstrap_events(explicit)
    assert [e for e in events if e.payload.get("kind") == "character"] == [
        e
        for e in compile_bootstrap_events(base)
        if e.payload.get("kind") == "character"
    ]
    town = WorldCatalog(tmp_path).create(implicit)
    with WorldRunner(town.database_path) as runner:
        world = replay_world(runner.store.read("main"))
        assert world.flags["work_sites"] is True
        assert world.entities["海滩"].components["work_site"] == SITE
        assert world.entities["营地"].components["work_site"] == {
            "name": "修屋",
            "shifts": 1000,
            "pay": 20,
        }
        assert "work_site" not in world.entities["森林"].components


def test_work_sites_require_character_lives_and_unique_known_locations():
    with pytest.raises(ValidationError, match="work_sites requires character_lives"):
        WorldConfig(name="镇", work_sites=[SITE])
    with pytest.raises(ValidationError, match="unknown work site location"):
        WorldConfig(
            name="镇",
            character_lives=True,
            location_count=1,
            work_sites=[{**SITE, "location": "集市"}],
        )
    with pytest.raises(ValidationError, match="one work site per location"):
        WorldConfig(
            name="镇",
            character_lives=True,
            work_sites=[SITE, {**SITE, "location": "农田", "name": "收麦"}],
        )


@pytest.mark.parametrize(
    "override",
    [
        {"pay": 1},
        {"pay": 3},
        {"pay": 22},
        {"pay": "4"},
        {"pay": 4.0},
        {"shifts": 0},
        {"shifts": 1001},
        {"shifts": True},
        {"shifts": "1"},
        {"name": "  "},
        {"location": " "},
        {"winner": "人物-001"},
    ],
)
def test_invalid_work_site_terms_rejected(override):
    with pytest.raises(ValidationError, match="work_sites"):
        WorldConfig(name="镇", character_lives=True, work_sites=[{**SITE, **override}])
