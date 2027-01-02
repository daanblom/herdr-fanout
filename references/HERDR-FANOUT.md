# Herdr Fan-Out

## Usage

`herdr-fanout` lives at `~/.hermes/profiles/herdr-orch/skills/herdr-fanout/scripts/herdr-fanout`
(symlinked as `~/.local/bin/herdr-fanout`). It submits prompts to multiple Herdr panes concurrently without waiting,
then lets an orchestrating agent poll for completion later. It shells out to the
`herdr` CLI for every operation, uses `/usr/bin/python3` stdlib only (it does
not require `jq`, though `jq` can be used to filter its `--json` output),
never answers blocked agents, and never re-sends a prompt automatically.

```sh
# Submit one prompt per pane (pairs may be repeated in either order)
herdr-fanout submit \
  --pane w1:p1 --prompt "Summarise the current diff" \
  --pane w2:p1 --prompt "Run the test suite and report failures"

# Fresh-eyes reviewer: worker result is only "accepted" after reviewer PASS
herdr-fanout submit --review-pane w9:p1 \
  --pane w1:p1 --prompt "Fix the failing tests"
herdr-fanout submit --review-pane w9:p1 --review-prompt "Verify strictly; REVIEW: PASS or REVIEW: FAIL: <reason>" \
  --pane w1:p1 --prompt "Fix the failing tests"
herdr-fanout submit --review-pane w9:p1 --max-fix-rounds 2 \
  --pane w1:p1 --prompt "Fix the failing tests"   # auto-fix on REVIEW: FAIL (up to 2 rounds)

# Or load jobs from a JSON file with optional per-job review fields:
# [{"pane": "w1:p1", "prompt": "...", "cwd": "/path/to/dir",
#   "worktree": "/path/to/repo", "worktree_base": "HEAD",
#   "review_pane": "w9:p1", "review_prompt": "..."}]
herdr-fanout submit --file jobs.json

# JSON jobs may use {{name}} templates; define variables with --var (repeatable):
herdr-fanout submit --file plan.json --var name=feature --var repo=/path/to/repo
# plan.json: {"vars": {"repo": "/path/to/repo"},
#             "jobs": [{"pane": "w1:p1", "prompt": "Create {{name}}.txt"}]}

# Give each job a fresh git worktree based at HEAD (or another ref)
herdr-fanout submit --worktree /path/to/repo --worktree-base HEAD \
  --pane w1:p1 --prompt "Fix the failing tests" \
  --pane w2:p1 --prompt "Audit the API error handling"

# Or prepend work-directory guidance without creating worktrees
herdr-fanout submit --cwd /path/to/existing/dir \
  --pane w1:p1 --prompt "Inspect and report"

# True worktree isolation: give each job its own workspace whose root pane cwd
# IS the worktree, start a fresh agent there, and prompt that pane (opt-in)
herdr-fanout submit --worktree /path/to/repo --spawn --spawn-kind codex \
  --prompt "Fix the failing tests" \
  --prompt "Audit the API error handling"
herdr-fanout submit --worktree /path/to/repo --spawn --spawn-kind opencode \
  --spawn-label my-batch --prompt "Add pagination to the list endpoint"

# A pane with an active record is refused unless --force is passed
herdr-fanout submit --force --pane w1:p1 --prompt "Follow-up task"

# Refresh ACTIVE tracked records (settled rows are never refreshed)
herdr-fanout status
herdr-fanout status --pane w1:p1 --json
herdr-fanout status --stall-seconds 120

# Re-run a fresh review for a worker whose review failed / produced no verdict
herdr-fanout review --id f1a2b3c4            # --force to bypass the busy/active guards

# Send a follow-up to a worker pane; opt jobs into the FANOUT: report channel
herdr-fanout message --id f1a2b3c4 --text "also handle the empty-input case"
herdr-fanout submit --report-footer --pane w1:p1 --prompt "build it"

# Wait for active records, or return when the first settles
herdr-fanout wait --timeout 120000 --poll-ms 1500
herdr-fanout wait --any --timeout 30000 --json
herdr-fanout wait --id f1a2b3c4          # primary: one job id only
herdr-fanout wait --stall-seconds 120    # override the 300s stall threshold

# Inspect or prune local tracker state
herdr-fanout list
herdr-fanout clean --hours 24     # or --all

# Inspect / integrate / remove per-job worktrees (explicit; never automatic)
herdr-fanout worktree list [--id ID] [--json]
herdr-fanout worktree merge --id ID [--no-ff|--ff]
herdr-fanout worktree remove --id ID [--force] [--delete-branch] [--close-workspace]

# Print the tool version (`herdr-fanout <version>`)
herdr-fanout --version
```

