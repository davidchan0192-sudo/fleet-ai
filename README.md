# fleet-ai

Twelve local commands for checking evidence, comparing batches, tracking delivery, rehearsing releases and handing tasks over. Each command reads files you choose. The examples use invented data and run offline with the Python standard library.

## Quick start

Work from `src`, with Python 3.11 or newer; the plain form is `python3 -m fleet_ai`. Only the standard library is used.
It has been tested only on Linux with Python 3.12. On Windows `py -3` should stand for `python`, but that is untested.

```sh
cd src
python -B -E -S -m fleet_ai --help
python -B -E -S -m fleet_ai delivery status --store ../examples/delivery/store.json --json
```

Look at `delta.items_count` and `delta.live_count`. The example has five tasks. Only `search-box` has matching evidence for every required page. The released `price-list` still shows `live: 0`.

No installation, server, API key or AI model is needed. Run the remaining commands from the same `src` folder. The flags disable bytecode writes, Python environment overrides and automatic site imports.

## Try eight more commands

### Which cells does a document decision cover?

```sh
python -B -E -S -m fleet_ai evidence plan --config ../examples/evidence/settings.json --document 949a74a933fca794356b8580cfcc3982d15b53160f04cdaaf7ec7e80a10ccbda --json
```

Expect `delta.clears_count` of 4 and `delta.held_count` of 3. The plan leaves the store unchanged. Omit `--document` to rank documents by potential impact.

### What would change in this batch?

```sh
python -B -E -S -m fleet_ai publish preview --batch ../examples/publish/batch.jsonl --live ../examples/publish/live.json --json
```

The five input rows split evenly across `new`, `changed`, `already_there`, `repeated` and `refused` in `delta.counts`. The preview reads a snapshot. It cannot publish to a service.

### Which saved work would add the most?

```sh
python -B -E -S -m fleet_ai salvage next --store ../examples/salvage/store.json --limit 2 --json
```

Expect `batch-1` first with 3 possible additions, followed by `batch-2` with 1. `batch-3` is waiting for pages. The ranking depends on the supplied snapshot of gaps, claims, reviews and existing records.

### Which CSV values meet the mapping?

```sh
python -B -E -S -m fleet_ai adapter validate --mapping ../examples/adapter/mapping.json --input ../examples/adapter/funds.csv --json
```

Of 12 cells, 5 are accepted and 7 refused. Inspect `delta.refused` before using the accepted values. Keep the original CSV bytes including line endings. The mapping checks the file digest.

### Which facts can each cell inherit?

```sh
python -B -E -S -m fleet_ai normalize records --input ../examples/normalize/input.json --json
```

Of 10 cells, 7 are qualified, 3 held and 6 eligible in `delta.counts`. `delta.unknowns` gives each open question with its next
action. `--batch NEW` writes the eligible rows for `publish preview`. See [normalize](docs/normalize.md).

### What can be claimed next?

```sh
python -B -E -S -m fleet_ai coverage queue --extract ../examples/coverage/extract.json --retained ../examples/coverage/retained.json --generation example-gen-2 --json
```

Expect three claimable items adding 5 figures, and five held items with a reason each. Nothing is claimed or written.
`coverage detached` checks an exported input against the generation and versions you name. See [coverage](docs/coverage.md).

### Would this module release work?

```sh
python -B -E -S -m fleet_ai release plan --profile ../examples/release/profile.json --guide ../examples/release/guide.json --json
```

Expect two surfaces in `delta.differing` and `counts` in `delta.untouched`. The other actions rehearse the release in a local
folder. Nothing is live. See [release](docs/release.md).

### What is already here to reuse?

```sh
python -B -E -S -m fleet_ai reuse inventory --manifest ../examples/reuse/manifest.json --root ../examples/reuse/files --json
```

Expect `tables-local` first in `delta.ranked`, two entries in `delta.gaps` and one pin conflict. It takes invented fixtures only,
writes nothing and decides no licence question. See [reuse](docs/reuse.md).

## Reading a result

Omit `--json` for a short summary. Use `--help` after any command name for input details. Paths supplied on the command line start at the working directory. File names inside a settings file resolve relative to that file.

| Exit | Status | Meaning |
| ---: | --- | --- |
| 0 | `usable` | The operation produced a usable result. It can still contain held or refused items. |
| 2 | `blocked` | Read the reason codes and next action before proceeding. |
| 1 | `error` | Check the arguments, settings or input format and read the error. |

With `--json`, a normal operation emits one JSON object. Help prints usage text. The shared [receipt schema](receipt-v1.schema.json) follows `fleet_ai/contract.py` in the source folder. Its version is the string `"1"`. The software version is 0.1.0.

| Field | How to use it |
| --- | --- |
| `operation_id`, `input_digest` | Identify a calculation and the inputs it used. Verify authenticity separately. |
| `status`, `reason_codes`, `next_action` | Decide what needs attention, even on a usable result. |
| `evidence_refs` | Follow command-specific references, which can include objects. |
| `delta` | Inspect counts, decisions and any refused items for this command. |
| `live_receipt` | Nullable evidence slot. The bundled examples set this to null. |

## Boundaries

The examples above write no state. The optional `publish rehearse` action models separate reader versions using `examples/publish/readers.json`. It needs a dedicated `--store` folder. Only adding `--apply` writes the model there. Keep that folder separate from real working files. A rehearsal does not verify a deployment. `release` follows the same rule. `normalize --batch NEW` and `coverage detached --out FILE --apply` write the file you name; the second also leaves a small lock file beside it.

`delivery status` evaluates supplied events. It does not visit pages, check how fresh a snapshot is, or authenticate who supplied it. Example URLs, credits and licence fields describe synthetic inputs only. Verify your own source rights and provenance independently. Keep receipts private when using sensitive inputs, as they may include values, references or file names.

## Hand a task to another profile

`continuity` keeps a task's reviewed revision, claim and next step when its work moves to another Claude profile. See
[continuity](docs/continuity.md), or run `python examples/continuity/demo.py` from this folder.

`handoff` replays sends, receipts, pickups and reviews into that same store and makes digested receipts of what it accepted.
See [handoff](docs/handoff.md), or run `python examples/handoff/demo.py` from this folder.

## Pack the context of a change

`context pack --module DIR --base DIR` lists what changed in a module, the exact lines to read and which tests to look at
first. It runs nothing, and the whole suite still has to be run. See [context](docs/context.md).

## Tests

From this folder: `python -B -m unittest discover -s tests`. Test files are independent and can run in parallel.
One test needs a private team-check file that is not part of this repository; it is skipped unless
`FLEET_PATH_TEAM_CHECK` names that file.

## State

This repository is source only. It installs and schedules nothing, nothing here is live, and all examples are made up.
No licence has been granted yet; see [NOTICE](NOTICE.md). What was reviewed and what is not verified is in
[STATUS](STATUS.md); what was changed for publication is in [PROVENANCE](PROVENANCE.md).
