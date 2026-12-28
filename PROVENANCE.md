# Provenance

This repository was made from one reviewed release of `fleet-ai`: 110 files, source digest
`147cf2c0118be551b943ecee6738b34734f3171be4d13938a30cda538fe1cf0b`.

The digest is the sha256 of the lines `<sha256 of file>  <relative path>`, one per file, sorted by path, each ending
with a line feed. Compiled Python caches are left out. The source digest was recomputed before copying and matched.

The first export of this repository was made from an earlier release, source digest
`b02492be00804751d35b6c1f264c88f3c4d4bf53cbd6c225f6e45130f170b15a`. Between the two releases 17 files changed, none
was added and none was removed: `docs/coverage.md`, `docs/handoff.md`, `docs/normalize.md`, `src/fleet_ai/cli.py`,
`src/fleet_ai/commands/continuity.py`, `src/fleet_ai/commands/coverage.py`, `src/fleet_ai/commands/handoff.py`,
`src/fleet_ai/commands/normalize.py`, `src/fleet_ai/readers.py`, `tests/test_cli.py`, `tests/test_coverage.py`,
`tests/test_coverage_detached.py`, `tests/test_coverage_reference.py`, `tests/test_handoff_replay.py`,
`tests/test_normalize.py`, `tests/test_publish.py` and `tests/test_readers.py`. What they change is in
[STATUS](STATUS.md).

## Changed files

Thirteen of the 110 files were edited so that nothing private is published. The other 97 are byte for byte the reviewed
files. No file of the release was left out. Behaviour is meant to be identical. Two files under `src/` were touched,
each by one comment line. Four test files and one example script had names or made-up strings changed, as listed below.
The other six edited files are documentation and `module.toml`.

The edits are the same as in the first export, applied again to the new release, plus the two marked "New in this
export". Seven of the thirteen files are byte for byte what the first export published.

No digest of an original, unedited file is published here, because it would let a reader test guesses of the removed
words.

| File | Reason | New sha256 |
| --- | --- | --- |
| `README.md` | Run instructions and tested platform stated; the note on the optional private test made neutral; the state paragraph now points to NOTICE, STATUS and PROVENANCE. | `4ee12f0fc33ec49ee2ee82adad2090918170abcbd954aa49209ab592bfef271b` |
| `docs/continuity.md` | Removed a private issue reference, private repository paths, tool and file names and a private commit id; replaced with neutral wording. | `013138ec42ca1421def148ec47dda37fc2b2ddad91ecf068896765da629bbbce` |
| `docs/coverage.md` | Replaced an internal tool name with neutral wording. The file itself changed since the first export. | `575b99b6baf2cae88edab4f54a9781fecfd412de70431ddd22061dbea3af4f1e` |
| `docs/handoff.md` | Replaced an internal system name with neutral wording (two places). The file itself changed since the first export. | `17844738b50e2e43b1d5b59877527d7957a7a3764b3c896fbf7c0f2c1409471d` |
| `docs/normalize.md` | Replaced an internal system name with neutral wording. The file itself changed since the first export. | `8123960fed4196725899c35753f4603b44bfcd4147a4b5d18deb9895e7e00364` |
| `examples/normalize/synthetic.py` | One constant was named after a real organisation; renamed (two places). Output unchanged. | `d48179a2dabb8b8de672b5733338c901af2e9f7261bb29450aebfddff9cad43a` |
| `module.toml` | Owner's name replaced by a neutral word; the optional path entry for a private file renamed. | `bbf19c399eadfdada61c929980399b95422096060c1492237cccbfc1815ba231` |
| `src/fleet_ai/commands/handoff.py` | One comment line: internal system name replaced. No code changed by the edit; the parsed program is identical. The file itself changed since the first export. | `680a6a37cc78557262d88202b4739ed72083e5313671188f9944870c1fd8a1ba` |
| `src/fleet_ai/commands/normalize.py` | New in this export. One comment line: a made-up label that was also the name of a real company replaced. No code changed; the parsed program is identical. | `7b33da34141901e4496d4466a993e7ce6779b0207b4db33113407584cc5514ab` |
| `tests/test_handoff.py` | A made-up path in a refused-input case no longer looks like a home folder. Still refused for the same reason. | `67fdaa2a2cd16f2311976b6abc571e34deb822169210f991e8d8ef49680f4a09` |
| `tests/test_handoff_reduce.py` | The made-up canary path no longer looks like a home folder. The test still checks that it never leaks. | `7c526456f816ab57679ff1b331ab6dffe9a98b73c2558fa5b839f3bf5539f4dd` |
| `tests/test_normalize.py` | One docstring named a real organisation; one made-up facet key carried an internal name (two places). New in this export: four made-up ordinary labels that were also names of real companies were replaced by made-up ones that take the same path through the rules. Test data only; the assertions are the same. | `bbfe3df5063fea7e255f8dd350595d1f3d7c4a5e935ee338d6d3aad6d0973e63` |
| `tests/test_reuse.py` | Test and its setting changed together: the environment variable for one optional private file is now `FLEET_PATH_TEAM_CHECK`, and a comment naming a person was replaced. The test is skipped unless that variable is set, as before. | `bc85294fe32cb40e1bc452f88fca66fa00850cd423ceac797aea79bbad4f2624` |

## Added files

| File | Purpose | sha256 |
| --- | --- | --- |
| `.gitignore` | Keeps compiled Python caches out. | `862263fa1f46c20f0d1e4dac5ffcc75abd55c08211b2c3864c5f8764b9d87793` |
| `NOTICE.md` | States that no licence has been granted. | `467354412bd74c84918e9a5bd112b787249a6ec41a17b9d2445c972249c25afa` |
| `STATUS.md` | What was reviewed, what is not verified, and what is still open. | `50ccd1cd5a6ad9c1a356de2b5df7fbb10e19b4affb5365f60c9372c74f8ce792` |
| `PROVENANCE.md` | This file. | not listed: a file cannot hold its own digest |

## Tests after the edits

The full suite was run on this edited copy, on Linux with Python 3.12, under a hard memory limit: 373 tests, 1 skipped,
none failing. That is the same count as the source release. It includes the test files of every file that differs from
the first export.

## Not from the reviewed release

`README.md` was edited, and `NOTICE.md`, `STATUS.md`, `PROVENANCE.md` and `.gitignore` were written for publication.
They were not part of the independent review.
