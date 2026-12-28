# Continuity: continue a task under another profile

First slice of a task-continuity harness.

A task that was checkpointed under one Claude profile, after its exact revision passed review, carries on under a second
profile: same work id, same reviewed digest, same next action, no second review, one claim, and the old profile shut out.

This is source only. It is not installed or live, and it has only ever handled made-up data.

## Run it

Python 3.12 (the version tested), standard library only. From the repository root:

    python examples/continuity/demo.py           the handover, step by step; ends with 1 if a claim fails
    python -B -m unittest discover -s tests      all tests; each file also runs alone, so they can run in parallel

From `src`: `python -m fleet_ai continuity --help`. The examples below shorten that to `continuity`.

A handover, once the store has a template, both rosters and a task that has passed review:

    continuity checkpoint W-1 --store S --profile profile-a --generation 1 --event E1 --prior LAST
                  --artifact DIGEST --reviewed DIGEST --next "engineer-1: release it"
    continuity resume W-1 --store S --profile profile-b --generation 1 --event E2 --authority REF

Every answer is a `fleet_ai` receipt. Exit codes: 0 usable, 2 blocked (a refusal: reason code, next action, nothing
changed), 1 error (the input cannot be read).

## What it stores

One SQLite file. The rules below are database constraints and triggers unless marked *(code)*. No row of any table can
be replaced by inserting its key again.

| Table | Holds | Rules |
|---|---|---|
| seat | the 14 seats, their pairs, template digest | one coordinator; engineer and reviewer name each other; never edited. The 1/5/5/3 count *(code)* |
| profile | opaque id, provider, enabled, time of the roster check | turned on or off only by a newer check; an older one is refused |
| binding | profile + seat + session, generation, state, first and latest check | one active session per seat per profile; a session in one active seat only; a new session is a new row with the next generation; only the state and the latest check move, the state only towards retired and only by a newer check. A new session also needs a check newer than any recorded for that seat *(code)* |
| task | work id, seats, revision, reviewed digest, next action, block, claim, fence, checkpoint | a PASS needs a recorded verdict on that digest by the paired reviewer; the claim moves only with a fence one higher, a checkpoint, nothing unresolved, and an active binding in an enabled profile |
| event | who (seat, profile, session, generation), action, digest, evidence, time, prior event | append-only; one unbroken chain per task; old fence or other profile refused; an engineer's session can never review the same task. Same id with other content *(code)* |
| effect | a send or release: target, digest, state | `intended` to `sent_unknown` or `receipted`, then `picked_up`; doubt ends only by a reconcile with evidence; only a send may also be held or dropped after its receipt, or picked up after a reconcile found it had arrived; one release per target and digest, one send per attempt |

Receipt, pickup and completion are separate. The store never says "complete" or "live": no page is read here.

## Choices worth knowing

- **A roster file is the whole profile, not a patch.** A later file must name every seat the profile holds *(code)*, or it
  is refused. To let a seat go, list its session as `reference` or `retired`; the profile is then incomplete and cannot
  take over a task. A file older than the last one loaded is refused whole. A first file may be short; `roster check` says so.
- **Every check of a seat counts, also one that only confirms.** To change a seat, its own check in the file must be newer than
  the latest one recorded for it. An older check that agrees with the store is accepted and changes nothing.
- **A revision is sent to its reviewer once per attempt**, even when the engineer returns to it. Reconcile a send in doubt first.
- **A transport receipt is not delivery.** The recipient's side can still hold a message or drop it. `effect record --outcome held`
  puts a send in doubt again, and `effect reconcile --outcome not-done` settles one that was dropped, both with evidence.
  While a revision is in review and not checkpointed, a step of its latest send to the reviewer sets the next action to that review;
  a reconcile sets what `--next` says.
- **A late repeat of an old claim, resume, send or release is refused** once the task has moved to another claim,
  or once its profile is disabled or its session no longer holds the seat. Other repeated events are no-ops.