Targets must be pane IDs (`w3:p1`), not agent names. Reviewer panes are validated
the same way and must differ from their worker pane; a busy reviewer pane is
subject to the same duplicate-active guard as a worker pane. Prompts are passed
as argv (no shell, no `eval`), so multiline and special-character text is safe.
`submit` captures `agent_status`, `revision`, `state_change_seq` and
`completion_seq` before prompting, sends `herdr agent prompt <pane> <text>`
**without `--wait`** to every pane in parallel, then polls `agent get` for up to
~5s to record `working` vs `submitted_unverified` (using revision/seq activity;
a stale `done`/`idle` without state change is not accepted as completion). A
failing or blocked pane never aborts the other submissions, and no prompt is
ever re-sent.

## Per-job cwd and worktree isolation

`submit` accepts optional defaults `--cwd PATH`, `--worktree REPO`, and
`--worktree-base REF` (default `HEAD`). JSON `--file` jobs may instead set
`"cwd"`, `"worktree"`, and `"worktree_base"` individually alongside the existing
`pane`, `prompt`, `review_pane`, and `review_prompt` fields. CLI values are
defaults for jobs that omit the corresponding JSON field.

- `cwd` must resolve to an existing directory. Without a worktree, the effective
  prompt starts with `Work in <absolute cwd>`.
- `worktree` must resolve to a directory inside or at a git work tree. The tool
  verifies it with `git -C REPO rev-parse --is-inside-work-tree` and
  `--show-toplevel`, then uses that top-level repository. The checkout does not
  need to be clean.
- A `worktree` path that does not exist yet (or is an empty directory) is
  bootstrapped for you: the directory is created (parents as needed), `git init`
  runs, and one empty `Initial commit` is made, so a brand-new project can start
  from a jobs file with no manual prep. The record sets
  `worktree_repo_initialized=true`. An existing **non-empty** directory that is
  not a git work tree is never modified; it still fails as `Invalid worktree
  repo`.
- Validation and worktree creation are per job. Invalid paths or creation
  failures produce an `error` record with concise reason/evidence, do not prompt
  that pane, and do not abort other jobs in the batch; `submit` exits `1` if any
  job failed.

For each worktree job, the worktree is created before any Herdr prompt is sent:

```text
root:   ${HERDR_FANOUT_WORKTREE_ROOT:-~/.local/state/herdr-fanout/worktrees}
path:   <root>/<record id>
branch: herdr-fanout/<record id>
base:   --worktree-base REF, or HEAD
```

The parent directory is created as needed. If the candidate path or branch
already exists, a unique numeric suffix is used (`<record id>-2`,
`herdr-fanout/<record id>-2`, and so on). Existing directories are never reused.
The actual repo top level, path, branch, requested base, and resolved base commit
are recorded on the job (plus `worktree_repo_initialized` when the repo itself
was bootstrapped from a missing/empty directory).

The original user text stays in `prompt`; the text actually sent is stored in
`effective_prompt`. Worktree prompts prepend instructions to work only inside the
worktree path on its branch, run commands there, and leave the original checkout
untouched.

Worktrees are never deleted automatically. After accepting the work, review and
integrate the branch as usual, then remove the worktree when it is no longer
needed:

```sh
git -C "$worktree_path" status
git -C "$worktree_path" add -A
git -C "$worktree_path" commit -m "Describe the change"

git -C "$worktree_repo" merge --no-ff "$worktree_branch"
git -C "$worktree_repo" worktree remove "$worktree_path"
git -C "$worktree_repo" branch -d "$worktree_branch"
```

The manual `git` path above refuses worktrees with uncommitted changes unless
forced; the `worktree remove` helper below does the same and only force-removes
when you explicitly pass `--force`.

### Worktree management helpers

Fanout still never merges or deletes automatically, but now exposes explicit
commands for the same operations:

```sh
# Read-only inspection: present, dirty, merged into the repo's current branch
herdr-fanout worktree list [--id ID] [--json]

# Merge a job's branch into the repo's current checked-out branch (default --no-ff;
# refuses a dirty main checkout or an already-merged branch; leaves conflicts in
# place with instructions instead of aborting or committing)
herdr-fanout worktree merge --id ID [--no-ff|--ff]

# Remove the worktree; refuses dirty unless --force; --delete-branch uses
# git branch -d (and -D only when --force is also passed; refuses unmerged branch);
# --close-workspace first closes the record's spawned SPAWN workspace (see below)
herdr-fanout worktree remove --id ID [--force] [--delete-branch] [--close-workspace]
```

`worktree list` shows `ID`, `STATUS`, `REPO`, `PATH`, `BRANCH`, `SPAWNED`,
`PRESENT`, `DIRTY`, and `MERGED_INTO`; `--json` is the record plus `present`,
`dirty`, `merged`, `merge_target`, `merged_into`, and `inspect_reason` (and, for
SPAWN records, the spawned workspace / agent fields). It only inspects
read-only git state and never mutates records. Review-child records that
inherited their worker's `worktree_path` appear in the list too (same worktree,
different record id). If the worktree path is already missing, `worktree remove`
runs `git worktree prune` and reports success. Successful remove records
`worktree_removed_at`, `worktree_removed_bool`, and `worktree_branch_deleted`;
successful merge records `merged_at`, `merge_commit`, and `merge_target`. The
record itself is always kept.

