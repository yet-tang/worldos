# Phase L — Behavioral mechanisms

A final food total cannot show whether neighbors traded first, argued first, or never met.
The signature preserves the order and evidence of the observed process. A transition
describes adjacency in the behavioral record. It does not prove that one event caused another.

## Read-only MCP calls

- `behavioral_mechanism(world_id, timeline="main", domains=None, actor_ids=None, from_tick=None, to_tick=None)`
- `compare_behavioral_mechanism(world_id, treatment_timeline, control_timeline, domains=None, actor_ids=None, from_tick=None, to_tick=None)`

World and timeline IDs are strings. Domains and actor IDs are optional string lists.
Tick bounds are inclusive integers. Omission selects all, an empty list selects none.
Actor selection matches the source actor or any subject. An inverted window, unknown
domain or duplicate behavioral sequence is invalid. Use the same clock window for
both arms. Select a smaller window for long histories because complete anchors are returned.

## Signature and audit

1. Reuse the Phase K phenotype matching rules for `scarcity`, `rumor`, `conflict`,
   `trade` and `social`. Normalize the two runtime conflict decisions but keep the
   raw event type in each anchor. An evaluation does not imply a resolution.
2. Use the Phase K trajectory order across the whole behavioral selection, including
   events beyond the default display limit. Unrelated bookkeeping does not form a stage.
3. A stage is a maximal consecutive run of one domain. Re-entry creates a new stage.
   An excluded behavioral observation breaks adjacency, even if it has the same domain.
   Hiding a rumor between scarcity and conflict cannot manufacture a direct link.
4. `stages[]` carries the domain, event count, sorted unique actor and subject IDs,
   participant count, first/last ticks, inclusive span and ordered `evidence[]`.
   Each anchor stores event_id, sequence, tick, raw event_type, normalized behavior,
   actor_id, subject_ids, optional target_id and recipients.
5. Each transition references adjacent zero-based source and target stage indexes,
   plus the last outgoing and first incoming event sequence. Look up the event IDs
   in those stages against that timeline, including its inherited history.

The semantic signature fingerprint covers selected domains, stages, ticks, behaviors,
participants, target, recipients and edges. Raw storage IDs, timeline labels and absolute
sequence offsets are excluded. Reordering equivalent input preserves canonical output.
The separate evidence digest binds the actual references. It can differ across stores.
Neither digest is proof of origin. Payload changes outside the projected fields, such
as price, require direct event inspection.

## Comparison

The comparison embeds both signatures. The first divergence index is zero-based in
the selected event path, including run boundaries and connectivity. Its tick is
the earlier of the mismatched observations or the first unmatched observation.
A pair of identical paths returns null for both fields. `divergent_stages` provides
positional pairs of stage indexes, with null for a missing side. Repeated runs are
retained. A new early stage can shift later pairs.

`stage_deltas` groups by domain. Counts, summed inclusive run spans, onset and end
times, participant counts and added/removed IDs describe treatment relative to control.
Timing deltas require observations on both sides. `transition_deltas` covers every
ordered pair of distinct selected domains, including absent pairs. Presence is
`treatment`, `control`, `both` or `neither`. Count and presence deltas are separate.
`transition_order_changed` compares the ordered edge lists, including repeats.
`same_endpoint_different_path` refers to a common final behavioral milestone
(behavior and parties, ignoring time) reached by different paths. Compare world
outcomes separately with `compare_timelines`.

## Campaigns and attribution

Submit the unmodified comparison as `mechanism_comparison` to `campaign_trial_result`.
Optional `phenotype_comparisons` and custom numeric evidence remain additive.
The `mechanism.` prefix is reserved. Example features include

- `mechanism.diverged`, `mechanism.first_divergence_tick`, `mechanism.first_divergence_index`
- `mechanism.same_endpoint_different_path`, `mechanism.transition_order_changed`
- `mechanism.stage.scarcity.event_count_delta`, `mechanism.stage.conflict.first_tick_delta`
- `mechanism.transition.scarcity_to_conflict.present_delta` and `count_delta` under the same prefix

Unknown timings are omitted. Only finite metrics are aggregated. The converter checks
anchors, stages, edges, named arms and recomputed comparisons. Version 2 trial evidence
binds normalized metrics to the source fingerprint. Legacy J/K results without a
version remain readable. No evidence upgrades an unverified trial. Only a valid
H/I report, correct seed and matching protocol qualify for Phase J replication.
Keep the actual pre-treatment attestation, lineage, intervention events and symmetric
execution records for audit. The comparison does not replay the experiment or certify
that the caller applied only the declared change.

## Production acceptance target

A separately authorized VPS task must pin the reviewed commit and image. Record
protected-world baselines. Use temporary replicated trials across distinct seeds
with identical forks, verified physical conditions, lineage and seed, then apply
the declared memory interventions and advance symmetrically. Cross-check every
reported transition and differing stage against raw history. Include an identical
control, repeat a route under a new catalog ID, verify rejected and altered trials
stay excluded, and reorder inputs to reproduce the report fingerprint. Check hashes,
tick and event counts before and after every read-only comparison. Clean up
temporary worlds through supported APIs and verify both protected worlds unchanged.
