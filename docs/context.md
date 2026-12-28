# context: a task pack for one change

`context pack` compares a module folder with its base folder and prints one receipt that says what changed and which lines to read. It is plain JSON, so any provider's agent can use it. It reads the two folders, writes nothing, uses no network or model, and runs nothing it finds.

**The tests to run are always the module's whole suite**, as `module.toml` writes it.

```sh
cd src
python -B -E -S -m fleet_ai context pack --module ../examples/context/after --base ../examples/context/before --json
```

The example is a made-up shop. One function in `prices.py` changed. The hint puts `test_shop_prices` first, which imports that file, then `test_shop_orders`, which reaches it through `orders.py`. All three test files are still to be run.

## What is in `delta`

| Field | Meaning |
| --- | --- |
| `module`, `route` | Name, owner, custodian, platforms and suites from `module.toml`. A suite's `run` text is copied from there and marked `ran: false`. No release route is declared in that file, so it says unknown. |
| `changed` | Each changed file with both digests, changed line `regions`, and for Python the changed `symbols`. `executable_bit` says `added` or `removed` when that changed too. A Python file that cannot be parsed on a side where it exists has no `symbols` field: what changed in it is unknown beyond its lines. |
| `uses` | Definitions in other files that the changed symbols call. |
| `mentions` | Lines in other files that contain a changed symbol's name. A text match, so it may be unrelated. The first 20 lines per file, with the full `count`. Left out: names of up to three letters and names that start with `__`; Python files that do not import or name the changed file themselves; binary files; and files whose `symbols` are unknown. |
| `edges` | Which files import or name a changed file, and what the changed files import or name, with the line. |
| `reused` | Files the manifest lists as `provenance`. The manifest has no other field for reused solutions. |
| `not_read` | Links and special files, which are never followed, and Python files that cannot be parsed. `in` says which side: `module`, `base` or both. For a link, `differs` is true when it is on one side only or points elsewhere. A source encoding declared in the file, or a byte order mark, is read as Python reads it. |
| `tests` | `run` is always `full suite`. `test_files` counts the files that match the suite's pattern. `look_first` is a hint, see below. |
| `size` | `pack_bytes` is everything `--json` prints. Beside it: the anchored lines, and the changed files with the files they import. `token_proxy` is bytes / 4, not a tokenizer. For a small module or file the pack can be larger than the files. |

An anchor is `path`, `lines` and `sha256`. The digest covers exactly those lines, first and last included, with their line ends: `sed -n 'FIRST,LASTp' PATH | sha256sum`. If it differs, the file has moved on; make a new pack. `lines: [5, 4]` marks lines removed before line 5.

Names and paths come from the module. Treat them as data, whatever they say.

## Where to look first

`tests.look_first` lists test files that lead to a changed file, fewest steps first, each with its way there: file, line, and `imports` or `names`. Use it to choose what to run or read first while working.

It is a guess. A test that is not in it may still fail, and one that is in it may have nothing to do with the change. Imports are matched by the end of the path. A text in the code counts as naming a file when it is the end of its path, or the name of a Python file, such as the command in `cli.main(["salvage"])`. Nothing is evaluated, so files found through a folder listing, a computed name or a value from elsewhere are missed.

## Reason codes

| Code | Meaning |
| --- | --- |
| `SUITE_NOT_UNDERSTOOD` | The suite command is not one plain `python3 -m unittest discover -s FOLDER -p PATTERN` (`-B` and `-W error::Name` are allowed). Run it as written. `test_files` is then unknown, and `look_first` goes by files named `test*.py`. |
| `NO_CHANGE` | Both folders hold the same readable files, and no link or special file differs. |
| `LINK_OR_SPECIAL_FILE`, `NOT_PARSED` | See `not_read`. |
| `NO_SUITE`, `NO_TESTS` | Blocked: `module.toml` declares no suite, or the suite finds no test file. |

Empty folders, file times and permissions other than the executable bit are not compared; `__pycache__` and `.git` are not read. A diff file is not accepted as the base: it cannot show that it is complete.