Safety notes for `worktree merge` / `worktree remove`:

- A branch that is checked out in a worktree cannot also be checked out in the
  main checkout; git refuses to check the same branch out in two worktrees at
  once. `worktree merge` merges **by branch name**, so it does not require
  checking the branch out -- you never need to switch the main checkout to the
  job branch first.
- Because the branch stays checked out in the worktree, run `worktree remove`
  (which unregisters the worktree) **before** you try to check the branch out in
  the main checkout or delete it by hand.
- Both commands are explicit, per-record actions. Fan-out (`submit`/`status`/
  `wait`) still never merges, deletes, or removes a worktree automatically.
- IDs are resolved in the tracker state and only that record's own
  `worktree_repo` / `worktree_path` / `worktree_branch` are used, passed to git
  as argv (no shell). Unrelated paths are never touched, and no unrelated changes
  are ever committed.

## SPAWN mode: true filesystem worktree isolation

Plain `--worktree` creates a worktree but still prompts a pane you chose, whose
cwd may be elsewhere; isolation is then only enforced by the prompt text. SPAWN
mode (`--spawn`) removes that ambiguity. For each job it creates the worktree,
creates a **fresh Herdr workspace whose root pane cwd is the worktree path**,
starts a **fresh agent of the requested kind** in that root pane, and prompts
*that* pane. The worker never shares a pane or a cwd with another job, so
isolation is enforced by the filesystem, not by instructions.

```sh
# CLI: one --prompt per spawned worker (no --pane)
herdr-fanout submit --worktree /path/to/repo --spawn --spawn-kind codex \
  --prompt "Fix the failing tests"
herdr-fanout submit --worktree /path/to/repo --spawn --spawn-kind opencode \
  --spawn-label my-batch --prompt "Add pagination"

# JSON: omit "pane"; set "spawn" to true or to the kind
herdr-fanout submit --file spawn-jobs.json
```

Flags and JSON fields:

- `--spawn` opts a job into SPAWN mode (JSON `"spawn": true`). JSON `"spawn"`
  may also be a kind string (`"spawn": "codex"`), which implies `true` and sets
  the kind. The CLI flag is a default for jobs that do not set `"spawn"`.
- `--spawn-kind KIND` is **required** whenever a job spawns (JSON `spawn_kind`,
  or the string form of `"spawn"`); it must be non-empty. Typical kinds:
  `codex`, `opencode`, `hermes`.
- `--spawn-label LABEL` is optional (JSON `spawn_label`); the default is
  `fanout-<record id>`. The spawned agent is named `fanout-<record id>` (unique).

Example `spawn-jobs.json`:

```json
[
  {"prompt": "Fix it", "worktree": "/path/to/repo", "spawn": "codex"},
  {"prompt": "Audit it", "worktree": "/path/to/repo",
   "spawn": true, "spawn_kind": "hermes", "spawn_label": "audit"}
]
```

### Spawn flow

1. Create the worktree exactly as for `--worktree` (branch `herdr-fanout/<id>`;
   `worktree_path` / `worktree_branch` are recorded).
2. `herdr workspace create --label <label> --cwd <worktree_path> --no-focus`.
   The reply's `workspace_id`, `root_pane.pane_id`, and `tab_id` are recorded.
   `--no-focus` is used so fan-out never steals your focus.
3. `herdr agent start fanout-<id> --kind <spawn_kind> --pane <root_pane_id>
   --timeout 60000`, in the new root pane.
4. Record the spawned pane as the worker `pane_id`, then run the normal baseline
   `agent get`, `agent prompt` (no `--wait`), and ~5s verification against that
   pane. The effective prompt notes that the pane cwd already is the worktree.

### Refusal rules

- `--spawn` requires `--worktree` (CLI value or per-job JSON). A spawned job with
  no worktree is an `error` record (exit `1`) and creates **no** resources.
- `--spawn` requires a non-empty `--spawn-kind`; `--spawn` without `--spawn-kind`
  is a usage refusal (exit `1`).
- `--pane` cannot be combined with `--spawn` on the CLI (ambiguous): the spawned
  workspace root pane is the target. JSON spawn jobs omit `"pane"`; a JSON job
  that sets both a pane and `"spawn"` gets a per-job `error` record.
  `--review-pane` is still allowed and points at an existing reviewer pane.

### Failure handling

If `workspace create` fails, the job is an `error` record and nothing is created.
If the workspace is created but `agent start` fails (including a blocked startup
that returns `agent_not_ready`), fan-out records a concise `error`, then attempts
to **close only the workspace it just created** (best effort) so it never leaks a
silent workspace or a live pane, and notes the outcome. Fan-out never sends keys
to dismiss a startup prompt. A failing job never aborts the other jobs in the
batch. If `agent prompt` fails after a successful start, the same best-effort
close is attempted.

### New record fields