- **Callers are trusted to say who they are.** Seat, profile and generation are checked against the roster, not
  authenticated. Whoever can write the file can also bypass the command.
- **The coordinator seat** may also checkpoint, block, unblock and reconcile, from a profile that never held the task or
  holds it now. Without this a finished account could leave a task stuck. It cannot claim, submit, review or release.
- **Any further work ends a checkpoint.** Blocking, or settling an effect, does not.
- **A block travels with the task.** Resume is allowed, but nothing moves until it is unblocked with evidence.
- **An unchanged revision keeps its PASS** if the engineer returns to it. A failed revision cannot be submitted again.
- **Released work takes no new revision**; open a new task. `delivery status` has the same rule.
- **A clock set back** gives an event the time of the one before it, so order is never lost.
- `delivery status` has no word for "uncertain" or "blocked". It shows a task with a release in doubt as "passed, release
  this". The export receipt lists such tasks under `held`; trust that first.

## Reuse

| Existing piece | Decision |
|---|---|
| `fleet_ai/contract.py`, `cli.py` | **adopt**: same receipt and exit codes, one more command file |
| `fleet_ai/commands/delivery.py` | **adopt**: the export feeds the real command; no second projection |
| The host's private team definition and its checker | **adapt**: seat ids, kinds and pairs only; the real checker accepts the fixture |
| The host's private direct-handoff tool | **adapt**: transport receipt is not pickup, and uncertain history never permits a retry |
| The host's private team-member tool | **adapt**: stable role ids; active, reference, retired |
| The host's private claim-takeover rule | **adapt**: prior event must match, and both the old and new engineer sessions are barred from reviewing. Its 24-hour rule covers a new session in one team; here a checkpoint and an authority reference take its place |
| The host's private outcomes projection | **reject as the store**: a read-only projection, with pinned helpers and no writes |

Upstream patterns, as described in a private design note. No code was copied, nothing was installed, and the
licences are as that note records them; they were not rechecked, because this slice used no network.

| Source | Decision |
|---|---|
| LangGraph `libs/checkpoint-sqlite/langgraph/checkpoint/sqlite/__init__.py` (MIT) | **adapt**: keyed checkpoints in SQLite. Differs on purpose: a repeated key with other content is refused, never replaced |
| OpenHands `openhands-sdk/openhands/sdk/conversation/event_store.py` (MIT) | **adapt**: unique event ids, a named parent, append-only order. Not its file-per-event store |
| A2A `specification/a2a.proto` (Apache-2.0) | **adapt**: a typed recipient, with status separate from the artifact |
| Temporal, CrewAI, AutoGen | **reject**: another engine or framework for what one SQLite file does here |

## How it would connect

None of these connections exists yet.

| Here | Host |
|---|---|
| `roster load` | an adapter that writes a whole, dated roster file from the host's private record of role bindings; the host's own member tool stays the only editor of members |
| `effect intend` and `record` | around the host's direct-handoff tool: READY_UNSENT to intend, TRANSPORT_RECEIPT to receipted, SEND_UNKNOWN to unknown |
| `event.evidence_ref` | the host's decision-record event id, or for events from [handoff](handoff.md) the digest of the normalized event. The host's decision record stays the record of decisions; this store only points to the next step |
| `export-delivery` | the host's team page, through `delivery status` |

The store file is private state and stays out of Git: a real one would hold native session ids.

## Limits, and what is not verified

- No real profile, session, account, send, pickup or release has been used. A real Claude route is unproven.
- One computer, one local disk. Not for a network folder.
- "Stale" means an old generation, an older roster file, or an older check of one seat that disagrees with a later one. How long
  ago a check was made is stored but not judged.
- A binding's state change or confirmation keeps the time of its check but no evidence of its own, and turning a profile on or off is not in the event list.
- Killed processes were tested, a power cut was not.
- There is no schema upgrade yet; a changed schema needs a new store. In a store made before
  `held` existed, a send that was only intended can be held; held again, held or dropped after a receipt, and picked up after a reconcile
  are refused as `EFFECT_STATE`.
