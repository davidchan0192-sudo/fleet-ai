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

The work was done in five lanes, then three additions:

1. runtime receipts (`continuity`, `handoff`)
2. module release rehearsal and readback (`release`, readers)
3. context checks (`context`)
4. evidence normalization (`normalize`)
5. coverage and salvage (`coverage`, `salvage`)
6. a later change to lane 5: ranking from a detached, pinned input (`coverage detached`)
7. the reuse inventory (`reuse`)
8. five improvements to existing behaviour, delivered on 2026-12-29 (see "Delivered since the first export")

Each piece had one engineer and one independent reviewer who had not written it. Engineers and reviewers were AI coding
agents working under the owner's direction; this was not a human audit. The reviewer checked a sealed digest, tried to
break the change, and a piece was installed only after a PASS on that exact digest.

The reviewed release this repository was made from ran its full suite of 373 tests when it was installed: none failed
and 1 was skipped (it needs a private file). This repository is that release with the small text edits listed in
[PROVENANCE](PROVENANCE.md). The full suite was run again on this edited copy, on Linux with Python 3.12 under a hard
memory limit, with the same result: 373 tests, 1 skipped, none failing. Work on the tool goes on privately, so a later
release may exist that is not here; what is known to be under way is listed in "Work in progress, not included".

The first export of this repository was made from an earlier release (358 tests, 1 skipped).

## Delivered since the first export

Five improvements were reviewed and installed, one at a time, and are in this repository. None adds a command or a
dependency. All figures below were measured with made-up data on one shared, loaded two-core virtual machine, so the
spread is wide: read the ratios, not the absolute numbers.

**Reader pointers (the defect behind the incident below) are fixed.** `src/fleet_ai/readers.py` now opens only the
file name this tool itself writes for that reader, and only when it is a regular file and not a link. The pointer file
is read up to 65,536 bytes and must itself be a regular file. A pointer that cannot be used holds that one reader or is
repaired; the other readers still proceed.

| 53 tampered pointers, each in preview and in apply | Before | After |
| --- | --- | --- |
| Cases that opened a file outside the store | 30 | 0 |
| Runs that ended in an internal error or did not end | 10 | 0 |

A normal `publish rehearse` is not measurably slower (CPU time, median of 11: first run 423 ms before and 429 ms
after; repeat run 119 ms and 122 ms). The reviewer's own rerun of the repeat case gave a median 14 percent higher with
overlapping ranges, and judged it noise. Review: one round, 288 probe cases, 12 of 12 mutations caught by the tests.

**Commands start faster.** A call that names a command no longer parses the source of every other command file.

| Median start time | Before | After |
| --- | --- | --- |
| `delivery status` | 277 ms | 92 ms |
| `salvage next` | 256 ms | 83 ms |
| `evidence plan` | 185 ms | 68 ms |
| `normalize --help` | 298 ms | 123 ms |
| an unknown command | 159 ms | 46 ms |
| `--help` (the listing) | 171 ms | 176 ms |

Twenty alternating runs each. The listing still parses every file, by design. The salvage tests, which call the
command many times in one process, went from 89.5 s to 3.5 s. Output and exit codes are the same, except in three odd
cases about an unrelated command file: one that cannot be read, or a folder or dangling link named `*.py`, no longer
stops a named or unknown command; and a warning about an invalid escape in such a file is no longer printed.

**`coverage` confirms writes, names errors, and uses less memory.**

| | Before | After |
| --- | --- | --- |
| Rerun with `--apply` while the folder still cannot be flushed | `already_there` | `WRITE_UNCONFIRMED`; `already_there` only once confirmed |
| `--out` name too long, or its folder cannot be opened | internal error that printed a local path | `OUT_INVALID`, no path |
| `coverage queue`, open claim that fits no expected figure | no sign | `CLAIM_MATCHES_NOTHING_EXPECTED`, named in `delta.unmatched` |
| `coverage detached`, peak memory, first write (median of 5) | 268 MB | 162 MB |
| `coverage detached`, peak memory, rerun (median of 5) | 269 MB | 167 MB |

The memory figures are for 98,286 made-up figures. Results are byte for byte the same. CPU time went from about 8.6 s
to 7.2 s with overlapping ranges, so the claim is only "not slower". Review: one round, 700 seeded cases identical
apart from the new sign, 8 of 9 mutations caught.

**`normalize` holds more period wordings in row and column labels.** With `at_date`, a label that states a stretch of
time or another basis ("Annualised", "52wk", "Pro rata", "Since July", "1 July to 30 June", "Q3FY30") now holds the cell.

| | Before | After |
| --- | --- | --- |
| Missed, of the 116 period wordings in the tests | 104 | 7 |
| Wrongly held, of the 111 ordinary labels in the tests | 0 | 0 |
| Missed, of 127 wordings the reviewer wrote and the engineer had not seen | 84 | 24 |
| Newly held, of 94 ordinary labels the reviewer wrote | - | 8 |
| Slowest 20,000-character hostile label, median | 703 ms | 15 ms |

On unseen wordings the gain is 71 percent, less than on the list in the tests. Review: one round, 9 of 9 mutations of
the new rules caught.