Spawned records add `spawned` (`true` only once the agent started), `spawn_kind`,
`spawn_label`, `spawned_workspace_id`, `spawned_pane_id`, `spawned_tab_id`,
`spawned_agent_name`, `spawned_at`, `codex_trust_added` (for codex spawns:
whether fanout just wrote the repo's trust entry), `codex_trust_note` (only on a
trust write failure), and the cleanup fields `workspace_closed` and
`spawned_workspace_closed_at`. Non-spawn records keep `spawned=false` with the
rest `null`. `worktree list` adds a `SPAWNED` column (the spawned workspace id,
or `-`) and its `--json` output includes all of these fields.

### Lifecycle and cleanup: --close-workspace

`worktree remove` refuses (exit `1`, clear message) to remove a worktree whose
recorded spawned workspace still exists, because removing the worktree would pull
the cwd out from under a live pane. Pass `--close-workspace` to close that
spawned workspace first, then remove the worktree:

```sh
herdr-fanout worktree remove --id <id> --close-workspace
```

If the spawned workspace is already gone (or its existence cannot be determined),
`worktree remove` proceeds. Only the record's own `spawned_workspace_id` is ever
closed; fan-out never closes a workspace it did not create. `worktree merge`
behaves exactly as before for spawned and non-spawned jobs and never closes a
workspace.

### Limitations

- `agent start` may still surface the agent's own startup UI (for example a codex
  update prompt). Fan-out records that as `agent_not_ready`/`error` and does not
  dismiss it; inspect the pane yourself.
- Codex gates each new directory behind its own "Trust this folder?" prompt,
  which Herdr reports as `blocked` during startup -> `agent_not_ready`. Codex
  keys that trust on the **git repository root**, and every fanout job gets a
  fresh worktree path, so for `--spawn-kind codex` fanout appends
  `[projects."<repo root>"] trust_level = "trusted"` to
  `${CODEX_HOME:-~/.codex}/config.toml` before starting the agent (once per
  repository; `codex_trust_added` records whether it wrote an entry, and
  `codex_trust_note` explains a failure). Hand-trusting a repo once in Codex
  also works.
- Spawned workspaces appear in Herdr like any other workspace and are yours to
  manage; fan-out only closes the ones it created, and only on
  `--close-workspace`.
- `--spawn` requires a Herdr server that supports `workspace create` /
  `agent start` and reports the `workspace` / `tab` / `root_pane` ids.

## JSON templates and variables

`submit --file` accepts two JSON shapes:

- Array (unchanged): `[{job}, ...]`.
- Object: `{"vars": {name: value, ...}, "jobs": [{job}, ...]}`. `vars` is
  optional; when present it must be an object of string/number/bool values, and
  `jobs` must be an array. A malformed top-level payload (for example `vars`
  without `jobs`, `jobs` that is not an array, or a bare number) is a usage error
  (exit `2`); a malformed per-job `vars` object is also exit `2`.

Each JSON job (array or object form) may contain a `{{name}}` placeholder in any
of its string fields: `prompt`, `review_prompt`, `cwd`, `worktree`,
`worktree_base`, `review_pane`, `spawn_kind`, `spawn_label`, `pane`, and a
string-valued `spawn`. Surrounding spaces/tabs inside the braces are allowed
(`{{ name }}`); names must match `[A-Za-z_][A-Za-z0-9_]*`.

Substitution is a **single literal pass**: no expressions, conditionals, loops,
recursion, or escaping. `{{` is therefore **reserved** in JSON job strings -- do
not use a literal `{{` there. Text that does not match the placeholder grammar
(`{{ }}`, `{{1bad}}`, an unclosed `{{name`) is left as-is.

### Variable precedence

For a JSON job the effective variables are merged, most specific last:

1. file top-level `"vars"` (defaults)
2. `--var NAME=VALUE` (CLI)
3. the job's own `"vars"` object (per-job overrides)

So a job-level var beats `--var`, which beats a file default. A user var with the
same name as a builtin shadows that builtin in the late-rendered fields.

`--var` is repeatable and accepts both `--var NAME=VALUE` and `--var=NAME=VALUE`;
the value may be empty (`--var name=`). A missing `=`, or a name that does not
match `[A-Za-z_][A-Za-z0-9_]*`, is a usage error (exit `2`). Environment
variables are **never** imported automatically; only explicit `--var` and file
`vars` are used, so secrets are not silently pulled from the environment.

### Builtin variables

`id` and the worktree/project fields are created per job, so rendering happens in
two stages: config fields (`pane`, `review_pane`, `cwd`, `worktree`,
`worktree_base`, and the spawn kind) are rendered first with the user vars above;
the record id and worktree are then allocated; finally `prompt`, `review_prompt`,
and `spawn_label` are rendered with the user vars **plus** the builtins below:

