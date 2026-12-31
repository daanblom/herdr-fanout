# herdr-fanout

Non-blocking prompt fan-out for [Herdr](https://herdr.dev) panes and coding agents.

`herdr-fanout` submits prompts to many Herdr panes at once without waiting, tracks
each job by job id, and lets you poll for completion later. It supports per-job git
worktree isolation, fresh-eyes reviewer panes, and explicit worktree management.
It never answers blocked agents and never re-sends a prompt automatically.

It is also packaged as a Hermes Agent skill: `SKILL.md` holds the short workflow
and pitfalls, and `references/HERDR-FANOUT.md` is the full reference.

## Version

```sh
herdr-fanout --version
```

## Requirements

- Python 3.11+ (`/usr/bin/python3` stdlib only; no `jq` needed, though `jq` can
  filter its `--json` output)
- The `herdr` CLI on `PATH`, with a running Herdr session
- `git` for worktree features

## Install

Copy this directory somewhere stable (or clone the repository) and make
`scripts/herdr-fanout` callable:

```sh
chmod +x scripts/herdr-fanout
ln -s "$(pwd)/scripts/herdr-fanout" ~/.local/bin/herdr-fanout
herdr-fanout --help
```

## Quick start

Submit a prompt to two panes at once (returns immediately):

```sh
herdr-fanout submit \
  --pane w1:p1 --prompt "Summarise the current diff" \
  --pane w2:p1 --prompt "Run the test suite and report failures"
```

Tracked jobs with worktree isolation, a spawned Codex worker, and a reviewer:

```json
{
  "vars": { "repo": "/path/to/repo", "review_pane": "w1:p3" },
  "jobs": [
    {
      "worktree": "{{repo}}",
      "spawn": "codex",
      "spawn_label": "feature-{{id}}",
      "review_pane": "{{review_pane}}",
      "prompt": "Add the feature described in README.md and commit it.",
      "review_prompt": "Review the change in {{worktree_path}} on branch {{worktree_branch}}. Run the tests and end with REVIEW: PASS or REVIEW: FAIL: <reason>."
    }
  ]
}
```

```sh
herdr-fanout submit --file jobs.json     # non-blocking
herdr-fanout status                      # refresh tracked records
herdr-fanout wait --timeout 600000       # block until settled
```

If a worker stops on an approval or question prompt, its record becomes `needs`
with reason/evidence and is reported **NOT answered**. Answer the prompt in the
pane yourself, then re-run `status` or `wait`: the record is re-checked and
resumes automatically once the agent moved on.

Integrate and clean up explicitly — nothing is merged or deleted for you:

```sh
herdr-fanout worktree merge --id <job id>
herdr-fanout worktree remove --id <job id> --close-workspace --delete-branch
```

Re-run a fresh review for a worker whose review failed or produced no verdict:

```sh
herdr-fanout review --id <worker id>        # add --force to re-review a live/active worker
```

Send a follow-up to a worker, and opt jobs into the worker->orch report channel:

```sh
herdr-fanout message --id <worker id> --text "also cover the empty-input case"
herdr-fanout submit --report-footer --pane w1:p1 --prompt "build it"
```

## Features

- Concurrent non-blocking `submit` (no `--wait`, no shell, prompts passed as argv)
- Job files with `{{var}}` templates and late builtins (`{{id}}`, `{{worktree_path}}`,
  `{{worktree_branch}}`, `{{worktree_repo}}`, ...)
- Per-job `cwd` or git worktree (branch `herdr-fanout/<id>` under
  `~/.local/state/herdr-fanout/worktrees/<id>`); missing/empty worktree repos are
  bootstrapped (git init + initial commit)
- Spawn mode (`"spawn": "codex"` ...): fresh workspace whose root pane cwd is the
  worktree, fresh agent started there, true filesystem isolation
- Fresh-eyes reviewer children; worker becomes `accepted` only after a reviewer
  emits `REVIEW: PASS`
- Auto-fix rounds (`--max-fix-rounds N`, JSON `max_fix_rounds`): on an explicit
  `REVIEW: FAIL` the worker is re-prompted with the reviewer's findings and a
  fresh review runs, up to N rounds, before it settles `needs`
- Automatic re-review for worktree workers: a failed/empty-worktree review is
  retried once the worker commits again (bounded by `REVIEW_RETRY_CAP`)
- Orchestrator <-> worker messaging: `--report-footer` opts workers into a
  `FANOUT:<KIND> <text>` report channel (`status`/`wait` fold it into record
  `reports`); `message --id ID --text ...` delivers a tracked follow-up to a
  worker pane and re-arms it
- Worker <-> worker relay: the same footer also enables `FANOUT:TO <target>
  <text>` to message a peer worker (record id or `@all` in the batch); fan-out
  routes it via `herdr agent prompt`, never injecting into a blocked pane. A
  line whose target is neither a record id nor `@all` (for example an agent that
  echoes the literal `<target> <text>` example) is ignored, and a report value
  wrapped in `<...>` is treated as an echoed placeholder, not a real report
- `status`/`wait` surface the traffic (`RELAY`/`MSG` lines) and accept
  `--notify` to fire a Herdr toast for records that need attention
- Explicit `worktree list` / `merge` / `remove` helpers (never automatic)
- Worktree repo root registered in Codex config so `agent start` does not stall
  on the folder-trust prompt
- Active-only refresh with frozen settled records; `needs` records re-checked and
  resumed after a prompt is answered
- Append-only JSON state at `~/.local/state/herdr-fanout/state.json`; the
  duplicate-active guard, prompt I/O and append share one advisory lock, so
  concurrent `submit` calls cannot both send to the same pane

## Layout

```text
SKILL.md                        Hermes skill: workflow and pitfalls
references/HERDR-FANOUT.md      Full reference documentation
scripts/herdr-fanout            The CLI tool (Python 3 stdlib)
scripts/test_herdr-fanout-worktree.py  Test suite (stub herdr + temp git repos)
```

## Tests

```sh
/usr/bin/python3 scripts/test_herdr-fanout-worktree.py
```

The suite uses a stub `herdr` executable and temporary git repositories; it never
touches live panes or agents.

It shortens the production poll/verify timings via environment overrides
(`HERDR_FANOUT_SUBMIT_VERIFY_SEC`, `HERDR_FANOUT_SUBMIT_POLL_SEC`,
`HERDR_FANOUT_WAIT_POLL_MS`, `HERDR_FANOUT_MIN_WAIT_POLL_SEC`) so a full run is
about 40s instead of ~75s; the defaults for real use are unchanged.

## Linting and CI

```sh
ruff check scripts/
```

Lint rules and settings live in `pyproject.toml` (`E`, `F`, `W`, `I`;
line length 120). GitHub Actions runs the test suite on Python 3.11 and 3.13
and the ruff lint on every push and pull request (`.github/workflows/ci.yml`).

## License

MIT
