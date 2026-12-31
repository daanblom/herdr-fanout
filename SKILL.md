---
name: herdr-fanout
description: "Use when fanning out prompts to Herdr panes or agents."
version: 1.2.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [herdr, fanout, worktree, codex, review, parallel]
    category: software-development
    related_skills: [herdr, requesting-code-review, github]
---

# herdr-fanout

Non-blocking prompt fan-out to Herdr workers. The tool lives in this skill:
`scripts/herdr-fanout` (also on PATH as `herdr-fanout` via the
`~/.local/bin/herdr-fanout` symlink). Reference docs: `references/HERDR-FANOUT.md`
in this skill (read the relevant section before unusual flags; this skill
holds the workflow and pitfalls only).

Repo: github.com:daanblom/herdr-fanout (deploy key `~/.ssh/github_herdr_fanout_ed25519`
in `core.sshCommand`); this skill directory is the repo root, commit and push
changes after editing the script or docs.

## When to Use

Use for: several coding jobs at once, per-job git worktree isolation,
fresh-eyes reviewer panes, tracked wait/status/merge/remove. Do not use for a
single prompt, ordinary background commands, or reads (`herdr agent read`).

## Workflow

1. Prefer JSON job files (`{"vars": {...}, "jobs": [...]}`) over repeated
   CLI flags. Templated fields: `worktree`, `spawn`, `spawn_kind`, `spawn_label`,
   `review_pane`, `review_prompt`, `prompt`, `cwd`. Late builtins: `{{id}}`,
   `{{worktree_path}}`, `{{worktree_branch}}`, `{{worktree_repo}}`.
2. Spawn mode (`"spawn": "codex"`) gives true isolation: fresh workspace whose
   root pane cwd is a fresh worktree. Requires `worktree`; omit `pane`.
3. Submit: `herdr-fanout submit --file FILE` (non-blocking).
4. Babysit: `wait --timeout N --poll-ms 5000`, then `status [--id]`.
   - `needs` = agent blocked on an approval/question prompt. Inspect the pane
     (`herdr agent read <pane> --source visible --lines 30`), verify the
     command is safe/intended, then answer it in the pane yourself (e.g.
     `herdr agent send-keys <pane> y`) — the user wants these handled without
     asking him. Routine work inside the job's own worktree/venv/git (pip
     install into its venv, pytest, file writes, add/commit on its branch,
     network fetches the task needs) qualifies. Escalate to the user only for
     destructive or out-of-scope commands (rm -rf outside the worktree, force
     pushes, touching other repos, credentials, installing system packages).
     The herdr-fanout tool itself never
     answers; answering is a deliberate step by the orchestrating agent (or
     the human) and the record only reflects it after the pane moves on.
   - After answering, just run `wait` or `status` again: `needs` records are
     re-checked and resume when the live agent moved on. No state surgery.
     Resume triggers on the live pane no longer being `blocked` at the same
     fingerprint — normally because you answered, but also if the prompt was
     denied/dismissed or closed on the agent side; fan-out itself still sends
     no input.
   - `status`/`wait` only see live agent state; a finished worker stays `done`
     even if its review could not start (review_status reports the reason).
5. Review children settle into the parent: PASS -> `accepted`, FAIL -> `needs`.
   To let fan-out re-prompt the worker with the reviewer's findings and run a
   fresh review automatically, pass `--max-fix-rounds N` on `submit` (JSON
   `max_fix_rounds`). Each round re-prompts the same worker pane with the
   review evidence and starts a new review child on the next clean `done`; when
   the N rounds are used up the record settles `needs` with `max fix rounds
   reached`. A MISSING verdict (`review_status=evidence`) is never auto-fixed —
   only an explicit `REVIEW: FAIL`.
6. Integrate only explicitly: `worktree merge --id ID` (one branch at a time,
   re-run build/tests after each), then
   `worktree remove --id ID --close-workspace --delete-branch`. Never merges
   or deletes automatically.

7. Talk to workers both ways (opt-in, kind-agnostic):
   - worker -> orch: `submit --report-footer` appends a `FANOUT:<KIND> <text>`
     contract to the prompt; `status`/`wait` fold the newest line per kind into
     the record's `reports` and print a `REPORT <id> ...` line.
   - orch -> worker: `herdr-fanout message --id ID --text TEXT` delivers a
     tracked follow-up via `herdr agent prompt` and re-arms the worker; a blocked
     worker refuses (record settles `needs`, `Message not delivered`).
   - worker -> worker: the same footer enables `FANOUT:TO <target> <text>` to
     message a peer (`<target>` is a record id or `@all` in the batch); fan-out
     routes it via `herdr agent prompt`, holding it while the peer is blocked.
   - a `{{orch_pane}}` builtin carries this orchestrator's pane id in prompts.
   - `status`/`wait` print `RELAY`/`MSG` lines for the traffic, and `--notify`
     fires a Herdr toast for records that need attention.

