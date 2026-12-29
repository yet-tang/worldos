# First Living World runbook

The reference town starts with twelve residents, three locations, production jobs, inventories, money, a trade offer, a conflict and a rumor. Use separate local databases for the two modes. Both commands initialize a fresh database automatically.

## Follow the residents

Active mode runs the regular adaptive memory and survival economy modules on every tick. It keeps residents in the simulation beyond tick 20. Ordinary world rules can still deactivate individual residents.

```bash
python -m pip install -e '.[dev]'
worldos-living run --mode active --db town.db --ticks 25 --restart-at 12 --branch checkpoint-12
worldos-inspector --db town.db
```

Open `http://127.0.0.1:8765` to inspect the local world. This example should report 25 behavior ticks, zero clock-only ticks and a verified restart at tick 12. A `survival.metabolized` event after tick 20 provides direct evidence of continued resident activity. The same Python entry point is `run_first_living_world("town.db", mode="active", ticks=25, restart_at=12, branch_timeline_id="checkpoint-12")`.

The active default is 25 ticks. Choose a modest target first. Each tick can produce many events, and the engine still reads the history into memory.

## Exercise persistence

```bash
worldos-living run --mode durability --db durability.db --ticks 10000 --restart-at 5000
```

Durability is the default for compatibility with the 10,000-tick CI check. On a fresh run it simulates 20 behavior ticks, deactivates the residents with reason `durability_phase`, then commits 9,980 clock-only ticks. This verifies persistence, restart, branching, snapshots and replay. The report distinguishes the initial 12 residents from the zero still active. Active mode refuses a history that has entered the clock-only phase. A longer active run must also continue in active mode.

## Read the report

- `ticks` is the final tick. The requested target is absolute. To continue the example, run `worldos-living run --mode active --db town.db --ticks 30 --restart-at 27 --branch checkpoint-27` with the original seed.
- `behavior_ticks` and `durability_only_ticks` count completed ticks across the whole timeline. `actor_count` is the starting population and `active_actor_count` is the final active population.
- `metrics` covers only the work done by the regular runner in this invocation, including both sides of the restart. Clock-only batches are excluded.
- `restart_tick` records the actual checkpoint. The simulation never rewinds when the requested restart is earlier than the current tick. `restart_verified` checks the reopened tick, event count and world hash, then verifies the alternate branch against that checkpoint. Use a new branch name for each distinct checkpoint.
- Repeating a run with the same seed and target on a fresh database must produce the same main world hash and event count. Narrator counts cover both omniscient and resident perspectives.
