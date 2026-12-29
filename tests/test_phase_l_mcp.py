"""Dispatch Phase L through FastMCP against real, temporary SQLite timelines."""

import asyncio

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from worldos_core.events import NewEvent
from worldos_core.mcp_server import build_mcp
from worldos_core.sqlite_store import SQLiteEventStore
from worldos_core.world import replay_world
from worldos_core.world_creator import WorldCatalog, WorldConfig


def _call(server, tool_name, **arguments):
    result = asyncio.run(server.call_tool(tool_name, arguments))
    # FastMCP may return both text blocks and the structured result.
    return result[1] if isinstance(result, tuple) else result


def _state(database):
    with SQLiteEventStore(database) as store:
        snapshots = {}
        for timeline in ("main", "trial"):
            history = store.read(timeline)
            world = replay_world(history)
            snapshots[timeline] = (world.tick, len(history), world.canonical_hash())
        return snapshots


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("WORLDOS_DB", str(tmp_path / "world.db"))
    monkeypatch.delenv("WORLDOS_CONTROL_TOKEN", raising=False)
    world = WorldCatalog(tmp_path).create(WorldConfig(name="Phase L", population=3))
    with SQLiteEventStore(world.database_path) as store:

        def event(tick, kind, actor="人物-001", **payload):
            return NewEvent(
                tick=tick,
                phase="module",
                event_type=kind,
                actor_id=actor,
                subject_ids=("人物-002",),
                payload=payload,
            )

        store.append_batch(
            "main",
            [
                event(1, "rumor.spread"),
                event(2, "scarcity.perceived"),
            ],
            expected_sequence=len(store.read("main")),
        )
        store.create_timeline("trial")
        source = store.append_batch(
            "trial",
            [
                event(3, "decision.evidence", decision="resource_conflict_propensity"),
                event(4, "conflict.resolved", actor="人物-003"),
            ],
            expected_sequence=len(store.read("trial")),
        )
    return build_mcp(), world, source[0]


def test_mechanism_tools_are_read_only_and_auditable(lab):
    server, world, evidence = lab
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    for name in ("behavioral_mechanism", "compare_behavioral_mechanism"):
        assert tools[name].annotations.readOnlyHint is True
        assert {"domains", "actor_ids", "from_tick", "to_tick"} <= set(
            tools[name].inputSchema["properties"]
        )

    before = _state(world.database_path)
    filters = {"world_id": world.world_id, "actor_ids": ["人物-002"], "from_tick": 2, "to_tick": 3}
    signature = _call(server, "behavioral_mechanism", timeline="trial", **filters)
    assert [s["domain"] for s in signature["stages"]] == ["scarcity", "conflict"]
    anchor = signature["stages"][1]["evidence"][0]
    assert anchor["event_id"] == evidence.event_id and anchor["sequence"] == evidence.sequence
    assert anchor["event_type"] == "decision.evidence"
    assert signature == _call(server, "behavioral_mechanism", timeline="trial", **filters)
    assert not _call(server, "behavioral_mechanism", domains=["conflict"], **filters)["stages"]
    arms = dict(treatment_timeline="trial", control_timeline="main", **filters)
    comparison = _call(server, "compare_behavioral_mechanism", **arms)
    assert comparison["first_divergence_tick"] == 3
    assert comparison["transition_deltas"]["scarcity_to_conflict"]["presence"] == "treatment"
    assert _call(server, "compare_behavioral_mechanism", domains=["scarcity"], **arms)["identical"]
    other_actor = {**arms, "actor_ids": ["人物-003"]}
    assert _call(server, "compare_behavioral_mechanism", **other_actor)["identical"]
    with pytest.raises(ToolError, match="domain"):
        _call(server, "behavioral_mechanism", domains=["invented"], **filters)
    with pytest.raises(ToolError, match="domain"):
        _call(server, "compare_behavioral_mechanism", domains=["invented"], **arms)
    assert _state(world.database_path) == before


def test_campaign_accepts_comparison_without_upgrading_an_ineligible_trial(lab):
    server, world, _ = lab
    before = _state(world.database_path)
    arms = {"world_id": world.world_id, "treatment_timeline": "trial", "control_timeline": "main"}
    mechanism = _call(server, "compare_behavioral_mechanism", **arms)
    phenotype = _call(server, "compare_behavioral_phenotype", **arms, name="conflict")
    plan = _call(
        server, "plan_experiment_campaign", campaign_name="test", base_seed=world.seed, trial_count=2
    )
    trial = plan["trials"][0]
    result = _call(
        server,
        "campaign_trial_result",
        seed=trial["seed"],
        trial_id=trial["trial_id"],
        causal_report={"attribution": {"eligible": False}},
        behavioral_outcomes={"custom": 7},
        phenotype_comparisons=[phenotype],
        mechanism_comparison=mechanism,
    )
    assert result["attribution_eligible"] is False and result["attestation_verified"] is False
    metrics = result["behavioral_outcomes"]
    assert metrics["custom"] == 7
    assert metrics["phenotype.conflict.event_count_delta"] == 2
    assert metrics["mechanism.stage.conflict.event_count_delta"] == 2
    assert metrics["mechanism.transition.scarcity_to_conflict.present_delta"] == 1
    report = _call(server, "summarize_experiment_campaign", plan=plan, trial_results=[result])
    assert report["eligible_trial_count"] == 0
    assert report["behavioral_metrics"] == {}
    assert trial["trial_id"] in {item["trial_id"] for item in report["rejected_trials"]}
    assert _state(world.database_path) == before