| Builtin | Value |
| --- | --- |
| `id` | record id (`fXXXXXXXX`) |
| `pane` | final worker pane (the spawned pane in SPAWN mode) |
| `workspace_id`, `workspace` | record workspace (the pane's workspace; empty until known) |
| `cwd` | record cwd, else the worktree path (empty if neither) |
| `worktree_repo` | repository top level of the job's worktree |
| `worktree_path` | worktree path |
| `worktree_branch` | worktree branch |
| `worktree_base` | requested worktree base ref |
| `spawned_workspace_id`, `spawned_pane_id`, `spawned_agent_name` | SPAWN ids (empty for non-SPAWN jobs) |

Optional builtins that are legitimately unset substitute the empty string; `id`
and `pane` are always defined. Builtins are usable in `spawn_label` too (for
example `"spawn_label": "job-{{id}}"`), which is rendered before the workspace is
created. Builtins are available only in the late-rendered fields (`prompt`,
`review_prompt`, `spawn_label`); config fields use user vars only.

### Unresolved placeholders

A placeholder with neither a user var nor a builtin is unresolved. The job fails
cleanly with an `error` record:

- reason `template unresolved`, with `evidence` listing the missing names;
- if the unresolved placeholder is in a **config** field, the job fails **before**
  creating a worktree or spawned workspace;
- if it is in `prompt`/`review_prompt`, the job fails **before** prompting; an
  already-created worktree is kept (a spawned workspace is closed best-effort).

Other jobs in the batch are unaffected, and `submit` exits `1` when any job
errors. Template rendering applies only to values set by a JSON job: CLI text
(`--prompt`), and CLI flag values used as defaults for fields a JSON job omits
(`--review-prompt`, `--spawn-label`, and so on) are always literal.

### Examples

```sh
# Array form + --var
herdr-fanout submit --file jobs.json --var name=feature
# jobs.json: [{"pane": "w1:p1", "prompt": "Create {{name}}.txt"}]

# Object form: file defaults in "vars"
herdr-fanout submit --file plan.json
```

```json
{
  "vars": {"repo": "/tmp/r", "name": "feature"},
  "jobs": [
    {"prompt": "Create {{name}}.txt", "worktree": "{{repo}}",
     "review_pane": "w9:p1", "spawn": "codex"}
  ]
}
```

```json
[
  {"pane": "w1:p1", "prompt": "Ship {{name}}", "vars": {"name": "job-wins"}},
  {"pane": "w2:p1", "prompt": "id={{id}} branch={{worktree_branch}}",
   "worktree": "/path/to/repo", "review_pane": "w9:p1",
   "review_prompt": "Review {{worktree_path}} on {{worktree_branch}}"}
]
```

The first job's `vars` overrides any `--var name=...`/file default; the second
uses builtins in both `prompt` and `review_prompt`. File top-level `vars` are
defaults, `--var` overrides them, and per-job `vars` override everything.


## Record semantics

Records are **append-only** with stable short job ids (`fXXXXXXXX`). `submit`
refuses (exit 1, clear message) if a worker or reviewer pane already has an
active/unsettled record, or appears twice in the same batch, unless `--force` is
passed. The duplicate-active guard, the prompt I/O and the record append all run
inside one advisory state lock, so concurrent `submit` invocations targeting the
same pane are serialized: the second process sees the first record and refuses
instead of both sending a prompt.

Active statuses: `submitted_unverified`, `working`, `reviewing`.
Settled statuses (frozen, never overwritten from live pane state):
`done`, `idle`, `needs`, `error`, `timeout`, `stopped`, `stalled`, `accepted`.
One exception: a `needs` record is **re-checked** by `status` and `wait` (when
first selected, and on every wait poll). If the live agent still reports
`blocked` with the same `(agent_status, revision, state_change_seq)` fingerprint
as when it stopped, the record stays frozen. If the human answered the prompt and
the agent moved on (status/revision/sequence changed, or it is no longer
blocked), the record is re-armed and tracked again — so the rest of the turn,
its review, and the verdict are kept rather than lost. The resume condition is
purely "the live agent is no longer `blocked` at the same fingerprint": that
happens when the human answers the prompt, but also if the prompt is denied or
dismissed in the pane, times out on the agent side, or Herdr reclassifies the
pane (for example as `idle`/`unknown`). It never means fan-out answered the
prompt itself. A revived review child
also puts its attention-stalled parent back into `reviewing` so the verdict can
still propagate. Nothing is ever answered or re-sent by fan-out itself.
`status` calls `herdr agent get` only for active non-`reviewing` records;
settled rows and `reviewing` worker rows are never refreshed from the worker pane.
`wait` selects active records by default; `--pane` filters active records for
that pane; `--id` targets one job id (a settled id is reported as already
settled and ignored, unless the `needs` re-check just revived it).

- `done`: agent reports `done`, or working activity was observed and the agent
  later returned to `idle`/`done`.
- `idle`: agent is idle but no working activity was ever observed
  ("idle at prompt; may be waiting for you"); clean settlement with exit 0.
- `needs`: `agent_status` is `blocked`. `reason` (<=40 chars) and `evidence`
  (one compact line <=200 chars) come from read-only
  `herdr agent explain <pane> --format json` and
  `herdr agent read <pane> --source visible --lines 12`, classified by keywords
  (`Asks permission`, `Question for you`, `Asks to trust this folder`,
  `Signed out`, `Needs your attention`). Reported with evidence and **NOT answered**;
  once you answer in the pane, the next `status`/`wait` re-check resumes the
  record automatically (see above).
- `stopped`: `herdr agent get` failed with `agent_not_found`.
- `stalled`: an active record has had unchanged `(agent_status, revision,
  state_change_seq)` for `--stall-seconds` (default 300; override with
  `HERDR_FANOUT_STALL_SECONDS`) *and* its visible pane text (`herdr agent read
  --source visible`, fingerprinted in `last_screen_fp`) is unchanged. A changed
  screen resets the stall timer, since Herdr revision/sequences stay flat
  during long agent turns.

The status table includes `KIND`, `DIR`, `REVIEW`, and `REASON` columns and prints
evidence lines for `needs` and failed/attention reviews. `DIR` shows the
worktree path relative to the worktree root (`worktrees/<id>`) when present,
otherwise the configured cwd, or `-`. A plain-pane follow-up submitted to a pane
that hosts a worktree record (no `worktree_path` of its own) shows that
worktree annotated as `@worktrees/<id>`. `--json` includes all cwd, worktree, and
review fields. Detail lines (`NOTE`, `REPORT`, `MSG`, `RELAY`) print *above* the
table so the table stays at the bottom of the output; `REPORT`/`MSG`/`RELAY` lines
are limited to the last 24h (`HERDR_FANOUT_COMM_WINDOW_HOURS`, 0 disables the
window), while `NOTE` lines show for merge outcomes, attention records and recent
records (e.g. `NOTE f8fe93b46 (wN:p1): merged herdr-fanout/f8fe93b46 into master`).

## Fresh-eyes reviewer

Pass `--review-pane PANE` (optionally `--review-prompt TEXT`) on `submit`, or set
`"review_pane"` / `"review_prompt"` per job in `--file`. Only worker records
submitted with a reviewer get a review child; records without one behave exactly
as before (`done`, never `accepted`).

1. When a worker settles cleanly (`done`, or `idle` with observed activity →
   `done`; never on `needs`/`error`/`stopped`/`stalled`/`timeout`), an active
   review child record is created (`kind="review"`, `parent_id=<worker id>`) and
   prompted once via `herdr agent prompt <review_pane> <text>` without `--wait`.
   `review_id` guards against duplicate submission; worker becomes `reviewing`
   (`review_status="working"`) and is no longer polled via `agent get`.
   If the reviewer prompt fails, the worker settles `error`/`needs` with reason
   `Reviewer prompt failed`.
2. Default review prompt explains the original worker prompt, instructs the
   reviewer to inspect the worker's `worktree_path` when present (otherwise its
   `cwd`, or the current/default directory), tells it to inspect read-only, and
   requires the final answer to end with a line exactly `REVIEW: PASS` or
   `REVIEW: FAIL: <short reason>`. A custom `--review-prompt` also receives the
   target directory context prepended. Review child records inherit the worker
   worktree/cwd fields.
