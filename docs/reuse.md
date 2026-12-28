# reuse inventory

Before something new is written: what is already here that does it, and what is still open about each option?

```sh
python -B -E -S -m fleet_ai reuse inventory --manifest ../examples/reuse/manifest.json --root ../examples/reuse/files --json
```

The owner writes the manifest. The command checks it against ordinary files below `--root` and prints one receipt. It takes
invented fixtures only (`"source": "synthetic"`). It runs, imports, copies, fetches and writes nothing, and never decides a
licence question: `legal_decision` is always null. The upstream facts are the owner's; no upstream is contacted.

## Manifest

Exactly these fields; anything missing, extra or repeated is refused. Write `"unknown"`, in small letters, where the
table allows it and the fact is not known. A file or function that is really called `unknown` cannot be listed.

| Field | Content |
| --- | --- |
| `schema_version`, `source`, `owner` | `"1"`, `"synthetic"`, one line of text |
| `need` | `capabilities` (names), `language`, `platform`; none can be `"unknown"` |
| `solutions` | at most 500, each with the fields below |
| `id` | a name used once |
| `capabilities` | names, matched to the need letter by letter |
| `languages`, `platforms` | names, `["any"]`, or `"unknown"` |
| `local` | `file` (path below `--root`), `function` (`name` or `Class.method`), `sha256` of the file, each or `"unknown"`; or null |
| `upstream` | `url` (plain https, no sign-in or query), and `revision` (full id), `file` and `sha256` of that file, each or `"unknown"`; null for own work; or `"unknown"` as a whole |
| `licence` | `spdx` (an SPDX expression, or `"unknown"`) and `evidence` (`file` and `sha256` of a file below `--root` with an SPDX line, or `"unknown"`) |
| `attribution` | who to credit, or `"unknown"` |
| `use` | `own`, `as_is`, `adapted`, `reference` or `"unknown"` |

`own` goes with upstream null; any other use needs an upstream or `"unknown"`.

## Order

A solution whose local file was found always comes before one without. Then: nothing open, facts missing, something to settle;
then the most capabilities covered, the fewest flags, and the id. `reasons` says why. Because of the first rule a local
solution can rank first although it must not be used yet, so read `state`. The `next_action` of the receipt is about the first
solution without a `stop` flag.

`gaps` lists each needed capability that no solution covers, or that only solutions with a `stop` flag cover. `not_matching`
lists the flags of solutions that cover none of the need. The status is `blocked` when no solution can be looked at further.

## Flags

A flag ends with its place, for example `HASH_STALE:local`.

| State | Flags |
| --- | --- |
| `stop`: settle first | `SCOPE_UNSUPPORTED`, `FILE_MISSING`, `FILE_REFUSED`, `FUNCTION_MISSING`, `HASH_STALE`, `HASH_BAD`, `PIN_NOT_EXACT`, `PIN_CONFLICT`, `HASH_CONFLICT`, `NOT_AS_IS`, `LICENCE_DIFFERS` |
| `ask`: a fact is missing | `DUPLICATE`, `LICENCE_UNKNOWN`, `SPDX_NOT_VALID`, `SPDX_UNCLEAR`, `SPDX_UNPROVEN`, `UPSTREAM_UNKNOWN`, `FILE_UNKNOWN`, `PIN_UNKNOWN`, `HASH_UNKNOWN`, `SCOPE_UNKNOWN`, `FUNCTION_UNKNOWN`, `FUNCTION_UNCHECKED`, `ATTRIBUTION_UNKNOWN`, `USE_UNKNOWN` |

- **Duplicate:** the same file and function; the same function name in files with the same bytes; the same function text in two
  files; or, when one of the two has no local file, the same upstream file by address or by sha256. `same_as` shows at most 10 ids
  and `same_as_count` the number.
- **Pins:** one upstream repository with two different revisions written down is a conflict, also when one is a branch or a short id.
  A full id in capitals is the same revision.
  One upstream file at one revision with two full hashes is a conflict too; a hash that is not full takes no part. The address is compared without `.git` and without regard to capitals in the host name.
- **Licence:** `NOASSERTION` and `NONE` count as unknown. `spdx_lines` counts the SPDX lines in the local file and the evidence file:
  the `same` expression as the manifest, an `other` one, or `unclear`. Order, capitals and needless brackets make no difference.
  The lines are not repeated; open the file to read them.

## Limits

- `clear` means that this command found nothing open. It is not an approval, and not a statement about the licence.
- An SPDX expression may have 300 characters and 20 opening brackets. It is checked for its form, not against the official list of licences.
- Functions are found only in Python files of at most 512 KiB, at the top level, in classes, and in `if`, `try`, `with`, loops and `match`.
  Of several with one name the last in the file counts, and a method counts only in its class as last defined. Names set in other ways, such as by assignment or import, are not found.
- The same work written differently is not recognised as a duplicate.
- A listed file is refused when a link is on its way below `--root`. `--root` and the manifest may themselves be links. The way is
  checked before a file is opened and again before it is read; a program that swaps files in between on purpose, and back, is not ruled out.
- Files can change after they are read. Compare `sha256` again before use.