## Pitfalls

- JSON rules: every root pane id (`review_pane`, `pane`) must be unique across
  the batch and must not be a pane id a spawned workspace will get — spawned
  workspaces take new `wN` ids, so never reuse a workspace-style id for a
  reviewer. Distinct reviewer panes per job: duplicate reviewer panes in one
  submit are refused.
- **Codex can flash `idle` right after a prompt** (during its startup/think
  phase too), so `submit`'s 5s verification may see activity then `idle`, settle
  the worker `done`, and fire the reviewer while the worktree is still empty.
  Symptom: review fails "worktree is empty" seconds after submit while the
  codex pane is still working. Do not trust a `done` settlement seconds after
  submit for a non-trivial task: check the pane (`agent get`) and the worktree
  (`git log`, files). For a **worktree** worker, once it actually commits, the
  next `status`/`wait` auto-runs a fresh review (a failed empty-worktree review
  is retried up to `REVIEW_RETRY_CAP`=3, keyed on the worktree HEAD moving past
  the reviewed commit). A plain-pane (non-worktree) failed review is **not**
  retried automatically — run `herdr-fanout review --id ID` to start a fresh
  review child (use `--force` if the worker pane is still active).
  Codex in a spawn worktree also prompts approval for `.venv/bin/pip install`
  (network) and for `git add/commit`; inspect and answer those in the pane.
- **A freshly SPAWNed `hermes` worker can swallow `agent prompt`.** The tool
  sends the (multi-line) text + Enter in one `herdr agent prompt <pane> <text>`
  (15s, no `--wait`), but on a just-started hermes TUI the prompt can land in the
  composer as a bracketed paste and start no turn: `submit` reports
  `submitted_unverified`, the record revision stays at the baseline, and
  `agent explain` keeps showing `idle` with the pasted text visible. This is
  correlated with a cold hermes startup racing the submission. Remedy: read the
  pane (`herdr agent read <pane> --source visible`); if the composer still holds
  the prompt, commit it with `herdr agent send-keys <pane> enter`. Always confirm
  a spawn worker actually shows `Working…` before trusting a `done`/`idle`
  settlement; a small first prompt or a short delay before prompting reduces it.
- Reviewer panes must actually exist and hold an agent when the review starts.
  `agent_not_found` means the pane vanished (closed pane/session), not a fanout
  bug; recreate the reviewer (prefer a workspace or a pane outside the user's
  working tab) and resubmit/reset that row.
- Codex specifics now automatic in submit: missing/empty worktree repo is
  bootstrapped (mkdir + git init + empty initial commit), and `--spawn-kind
  codex` appends the repo root's trust entry to `${CODEX_HOME:-~/.codex}/config.toml`
  so `agent start` does not stall on Codex's folder-trust prompt. Do not
  hand-edit these unless investigating a failure.
- Reviewer agents often block on running `npm test`/`build` in a worktree
  (sandbox read-only outside their cwd). That is a normal approval prompt;
  inspect and answer, then re-run `status`/`wait`.
- Coherence: parallel workers on one repo must own disjoint files (state the
  file lists in each prompt/review prompt) or the second merge conflicts.
- Never set `HERDR_FANOUT_STATE` in the persistent shell; background waiters
  read a different state file. Scope overrides inline on one command.
- Never edit, commit, or merge in a worktree while its agent is live/blocked
  (split-brain); answer it or stop it first.
- State lives at `~/.local/state/herdr-fanout/state.json`; worktrees under
  `~/.local/state/herdr-fanout/worktrees/<id>`. Delete stale failed worktrees
  with `worktree remove --id ID --force`, not by hand unless git no longer
  tracks them (then `rm -rf` the orphan dir).
- Tests for the script live in `scripts/test_herdr-fanout-worktree.py`
  (stub `herdr`, real temp git repos): run `/usr/bin/python3` on it after any
  edit to the script.
- Tool version is `herdr-fanout --version`, kept in sync with the `version:`
  frontmatter above and `pyproject.toml` (a test enforces all three). Lint with
  `ruff check scripts/` (config in `pyproject.toml`); CI runs lint + tests on
  3.11/3.13 via `.github/workflows/ci.yml` after editing the script or docs.