3. When the review child settles, the tool reads
   `herdr agent read <review_pane> --source recent-unwrapped --lines 120` and
   takes the **last** line matching `^\s*REVIEW:\s*PASS\b` or
   `^\s*REVIEW:\s*FAIL:?\s*(.*)$` (leading whitespace allowed, case-insensitive
   `REVIEW:` prefix, PASS/FAIL token required). A missing verdict is treated as
   FAIL. `PASS` ⇒ worker `accepted`, `review_status="passed"`,
   `review_verdict="PASS"`; `FAIL`/missing ⇒ worker `needs`, reason
   `Review failed`, `review_evidence` with excerpt, **NOT answered**. If the
   child settles `needs`/`error`/`stopped`/`stalled`/`timeout`, that attention
   propagates to the worker with reason `Reviewer: <short>` and
   `review_status="attention"`.
4. `wait --id <worker id>` (or `--pane`/default selection) watches the active
   review child and blocks until the worker reaches `accepted` or an attention
   status. `wait --id <review child id>` also works as a normal job target.

Review fields stored on records: `kind`, `parent_id`, `review_pane`,
`review_prompt`, `review_id`, `review_status` (`none`/`pending`/`working`/
`passed`/`failed`/`evidence`/`attention`), `review_verdict`, `review_evidence`,
`review_started_at`, `review_settled_at`, `review_attempts` and
`review_base_commit`.

### Retrying a failed review of an empty worktree

