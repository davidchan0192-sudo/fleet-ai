# Rehearse a module release

`release` checks one module release, plays it through a local folder and asks the result what it serves. It is a
rehearsal: it reaches no real target, and every receipt says `"live": false` with `live_receipt` null.

Work from `src`. The example is made up.

```sh
A="--profile ../examples/release/profile.json --guide ../examples/release/guide.json"
python -B -E -S -m fleet_ai release plan $A                            # writes nothing
python -B -E -S -m fleet_ai release start $A --store FOLDER --apply    # an empty folder of its own
python -B -E -S -m fleet_ai release rehearse $A --store FOLDER --apply
python -B -E -S -m fleet_ai release readback $A --store FOLDER
python -B -E -S -m fleet_ai release inverse $A --store FOLDER --apply  # back to the previous release
```

## The profile

| Field | Meaning |
| --- | --- |
| `module`, `target`, `route` | Must match the module's entry in the guide. This tool carries out only `local-rehearsal`. |
| `change` | The intended change, in words. |
| `batch`, `readers`, `base` | The rows, the surfaces and the starting content, relative to the profile. |
| `approval` | `revision` (the digest over the exact batch and readers files), `verdict` and the review's `ref`. |
| `pre`, `post` | The content hash before and after. |
| `affected` | Exactly the surfaces this release rebuilds, all of them surfaces of this module. |
| `readback` | For each affected surface, a look-up and the value a reader should find. |

When a claim is wrong, the run stops before any write with one reason code. `details` shows what the profile named and
what was found, so `plan` also helps to fill a profile in. The approval is taken as stated: this tool does not verify who gave it.

## What is rebuilt

A surface is reused only when four digests equal those recorded at its last good readback: its input rows, the exporter's code,
the row schema and its settings. That record is withdrawn before a surface is moved and written again only after its readback. So a surface that an interrupted run
left in between is shown as `not_read_back`, and a different next release must name and rebuild it.
A reused surface is not opened at all, so later damage to its files is not noticed.
`rehearse --apply --full` rebuilds every surface.

## After an interruption

Run the same command again. From any crash point, repeating the command finishes the release: with the same files and the same
version of this tool, `start`, `rehearse` (with or without `--full`) and `inverse` each end as an uninterrupted run would,
with one release made. A fault that lasts, such as a full disk, must be corrected first.

It reads the release files first:

| Found | Then |
| --- | --- |
| The content from before | The release is made, once. |
| This release | No second release; only affected surfaces that do not serve it yet are built, and any other surface that is `not_read_back`. |
| A later release, or this one reversed | `SUPERSEDED` or `ALREADY_REVERSED`; nothing is written. |
| Neither, after an earlier attempt | `OUTCOME_UNKNOWN`; it is not tried again until a person has looked. |

An interrupted `--full` can leave a surface the profile does not name as `not_read_back`. The next `rehearse` of that release, in
either mode, brings it up and lists it under `delta.repaired`, apart from `delta.surfaces`. Before a release is committed there is
no such allowance: the profile must name every surface that differs.

If the note of a commit is damaged, a resume stops with `COMMIT_NOTE_UNREADABLE`; `inverse` still works.

One revision cannot be named. If a release was committed but none of its surfaces moved, a next revision that returns exactly to
what they still serve affects no surface, and `affected` may not be empty. Finish or reverse the first release, then plan again.

A surface that cannot be written keeps its last good file. The way back is one new release holding the previous
release's rows, checked against `pre` first. It works out for itself which surfaces must move and ignores `affected`.
It returns rows, not surface settings: a change to the readers file stays in force.

`readback` asks only the surfaces the profile names, and only its questions. `served_sha256` identifies the whole file.

## The folder

Everything is written inside `--store`. A store in which a link stands in place of one of its own files or folders is refused with
`STORE_HAS_LINKS`; a link inside a surface's folder is replaced, never followed. A pointer may name only a file of its own surface.
This guards against leftovers and mistakes, not against someone who changes the folder while a run is writing.

## The guide

`examples/release/guide.json` is a made-up stand-in for the host's published module guide. A module whose `route` is null, or
that is not listed, is refused by name.
