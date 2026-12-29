# Public ration promises

Enable `social_dilemmas: true` at world creation to let residents make and reconsider food promises. Roles and names have no influence. The default is off.

Read the [Chinese scene and run the example](../examples/one_bowl.md).
For a persistent local world, run `worldos-create --config examples/one_bowl.json --data-dir ./data`.
In `cast`, name ties with `relationships` and assign a narrative `role` of `protagonist`, `supporting` or `background`. A missing job inherits the town default. An explicit null leaves the resident unemployed. Unspecified residents keep generated identities and traits. The built-in runner adds the module automatically when enabled. Callers passing a custom module list must include `DilemmaModule` explicitly.

## What changes a decision

1. After normal actions, local residents can signal distress. The signals distinguish reserve pressure, an empty larder, hunger and acute hunger. Nobody offers the last ration. A willing resident with a stronger attachment may initially promise food to an old friend even when another resident faces greater need.
2. Two ticks later the giver considers current local claims and actual supplies. With two spare rations both can receive food. With one, generosity makes the giver more responsive to urgency and loyalty raises the cost of breaking the promise. A diversion damages the injured party's relationship with the giver. A promise can lapse peacefully if need disappears or the parties separate.
3. A broken promise leaves two ticks for circumstances to change. The giver may make restitution. A generous witness who saw the breach and remains present may offer their own ration. Otherwise the hurt party can confront the giver or forgive them according to assertiveness and their relationship. The updated relationships affect future choices.

A resident can feel short of food while still holding several rations. If the giver’s distress catches up with the claimant’s and their security drive exceeds their generosity, the giver protects their reserve. The same check applies before offering restitution. Loans and promised gifts remain separate. A loan creates a debt and does not count as the gift. In opted-in towns the loan acceptance roll and threshold stay in audit metadata.

The planner checks personal episodic memories before initiating another confrontation. After a confrontation, forgiveness or restitution, a low relationship value alone cannot restart the argument with that person. A later breach or refused request can prompt a fresh response. This uses the resident’s own memories and never looks up another person’s private history.

[Two accounts of the same 37 turns](../examples/lean_year.md) show the interaction of short reserves, forgiveness, lending and another promise in a seed-generated town.

Each location handles one open promise at a time and waits eight ticks after the final outcome before another offer. The module uses a bounded history window. It proposes events alongside other modules for the normal atomic tick commit.

## Reading a scene

Filter by `metadata.module == "dilemmas"` and group by `correlation_id`. Follow `caused_by` to audit decisions, including those made on an inherited timeline. Direct parties are in `subject_ids`. Local bystanders in `metadata.witness_ids` can observe the scene without being counted as parties. Movement during the same tick changes that audience. A lapse or administrative closure of a dispute is visible only to participants and prior witnesses still there. Internal decision thresholds stay in audit metadata. A donor with no spare food links the decision to their own current evidence when available. Only an actual transfer to the competing claimant links that claimant’s distress to the decision.

- `social.food_promised` records a pledge, with `due_tick` and `pledged_quantity`.
- `social.promise_kept`, `social.promise_broken` or `social.promise_lapsed` records the decision.
- A breach records `response_tick`. Follow-up events include `social.promise_repaired`, `social.promise_mediated`, `social.confronted`, `social.promise_forgiven` and `social.promise_lapsed`.

The giver and the original claimant are identified by `giver_id` and `promised_id`. Use `recipient_ids` and `quantity` for actual transfers. One ration goes to each recipient from the event actor. For mediation the actor is the witness. Inspect the associated `entity.component_set` events for inventory and relationship changes. Promises are voluntary, separate from the existing loan and favor ledger.

## Reproducible cases

See [the module tests](../tests/test_dilemmas.py) for matched situations. Changing only the giver's generosity can redirect the ration. Changing the injured party's assertiveness can replace a confrontation with forgiveness. A witness arriving after the breach cannot act on it. These examples describe local rules in this simulation and do not imply a universal model of human behavior.

If the claimant has already confronted the giver since the breach, the module links
that existing action in its response. Without restitution or mediation it closes the
thread with `social.promise_disputed` and no duplicate relationship penalty.
