# Publishing a release

Issue [#32](https://github.com/elenaatorralbo/txori-kantua/issues/32). Project
rule: **`v1.0.0` is not published because a date arrives**, but when the MVP is
accepted with evidence ([roadmap.md](roadmap.md)).

> **Status as of 05/12/2026: it cannot be published.** No acceptance gate has
> been passed. No tag exists and this issue must not be closed until a real
> release is published after the acceptance of 10–11/12.

## The pieces

| File | What for |
|---|---|
| `release/acceptance.yaml` | Status of the 8 gates of [acceptance.md](acceptance.md): who executed, who reviewed, when and with what evidence |
| `release/notes-v1.0.0.md` | Draft of the notes, with the mandatory structure and `_fill in_` gaps |
| `release/release_gate.py` | Checks every condition and, if they are met, **prints** the publishing commands. It never tags |

## What the gate checks

```bash
python release/release_gate.py v1.0.0
```

| Condition | Why |
|---|---|
| `pyproject.toml` and `txori_kantua.__version__` say `1.0.0` | The installed version must match the tag |
| Branch `main`, clean tree, `HEAD == origin/main`, tag does not exist | Only what was merged by PR and reviewed is published; a published version is never re-tagged |
| The 8 gates `passed`, with evidence, date and a reviewer **different** from whoever executed | Criterion of the issue: nothing is published without full acceptance |
| No tracked file is a `.env`, key, database, dump or audio, nor contains a private key or an MQTT password | Checked on what is **tracked**, because `git add -f` bypasses `.gitignore` |
| Notes with Installation, Changes, Evidence, Known limitations and Privacy, the 11/12/2026 date and no text left to fill in | Criterion of the issue about the notes content |
| `pytest` passes on that commit | `--skip-tests` exists to rehearse the gate, but its report never authorises |

Current output on `main` (summary): version, gates, notes and skipped tests
fail; the secrets and audio check passes.

## Publishing procedure

1. Each owner marks their gate in `release/acceptance.yaml` **through a PR**,
   linking the report in [docs/evidence/](evidence/README.md). The PR is
   reviewed by whoever is listed as `reviewed_by`.
2. Complete `release/notes-v1.0.0.md`, especially the limitations: what only
   works in simulation or was cut according to [mvp-scope.md](mvp-scope.md).
3. Raise the version to `1.0.0` in `pyproject.toml` and in
   `src/txori_kantua/__init__.py`, through a PR.
4. With everything merged: `git checkout main && git pull`, and
   `python release/release_gate.py v1.0.0`.
5. If everything is `OK`, the team confirms and one person runs the three
   commands the gate prints (`git tag -a`, `git push`, `gh release create
   --verify-tag`).
6. Close #32 linking the release.

If on 11/12 any gate has not passed: **`v1.0.0` is not published**. The status
is communicated with its limitations, as the roadmap states.

## Acceptance criteria of #32

| Criterion | How it is guaranteed | Status |
|---|---|---|
| No tag or release is created until every MVP criterion is met | The gate fails with a single pending gate and never tags by itself (`tests/release`, 38 tests) | Tool ready; the criterion is met when publishing |
| The release points to a main commit with linked tests and acceptance | Check of `main`/`origin/main` and of evidence per gate; the printed command pins the exact commit | Pending publication |
| Notes include installation, changes, limitations and the 11/12 date | Check of sections, date and gaps | Structured draft; content pending |
