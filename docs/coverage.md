# Coverage: a work queue of figures still missing

`coverage queue` reads two JSON files and prints which saved work, and then which new sources, would still add figures
to one generation. It claims nothing and writes nothing. `python -m fleet_ai coverage --help` lists every field.

From `src`, with the made-up example:

    python -B -E -S -m fleet_ai coverage queue --extract ../examples/coverage/extract.json
        --retained ../examples/coverage/retained.json --generation example-gen-2 --json

Expect three claimable items (`batch-2`, `batch-1`, `source-1`) adding 2, 1 and 2 figures, and five held ones.

## Reading the queue

Claimable items come first, best first, then held ones. A candidate can appear in both: the figures that are safe to
take, and one held item for each reason. Every item lists its exact keys.

| Field | Meaning |
|---|---|
| `state`, `reason`, `next_action` | claimable or held, why, and what to do |
| `expected_new`, `score` | figures only this item adds, given the items above it; and the value it was ranked by |
| `idempotency_key` | the same for the same generation, candidate revision and keys, whatever the input order. `null` when held |

`counts.expected_new` covers the whole queue, also what `--limit` hides, and equals the number of different keys offered.
`counts.missing` splits every missing figure into offered, held and no candidate. Null keys are counted separately.
An open claim that fits no expected figure protects none of them; often a name is spelled another way. Then the reason
`CLAIM_MATCHES_NOTHING_EXPECTED` is there and `delta.unmatched.claims` names the claims.

**A claim changes the queue.** The idempotency key stops the same claim from being made twice. It does not stop two
different claims from overlapping when the queue was read at two moments. A claimer must record the keys as a claim and
take a new extract before trusting the rest of the queue.

## Rules

- **Live, reserved, reviewed and not wanted** are decided by `salvage` itself, not by a copy. Every open claim holds work,
  also one of your own. Figures accepted but not yet on a page belong in `live` too, so nobody collects them again.
- **Null:** a null in a key matches nothing, not even another null. In plain SQL an anti join would return such a row as
  new work, so it is held as `NULL_KEY` instead. A null unit is a unit mismatch.
- **Generation:** `--generation` must equal the extract's, or the run is blocked. A candidate built on another
  generation, or on an unknown one, is held.
- **Denominator:** the figures expected for one target. The command prints a sha256 of that exact list, so a swap that
  keeps the count is noticed too. A candidate carries the sha256 it was built on. Only the changed target is held. If the
  extract's own count disagrees with its list, that target is held until there is a new extract.
- **Order:** salvage before new sources. Then the sum of subject weight x target weight over the new figures, times the
  ease of the source. Ties: more figures, reviewed first, id. All weights come from the extract; a missing one holds the figure.

## From a detached export

`coverage detached` ranks the same two files when a manifest pins them, all of it, with no `--limit`. Use it when the
export was made somewhere else. The manifest sits beside the files and is read first. With the made-up example:

    python -B -E -S -m fleet_ai coverage detached --manifest ../examples/coverage/manifest.json
        --generation example-gen-2 --ledger made-up-ledger-1 --index made-up-index-1 --schema made-up-schema-1
        --mapping made-up-mapping-1 --out last-good.json --apply --json

- **You name the generation and the four versions yourself,** so a manifest cannot vouch for itself. Do not copy them from
  the manifest. Whoever writes the manifest can still make false files and pins agree; this is a check, not a signature.
- **One reason for each refusal:** `..._MISSING` or `..._MISMATCH` for `GENERATION`, `LEDGER_VERSION` (`INDEX`, `SCHEMA`,
  `MAPPING`), `EXTRACT_DIGEST` (`RETAINED`), `LIVE_COUNT` (one for each list), `KEY_SET`; also `EXTRACT_TRUNCATED`,
  `EXTRACT_SIZE_MISMATCH`, `EXTRACT_FILE_MISSING` and `EXTRACT_GENERATION_MISMATCH`. Nothing is ranked before all of it fits.
- **`keys_sha256`** is the sha256 of the JSON object `{"candidates": {id: keys}, "expected": keys, "live": keys}` without
  spaces, ASCII only, names sorted. A key is `[subject_ref, target_id, period_end]`. Keep repeats and nulls. Sort each list
  of keys by the JSON text of the key, written with `, ` between its parts.
- **Files are read once.** The bytes that are hashed are the bytes that are used. Do not let a tool change their line endings.
- **`delta.unmatched`** names live figures and open claims that fit no expected figure, because names are compared letter by
  letter. The run goes on, with `LIVE_MATCHES_NOTHING_EXPECTED` or `CLAIM_MATCHES_NOTHING_EXPECTED` as a visible reason.

### The last good result

Without `--out` the whole result is in the receipt. With `--out` it is compared with that file; only `--apply` writes.

- It is written beside the file, flushed and renamed, so a kill or a full disk leaves the old file or the whole new one.
  Two small names belong to it: `.NAME.part`, removed by the next run, and `.NAME.lock`, an empty file that stays.
- The bytes depend only on the content, not on the order of rows, so a rerun changes nothing (`already_there`).
- **A generation never changes.** The same name with other content, a new review or claim included, is `GENERATION_REUSED`:
  a new export needs a new generation name. Names have no order, so the command cannot tell that one is older than the last;
  that is decided by the generation you name.
- A file that is not a whole result is `LAST_GOOD_DAMAGED` and is left for you to look at. A link or an input is refused.
- `WRITE_UNCONFIRMED` means that the new file is in place but the disk did not confirm the rename. Run again with
  `--apply`: that asks the disk again, and `already_there` then means confirmed. Without `--apply` nothing is confirmed.
- `OUT_INVALID` means that `--out` cannot be used: no such folder, a folder that cannot be opened, or a name too long for
  the system. The two small names need room as well.

## What is not known

The real upstream scanner's output was not available. The input above is the smallest shape these rules need, not that
scanner's format. Whoever has the scanner must confirm where each part comes from, in particular the generation a
retained key was built on, its unit, its denominator, and the weights. Work without a known generation is held, so older
retained keys count as zero until they are checked again. No real yield has been measured.
