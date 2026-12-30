"""Voluntary partnerships are a world rule and never pre-assign any partners."""

import json
import re
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from worldos_core.runner import WorldRunner
from worldos_core.web_console import CREATOR_HTML
from worldos_core.world import replay_world
from worldos_core.world_creator import (
    WorldCatalog,
    WorldConfig,
    bootstrap_identity,
    compile_bootstrap_events,
    make_world_id,
)
from worldos_core.world_creator_cli import main


@pytest.mark.parametrize("value", [0, 1, "true", "false", None, ["甲", "乙"]])
def test_partnerships_accepts_only_a_boolean(value):
    with pytest.raises(ValidationError, match="partnerships"):
        WorldConfig(name="塘", character_lives=True, partnerships=value)


def test_partnerships_requires_character_lives():
    with pytest.raises(ValidationError, match="partnerships requires character_lives"):
        WorldConfig(name="塘", social_dilemmas=True, partnerships=True)


def test_working_town_is_unchanged_without_partnerships(tmp_path):
    path = Path(__file__).resolve().parents[1] / "examples" / "two_moons.json"
    original = WorldConfig.model_validate_json(path.read_bytes())
    disabled = WorldConfig(**original.identity_payload(), partnerships=False)
    assert original.partnerships is False
    assert "partnerships" not in disabled.identity_payload()
    assert make_world_id(disabled) == "world-982f8c70"
    assert bootstrap_identity(disabled) == (
        "9a4a3d5edfd83971027ccedd9ac4ba33188f7c7dfff183ec53ea43059b3d8ab6"
    )
    events = compile_bootstrap_events(disabled)
    assert events == compile_bootstrap_events(original)
    assert "partnerships" not in events[0].payload["flags"]
    with WorldRunner(WorldCatalog(tmp_path).create(disabled).database_path) as runner:
        status = runner.run(7).status
        assert status.event_count == 3956
        assert status.world_hash == (
            "3528b6fb7832401153ec86080621f2560353cae3ea3cca530db5fbb2f36bc11d"
        )
        assert not any(
            e.event_type.startswith("partnership.") for e in runner.store.read("main")
        )


def test_cli_allows_partnerships_without_cast_or_jobsites(
    tmp_path, monkeypatch, capsys
):
    baseline = WorldConfig(name="塘", population=4, character_lives=True)
    enabled = WorldConfig(**baseline.identity_payload(), partnerships=True)
    assert bootstrap_identity(enabled) != bootstrap_identity(baseline)
    assert (
        compile_bootstrap_events(enabled)[1:] == compile_bootstrap_events(baseline)[1:]
    )
    config = tmp_path / "town.json"
    config.write_text(json.dumps(enabled.identity_payload()), encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["worldos-create", "--config", str(config), "--data-dir", str(tmp_path)],
    )
    main()
    descriptor = json.loads(capsys.readouterr().out)
    with WorldRunner(descriptor["database_path"]) as runner:
        flags = replay_world(runner.store.read("main")).flags
    assert flags["partnerships"] is True
    assert flags["character_lives"] is True
    assert flags["bootstrap_identity"] == bootstrap_identity(enabled)
    assert not {"work_sites", "inner_conflicts", "social_dilemmas"} & flags.keys()


def test_creator_partnerships_only_depends_on_character_lives():
    (checkbox,) = re.findall(r'<input [^>]*id="partnerships"[^>]*>', CREATOR_HTML)
    assert 'type="checkbox"' in checkbox and "disabled" in checkbox
    assert "checked" not in checkbox and 'name="conflict"' not in checkbox
    assert "允许居民合伙经营" in CREATOR_HTML
    assert "partners.disabled=!$('characterLives').checked" in CREATOR_HTML
    assert "if(partners.disabled) partners.checked=false" in CREATOR_HTML
    assert (
        "partnerships:$('characterLives').checked&&$('partnerships').checked"
        in CREATOR_HTML
    )
