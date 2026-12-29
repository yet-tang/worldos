import hashlib
import json
import sys

import pytest
from pydantic import ValidationError

from worldos_core.motivation import MotivationEngine
from worldos_core.scheduler import DeterministicTickEngine
from worldos_core.sqlite_store import SQLiteEventStore
from worldos_core.store import InMemoryEventStore
from worldos_core.world import replay_world
from worldos_core.world_creator import WorldConfig, bootstrap_identity, compile_bootstrap_events, make_world_id
from worldos_core.world_creator_cli import main


def _store(config):
    store = InMemoryEventStore()
    store.append_batch("main", compile_bootstrap_events(config), expected_sequence=0)
    return store


def _cast():
    return [
        {"name": " 一帆 ", "role": "supporting", "location": "集市",
         "personality": {"generosity": 100}, "drives": {"security": 0},
         "food": 0, "wallet": 0, "hunger": 80, "job": None, "relationships": {"余温": -35}},
        {"name": "余温", "job": {"resource": "cloth", "rate": 3}, "relationships": {"一帆": 76}},
    ]


def test_legacy_identity_and_bootstrap_event_stream_unchanged():
    # Recorded from the pre-cast compiler, including original JSON separators.
    old = WorldConfig(name="Legacy Orchard", population=4, location_count=2, seed="cast-compatibility",
                      conflicts=["resource_scarcity", "disease"])
    explicit = WorldConfig(**{**old.model_dump(), "social_dilemmas": False, "cast": []})
    for config in (old, explicit):
        assert make_world_id(config) == "legacy-orchard-984ba5dc"
        assert bootstrap_identity(config) == "c8aecfe9bafe3621869fcd7bdd31727128b19614fd7272badb10a54fb94b72a3"
        events = [e.model_dump(mode="json") for e in compile_bootstrap_events(config)]
        encoded = json.dumps(events, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        assert hashlib.sha256(encoded).hexdigest() == "7c966b45ce59912ba919fb3bcfdbbb8126b452f7f9541f079664d403412bf6a0"
        assert "social_dilemmas" not in events[0]["payload"]["flags"]


def test_named_residents_override_template_values_and_keep_other_traits_seeded():
    config = WorldConfig(name="雨镇", population=4, seed="river", cast=_cast(), social_dilemmas=True)
    world = replay_world(_store(config).read("main"))
    assert world.flags["social_dilemmas"] is True
    first, second, third, fourth = [
        world.entities[f"人物-{i:03d}"].components for i in range(1, 5)
    ]
    assert first["identity"] == {"name": "一帆", "role": "supporting", "home": "农田"}
    assert first["inventory"]["food"] == first["wallet"] == 0
    assert first["survival"]["hunger"] == first["needs"]["hunger"] == 80
    assert first["position"]["location_id"] == "集市"
    assert "job" not in first
    assert second["job"] == {"resource": "cloth", "rate": 3}
    assert first["relationships"]["人物-002"] == -35
    assert second["relationships"]["人物-001"] == 76
    assert first["personality"] == MotivationEngine._profile({"generosity": 100}, "river:人物-001")
    assert first["drives"] == MotivationEngine._drives({"security": 0}, "river:人物-001")
    plain = replay_world(_store(WorldConfig(name="雨镇", population=4, seed="river")).read("main"))
    for i, generated in enumerate((third, fourth), 3):
        key = f"人物-{i:03d}"
        assert generated["personality"] == MotivationEngine._profile({}, "river:" + key)
        assert generated["drives"] == MotivationEngine._drives({}, "river:" + key)
        for field in ("inventory", "wallet", "job", "needs", "relationships"):
            assert generated[field] == plain.entities[key].components[field]
    assert all(c["identity"]["role"] == "background" for c in (second, third, fourth))
    assert compile_bootstrap_events(config) == compile_bootstrap_events(WorldConfig.model_validate_json(config.model_dump_json()))


def test_omitted_job_survives_roundtrip_and_differs_from_unemployment():
    base = WorldConfig(name="城", population=1, cast=[{"name": "甲"}])
    idle = WorldConfig(name="城", population=1, cast=[{"name": "甲", "job": None}])
    restored = WorldConfig.model_validate_json(base.model_dump_json())
    assert bootstrap_identity(restored) == bootstrap_identity(base) != bootstrap_identity(idle)
    assert replay_world(_store(restored).read("main")).entities["人物-001"].components["job"]["rate"] == 2
    assert "job" not in replay_world(_store(idle).read("main")).entities["人物-001"].components


def test_generated_names_cannot_collide_with_authored_names():
    plain = replay_world(_store(WorldConfig(name="城", population=2)).read("main"))
    name = plain.entities["人物-002"].components["identity"]["name"]
    config = WorldConfig(name="城", population=2, cast=[{"name": name}])
    world = replay_world(_store(config).read("main"))
    assert world.entities["人物-001"].components["identity"]["name"] == name
    assert world.entities["人物-002"].components["identity"]["name"] != name


def test_cast_roles_do_not_change_simulated_decisions():
    def run(role):
        cast = _cast()
        cast[0]["role"] = role
        config = WorldConfig(name="城", population=4, cast=cast, seed="same")
        engine = DeterministicTickEngine(_store(config), world_seed=config.seed)
        return [e for t in range(1, 5) for e in engine.run_tick("main", t).committed_events]

    assert run("protagonist") == run("background")


@pytest.mark.parametrize("settings", [
    {"population": 1, "cast": _cast()}, {"social_dilemmas": "false"}, {"unkown": True},
    {"cast": [{"name": "甲"}, {"name": " 甲"}]}, {"cast": [{"name": " "}]},
    {"cast": [{"name": "甲", "role": "villain"}]}, {"cast": [{"name": "甲", "strength": 50}]},
    {"cast": [{"name": "甲", "relationships": {"乙": 30}}]},
    {"cast": [{"name": "甲", "relationships": {"甲": 10}}]},
    {"cast": [{"name": "甲", "relationships": {"乙": -101}}, {"name": "乙"}]},
    {"cast": [{"name": "甲", "location": "粮仓"}], "location_count": 1},
    {"cast": [{"name": "甲", "hunger": 101}]}, {"cast": [{"name": "甲", "wallet": -1}]},
    {"cast": [{"name": "甲", "food": False}]}, {"cast": [{"name": "甲", "food": -1}]},
    {"cast": [{"name": "甲", "personality": {"generosity": -1}}]},
    {"cast": [{"name": "甲", "personality": {"greed": 50}}]},
    {"cast": [{"name": "甲", "drives": {"curiosity": 101}}]},
    {"cast": [{"name": "甲", "drives": {"rage": 10}}]},
    {"cast": [{"name": "甲", "job": {"resource": "wood", "rate": 0}}]},
    {"cast": [{"name": "甲", "job": {"resource": " ", "rate": 1}}]},
    {"cast": [{"name": "甲", "job": {"resource": "cloth", "rate": 1, "extra": True}}]},
])
def test_bad_config_rejected_before_creation(settings):
    with pytest.raises(ValidationError):
        WorldConfig(name="镇", **settings)


def test_cli_creates_from_json_or_flags_and_rejects_mixing(tmp_path, monkeypatch, capsys):
    path = tmp_path / "cast.json"
    path.write_text(json.dumps({"name": "城", "cast": _cast()}, ensure_ascii=False), encoding="utf-8")
    argv = ["worldos-create", "--data-dir", str(tmp_path / "data")]
    monkeypatch.setattr(sys, "argv", [*argv, "--config", str(path), "--seed", "worldos"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert not (tmp_path / "data").exists()
    monkeypatch.setattr(sys, "argv", [*argv, "--config", str(path)])
    main()
    descriptor = json.loads(capsys.readouterr().out)
    with SQLiteEventStore(descriptor["database_path"]) as store:
        world = replay_world(store.read("main"))
        assert world.entities["人物-001"].components["identity"]["name"] == "一帆"
        assert "social_dilemmas" not in world.flags
    monkeypatch.setattr(sys, "argv", [*argv, "--name", "Old", "--population", "1"])
    main()
    assert json.loads(capsys.readouterr().out)["population"] == 1


@pytest.mark.parametrize("content", [
    '{"name":"城","cast":[{"name":"甲","food":1,"food":2}]}',
    '{"name":"城","cast":[{"name":"甲","location":"无名城"}]}',
    '{"name":"未完成"',
])
def test_cli_rejects_ambiguous_or_invalid_files_before_creation(tmp_path, monkeypatch, content):
    path = tmp_path / "invalid.json"
    path.write_text(content, encoding="utf-8")
    data = tmp_path / "data"
    monkeypatch.setattr(sys, "argv", ["worldos-create", "--config", str(path), "--data-dir", str(data)])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert not data.exists()
