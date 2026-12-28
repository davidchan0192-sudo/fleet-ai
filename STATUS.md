# Status

Written 2026-12-29 for engineers who want to know what this repository is, how far it was checked, and what is
missing. Everything here was built and tested with made-up data. Nothing in it is live, and none of it has run on real data.

## What the tool does

`fleet-ai` is a set of twelve offline commands. Each reads files you name and prints one receipt (see the README).
It needs Python 3.11 or newer and only the standard library.

| Command | What it does |
| --- | --- |
| `evidence` | Shows which cells a document decision would clear and which stay held. |
| `publish` | Previews what a batch would change against a snapshot; `rehearse` models reader versions in a local folder. |
| `delivery` | Works out the state of each task from supplied events. It visits no page. |
| `salvage` | Ranks saved work by how much it would still add. |
| `adapter` | Checks CSV values against a mapping that pins the file by digest. |
| `normalize` | Hands one approved fact (unit, currency, licence, period) to the cells it covers and holds the rest. |
| `coverage` | Lists which saved work and which new sources would still add figures; `detached` checks a pinned export first. |
| `release` | Rehearses a module release in a local folder, reads it back, and can reverse it. |
| `reuse` | Checks an owner-written manifest of existing solutions against local files and ranks them. |
| `continuity` | Keeps a task's reviewed revision, claim and next step in one SQLite file when work moves to another profile. |
| `handoff` | Replays send, receipt, pickup and review events into that store and makes digested receipts. |
| `context` | Compares a module folder with its base and lists the changes, exact lines and tests to look at first. |

## What was built and reviewed

The work was done in five lanes, then two additions:

1. runtime receipts (`continuity`, `handoff`)
2. module release rehearsal and readback (`release`, readers)
3. context checks (`context`)
4. evidence normalization (`normalize`)
5. coverage and salvage (`coverage`, `salvage`)
6. a later change to lane 5: ranking from a detached, pinned input (`coverage detached`)
7. the reuse inventory (`reuse`)

Each piece had one engineer and one independent reviewer who had not written it. Engineers and reviewers were AI coding
agents working under the owner's direction; this was not a human audit. The reviewer checked a sealed digest, tried to
break the change, and a piece was installed only after a PASS on that exact digest.

The installed, reviewed release passed its full suite: 358 tests passed, 1 skipped (the skipped test needs a private
file). This repository is that release with the small text edits listed in [PROVENANCE](PROVENANCE.md). After those
edits only the tests of the touched files and `test_cli` were run again (114 passed, 1 skipped). The full suite was
not run again on this edited copy.

## What is not verified

- Windows. The code tries to be portable, but no test has run there.
- Any Python version other than 3.12. 3.11 is the stated minimum and is untested.
- Any live or real data. Every input so far was made up. No real profile, session, message, export, page or release
  has passed through these commands.
- Copies on any other machine. Only the one installed release on one Linux machine was reviewed; nobody has checked
  that a copy elsewhere matches it.
- Licences of the upstream projects named in `docs/continuity.md`. They were recorded at design time and not rechecked.
  No upstream code was copied.
- Who supplied an input. The commands check form and consistency. Digests detect change; they are not signatures.

## Incident of 2026-12-28

During review, a probe pointed a reader pointer at an endless device file. The old reader code read it without any
bound. The virtual machine ran out of memory and the working session was stopped for about seven hours. No installed
file was damaged.

Since then every probe, test and benchmark runs under a hard memory limit, so a runaway process fails alone.

The underlying defect is still in this repository: the reader code follows the file name in a pointer without checking
it (`src/fleet_ai/readers.py`, used by `publish rehearse` and `release`). A fix is in review and is NOT in this export.
Until it lands, do not point these commands at a store folder that someone else can write to.

## Work in progress, not included

Five improvement loops are open. Each improves existing behaviour only: no new commands, features or dependencies.
None has been delivered, and none is in this repository.

1. Startup: a normal command call should not parse the source of every other command.
2. Reader pointers: a tampered pointer must never lead outside its folder (the incident above).
3. Coverage: confirm the write on a rerun, named errors without local paths for a bad output name, a sign for a
   reservation that matches nothing, and less memory.
4. Handoff: one rule for the next action after an expired send, and a faster replay if there is avoidable work.
5. Normalize: hold period wordings in row and column labels that are missed today.

Queued after these: clearer names in the release receipt, the time and size of the context pack, and a mutation check
of guards in the detached write that have no test yet.

## Known limits

- `handoff`: a send to another seat recorded directly in `continuity` can leave the wrong next action after a later
  `expired` event. No real named sender and recipient pair has been proven.
- `release` and `publish rehearse`: the module guide and profile in the examples are stand-ins. A real guide has not
  been seen. The pointer defect described above applies.
- `context`: it never leaves a test out. An earlier aim to run fewer tests was dropped, because narrowing could miss
  tests and saved nothing. The pack gives changes, exact lines, links and a hint of where to look first. It is not yet
  joined to any host check.
- `normalize`: the input shape was made for this tool; the mapping from a real upstream extractor is unverified.
  A wrong unit that nothing in the document contradicts is not caught. Unusual period wording in labels is missed.
- `coverage`: the input is the smallest shape the rules need, not a real scanner's export. Keys match letter by letter,
  and `coverage queue` gives no warning for a reservation that matches nothing (`detached` does). After
  `WRITE_UNCONFIRMED` a rerun does not confirm the flush. A bad `--out` path gives an internal error. Peak memory was
  267 MB for 98,286 made-up figures.
- `reuse`: `clear` means the command found nothing open. It is not an approval and decides no licence question.

## Other work

Other work exists alongside this tool and is not part of this repository.

## Licence

None yet. See [NOTICE](NOTICE.md).