**`handoff` names the right next action after a send to another seat.** One rule now decides whether a task waits for
a send: it must be the latest send to the reviewer of the revision in review. `handoff` and `continuity` both use it. A
send to another seat, recorded directly in `continuity`, no longer hides the send to the reviewer.

| | Before | After |
| --- | --- | --- |
| Review send expires after a send to another seat | "review this exact revision" (wrong) | "send this exact revision again" |
| Wrong next action, of the 2,277 cases in the reviewer's exhaustive check | 384 | 0 |
| Replay of 282 events, median of 10 | 4.86 s | 3.69 s |

The replay ranges overlap (2.68 to 6.93 s before, 2.84 to 6.71 s after), so no gain in speed is claimed. Most of the
time is the disk sync at each commit, which must stay. Sharing one connection halved CPU time but made another writer
wait longer, at most 7.67 s against 4.16 s, so it was left out. Next actions that were already stored wrongly are not
rewritten; the rule applies to events recorded from now on. Review: one round, no findings, 4 of 7 mutations of the new
rule caught by the tests. The three that are not caught are listed under "Known limits".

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

The defect behind it, a reader that followed the file name in a pointer without checking it, is fixed in this
repository (see "Delivered since the first export"). Two weaker spots of the same kind are still open and are being
worked on: `release` reads a served file by its own code, which still gives an internal error on very deeply nested
JSON and waits for ever on a named pipe; and a shown file with the right name is read without a size bound. Until
that work lands, do not point `release` or `publish rehearse` at a store folder that someone else can write to.

## Work in progress, not included

None of the following is in this repository. The list is as it stood when this copy was made; items on it may since
have been reviewed and installed privately.

- Reviewed and installed privately after this copy was made, not included: tests that notice if a guard in the
  `coverage` write path is removed.
- Assigned when this copy was made: tests that catch the three uncaught mutations of the new `handoff` rule, and a
  refusal of non-regular or oversized input files in `handoff` and `continuity`; a check of how `evidence`, `adapter`,
  `delivery`, `salvage`, `reuse` and the settings file treat hostile input files, with the same refusal; `release` and
  `publish` must refuse a file that is not a regular file and read at most a stated bound, and must name a repair that
  failed apart from those that worked; the period wordings in `normalize` that the reviewer still got through, and
  fewer wrong holds.
- Measured, nothing to change: whether the `context` pack's hint of where to look first names the test files that real
  changes edited or added. It did in 33 of 33 cases over 15 pairs of this tool's own releases and work trees (11
  distinct changes), so no code was changed.
- Queued: small notes on the reuse inventory.
- Held until the owner supplies real inputs: a real module guide, a real scanner export and a real extractor's output
  shape.

## Known limits

- `handoff`: the tests do not yet protect all of the new next-action rule. Three changes to it pass them: leaving out
  the comparison of digests, taking the first send where the last is meant, and taking any send where the last is
  meant. The reviewer's exhaustive check found the code itself right. A next action stored wrongly before this release
  stays as it is. The events file is read without a check that it is a regular file and without a size bound; how the
  other input files of `handoff` and `continuity` treat a hostile file has not been measured. No real named sender and
  recipient pair has been proven.
- `release` and `publish rehearse`: the module guide and profile in the examples are stand-ins. A real guide has not
  been seen. A tampered pointer no longer leads outside its folder, but: a served file that `release` reads itself can
  still give an internal error or hang, a shown file with the right name has no size bound, a forged pointer that
  agrees with a planted, correctly named regular file in the reader's own folder still counts as `already_there`, and
  where the pointer, a reader folder or the readers folder is a link the reader is held until a person removes the
  link. A pointer whose file name or digest is missing or of the wrong type is now repaired, where some were held before.
- `context`: it never leaves a test out. An earlier aim to run fewer tests was dropped, because narrowing could miss
  tests and saved nothing. The pack gives changes, exact lines, links and a hint of where to look first. It is not yet
  joined to any host check.
- `normalize`: the input shape was made for this tool; the mapping from a real upstream extractor is unverified.
  A wrong unit that nothing in the document contradicts is not caught. Period wordings in labels are matched against
  lists, in English only: seven wordings in the tests are still missed ("MAT June 2030", "Interim", "S1 2030",
  "Revenue to 30 June 2030", "PY", "29/30", "Season"), and so are others found in review, such as "July 1st to
  December 31st", "1/7-31/12", "HY1 2030", "28d", "WTD" and "MoM". The same words now also hold a cell when they are
  part of a name or a description, such as "60D battery" or "Term deposits, 4.5% p.a."; a decision naming the cell
  releases it.
- `coverage`: the input is the smallest shape the rules need, not a real scanner's export. Keys match letter by letter,
  so a claim spelled another way protects nothing; the queue now says so. In a folder that can be written but not
  listed, or on a disk that never confirms, every `--apply` rerun says `WRITE_UNCONFIRMED` and running again does not
  help. A NUL character in `--out` still gives an internal error, without a path. Memory of `coverage queue` is not
  lower (about 210 MB for 98,286 made-up figures); only `detached` is. One added check of `--out` has no test in this
  repository that fails without it.
- `reuse`: `clear` means the command found nothing open. It is not an approval and decides no licence question.

## Other work

Other work exists alongside this tool and is not part of this repository.

## Licence

None yet. See [NOTICE](NOTICE.md).
