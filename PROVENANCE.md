# Provenance

This repository was made from one reviewed release of `fleet-ai`: 110 files, source digest
`b02492be00804751d35b6c1f264c88f3c4d4bf53cbd6c225f6e45130f170b15a`.

The digest is the sha256 of the lines `<sha256 of file>  <relative path>`, one per file, sorted by path, each ending
with a line feed. Compiled Python caches are left out. The source digest was recomputed before copying and matched.

## Changed files

Twelve of the 110 files were edited so that nothing private is published. The other 98 are byte for byte the reviewed
files. No file of the release was left out. Behaviour is meant to be identical. One file under `src/` was touched, by
one comment line. Four test files and one example script had names or made-up strings changed, as listed below. The
other six edited files are documentation and `module.toml`.

No digest of an original, unedited file is published here, because it would let a reader test guesses of the removed
words.

| File | Reason | New sha256 |
| --- | --- | --- |
| `README.md` | Run instructions and tested platform stated; the note on the optional private test made neutral; the state paragraph now points to NOTICE, STATUS and PROVENANCE. | `4ee12f0fc33ec49ee2ee82adad2090918170abcbd954aa49209ab592bfef271b` |
| `docs/continuity.md` | Removed a private issue reference, private repository paths, tool and file names and a private commit id; replaced with neutral wording. | `013138ec42ca1421def148ec47dda37fc2b2ddad91ecf068896765da629bbbce` |
| `docs/coverage.md` | Replaced an internal tool name with neutral wording. | `a8ef62f5d656f56f26f0a42862cc5a8b1efe0ac0631460a7990eef7ac43f531c` |
| `docs/handoff.md` | Replaced an internal system name with neutral wording (two places). | `aaff308cd0cbef22b874143addcacae415bc170c8df397605ee73c827cafffaa` |
| `docs/normalize.md` | Replaced an internal system name with neutral wording. | `fefd8e98d4ca6e3ef12a00f940e8c23d180fe0598a96892df56e6cdee39f139d` |
| `examples/normalize/synthetic.py` | One constant was named after a real organisation; renamed (two places). Output unchanged. | `d48179a2dabb8b8de672b5733338c901af2e9f7261bb29450aebfddff9cad43a` |
| `module.toml` | Owner's name replaced by a neutral word; the optional path entry for a private file renamed. | `bbf19c399eadfdada61c929980399b95422096060c1492237cccbfc1815ba231` |
| `src/fleet_ai/commands/handoff.py` | One comment line: internal system name replaced. No code changed. | `45143230170a4dab001d1299f1d4a05998442b87ba9658455b5f0fddd61aaf69` |
| `tests/test_handoff.py` | A made-up path in a refused-input case no longer looks like a home folder. Still refused for the same reason. | `67fdaa2a2cd16f2311976b6abc571e34deb822169210f991e8d8ef49680f4a09` |
| `tests/test_handoff_reduce.py` | The made-up canary path no longer looks like a home folder. The test still checks that it never leaks. | `7c526456f816ab57679ff1b331ab6dffe9a98b73c2558fa5b839f3bf5539f4dd` |
| `tests/test_normalize.py` | One docstring named a real organisation; one made-up facet key carried an internal name (two places). Test data only; the assertions are the same. | `ca971fee7f4fae88b0eae2e2d6e54c6bc4c623a8b50751ee43521d23d5220c4d` |
| `tests/test_reuse.py` | Test and its setting changed together: the environment variable for one optional private file is now `FLEET_PATH_TEAM_CHECK`, and a comment naming a person was replaced. The test is skipped unless that variable is set, as before. | `bc85294fe32cb40e1bc452f88fca66fa00850cd423ceac797aea79bbad4f2624` |

## Added files

| File | Purpose | sha256 |
| --- | --- | --- |
| `.gitignore` | Keeps compiled Python caches out. | `862263fa1f46c20f0d1e4dac5ffcc75abd55c08211b2c3864c5f8764b9d87793` |
| `NOTICE.md` | States that no licence has been granted. | `467354412bd74c84918e9a5bd112b787249a6ec41a17b9d2445c972249c25afa` |
| `STATUS.md` | What was reviewed, what is not verified, and what is still open. | `90200d696ba45720a11f1ff82f62bc0b2c63bbd9e26c0fe60762770a1ec6a522` |
| `PROVENANCE.md` | This file. | not listed: a file cannot hold its own digest |

## Tests after the edits

Run on Linux with Python 3.12, under a hard memory limit: `test_cli`, `test_handoff`, `test_handoff_reduce`,
`test_handoff_replay`, `test_reuse`, `test_normalize`, `test_context`, `test_context_pack` and `test_context_module`.
Result: 114 tests passed, 1 skipped, none failing. The full suite (358 passed, 1 skipped) was run on the source
release, not again on this edited copy.

## Not from the reviewed release

`README.md` was edited, and `NOTICE.md`, `STATUS.md`, `PROVENANCE.md` and `.gitignore` were written for publication.
They were not part of the independent review.