The false-idle symptom (worker settles `done` before its commits land) can fire
a review against an empty worktree that then fails. For a **worktree** worker
whose `review_status` is `failed`/`evidence`, the next `status`/`wait` re-checks
the live worker pane: when the worktree HEAD has moved past `review_base_commit`
(the commit the failed review saw) and the worker pane is `done`/`idle`, the
record is re-armed (`review_status=pending`, `review_id=null`) so a fresh review
starts automatically, up to `review_attempts` = 3 (`REVIEW_RETRY_CAP`). This is
worktree-only and never changes a `PASS`/real `FAIL` verdict; a plain-pane
failed review is not retried automatically. Use `herdr-fanout review --id ID`
to start a fresh review child on demand for any worker record (it refuses a
record that is mid-review or whose worker pane is still `working`/`blocked`
unless `--force`; `--id` must be a worker with a `review_pane`).

## Orchestrator <-> worker messaging

Both directions are opt-in, plain-text, and kind-agnostic (no agent tooling
needed, so they work for codex/opencode/hermes alike).

**Worker -> orchestrator (reports).** Submit with `--report-footer` (JSON
`report_footer: true`) to append a short contract to each worker prompt asking
it to emit tagged lines as it works:

```
FANOUT:STATUS <running|done|blocked>
FANOUT:NOTE <one-line update>
FANOUT:BLOCKER <what is blocking you>
FANOUT:QUESTION <question for the orchestrator>
FANOUT:ARTIFACT <path you produced>
FANOUT:TO <target> <text>   (message a peer worker)
```

`status`/`wait` read each such worker's pane, keep the newest line per kind in
the record's `reports` (with `reports_at`), print a `REPORT <id> ...` summary
line, and include `reports` in `--json`. Records without `want_reports` skip the
extra read, so only opted-in jobs pay for it.

**Orchestrator -> worker (messages).** `herdr-fanout message --id ID --text TEXT`
sends a follow-up with `herdr agent prompt <worker pane> <text>`, appends it to
the record's `messages`, and re-arms the worker (`working`, fresh baselines,
`activity_seen=false`, review reset to `pending` when a `review_pane` is
configured) so `wait` tracks the new turn and a later clean `done` is reviewed
again. If the worker is blocked, delivery is refused: the record settles `needs`
with reason `Message not delivered`, and you answer the pane yourself, then
retry. `--force` skips the mid-review guard. `message` only targets worker
records.

