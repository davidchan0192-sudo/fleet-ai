# Normalize: settle a shared fact once

A report prints its unit, currency, licence and reporting scope once, for hundreds of figures. `normalize` takes one
approved decision for each such fact, hands it to the cells it covers, and says plainly which cells it does not cover.

First slice, source only. It has only handled made-up data, and it does no text recognition.

## Run it

From `src`:

    python -B -m fleet_ai normalize records --input ../examples/normalize/input.json --json

Ten cells: 7 qualified, 3 held, 6 eligible. Add `--batch NEW.jsonl` to write the eligible rows, then:

    python -B -m fleet_ai publish preview --batch NEW.jsonl --live LIVE.json

`python ../examples/normalize/synthetic.py` measures the command on 1,724 made-up cells with known answers.
The input is described in `normalize --help`.

## What decides a fact

1. The narrowest approved decision: named cells, then table with column, then table or column, then the document.
2. Two decisions at that level that differ are a conflict. The cell is held; a wider decision does not break the tie.
3. A decision without evidence, or with a wildcard, blocks. It does not fall back to a wider one.
4. `stated` is what the source prints beside this cell. If it differs from the decision, the cell is held (`DIFFERS`). So
   are the silent cells of its table that inherit something else than what is printed there (`MIXED`), whatever level their
   fact came from: document, column, table, or table with column.
   What is printed counts even when the cell that prints it is unmapped, wrongly mapped, raw or held.
5. Settling only the cells that print it does not release the silent ones: nobody has spoken for them. For a unit, only a
   decision naming those cells does, or a wide decision that says what is printed. For the other facts, a table or column
   decision that agrees with the print also draws the line, as with a "restated" column beside an original one.
   Two things raise no doubt about a unit: a bare "number" or "per cent" beside another kind of unit, which speaks for its own
   line only; and a cell that prints its own unit, in agreement with its decision, is not silent.
6. An `exceptions` entry blocks its fact until a decision names that cell. An exception on `value` always holds the cell:
   correct the cell itself.

Each supplied fact says `from` (one decision), `level`, `agrees` for others that say the same, and `overrides` for wider ones that differ. The evidence
text stands once, under `delta.decisions`.

## Parts that travel together

- **Licence and reuse.** Only an exact licence from the `LICENCE` list in `normalize.py` qualifies a cell: Creative Commons
  with its version, CC0, OGL, ODbL, ODC-By, PDDL, or "All rights reserved". Anything else is held. Only `reuse: granted` in
  the same decision makes it eligible, and never for "All rights reserved".
- **Unit and scale.** The number is multiplied only by the scale in that decision. The printed text, number and unit stay in
  `original`. The unit is `currency`, `count` or `percent`. The printed text must be fully understood and name the same scale:
  `$'000`, `$000,000`, `AUD m`, `$ million`, `per cent`. Any other spelling, such as `$ (millions)`, is held.
- **Currency** must fit the printed unit. A code or a sign such as `US$` or `€` names its own; `£` fits GBP, FKP, GIP and SHP;
  `¥` fits JPY and CNY. A plain `$` fits any dollar currency (`DOLLARS` in the code) and no other: which dollar it is rests
  on the currency decision and its evidence.
- **Period** has the printed label and real dates. One period cannot cover two columns. Without a start the length is unknown
  and the cell is held, unless the decision says `at_date: true`, for a balance on one day.
  Then the printed period must be one written-out day equal to `end`, alone or after "at", "as at", "as of", "on", "balance at"
  or "position at", such as "At 30 June 2030" or "2030-06-30". Anything else is held, also "2030" and "6/7/2030", which could be
  two days. A row or column label that states a stretch of time or another basis holds the cell too, until a decision names that
  cell: "Due within one year", "2029-30", "Annualised", "52wk", "Pro rata", "Since July", "1 July to 30 June", "Q3FY30".
- **Notation** says how numbers are printed, whether brackets mean negative, and what each mark means. Without it a dash or
  bracket is not read. A blank is never zero, and a mark never contains a digit. A printed number has at most 1,000 characters.

## Three states, and eligibility

| | Meaning |
|---|---|
| raw | nothing approved speaks for the cell yet |
| held | something does, but at least one fact is unknown; each has a reason and a next action |
| qualified | every fact is supported; it becomes an entry in `annual_records` |
| eligible | separate, only for qualified: accepted review, reuse granted, a number, a year long or a balance on one day, no repeat |

`annual_records[]` has the publisher's fields under `row`, and `kind`, `basis`, `edition`, `original`, `facts` and your own
`facets` beside it. New information goes beside `row`, so the publisher's shape does not change.

The publisher has no field for the basis. It is written into `locator`, and when the original and restated figure would share
one publisher key, neither is eligible. When cells give the same figure, the eligible one with the lowest id goes, whatever
the input order; the others name it in `same_as`.

## Limits

- Unknown licences and unit spellings are held on purpose, also genuine ones such as `employees`. Adding one is a reviewed code change, not a setting.
- Row and column labels are free text, checked against a list of wordings (`DURATION` and `STRETCH`). A stretch of time worded in
  any other way is missed there: with `at_date` such a cell is taken as a balance on the day the decision names. Known to be
  missed: "Interim", "Season", "Summer term", "Hourly", "Cumulative", "MAT", "PY", "YE June 2030", "S1 2030", "M9 2030", a bare
  "29/30" or "Jul/Jun", "p.a." before another word, languages other than English, and one end of a stretch anywhere but at the
  start of the label ("Revenue to 30 June 2030"; "Restricted until June 2032" is a balance).
- The same words hold a cell when they are part of a name or a description: "Half-price sales", "Monthly donors", "Weeks Ltd",
  "FY Holdings", "March-April Partnership". A decision naming the cell settles it.
- Cells are compared within one named table. A cell with no table raises no doubt for the cells of a named table, nor they for it.
- A wrong unit that nothing in the file contradicts is not caught. A wrong wide decision reaches every cell it covers.
- `stated` is compared letter by letter, so `$000` and `$'000` differ and are held.
- Mapping a row to a measure, and naming cells in a cell-level decision, happen before this command.
- One figure printed twice with different rounding counts as two values and is held.
- The caller says which decisions are approved and which reviews accepted. The command does not authenticate them.
- The input shape was made for this slice. How the real upstream extractor's output maps to it is unverified.