A `{{orch_pane}}` builtin (this orchestrator's own pane, from `HERDR_PANE_ID`)
is available in prompts so a hermes-kind worker could message the orchestrator
back with `herdr agent prompt {{orch_pane}} ...` if instructed to.

**Seeing the traffic.** `status` and `wait` print one line per recent relayed
or delivered message so the orchestrator can follow the conversation without
reading `--json`: `RELAY <id> (<pane>) -> <to> [<status>]: <text>` for outgoing
relay lines and `MSG <id> (<pane>) <- <from> [<source>]: <text>` for inbound
messages (at most the last four of each per record, within the 24h comm window;
older settled records keep their traffic in `--json` but do not clutter the table).

**Attention toasts (`--notify`).** Both `status --notify` and `wait --notify`
fire a Herdr toast (`herdr notification show ...`, sound `request`) for each
displayed record whose effective status is in the attention set, with the
record id/pane and reason as the body. It is opt-in and fires at the command
boundary, so `wait --notify` pings once when it returns and `status --notify`
pings on each invocation that still has attention records.

**Worker -> worker (relay).** The same opt-in trailer carries
`FANOUT:TO <target> <text>` lines to message a peer. `<target>` is another
worker record id, or `@all` for every other worker submitted in the same batch
(the orchestrator is deliberately excluded — reports already reach it). The
orchestrator resolves the target during `status`/`wait` and delivers via
`herdr agent prompt`, so routing has a single source of truth. Delivery is
queued-into-pane and the peer is re-armed like an explicit `message`. Safety:
fan-out never injects into a `blocked` pane — the line is held and retried on a
later pass (per-peer idempotency skips peers already delivered). Delivery is
deduped by `target + text`; identical lines collapse, and a repeated line only
re-delivers after the sender record is cleaned. The sender records each line in
`messages_sent` (`to`, `text`, `sent_at`, `status`), the receiver in `messages`
(`from`, `text`, `sent_at`, `source: "relay"`). At most `RELAY_MAX_PER_PASS`
(5) new lines per sender per pass, each capped to `RELAY_TEXT_LIMIT` (300)
characters, with a bounded `relay_seen` (last 200) idempotency set. A `FANOUT:TO`
line whose target is not a peer record id or `@all` (for example an agent that
echoes the literal `<target> <text>` example from the footer) is ignored, and a
report value wrapped in angle brackets (`<...>`) is treated as an echoed
placeholder, not a real report.

## Auto-fix rounds (`--max-fix-rounds`)

By default a `REVIEW: FAIL` verdict settles the worker `needs` and waits for
you. Pass `--max-fix-rounds N` on `submit` (or `"max_fix_rounds": N` per job in
a JSON file; the CLI flag is the default for jobs that omit it) to let fan-out
run up to N fix rounds automatically:

1. When a review child settles `done` with an explicit `REVIEW: FAIL`, and the
   worker has fix rounds left, fan-out re-prompts the **same worker pane** with
   a fix prompt built from the verdict: the reviewer's reason, its evidence
   excerpt, the worker's worktree path/branch when it has one, and "re-run the
   tests, commit on the same branch, do not push". The worker record goes back
   to `working` (`review_id=null`, `review_status=pending`, `activity_seen=false`).
2. The next clean `done` starts a fresh review child (same `review_pane`) as
   usual. PASS ⇒ `accepted`; FAIL with rounds left ⇒ another fix round; FAIL
   with no rounds left ⇒ `needs` with reason `Review failed` and note
   `max fix rounds reached (used/max); last review: <reason>`.
3. If the fix prompt itself fails, the worker settles `needs` (or `error`)
   with reason `Fix prompt failed` and `review_status=attention`; the loop stops.
4. Only an explicit `REVIEW: FAIL` is auto-fixed. A missing verdict
   (`review_status=evidence`) and reviewer attention (`needs`/`error`/timeout)
   are never auto-fixed — they settle the worker as before.

Notes:

- The loop lives in the state machine, so it advances on `submit`, `status`
  and `wait`. While a worker is in a fix round its status is `working`, so
  `wait` keeps watching it and its new review child; the wait deadline is not
  extended per round, so size `--timeout` for all rounds.
- Workers without `--review-pane` are unaffected; `--max-fix-rounds` requires a
  reviewer to do anything.
- `0` (the default) disables auto-fix entirely; negative values are rejected.
- Records gain `max_fix_rounds`, `fix_rounds_used`, and `fix_history` (one entry
  per re-prompt: `round`, `review_id`, `verdict`, `reason`, `evidence`,
  `prompted_at`). Earlier review children stay in state as settled records.
- Mid-round reminders: if the worker blocks on an approval during a fix round,
  the record settles `needs` exactly like the first round; answer the prompt in
  the pane and `status`/`wait` revives it, then the loop continues.

State is stored at `~/.local/state/herdr-fanout/state.json` (outside any git
repo); set `HERDR_FANOUT_STATE` to override the path. Worktrees default under
`~/.local/state/herdr-fanout/worktrees`; set `HERDR_FANOUT_WORKTREE_ROOT` to
override that root. Each record also stores `id`, `pane_id`, `workspace`,
`label`, `prompt`, `effective_prompt`, `cwd`, `worktree_repo`, `worktree_path`,
`worktree_branch`, `worktree_base`, `worktree_base_commit`, `submitted_at`,
`baseline_agent_status`, `baseline_revision`, `baseline_state_change_seq`,
`baseline_completion_seq`, `status`, `activity_seen`, `last_seen_*` fields,
`last_change_at`, `last_observed_fp`, `reason`, `evidence`, `result`, `note`,
`messages`, `messages_sent`, `reports`, `reports_at`, `want_reports` and
`batch_id`.
SPAWN records also store `spawned`, `spawn_kind`, `spawn_label`,
`spawned_workspace_id`, `spawned_pane_id`, `spawned_tab_id`,
`spawned_agent_name`, `spawned_at`, `workspace_closed`, and
`spawned_workspace_closed_at`. Unused cwd/worktree/spawn fields are `null`
(except `spawned`/`workspace_closed`, which are `false`/`null`; and
`worktree_base_commit`, which is `null` for jobs that did not create a
worktree). `worktree remove` and `worktree merge` add `worktree_removed_at`,
`worktree_removed_bool`, `worktree_branch_deleted` and/or `merged_at`,
`merge_commit`, `merge_target` to the existing record; the record itself is never
deleted.

Exit codes: `0` success / clean settlement (`done`/`idle`/`accepted`), `1`
submit failure or refusal or `wait` observing `needs`/`error`/`stopped`/`stalled`,
`2` usage error, `3` `wait` timed out. `wait` uses per-pane deadlines and
`--any`, `--timeout`, `--poll-ms`, `--json`; one slow pane cannot hang the whole call.
`worktree remove` / `worktree merge` refuse (exit `1`, clear message) dirty
worktrees, dirty main checkouts, missing repos, already-merged branches, and
merge conflicts (conflicts are left in place for you to resolve or abort).

## Tests

Run from the skill's scripts directory (stub `herdr`, temporary real git repos,
no live agents):

```sh
/usr/bin/python3 ~/.hermes/profiles/herdr-orch/skills/herdr-fanout/scripts/test_herdr-fanout-worktree.py
```

The suite overrides the production poll/verify timings through environment
variables so it does not spend most of its time in poll sleeps (defaults are
unchanged for real use): `HERDR_FANOUT_SUBMIT_VERIFY_SEC` (5.0),
`HERDR_FANOUT_SUBMIT_POLL_SEC` (0.4), `HERDR_FANOUT_WAIT_POLL_MS` (1500) and
`HERDR_FANOUT_MIN_WAIT_POLL_SEC` (0.2).
