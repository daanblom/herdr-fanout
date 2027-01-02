#!/usr/bin/env python3
"""Tests for the `herdr-fanout` CLI (submit/status/wait/clean and worktrees).

Uses a stub `herdr` executable (no live agents, never prompts a real pane) and
temporary real git repositories under /tmp. Run:

    python3 test_herdr-fanout-worktree.py
"""

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "herdr-fanout"

# Stub `herdr`: a stateful fake (state file at HERDR_STUB_STATE) that records the
# workspaces, agents and prompts it sees. It never touches a real pane, and flips
# an agent to "done" once it has been prompted, so `submit` settles and reviews
# start. Failure injection is available through HERDR_STUB_FAIL_* env vars.
STUB = '''#!/usr/bin/env python3
import fcntl, json, os, sys, time

STATE_PATH = os.environ.get("HERDR_STUB_STATE")
_LOCK = None

def lock_state():
    """Serialize concurrent stub invocations so they cannot corrupt the state."""
    global _LOCK
    if STATE_PATH:
        _LOCK = open(STATE_PATH + ".lock", "a+")
        fcntl.flock(_LOCK.fileno(), fcntl.LOCK_EX)

def load():
    if STATE_PATH and os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            pass
    return {"workspaces": [], "agents": [], "prompts": [], "seq": 1}

def save(state):
    if STATE_PATH:
        tmp = "%s.tmp-%d" % (STATE_PATH, os.getpid())
        with open(tmp, "w") as fh:
            json.dump(state, fh)
        os.replace(tmp, STATE_PATH)

def out(obj):
    sys.stdout.write(json.dumps(obj))
    sys.exit(0)

def fail(code, message):
    sys.stderr.write(json.dumps({"error": {"code": code, "message": message}}))
    sys.exit(1)

def take(argv, flag):
    if flag in argv:
        i = argv.index(flag)
        return argv[i + 1], argv[:i] + argv[i + 2:]
    return None, argv

argv = sys.argv[1:]
lock_state()
state = load()

if argv and argv[0] == "workspace":
    sub = argv[1] if len(argv) > 1 else ""
    rest = argv[2:]
    if sub == "create":
        if os.environ.get("HERDR_STUB_FAIL_WORKSPACE_CREATE"):
            fail("workspace_create_failed", "stub workspace create failure")
        label, rest = take(rest, "--label")
        cwd, rest = take(rest, "--cwd")
        n = state["seq"]
        state["seq"] = n + 1
        ws_id = "w%d" % (n + 1)
        ws = {"workspace_id": ws_id, "label": label, "cwd": cwd,
              "root_pane_id": ws_id + ":p1", "tab_id": ws_id + ":t1"}
        state["workspaces"].append(ws)
        save(state)
        out({"result": {
            "workspace": {"workspace_id": ws_id, "label": label, "cwd": cwd},
            "tab": {"tab_id": ws["tab_id"]},
            "root_pane": {"pane_id": ws["root_pane_id"]}}})
    if sub == "list":
        out({"result": {"workspaces": [
            {"workspace_id": w["workspace_id"], "label": w["label"], "cwd": w["cwd"]}
            for w in state["workspaces"]]}})
    if sub == "close":
        ws_id = rest[0] if rest else None
        before = len(state["workspaces"])
        state["workspaces"] = [w for w in state["workspaces"]
                               if w["workspace_id"] != ws_id]
        save(state)
        if ws_id and len(state["workspaces"]) == before:
            fail("workspace_not_found", "no such workspace %s" % ws_id)
        out({"result": {"ok": True, "closed": ws_id}})
    out({"result": {}})

if argv and argv[0] == "agent":
    sub = argv[1] if len(argv) > 1 else ""
    rest = argv[2:]
    if sub == "start":
        if os.environ.get("HERDR_STUB_FAIL_AGENT_START"):
            fail("agent_start_failed", "stub agent start failure")
        if os.environ.get("HERDR_STUB_AGENT_NOT_READY"):
            fail("agent_not_ready", "stub agent blocked during startup")
        name = rest[0] if rest else "agent"
        kind, _ = take(rest, "--kind")
        pane, _ = take(rest, "--pane")
        state["agents"].append({"name": name, "kind": kind, "pane_id": pane})
        save(state)
        out({"result": {"agent": {"pane_id": pane, "agent": name, "agent_kind": kind}}})
    pane = rest[0] if rest else "w1:p1"
    if sub == "get":
        prompted = any(p["pane_id"] == pane for p in state["prompts"])
        agent_obj = {
            "pane_id": pane,
            "agent_status": "done" if prompted else "working",
            "revision": 3 if prompted else 2,
            "state_change_seq": 3 if prompted else 2,
            "completion_seq": 1,
            "workspace_id": pane.split(":")[0],
            "terminal_title_stripped": "stub", "agent": "stub"}
        ov = (state.get("agents_override") or {}).get(pane)
        if isinstance(ov, dict):
            agent_obj.update(ov)
        out({"result": {"agent": agent_obj}})
    if sub == "prompt":
        delay = float(os.environ.get("HERDR_STUB_PROMPT_DELAY") or 0)
        if delay:
            time.sleep(delay)
        after = os.environ.get("HERDR_STUB_FAIL_PROMPT_AFTER")
        if after is not None:
            pane_prompts = len([p for p in state["prompts"] if p["pane_id"] == pane])
            if pane_prompts >= int(after):
                fail(os.environ.get("HERDR_STUB_FAIL_PROMPT_CODE", "agent_blocked"),
                     "stub prompt failure")
        text = rest[1] if len(rest) > 1 else ""
        state["prompts"].append({"pane_id": pane, "text": text})
        save(state)
        out({"result": {"ok": True}})
    if sub == "read":
        source = None
        if "--source" in rest:
            source = rest[rest.index("--source") + 1]
        if source == "recent-unwrapped":
            ro = (state.get("report_override") or {}).get(pane)
            if isinstance(ro, str):
                sys.stdout.write(ro)
                sys.exit(0)
            rv = (state.get("read_override") or {}).get(pane)
            if isinstance(rv, list):
                text = rv.pop(0) if rv else "REVIEW: PASS\\n"
                state["read_override"][pane] = rv
                save(state)
            elif isinstance(rv, str):
                text = rv
            else:
                text = "REVIEW: PASS\\n"
            sys.stdout.write(text)
        else:
            sys.stdout.write("stub screen\\n")
        sys.exit(0)
    if sub == "explain":
        out({"result": {}})
if argv and argv[0] == "notification":
    sub = argv[1] if len(argv) > 1 else ""
    if sub == "show":
        title = argv[2] if len(argv) > 2 else ""
        body, _ = take(argv[2:], "--body")
        state.setdefault("notifications", []).append(
            {"title": title, "body": body})
        save(state)
    out({"result": {}})
out({"result": {}})
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="herdr-wt-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        stub = self.bin / "herdr"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.state = self.tmp / "state.json"
        self.wtroot = self.tmp / "worktrees"

        self.env = dict(os.environ)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env.get("PATH", "")
        self.env["HERDR_FANOUT_STATE"] = str(self.state)
        self.env["HERDR_FANOUT_WORKTREE_ROOT"] = str(self.wtroot)
        self.env["HERDR_STUB_STATE"] = str(self.tmp / "herdr-stub.json")
        # Keep the timing knobs short so the suite does not spend most of its
        # time in poll sleeps; production defaults stay unchanged.
        self.env["HERDR_FANOUT_SUBMIT_VERIFY_SEC"] = "0.5"
        self.env["HERDR_FANOUT_SUBMIT_POLL_SEC"] = "0.02"
        self.env["HERDR_FANOUT_WAIT_POLL_MS"] = "20"
        self.env["HERDR_FANOUT_MIN_WAIT_POLL_SEC"] = "0.02"
        self.env["GIT_CONFIG_GLOBAL"] = str(self.tmp / "gitconfig-none")
        self.env["GIT_CONFIG_SYSTEM"] = str(self.tmp / "gitconfig-none")
        self.env["GIT_AUTHOR_NAME"] = self.env["GIT_COMMITTER_NAME"] = "Test"
        self.env["GIT_AUTHOR_EMAIL"] = self.env["GIT_COMMITTER_EMAIL"] = "t@example.com"
        self.env["CODEX_HOME"] = str(self.tmp / "codex-home")

        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main", cwd=self.repo)
        self.git("config", "user.email", "t@example.com", cwd=self.repo)
        self.git("config", "user.name", "Test", cwd=self.repo)
        (self.repo / "a.txt").write_text("base\n")
        self.git("add", "a.txt", cwd=self.repo)
        self.git("commit", "-q", "-m", "initial", cwd=self.repo)

    # -- helpers -----------------------------------------------------------
    def git(self, *args, cwd):
        return subprocess.run(["git", "-C", str(cwd), *args], env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def fanout(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def records(self):
        return json.loads(self.state.read_text())["records"]

    def record(self, rid):
        return next(r for r in self.records() if r["id"] == rid)

    def stub_state(self):
        p = Path(self.env["HERDR_STUB_STATE"])
        return json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": []}

    def submit_worktree(self, pane="w1:p1"):
        r = self.fanout("submit", "--worktree", str(self.repo),
                        "--pane", pane, "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return [x for x in self.records() if x.get("worktree_path")][-1]

    def commit_in_worktree(self, rec, name, content, msg="work"):
        wt = Path(rec["worktree_path"])
        (wt / name).write_text(content)
        self.git("add", name, cwd=wt)
        self.git("commit", "-q", "-m", msg, cwd=wt)


class RepoInitTests(Base):
    def test_missing_repo_is_bootstrapped(self):
        repo = self.tmp / "new" / "proj"
        self.assertFalse(repo.exists())
        r = self.fanout("submit", "--worktree", str(repo), "--pane", "w1:p1",
                        "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x.get("worktree_path")][-1]
        self.assertTrue(rec["worktree_repo_initialized"])
        self.assertEqual(rec["worktree_repo"], str(repo.resolve()))
        self.assertTrue(repo.is_dir())
        log = self.git("log", "--oneline", cwd=repo).stdout.splitlines()
        self.assertEqual(len(log), 1, log)
        self.assertIn("Initial commit", log[0])
        self.assertTrue(Path(rec["worktree_path"]).is_dir())
        branch = self.git("rev-parse", "--abbrev-ref", "HEAD",
                          cwd=rec["worktree_path"]).stdout.strip()
        self.assertEqual(branch, rec["worktree_branch"])

    def test_empty_existing_dir_is_bootstrapped(self):
        repo = self.tmp / "emptyproj"
        repo.mkdir()
        r = self.fanout("submit", "--worktree", str(repo), "--pane", "w1:p1",
                        "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x.get("worktree_path")][-1]
        self.assertTrue(rec["worktree_repo_initialized"])
        self.assertEqual(rec["worktree_repo"], str(repo.resolve()))
        self.assertEqual(self.git("log", "--oneline", cwd=repo).stdout.count("\n"), 1)

    def test_existing_git_repo_not_marked_initialized(self):
        rec = self.submit_worktree()
        self.assertFalse(rec["worktree_repo_initialized"])

    def test_nonempty_non_git_dir_still_refused_untouched(self):
        repo = self.tmp / "notgit"
        repo.mkdir()
        (repo / "keep.txt").write_text("keep\n")
        r = self.fanout("submit", "--worktree", str(repo), "--pane", "w1:p1",
                        "--prompt", "x")
        self.assertEqual(r.returncode, 1)
        rec = self.records()[-1]
        self.assertEqual(rec["status"], "error")
        self.assertIn("Invalid worktree repo", rec["reason"])
        self.assertEqual((repo / "keep.txt").read_text(), "keep\n")
        self.assertEqual(sorted(p.name for p in repo.iterdir()), ["keep.txt"])
        self.assertEqual(self.stub_state()["prompts"], [])

    def test_spawn_on_missing_repo(self):
        repo = self.tmp / "brand" / "newproj"
        r = self.fanout("submit", "--worktree", str(repo), "--spawn",
                        "--spawn-kind", "codex", "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x.get("spawned")][-1]
        self.assertTrue(rec["worktree_repo_initialized"])
        self.assertTrue(Path(rec["worktree_path"]).is_dir())


class ListTests(Base):
    def test_list_table_and_json(self):
        rec = self.submit_worktree()
        self.commit_in_worktree(rec, "b.txt", "hi\n")

        before = self.state.read_text()
        r = self.fanout("worktree", "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(rec["id"], r.stdout)
        self.assertIn(rec["worktree_branch"], r.stdout)
        # list must be read-only: state file unchanged
        self.assertEqual(before, self.state.read_text())

        rj = self.fanout("worktree", "list", "--json")
        row = next(d for d in json.loads(rj.stdout) if d["id"] == rec["id"])
        self.assertTrue(row["present"])
        self.assertIs(row["dirty"], False)
        self.assertIs(row["merged"], False)
        self.assertEqual(row["merge_target"], "main")
        self.assertEqual(row["merged_into"], "no (main)")
        self.assertEqual(row["branch"], rec["worktree_branch"])

    def test_list_dirty_flag(self):
        rec = self.submit_worktree()
        (Path(rec["worktree_path"]) / "uncommitted.txt").write_text("x\n")
        rj = self.fanout("worktree", "list", "--id", rec["id"], "--json")
        row = json.loads(rj.stdout)[0]
        self.assertIs(row["dirty"], True)

    def test_list_unknown_id(self):
        r = self.fanout("worktree", "list", "--id", "fnope0000")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found", r.stderr)

    def test_list_no_records(self):
        r = self.fanout("worktree", "list")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no worktree records", r.stdout)


class MergeTests(Base):
    def test_merge_success_records_fields(self):
        rec = self.submit_worktree()
        self.commit_in_worktree(rec, "b.txt", "hi\n")

        r = self.fanout("worktree", "merge", "--id", rec["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.repo / "b.txt").exists(), "branch content merged into main")

        row = self.record(rec["id"])
        self.assertIn("merged_at", row)
        self.assertEqual(row["merge_target"], "main")
        self.assertTrue(row["merge_commit"])
        self.assertEqual(self.git("cat-file", "-e", row["merge_commit"], cwd=self.repo).returncode, 0)

        # list now reports merged into main
        rj = self.fanout("worktree", "list", "--id", rec["id"], "--json")
        d = json.loads(rj.stdout)[0]
        self.assertIs(d["merged"], True)
        self.assertEqual(d["merged_into"], "main")

    def test_merge_already_merged_refuses(self):
        rec = self.submit_worktree()
        self.commit_in_worktree(rec, "b.txt", "hi\n")
        self.assertEqual(self.fanout("worktree", "merge", "--id", rec["id"]).returncode, 0)
        head_before = self.git("rev-parse", "HEAD", cwd=self.repo).stdout.strip()

        r = self.fanout("worktree", "merge", "--id", rec["id"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("already merged", r.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.repo).stdout.strip(), head_before)

    def test_merge_refuses_dirty_main(self):
        rec = self.submit_worktree()
        self.commit_in_worktree(rec, "b.txt", "hi\n")
        (self.repo / "a.txt").write_text("dirty\n")  # uncommitted change in main checkout

        r = self.fanout("worktree", "merge", "--id", rec["id"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("not clean", r.stderr)
        self.assertFalse((self.repo / "b.txt").exists())

    def test_merge_conflict_leaves_conflict_state(self):
        rec = self.submit_worktree()
        self.commit_in_worktree(rec, "a.txt", "from-branch\n", msg="branch change")
        (self.repo / "a.txt").write_text("from-main\n")
        self.git("add", "a.txt", cwd=self.repo)
        self.git("commit", "-q", "-m", "main change", cwd=self.repo)

        r = self.fanout("worktree", "merge", "--id", rec["id"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("conflict", r.stderr.lower())
        # git left in a conflicted (unresolved) state
        self.assertEqual(
            self.git("rev-parse", "--verify", "--quiet", "MERGE_HEAD", cwd=self.repo).returncode, 0)
        # clean up in the test only (the tool never auto-aborts)
        self.git("merge", "--abort", cwd=self.repo)
        self.assertEqual(self.git("status", "--porcelain", cwd=self.repo).stdout.strip(), "")

    def test_merge_unknown_id(self):
        r = self.fanout("worktree", "merge", "--id", "fnope0000")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found", r.stderr)


class RemoveTests(Base):
    def test_remove_clean_delete_branch(self):
        rec = self.submit_worktree()
        self.commit_in_worktree(rec, "b.txt", "hi\n")
        self.assertEqual(self.fanout("worktree", "merge", "--id", rec["id"]).returncode, 0)
        wt, branch = rec["worktree_path"], rec["worktree_branch"]

        r = self.fanout("worktree", "remove", "--id", rec["id"], "--delete-branch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(Path(wt).exists())
        self.assertNotEqual(
            self.git("show-ref", "--verify", "--quiet", f"refs/heads/{branch}", cwd=self.repo).returncode, 0)

        row = self.record(rec["id"])
        self.assertTrue(row["worktree_removed_bool"])
        self.assertTrue(row["worktree_branch_deleted"])
        self.assertIn("worktree_removed_at", row)

    def test_remove_dirty_refused_then_forced(self):
        rec = self.submit_worktree()
        wt = Path(rec["worktree_path"])
        (wt / "dirty.txt").write_text("uncommitted\n")  # untracked -> dirty

        r = self.fanout("worktree", "remove", "--id", rec["id"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("uncommitted changes", r.stderr)
        self.assertTrue(wt.exists(), "worktree left intact after refusal")

        r2 = self.fanout("worktree", "remove", "--id", rec["id"], "--force")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertFalse(wt.exists())

    def test_remove_missing_path_prunes(self):
        rec = self.submit_worktree()
        wt = Path(rec["worktree_path"])
        shutil.rmtree(wt)
        self.assertFalse(wt.exists())

        r = self.fanout("worktree", "remove", "--id", rec["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("already gone", r.stdout)
        row = self.record(rec["id"])
        self.assertTrue(row["worktree_removed_bool"])
        # registration pruned from the repo
        self.assertNotIn(rec["worktree_path"],
                         self.git("worktree", "list", "--porcelain", cwd=self.repo).stdout)

    def test_remove_delete_branch_unmerged_refused(self):
        rec = self.submit_worktree()
        self.commit_in_worktree(rec, "b.txt", "hi\n")  # not merged
        r = self.fanout("worktree", "remove", "--id", rec["id"], "--delete-branch")
        # worktree removed, but branch not merged -> refusal (exit 1), branch kept
        self.assertEqual(r.returncode, 1)
        self.assertIn("not fully merged", r.stderr)
        self.assertFalse(Path(rec["worktree_path"]).exists())
        self.assertEqual(
            self.git("show-ref", "--verify", "--quiet",
                     f"refs/heads/{rec['worktree_branch']}", cwd=self.repo).returncode, 0)
        self.assertFalse(self.record(rec["id"])["worktree_branch_deleted"])

    def test_remove_unknown_and_non_worktree(self):
        r = self.fanout("worktree", "remove", "--id", "fnope0000")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found", r.stderr)

        r2 = self.fanout("submit", "--pane", "w2:p1", "--prompt", "x")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        nid = [x for x in self.records() if not x.get("worktree_path")][-1]["id"]
        r3 = self.fanout("worktree", "remove", "--id", nid)
        self.assertEqual(r3.returncode, 1)
        self.assertIn("no worktree", r3.stderr)


class SpawnTests(Base):
    def spawn(self, *extra, prompt="do the work"):
        return self.fanout("submit", "--worktree", str(self.repo),
                           "--spawn", "--spawn-kind", "codex", *extra,
                           "--prompt", prompt)

    def spawn_record(self, *extra):
        r = self.spawn(*extra)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return [x for x in self.records() if x.get("spawned")][-1]

    def test_spawn_creates_workspace_at_worktree_and_prompts_root_pane(self):
        rec = self.spawn_record()
        self.assertTrue(rec["spawned"])
        self.assertEqual(rec["spawn_kind"], "codex")
        self.assertTrue(rec["spawned_workspace_id"])
        self.assertTrue(rec["spawned_pane_id"])
        self.assertTrue(rec["spawned_tab_id"])
        self.assertEqual(rec["pane_id"], rec["spawned_pane_id"])
        self.assertEqual(rec["spawned_agent_name"], "fanout-" + rec["id"])
        self.assertEqual(rec["spawn_label"], "fanout-" + rec["id"])
        self.assertTrue(rec["spawned_at"])

        st = self.stub_state()
        ws = [w for w in st["workspaces"] if w["workspace_id"] == rec["spawned_workspace_id"]]
        self.assertEqual(len(ws), 1)
        # true isolation: the new workspace root pane cwd IS the worktree path
        self.assertEqual(Path(ws[0]["cwd"]).resolve(), Path(rec["worktree_path"]).resolve())
        ag = [a for a in st["agents"] if a["pane_id"] == rec["spawned_pane_id"]]
        self.assertEqual(len(ag), 1)
        self.assertEqual(ag[0]["kind"], "codex")
        prompts = [p for p in st["prompts"] if p["pane_id"] == rec["spawned_pane_id"]]
        self.assertTrue(prompts, "spawned root pane was prompted")
        self.assertIn("worktree", prompts[-1]["text"].lower())

    def test_spawn_label_override(self):
        rec = self.spawn_record("--spawn-label", "mylabel")
        self.assertEqual(rec["spawn_label"], "mylabel")
        st = self.stub_state()
        ws = [w for w in st["workspaces"] if w["workspace_id"] == rec["spawned_workspace_id"]][0]
        self.assertEqual(ws["label"], "mylabel")

    def test_json_spawn_string_kind(self):
        f = self.tmp / "j1.json"
        f.write_text(json.dumps([{"spawn": "codex", "prompt": "a",
                                  "worktree": str(self.repo)}]))
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x.get("spawned")][-1]
        self.assertEqual(rec["spawn_kind"], "codex")
        self.assertEqual(rec["spawn_label"], "fanout-" + rec["id"])

    def test_json_spawn_bool_with_kind_and_label(self):
        f = self.tmp / "j2.json"
        f.write_text(json.dumps([{"spawn": True, "spawn_kind": "opencode",
                                  "spawn_label": "jl", "prompt": "b",
                                  "worktree": str(self.repo)}]))
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x.get("spawned")][-1]
        self.assertEqual(rec["spawn_kind"], "opencode")
        self.assertEqual(rec["spawn_label"], "jl")

    def test_spawn_without_worktree_refused(self):
        r = self.fanout("submit", "--spawn", "--spawn-kind", "codex", "--prompt", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("worktree", (r.stderr + r.stdout).lower())
        self.assertEqual(self.stub_state()["workspaces"], [])  # no resources created
        rec = self.records()[-1]
        self.assertEqual(rec["status"], "error")
        self.assertIsNone(rec["spawned_workspace_id"])
        self.assertFalse(rec["spawned"])

    def test_spawn_kind_required(self):
        r = self.fanout("submit", "--worktree", str(self.repo), "--spawn", "--prompt", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("spawn-kind", r.stderr.lower())
        self.assertEqual(self.stub_state()["workspaces"], [])

    def test_pane_with_spawn_refused(self):
        r = self.fanout("submit", "--worktree", str(self.repo), "--spawn",
                        "--spawn-kind", "codex", "--pane", "w1:p1", "--prompt", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("spawn", r.stderr.lower())
        self.assertEqual(self.stub_state()["workspaces"], [])

    def test_workspace_create_failure_recorded(self):
        self.env["HERDR_STUB_FAIL_WORKSPACE_CREATE"] = "1"
        r = self.spawn()
        self.assertEqual(r.returncode, 1)
        rec = [x for x in self.records() if x.get("worktree_path")][-1]
        self.assertEqual(rec["status"], "error")
        self.assertIn("Workspace create", rec["reason"])
        self.assertIsNone(rec["spawned_workspace_id"])
        self.assertTrue(rec["worktree_path"])  # worktree was still created and recorded
        self.assertEqual(self.stub_state()["workspaces"], [])

    def test_agent_start_failure_recorded_and_cleanup(self):
        self.env["HERDR_STUB_FAIL_AGENT_START"] = "1"
        r = self.spawn()
        self.assertEqual(r.returncode, 1)
        rec = [x for x in self.records() if x.get("spawned_workspace_id")][-1]
        self.assertEqual(rec["status"], "error")
        self.assertTrue(rec["spawned_workspace_id"])
        self.assertTrue(rec["workspace_closed"])  # cleanup attempted
        self.assertTrue(rec["spawned_workspace_closed_at"])
        # the just-created workspace was closed; no leak
        st = self.stub_state()
        self.assertEqual(
            [w for w in st["workspaces"] if w["workspace_id"] == rec["spawned_workspace_id"]], [])

    def test_agent_not_ready_recorded_and_cleanup(self):
        self.env["HERDR_STUB_AGENT_NOT_READY"] = "1"
        r = self.spawn()
        self.assertEqual(r.returncode, 1)
        rec = [x for x in self.records() if x.get("spawned_workspace_id")][-1]
        self.assertIn("blocked", rec["reason"].lower())
        self.assertTrue(rec["workspace_closed"])

    def test_non_spawn_pane_submit_has_no_spawn_fields(self):
        r = self.fanout("submit", "--pane", "w1:p1", "--prompt", "x")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.records()[-1]
        self.assertFalse(rec["spawned"])
        self.assertIsNone(rec["spawned_workspace_id"])
        self.assertIsNone(rec["spawned_pane_id"])

    def test_codex_spawn_adds_repo_folder_trust_once(self):
        rec = self.spawn_record()
        self.assertTrue(rec["codex_trust_added"])
        cfg = Path(self.env["CODEX_HOME"]) / "config.toml"
        text = cfg.read_text()
        root = str(self.repo.resolve())
        self.assertIn(f'[projects."{root}"]', text)
        self.assertEqual(text.count(f'[projects."{root}"]'), 1)
        # second spawn in the same repo reuses the existing trust entry
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec2 = [x for x in self.records() if x.get("spawned")][-1]
        self.assertFalse(rec2["codex_trust_added"])
        self.assertEqual(cfg.read_text().count(f'[projects."{root}"]'), 1)

    def test_non_codex_spawn_leaves_codex_config_alone(self):
        r = self.fanout("submit", "--worktree", str(self.repo), "--spawn",
                        "--spawn-kind", "opencode", "--prompt", "x")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x.get("spawned")][-1]
        self.assertFalse(rec["codex_trust_added"])
        self.assertFalse((Path(self.env["CODEX_HOME"]) / "config.toml").exists())


class SpawnLifecycleTests(Base):
    def _spawn(self):
        r = self.fanout("submit", "--worktree", str(self.repo), "--spawn",
                        "--spawn-kind", "codex", "--prompt", "x")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return [x for x in self.records() if x.get("spawned")][-1]

    def test_list_shows_spawned_column_and_json_fields(self):
        rec = self._spawn()
        r = self.fanout("worktree", "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SPAWNED", r.stdout)
        self.assertIn(rec["spawned_workspace_id"], r.stdout)
        rj = self.fanout("worktree", "list", "--json")
        row = next(d for d in json.loads(rj.stdout) if d["id"] == rec["id"])
        self.assertTrue(row["spawned"])
        self.assertEqual(row["spawned_workspace_id"], rec["spawned_workspace_id"])
        self.assertEqual(row["spawned_pane_id"], rec["spawned_pane_id"])
        self.assertEqual(row["spawn_kind"], "codex")
        self.assertEqual(row["spawned_agent_name"], rec["spawned_agent_name"])

    def test_remove_refuses_while_spawned_workspace_live(self):
        rec = self._spawn()
        r = self.fanout("worktree", "remove", "--id", rec["id"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("spawned workspace", r.stderr.lower())
        self.assertIn("--close-workspace", r.stderr)
        self.assertTrue(Path(rec["worktree_path"]).exists())

    def test_remove_close_workspace_then_removes(self):
        rec = self._spawn()
        ws = rec["spawned_workspace_id"]
        r = self.fanout("worktree", "remove", "--id", rec["id"], "--close-workspace")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse(Path(rec["worktree_path"]).exists())
        row = self.record(rec["id"])
        self.assertTrue(row["workspace_closed"])
        self.assertTrue(row["spawned_workspace_closed_at"])
        self.assertTrue(row["worktree_removed_bool"])
        st = self.stub_state()
        self.assertEqual([w for w in st["workspaces"] if w["workspace_id"] == ws], [])

    def test_remove_proceeds_when_spawned_workspace_gone(self):
        rec = self._spawn()
        # Simulate the workspace already being gone, then remove without the flag.
        st = self.stub_state()
        st["workspaces"] = [w for w in st["workspaces"]
                            if w["workspace_id"] != rec["spawned_workspace_id"]]
        Path(self.env["HERDR_STUB_STATE"]).write_text(json.dumps(st))
        r = self.fanout("worktree", "remove", "--id", rec["id"])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse(Path(rec["worktree_path"]).exists())
        self.assertTrue(self.record(rec["id"])["workspace_closed"])

    def test_spawn_and_non_spawn_merge_unchanged(self):
        # merge works on the branch whether spawned or not; workspace not closed
        rec = self._spawn()
        wt = Path(rec["worktree_path"])
        (wt / "b.txt").write_text("hi\n")
        self.git("add", "b.txt", cwd=wt)
        self.git("commit", "-q", "-m", "work", cwd=wt)
        r = self.fanout("worktree", "merge", "--id", rec["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        row = self.record(rec["id"])
        self.assertIn("merged_at", row)
        self.assertIsNone(row["workspace_closed"])  # merge never closes spawned workspace


class AttentionReviveTests(Base):
    """Re-checking `needs` records after the human answers the prompt."""

    def edit_records(self, fn):
        s = json.loads(self.state.read_text())
        fn(s)
        self.state.write_text(json.dumps(s))

    def set_agent_override(self, pane, **kw):
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": [], "seq": 1}
        st.setdefault("agents_override", {})[pane] = kw
        p.write_text(json.dumps(st))

    def make_needs(self, rid, fp_status="blocked", rev=5, sseq=5):
        def fn(s):
            rec = next(r for r in s["records"] if r["id"] == rid)
            rec["status"] = "needs"
            rec["reason"] = "Asks permission"
            rec["evidence"] = "state=blocked | visible_blocker=True"
            rec["result"] = "needs: Asks permission; NOT answered"
            rec["note"] = "manual inspection required"
            rec["last_seen_agent_status"] = fp_status
            rec["last_seen_revision"] = rev
            rec["last_seen_state_change_seq"] = sseq
            rec["last_observed_fp"] = json.dumps([fp_status, rev, sseq], sort_keys=True)
        self.edit_records(fn)

    def test_still_blocked_prompt_stays_frozen(self):
        self.fanout("submit", "--pane", "w1:p1", "--prompt", "do the work")
        rid = self.records()[-1]["id"]
        self.make_needs(rid)
        self.set_agent_override("w1:p1", agent_status="blocked",
                                revision=5, state_change_seq=5)
        r = self.fanout("status", "--id", rid)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record(rid)
        self.assertEqual(rec["status"], "needs")
        self.assertEqual(rec["reason"], "Asks permission")
        self.assertEqual(rec["result"], "needs: Asks permission; NOT answered")
        self.assertIn("NOT answered", r.stdout)

    def test_answered_prompt_resumes_worker_to_done(self):
        self.fanout("submit", "--pane", "w1:p1", "--prompt", "do the work")
        rid = self.records()[-1]["id"]
        self.make_needs(rid)
        self.set_agent_override("w1:p1", agent_status="done",
                                revision=8, state_change_seq=8)
        r = self.fanout("status", "--id", rid)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record(rid)
        self.assertEqual(rec["status"], "done")
        self.assertNotIn("needs", r.stdout)

    def test_answered_prompt_resumes_into_working(self):
        self.fanout("submit", "--pane", "w1:p1", "--prompt", "do the work")
        rid = self.records()[-1]["id"]
        self.make_needs(rid)
        self.set_agent_override("w1:p1", agent_status="working",
                                revision=8, state_change_seq=8)
        r = self.fanout("status", "--id", rid)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record(rid)
        self.assertEqual(rec["status"], "working")
        self.assertEqual(rec["result"], "working (activity observed)")

    def test_answered_reviewer_prompt_accepts_worker(self):
        r0 = self.fanout("submit", "--pane", "w1:p1", "--review-pane", "w1:p2",
                         "--prompt", "do the work")
        self.assertEqual(r0.returncode, 0, r0.stderr + r0.stdout)
        worker = [x for x in self.records() if x.get("review_id")][-1]
        child_id = worker["review_id"]

        def fn(s):
            w = next(r for r in s["records"] if r["id"] == worker["id"])
            w.update(status="needs", reason="Reviewer: Needs your attention",
                     evidence="Needs your attention: manual inspection required",
                     result="needs: Reviewer: Needs your attention; NOT answered",
                     note="reviewer attention; not answered",
                     review_status="attention", review_verdict=None,
                     review_settled_at="2026-01-01T00:00:00+00:00")
            c = next(r for r in s["records"] if r["id"] == child_id)
            c.update(status="needs", reason="Asks permission",
                     evidence="state=blocked | visible_blocker=True",
                     result="needs: Asks permission; NOT answered",
                     note="manual inspection required",
                     last_seen_agent_status="blocked", last_seen_revision=5,
                     last_seen_state_change_seq=5,
                     last_observed_fp=json.dumps(["blocked", 5, 5], sort_keys=True))
        self.edit_records(fn)
        self.set_agent_override("w1:p2", agent_status="done",
                                revision=9, state_change_seq=9)
        r = self.fanout("status", "--id", worker["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        w = self.record(worker["id"])
        self.assertEqual(w["status"], "accepted")
        self.assertEqual(w["review_status"], "passed")
        self.assertEqual(w["review_verdict"], "PASS")


class AutoFixTests(Base):
    """Automatic fix rounds after a reviewer REVIEW: FAIL (--max-fix-rounds)."""

    def set_review_outputs(self, pane, outputs):
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": [], "seq": 1}
        st.setdefault("read_override", {})[pane] = list(outputs)
        p.write_text(json.dumps(st))

    def worker_prompts(self, pane="w1:p1"):
        return [p for p in self.stub_state()["prompts"] if p["pane_id"] == pane]

    def test_fail_round_then_pass(self):
        self.set_review_outputs("w1:p2", [
            "Inspecting...\n\nREVIEW: FAIL: missing docs and tests\n",
            "Looks good\n\nREVIEW: PASS\n",
        ])
        r = self.fanout("submit", "--pane", "w1:p1", "--review-pane", "w1:p2",
                        "--max-fix-rounds", "2", "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("kind") == "worker"][-1]
        self.assertEqual(worker["max_fix_rounds"], 2)
        self.assertEqual(worker["fix_rounds_used"], 1)
        self.assertEqual(worker["status"], "working")
        self.assertEqual(worker["review_status"], "pending")
        self.assertIsNone(worker["review_id"])
        self.assertEqual(worker["fix_history"][0]["round"], 1)
        self.assertEqual(worker["fix_history"][0]["reason"], "missing docs and tests")

        prompts = self.worker_prompts()
        self.assertEqual(len(prompts), 2)
        self.assertIn("missing docs and tests", prompts[1]["text"])
        self.assertIn("Reviewer feedback", prompts[1]["text"])
        self.assertIn("do not modify any other checkout", prompts[1]["text"])

        w = self.fanout("wait", "--id", worker["id"], "--timeout", "8000")
        self.assertEqual(w.returncode, 0, w.stderr + w.stdout)
        row = self.record(worker["id"])
        self.assertEqual(row["status"], "accepted")
        self.assertEqual(row["review_status"], "passed")
        self.assertEqual(row["review_verdict"], "PASS")
        self.assertEqual(row["fix_rounds_used"], 1)
        self.assertEqual(len(self.worker_prompts()), 2)
        # a fresh review child was created for the fix round
        reviews = [x for x in self.records() if x.get("kind") == "review"]
        self.assertEqual(len(reviews), 2)

    def test_max_fix_rounds_exhausted(self):
        self.set_review_outputs("w1:p2", [
            "REVIEW: FAIL: still broken\n",
            "REVIEW: FAIL: still broken\n",
        ])
        r = self.fanout("submit", "--pane", "w1:p1", "--review-pane", "w1:p2",
                        "--max-fix-rounds", "1", "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("kind") == "worker"][-1]
        self.assertEqual(worker["fix_rounds_used"], 1)

        w = self.fanout("wait", "--id", worker["id"], "--timeout", "8000")
        self.assertEqual(w.returncode, 1, w.stderr + w.stdout)
        row = self.record(worker["id"])
        self.assertEqual(row["status"], "needs")
        self.assertEqual(row["reason"], "Review failed")
        self.assertEqual(row["review_status"], "failed")
        self.assertEqual(row["fix_rounds_used"], 1)
        self.assertIn("max fix rounds reached", row["note"])
        self.assertEqual(len(self.worker_prompts()), 2)  # initial + one fix round

    def test_no_auto_fix_by_default(self):
        self.set_review_outputs("w1:p2", ["REVIEW: FAIL: nope\n"])
        r = self.fanout("submit", "--pane", "w1:p1", "--review-pane", "w1:p2",
                        "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("kind") == "worker"][-1]
        row = self.record(worker["id"])
        self.assertEqual(row["status"], "needs")
        self.assertEqual(row["reason"], "Review failed")
        self.assertEqual(row["review_status"], "failed")
        self.assertEqual(row["fix_rounds_used"], 0)
        self.assertEqual(row["fix_history"], [])
        self.assertEqual(len(self.worker_prompts()), 1)

    def test_missing_verdict_is_not_auto_fixed(self):
        self.set_review_outputs("w1:p2", ["I forgot the verdict line\n"])
        r = self.fanout("submit", "--pane", "w1:p1", "--review-pane", "w1:p2",
                        "--max-fix-rounds", "2", "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("kind") == "worker"][-1]
        row = self.record(worker["id"])
        self.assertEqual(row["status"], "needs")
        self.assertEqual(row["review_status"], "evidence")
        self.assertEqual(row["fix_rounds_used"], 0)
        self.assertEqual(len(self.worker_prompts()), 1)

    def test_fix_prompt_failure_settles_with_attention(self):
        self.set_review_outputs("w1:p2", ["REVIEW: FAIL: fix me\n"])
        self.env["HERDR_STUB_FAIL_PROMPT_AFTER"] = "1"
        r = self.fanout("submit", "--pane", "w1:p1", "--review-pane", "w1:p2",
                        "--max-fix-rounds", "2", "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("kind") == "worker"][-1]
        row = self.record(worker["id"])
        self.assertEqual(row["status"], "needs")
        self.assertEqual(row["reason"], "Fix prompt failed")
        self.assertEqual(row["review_status"], "attention")
        self.assertEqual(row["fix_rounds_used"], 0)
        self.assertEqual(row["fix_history"], [])
        self.assertIn("agent_blocked", row["evidence"])
        self.assertEqual(len(self.worker_prompts()), 1)

    def test_json_job_max_fix_rounds(self):
        self.set_review_outputs("w1:p2", [
            "REVIEW: FAIL: tweak it\n",
            "REVIEW: PASS\n",
        ])
        jobs = self.tmp / "jobs.json"
        jobs.write_text(json.dumps([
            {"pane": "w1:p1", "review_pane": "w1:p2", "prompt": "work",
             "max_fix_rounds": 1},
        ]))
        r = self.fanout("submit", "--file", str(jobs))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("kind") == "worker"][-1]
        self.assertEqual(worker["max_fix_rounds"], 1)
        self.assertEqual(worker["fix_rounds_used"], 1)
        w = self.fanout("wait", "--id", worker["id"], "--timeout", "8000")
        self.assertEqual(w.returncode, 0, w.stderr + w.stdout)
        self.assertEqual(self.record(worker["id"])["status"], "accepted")

    def test_worktree_fix_prompt_names_path_and_branch(self):
        self.set_review_outputs("w1:p2", [
            "REVIEW: FAIL: add edge-case test\n",
            "REVIEW: PASS\n",
        ])
        r = self.fanout("submit", "--worktree", str(self.repo), "--pane", "w1:p1",
                        "--review-pane", "w1:p2", "--max-fix-rounds", "1",
                        "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records()
                  if x.get("worktree_path") and x.get("kind") == "worker"][-1]
        self.assertEqual(worker["fix_rounds_used"], 1)
        prompt = self.worker_prompts()[-1]["text"]
        self.assertIn(worker["worktree_path"], prompt)
        self.assertIn(worker["worktree_branch"], prompt)
        w = self.fanout("wait", "--id", worker["id"], "--timeout", "8000")
        self.assertEqual(w.returncode, 0, w.stderr + w.stdout)
        self.assertEqual(self.record(worker["id"])["status"], "accepted")

    def test_invalid_max_fix_rounds_rejected(self):
        r = self.fanout("submit", "--pane", "w1:p1", "--prompt", "x",
                        "--max-fix-rounds", "-1")
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn("max-fix-rounds", r.stderr)
        jobs = self.tmp / "bad.json"
        jobs.write_text(json.dumps([
            {"pane": "w1:p1", "prompt": "x", "max_fix_rounds": True},
        ]))
        r = self.fanout("submit", "--file", str(jobs))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn("max_fix_rounds", r.stderr)


class SpawnReviewTests(Base):
    def test_review_pane_matching_worker_pane_is_refused(self):
        # stub layout: first spawned workspace is w2 and its root pane w2:p1
        r = self.fanout("submit", "--worktree", str(self.repo), "--spawn",
                        "--spawn-kind", "codex", "--review-pane", "w2:p1",
                        "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("spawned")][-1]
        self.assertEqual(worker["pane_id"], "w2:p1")
        row = self.record(worker["id"])
        self.assertEqual(row["status"], "done")  # finished work stays visible
        self.assertEqual(row["review_status"], "error")
        self.assertIsNone(row["review_id"])
        prompts = [p for p in self.stub_state()["prompts"] if p["pane_id"] == "w2:p1"]
        self.assertEqual(len(prompts), 1)  # worker prompt only; no review prompt

    def test_reviewer_flow_with_spawned_worker(self):
        r = self.fanout("submit", "--worktree", str(self.repo), "--spawn",
                        "--spawn-kind", "codex", "--review-pane", "w9:p1",
                        "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("spawned")][-1]
        self.assertTrue(worker["review_id"])
        self.assertEqual(worker["review_pane"], "w9:p1")
        child = self.record(worker["review_id"])
        self.assertEqual(child["kind"], "review")
        self.assertEqual(child["pane_id"], "w9:p1")
        self.assertTrue(worker["spawned_workspace_id"])
        reviewer_prompts = [p for p in self.stub_state()["prompts"] if p["pane_id"] == "w9:p1"]
        self.assertTrue(reviewer_prompts, "reviewer pane was prompted")

        # The reviewer flow completes (worker accepted); spawn fields are retained.
        w = self.fanout("wait", "--id", worker["id"], "--timeout", "8000")
        self.assertEqual(w.returncode, 0, w.stderr + w.stdout)
        row = self.record(worker["id"])
        self.assertEqual(row["status"], "accepted")
        self.assertEqual(row["review_status"], "passed")
        self.assertEqual(row["spawned_workspace_id"], worker["spawned_workspace_id"])
        self.assertEqual(row["spawned_pane_id"], worker["spawned_pane_id"])
        self.assertTrue(row["spawned"])


class ConcurrentSubmitTests(Base):
    """Duplicate-pane guard must hold across concurrent submits."""

    def submit_proc(self, args, env=None):
        e = dict(self.env)
        if env:
            e.update(env)
        return subprocess.Popen(
            [sys.executable, str(SCRIPT), *args],
            env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def set_agent_override(self, pane, **kw):
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": [], "seq": 1}
        st.setdefault("agents_override", {})[pane] = kw
        p.write_text(json.dumps(st))

    def finish(self, proc):
        out, err = proc.communicate(timeout=30)
        return proc.returncode, out, err

    def test_concurrent_submits_same_pane_yield_one_refusal(self):
        # Keep the accepted record active so the second submit's guard sees it.
        self.set_agent_override("w1:p1", agent_status="working",
                                revision=2, state_change_seq=2)
        env = {"HERDR_STUB_PROMPT_DELAY": "1.0"}
        p1 = self.submit_proc(
            ["submit", "--pane", "w1:p1", "--prompt", "first"], env)
        p2 = self.submit_proc(
            ["submit", "--pane", "w1:p1", "--prompt", "second"], env)
        results = [self.finish(p1), self.finish(p2)]
        self.assertEqual(sorted(r[0] for r in results), [0, 1], results)
        refused = [r for r in results if r[0] == 1][0]
        self.assertIn("already has active record", refused[2])
        self.assertEqual(
            len([r for r in self.records() if r["pane_id"] == "w1:p1"]), 1)
        self.assertEqual(
            len([p for p in self.stub_state().get("prompts", [])
                 if p["pane_id"] == "w1:p1"]), 1)

    def test_concurrent_json_and_cli_submit_same_pane_yield_one_refusal(self):
        self.set_agent_override("w1:p1", agent_status="working",
                                revision=2, state_change_seq=2)
        jobs = self.tmp / "jobs.json"
        jobs.write_text(json.dumps(
            [{"pane": "w1:p1", "prompt": "from file"}]))
        env = {"HERDR_STUB_PROMPT_DELAY": "0.8"}
        p1 = self.submit_proc(["submit", "--file", str(jobs)], env)
        p2 = self.submit_proc(
            ["submit", "--pane", "w1:p1", "--prompt", "from cli"], env)
        results = [self.finish(p1), self.finish(p2)]
        self.assertEqual(sorted(r[0] for r in results), [0, 1], results)
        self.assertEqual(len(self.records()), 1)

    def test_concurrent_submits_different_panes_both_accepted(self):
        env = {"HERDR_STUB_PROMPT_DELAY": "0.4"}
        p1 = self.submit_proc(
            ["submit", "--pane", "w1:p1", "--prompt", "one"], env)
        p2 = self.submit_proc(
            ["submit", "--pane", "w2:p1", "--prompt", "two"], env)
        results = [self.finish(p1), self.finish(p2)]
        self.assertEqual([r[0] for r in results], [0, 0], results)
        self.assertEqual(
            sorted(r["pane_id"] for r in self.records()), ["w1:p1", "w2:p1"])

    def test_force_allows_duplicate_active_pane(self):
        self.set_agent_override("w1:p1", agent_status="working",
                                revision=2, state_change_seq=2)
        r1 = self.fanout("submit", "--pane", "w1:p1", "--prompt", "first")
        self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
        r2 = self.fanout("submit", "--pane", "w1:p1", "--prompt", "second")
        self.assertEqual(r2.returncode, 1, r2.stderr + r2.stdout)
        self.assertIn("already has active record", r2.stderr)
        r3 = self.fanout("submit", "--pane", "w1:p1", "--prompt", "third",
                         "--force")
        self.assertEqual(r3.returncode, 0, r3.stderr + r3.stdout)
        self.assertEqual(
            len([r for r in self.records() if r["pane_id"] == "w1:p1"]), 2)

    def test_sequential_submit_after_settled_record_still_allowed(self):
        r1 = self.fanout("submit", "--pane", "w1:p1", "--prompt", "first")
        self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
        self.assertEqual(self.records()[0]["status"], "done")
        r2 = self.fanout("submit", "--pane", "w1:p1", "--prompt", "second")
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        self.assertEqual(len(self.records()), 2)


class StubOverrides(Base):
    """Shared helpers for stub agent overrides and direct state edits.

    Not a test case itself (no test_* methods); the three suites below extend it.
    """

    def set_agent_override(self, pane, **kw):
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": [], "seq": 1}
        st.setdefault("agents_override", {})[pane] = kw
        p.write_text(json.dumps(st))

    def keep_working(self, pane, revision=2, state_change_seq=2):
        """Pin a pane to a flat, non-settling `working` fingerprint."""
        self.set_agent_override(pane, agent_status="working",
                                revision=revision, state_change_seq=state_change_seq)

    def edit_records(self, fn):
        s = json.loads(self.state.read_text())
        fn(s)
        self.state.write_text(json.dumps(s))

    def set_record(self, rid, **kw):
        def fn(s):
            next(r for r in s["records"] if r["id"] == rid).update(kw)
        self.edit_records(fn)

    def _age(self, rid, field, seconds):
        ts = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(seconds=seconds)).isoformat(timespec="seconds")
        self.set_record(rid, **{field: ts})

    def age_last_change(self, rid, seconds):
        self._age(rid, "last_change_at", seconds)

    def age_last_seen(self, rid, seconds):
        self._age(rid, "last_seen_at", seconds)

    def set_report_output(self, pane, text):
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": [], "seq": 1}
        st.setdefault("report_override", {})[pane] = text
        p.write_text(json.dumps(st))

    def submit_ok(self, *args):
        r = self.fanout("submit", *args)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r

    def by_pane(self, pane):
        return next(r for r in self.records() if r["pane_id"] == pane)


class WaitTests(StubOverrides):
    """`wait` filters, --any, --json and the timeout exit path (exit 3)."""

    def test_no_outstanding_records_returns_immediately(self):
        r = self.fanout("wait", "--timeout", "5000")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no outstanding records to wait for", r.stdout)

    def test_no_outstanding_records_json_is_empty_list(self):
        r = self.fanout("wait", "--json", "--timeout", "5000")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [])
        self.assertNotIn("waiting on", r.stdout)

    def test_settled_id_is_reported_and_not_waited_on(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        self.assertEqual(self.record(rid)["status"], "done")
        r = self.fanout("wait", "--id", rid, "--timeout", "5000")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("already settled", r.stdout)

    def test_unknown_id_exits_attention(self):
        r = self.fanout("wait", "--id", "fnope0000", "--timeout", "5000")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found", r.stderr)

    def test_timeout_marks_record_and_exits_3(self):
        self.keep_working("w1:p1")
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        self.assertEqual(self.record(rid)["status"], "working")
        r = self.fanout("wait", "--id", rid, "--timeout", "400",
                        "--poll-ms", "100", "--stall-seconds", "3600")
        self.assertEqual(r.returncode, 3, r.stderr + r.stdout)
        rec = self.record(rid)
        self.assertEqual(rec["status"], "timeout")
        self.assertEqual(rec["reason"], "Timed out")
        self.assertEqual(rec["result"], "wait timed out after 400ms")
        self.assertIn("waiting on 1 record(s), timeout 400ms, poll 100ms, "
                      "stall 3600s, mode=all", r.stdout)

    def test_wait_json_prints_records_without_preamble(self):
        self.keep_working("w1:p1")
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        r = self.fanout("wait", "--id", rid, "--json", "--timeout", "400",
                        "--poll-ms", "100", "--stall-seconds", "3600")
        self.assertEqual(r.returncode, 3, r.stderr + r.stdout)
        self.assertNotIn("waiting on", r.stdout)
        rows = json.loads(r.stdout)
        self.assertEqual([x["id"] for x in rows], [rid])
        self.assertEqual(rows[0]["status"], "timeout")

    def test_any_returns_on_first_settlement_and_leaves_the_rest(self):
        self.keep_working("w1:p1")
        self.keep_working("w2:p1")
        self.submit_ok("--pane", "w1:p1", "--prompt", "slow",
                       "--pane", "w2:p1", "--prompt", "quick")
        slow, quick = self.by_pane("w1:p1"), self.by_pane("w2:p1")
        # w2 settles on the first poll; w1 is still pinned at `working`.
        self.set_agent_override("w2:p1", agent_status="done",
                                revision=9, state_change_seq=9)
        r = self.fanout("wait", "--any", "--timeout", "8000", "--poll-ms", "100")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn(f"first settled: {quick['id']} w2:p1 done", r.stdout)
        self.assertIn("mode=any", r.stdout)
        self.assertEqual(self.record(slow["id"])["status"], "working")
        self.assertEqual(self.record(quick["id"])["status"], "done")

    def test_pane_filter_ignores_other_panes(self):
        self.keep_working("w1:p1")
        self.keep_working("w2:p1")
        self.submit_ok("--pane", "w1:p1", "--prompt", "one",
                       "--pane", "w2:p1", "--prompt", "two")
        r = self.fanout("wait", "--pane", "w2:p1", "--timeout", "400",
                        "--poll-ms", "100", "--stall-seconds", "3600")
        self.assertEqual(r.returncode, 3, r.stderr + r.stdout)
        self.assertIn("waiting on 1 record(s)", r.stdout)
        self.assertEqual(self.record(self.by_pane("w2:p1")["id"])["status"], "timeout")
        self.assertEqual(self.record(self.by_pane("w1:p1")["id"])["status"], "working")

    def test_pane_filter_with_only_settled_records_settles_clean(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        r = self.fanout("wait", "--pane", "w1:p1", "--timeout", "5000")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("no outstanding records to wait for", r.stdout)


class StatusTests(StubOverrides):
    """`status` record selection, active-only refresh and stall detection."""

    def test_json_lists_all_selected_records(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "a",
                       "--pane", "w2:p1", "--prompt", "b")
        r = self.fanout("status", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(r.stdout)
        self.assertEqual(sorted(x["id"] for x in rows),
                         sorted(x["id"] for x in self.records()))
        self.assertEqual({x["pane_id"] for x in rows}, {"w1:p1", "w2:p1"})

    def test_pane_filter_limits_output(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "a",
                       "--pane", "w2:p1", "--prompt", "b")
        r = self.fanout("status", "--pane", "w2:p1", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([x["pane_id"] for x in json.loads(r.stdout)], ["w2:p1"])
        # The other pane's record is untouched and not printed.
        w1 = self.by_pane("w1:p1")
        self.assertNotIn(w1["id"], r.stdout)

    def test_refreshes_active_record_from_pane(self):
        self.keep_working("w1:p1")
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        self.assertEqual(self.record(rid)["status"], "working")
        self.set_agent_override("w1:p1", agent_status="done",
                                revision=9, state_change_seq=9)
        r = self.fanout("status", "--id", rid)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record(rid)
        self.assertEqual(rec["status"], "done")
        self.assertEqual(rec["last_seen_revision"], 9)

    def test_leaves_settled_record_frozen(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        self.assertEqual(self.record(rid)["status"], "done")
        seen_before = self.record(rid)["last_seen_revision"]
        # A settled row must not be re-derived from live pane state.
        self.set_agent_override("w1:p1", agent_status="working",
                                revision=42, state_change_seq=42)
        r = self.fanout("status", "--id", rid)
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record(rid)
        self.assertEqual(rec["status"], "done")
        self.assertEqual(rec["last_seen_revision"], seen_before)

    def test_stall_seconds_marks_stalled(self):
        self.keep_working("w1:p1")
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        self.assertEqual(self.record(rid)["status"], "working")
        self.assertIn("last_screen_fp", self.record(rid))
        self.age_last_change(rid, 7200)
        r = self.fanout("status", "--id", rid, "--stall-seconds", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record(rid)
        self.assertEqual(rec["status"], "stalled")
        self.assertEqual(rec["reason"], "No activity for 1s")
        self.assertIn("state_change_seq=2", rec["evidence"])

    def test_screen_change_resets_the_stall_timer(self):
        self.keep_working("w1:p1")
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        # Force the stored screen fingerprint to differ from the live pane.
        self.set_record(rid, last_screen_fp="stale-fingerprint")
        self.age_last_change(rid, 7200)
        r = self.fanout("status", "--id", rid, "--stall-seconds", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = self.record(rid)
        self.assertEqual(rec["status"], "working")  # not stalled
        self.assertEqual(rec["result"], "working (screen activity observed)")
        self.assertNotEqual(rec["last_screen_fp"], "stale-fingerprint")

    def test_table_is_printed_last_after_detail_lines(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "a", "--report-footer",
                       "--pane", "w2:p1", "--prompt", "b")
        self.set_report_output("w1:p1", "FANOUT:STATUS done\n")
        rid = self.by_pane("w1:p1")["id"]
        r = self.fanout("status", "--id", rid)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("REPORT", r.stdout)
        self.assertLess(r.stdout.index("REPORT"), r.stdout.index("ID "))

    def test_worktree_dir_shows_relative_worktree_path(self):
        rec = self.submit_worktree()
        r = self.fanout("status", "--id", rec["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("worktrees/" + rec["id"], r.stdout)

    def test_note_line_printed_for_merged_record(self):
        rec = self.submit_worktree()
        self.commit_in_worktree(rec, "b.txt", "hi\n")
        r = self.fanout("worktree", "merge", "--id", rec["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.set_record(rec["id"], note="merged x into main",
                        merged_at="2020-01-01T00:00:00+00:00")
        r = self.fanout("status", "--id", rec["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE", r.stdout)
        self.assertIn("merged x into main", r.stdout)

    def test_same_pane_followup_annotated_with_worktree(self):
        rec = self.submit_worktree()
        self.submit_ok("--pane", rec["pane_id"], "--prompt", "follow up")
        follow = [r for r in self.records() if r["pane_id"] == rec["pane_id"]][-1]
        self.assertIsNone(follow.get("worktree_path"))
        r = self.fanout("status", "--id", follow["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("@worktrees/" + rec["id"], r.stdout)

    def test_old_comm_traffic_suppressed_by_window(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "a", "--report-footer")
        rid = self.by_pane("w1:p1")["id"]
        self.set_record(
            rid, reports={"STATUS": "done"},
            reports_at="2020-01-01T00:00:00+00:00",
            last_seen_at="2020-01-01T00:00:00+00:00",
            messages=[{"text": "old message", "sent_at": "2020-01-01T00:00:00+00:00"}],
            messages_sent=[{"to": "@all", "text": "old relay",
                            "sent_at": "2020-01-01T00:00:00+00:00",
                            "status": "delivered"}])
        r = self.fanout("status", "--id", rid)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("old message", r.stdout)
        self.assertNotIn("old relay", r.stdout)
        # HERDR_FANOUT_COMM_WINDOW_HOURS=0 disables the window.
        env = dict(self.env, HERDR_FANOUT_COMM_WINDOW_HOURS="0")
        r = subprocess.run([sys.executable, str(SCRIPT), "status", "--id", rid],
                           env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("old message", r.stdout)
        self.assertIn("old relay", r.stdout)


class CleanTests(StubOverrides):
    """`clean` prunes settled records only, by age or wholesale."""

    def test_all_prunes_settled_and_keeps_active(self):
        self.keep_working("w2:p1")
        self.submit_ok("--pane", "w1:p1", "--prompt", "done work",
                       "--pane", "w2:p1", "--prompt", "live work")
        settled, active = self.by_pane("w1:p1"), self.by_pane("w2:p1")
        self.assertEqual(settled["status"], "done")
        self.assertIn(active["status"], ("working", "submitted_unverified"))
        r = self.fanout("clean", "--all")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("removed 1, kept 1", r.stdout)
        self.assertEqual([x["id"] for x in self.records()], [active["id"]])

    def test_hours_keeps_recent_and_prunes_old(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        r = self.fanout("clean", "--hours", "24")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("removed 0, kept 1", r.stdout)
        self.assertEqual([x["id"] for x in self.records()], [rid])
        self.age_last_seen(rid, 48 * 3600)
        r = self.fanout("clean", "--hours", "24")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("removed 1, kept 0", r.stdout)
        self.assertEqual(self.records(), [])

    def test_settled_record_without_timestamp_is_pruned(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        self.set_record(rid, last_seen_at=None, submitted_at=None)
        r = self.fanout("clean", "--hours", "24")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("removed 1, kept 0", r.stdout)

    def test_json_reports_removed_ids(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "x")
        rid = self.records()[-1]["id"]
        r = self.fanout("clean", "--all", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout),
                         {"removed": 1, "kept": 0, "removed_ids": [rid]})
        self.assertEqual(self.records(), [])


class SubmitTests(StubOverrides):
    """Submit-time prompt/record shaping that other suites only touch in passing."""

    def test_cwd_prefixes_the_effective_prompt(self):
        workdir = self.tmp / "workdir"
        workdir.mkdir()
        self.submit_ok("--cwd", str(workdir), "--pane", "w1:p1", "--prompt", "inspect")
        rec = self.records()[-1]
        self.assertEqual(rec["cwd"], str(workdir))
        self.assertEqual(rec["effective_prompt"], f"Work in {workdir}\n\ninspect")
        self.assertEqual(rec["prompt"], "inspect")

    def test_verification_timeout_records_submitted_unverified(self):
        # Idle with no revision/seq movement is not accepted as completion.
        self.set_agent_override("w1:p1", agent_status="idle",
                                revision=2, state_change_seq=2)
        r = self.fanout("submit", "--pane", "w1:p1", "--prompt", "x")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = self.records()[-1]
        self.assertEqual(rec["status"], "submitted_unverified")
        self.assertEqual(rec["result"],
                         "prompt accepted; no working/state change within 5s")


class TemplateTests(Base):
    """JSON template/variable support for submit --file (stub herdr, no agents)."""

    def json_file(self, name, payload):
        f = self.tmp / name
        f.write_text(json.dumps(payload))
        return f

    def last_record(self):
        return self.records()[-1]

    def all_prompt_texts(self):
        return [p["text"] for p in self.stub_state().get("prompts", [])]

    def test_array_with_cli_var(self):
        f = self.json_file("t1.json", [{"pane": "w1:p1", "prompt": "run {{name}}"}])
        r = self.fanout("submit", "--file", str(f), "--var", "name=hello")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = self.last_record()
        self.assertEqual(rec["prompt"], "run hello")
        self.assertNotIn("{{", rec["prompt"])
        self.assertIn("run hello", self.all_prompt_texts()[-1])

    def test_cli_var_equals_form_and_repeatable(self):
        f = self.json_file("t2.json", [{"pane": "w1:p1", "prompt": "{{a}}-{{b}}"}])
        r = self.fanout("submit", "--file", str(f), "--var=a=one", "--var", "b=two")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.last_record()["prompt"], "one-two")

    def test_empty_cli_var_value_allowed(self):
        f = self.json_file("t3.json", [{"pane": "w1:p1", "prompt": "x{{name}}y"}])
        r = self.fanout("submit", "--file", str(f), "--var", "name=")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.last_record()["prompt"], "xy")

    def test_object_vars_jobs_spawn_and_worktree(self):
        payload = {"vars": {"repo": str(self.repo), "name": "feature"},
                   "jobs": [{"prompt": "Create {{name}}.txt",
                             "worktree": "{{repo}}",
                             "review_pane": "w9:p1",
                             "spawn": "codex"}]}
        f = self.json_file("t4.json", payload)
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x.get("spawned")][-1]
        self.assertEqual(rec["spawn_kind"], "codex")
        self.assertEqual(Path(rec["worktree_repo"]).resolve(), self.repo.resolve())
        self.assertIn("Create feature.txt", rec["prompt"])
        self.assertNotIn("{{", rec["prompt"])
        spawned_prompts = [p["text"] for p in self.stub_state()["prompts"]
                           if p["pane_id"] == rec["spawned_pane_id"]]
        self.assertTrue(spawned_prompts)
        self.assertIn("Create feature.txt", spawned_prompts[-1])

    def test_precedence_toplevel_lt_cli_lt_job(self):
        payload = {"vars": {"name": "top"},
                   "jobs": [{"pane": "w1:p1", "prompt": "{{name}}"},
                            {"pane": "w2:p1", "prompt": "{{name}}",
                             "vars": {"name": "job"}}]}
        f = self.json_file("t5.json", payload)
        r = self.fanout("submit", "--file", str(f), "--var", "name=cli")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        recs = self.records()
        self.assertEqual(recs[0]["prompt"], "cli")   # CLI overrides top-level file vars
        self.assertEqual(recs[1]["prompt"], "job")   # job vars are most specific

    def test_toplevel_var_used_when_no_cli_or_job(self):
        payload = {"vars": {"name": "top"}, "jobs": [{"pane": "w1:p1", "prompt": "{{name}}"}]}
        f = self.json_file("t6.json", payload)
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.last_record()["prompt"], "top")

    def test_number_and_bool_var_stringified(self):
        payload = {"vars": {"n": 7, "flag": True},
                   "jobs": [{"pane": "w1:p1", "prompt": "n={{n}} f={{flag}}"}]}
        f = self.json_file("t7.json", payload)
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.last_record()["prompt"], "n=7 f=true")

    def test_builtins_in_prompt_and_review_prompt(self):
        payload = [{"pane": "w1:p1", "worktree": str(self.repo),
                    "review_pane": "w9:p1",
                    "prompt": "id={{id}} wt={{worktree_path}} br={{worktree_branch}} pane={{pane}}",
                    "review_prompt": "rid={{id}} rbr={{worktree_branch}}"}]
        f = self.json_file("t8.json", payload)
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x["kind"] == "worker"][-1]
        self.assertIn(rec["id"], rec["prompt"])
        self.assertIn(rec["worktree_path"], rec["prompt"])
        self.assertIn(rec["worktree_branch"], rec["prompt"])
        self.assertIn("w1:p1", rec["prompt"])
        self.assertNotIn("{{", rec["prompt"])
        self.assertIn(rec["id"], rec["review_prompt"])
        self.assertIn(rec["worktree_branch"], rec["review_prompt"])
        self.assertNotIn("{{", rec["review_prompt"])

    def test_builtin_unset_optional_is_empty(self):
        f = self.json_file("t9.json",
                           [{"pane": "w1:p1", "prompt": "sp={{worktree_path}}end"}])
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.last_record()["prompt"], "sp=end")

    def test_spawn_label_templating(self):
        payload = [{"worktree": str(self.repo), "spawn": "codex",
                    "spawn_label": "job-{{id}}", "prompt": "x"}]
        f = self.json_file("t10.json", payload)
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x.get("spawned")][-1]
        self.assertEqual(rec["spawn_label"], "job-" + rec["id"])
        ws = [w for w in self.stub_state()["workspaces"]
              if w["workspace_id"] == rec["spawned_workspace_id"]][0]
        self.assertEqual(ws["label"], "job-" + rec["id"])

    def test_unresolved_prompt_var_errors_without_prompt(self):
        f = self.json_file("t11.json", [{"pane": "w1:p1", "prompt": "hi {{missing}}"}])
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        rec = self.last_record()
        self.assertEqual(rec["status"], "error")
        self.assertEqual(rec["reason"], "Template unresolved")
        self.assertIn("missing", rec["evidence"])
        self.assertEqual(self.stub_state().get("prompts", []), [])

    def test_unresolved_config_var_creates_no_resources(self):
        f = self.json_file("t12.json",
                           [{"worktree": "{{nope}}", "spawn": "codex", "prompt": "ok"}])
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        rec = self.last_record()
        self.assertEqual(rec["status"], "error")
        self.assertEqual(rec["reason"], "Template unresolved")
        self.assertIn("nope", rec["evidence"])
        self.assertEqual(self.stub_state().get("workspaces", []), [])
        self.assertEqual(self.stub_state().get("prompts", []), [])
        self.assertFalse(self.wtroot.exists() and list(self.wtroot.glob("*")))

    def test_unresolved_var_does_not_abort_other_jobs(self):
        payload = {"vars": {},
                   "jobs": [{"pane": "w1:p1", "prompt": "bad {{missing}}"},
                            {"pane": "w2:p1", "prompt": "good {{name}}"}]}
        f = self.json_file("t13.json", payload)
        r = self.fanout("submit", "--file", str(f), "--var", "name=ok")
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        recs = self.records()
        self.assertEqual(recs[0]["status"], "error")
        self.assertEqual(recs[1]["prompt"], "good ok")
        self.assertEqual(len(self.all_prompt_texts()), 1)  # only the good job prompted

    def test_malformed_cli_var_usage_error(self):
        f = self.json_file("t14.json", [{"pane": "w1:p1", "prompt": "x"}])
        r = self.fanout("submit", "--file", str(f), "--var", "novalue")
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn("--var", r.stderr)

    def test_invalid_cli_var_name_usage_error(self):
        f = self.json_file("t15.json", [{"pane": "w1:p1", "prompt": "x"}])
        r = self.fanout("submit", "--file", str(f), "--var=1bad=v")
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_malformed_toplevel_json_exit_2(self):
        cases = [
            {"vars": {"a": "b"}},                 # vars without jobs
            {"jobs": "notarray"},                 # jobs not an array
            {"vars": [], "jobs": []},             # vars not an object
            42,                                    # not array/object
        ]
        for i, payload in enumerate(cases):
            f = self.json_file(f"t16_{i}.json", payload)
            r = self.fanout("submit", "--file", str(f))
            self.assertEqual(r.returncode, 2, f"{payload}: {r.stderr}{r.stdout}")

    def test_malformed_job_vars_exit_2(self):
        f = self.json_file("t17.json",
                           {"jobs": [{"pane": "w1:p1", "prompt": "x", "vars": []}]})
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)

    def test_valid_object_form_no_vars(self):
        f = self.json_file("t18.json",
                           {"jobs": [{"pane": "w1:p1", "prompt": "plain"}]})
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.last_record()["prompt"], "plain")

    def test_cli_defaults_stay_literal(self):
        # CLI flag defaults (used when a JSON job omits the field) are literals
        # and are never template-rendered, unlike JSON job fields.
        f = self.json_file("t20.json",
                           [{"pane": "w1:p1", "worktree": str(self.repo),
                             "review_pane": "w9:p1", "prompt": "work"}])
        r = self.fanout("submit", "--file", str(f),
                        "--review-prompt", "literal {{worktree_path}}")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rec = [x for x in self.records() if x["kind"] == "worker"][-1]
        self.assertEqual(rec["review_prompt"], "literal {{worktree_path}}")

        f2 = self.json_file("t21.json",
                            [{"worktree": str(self.repo), "spawn": "codex",
                              "prompt": "x"}])
        r2 = self.fanout("submit", "--file", str(f2),
                         "--spawn-label", "lit-{{id}}")
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        rec2 = [x for x in self.records() if x.get("spawned")][-1]
        self.assertEqual(rec2["spawn_label"], "lit-{{id}}")
        ws = [w for w in self.stub_state()["workspaces"]
              if w["workspace_id"] == rec2["spawned_workspace_id"]][0]
        self.assertEqual(ws["label"], "lit-{{id}}")

    def test_reserved_brace_left_literal_when_not_a_placeholder(self):
        # `{{ }}` and `{{1bad}}` do not match the placeholder grammar -> literal.
        f = self.json_file("t19.json",
                           [{"pane": "w1:p1", "prompt": "a{{ }}b{{1bad}}c{{x"}])
        r = self.fanout("submit", "--file", str(f))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.last_record()["prompt"], "a{{ }}b{{1bad}}c{{x")


class ReviewRetryTests(Base):
    """A failed empty-worktree review is retried once the worker commits."""

    def set_review_outputs(self, pane, outputs):
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": [], "seq": 1}
        st.setdefault("read_override", {})[pane] = list(outputs)
        p.write_text(json.dumps(st))

    def rearm_pane(self, pane):
        # The stub reports a pane "done" once it has ever been prompted; drop
        # its prompt history so a fresh prompt makes it look active again,
        # mirroring an idle reviewer that starts working on a new review.
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text())
        st["prompts"] = [pr for pr in st["prompts"] if pr["pane_id"] != pane]
        p.write_text(json.dumps(st))

    def test_failed_empty_worktree_review_is_retried_after_commit(self):
        self.set_review_outputs("w1:p2", [
            "Reviewing...\n\nREVIEW: FAIL: worktree is empty\n",
            "Work is present\n\nREVIEW: PASS\n",
        ])
        r = self.fanout("submit", "--worktree", str(self.repo), "--pane", "w1:p1",
                        "--review-pane", "w1:p2", "--prompt", "do the work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records()
                  if x.get("worktree_path") and x.get("kind") == "worker"][-1]
        row = self.record(worker["id"])
        # First review fired against the empty worktree and failed.
        self.assertEqual(row["review_status"], "failed")
        self.assertEqual(row["review_attempts"], 1)
        self.assertEqual(row["review_base_commit"], row["worktree_base_commit"])

        # The worker commits the real change after the (too early) review.
        self.commit_in_worktree(worker, "feature.txt", "done\n")
        self.rearm_pane("w1:p2")

        s = self.fanout("status")
        self.assertEqual(s.returncode, 0, s.stderr + s.stdout)
        final = self.record(worker["id"])
        self.assertEqual(final["review_status"], "passed")
        self.assertEqual(final["status"], "accepted")
        self.assertEqual(final["review_attempts"], 2)
        reviews = [x for x in self.records() if x.get("kind") == "review"]
        self.assertEqual(len(reviews), 2)


    def test_manual_review_command_restarts_a_failed_review(self):
        self.set_review_outputs("w1:p2", [
            "REVIEW: FAIL: nope\n",
            "REVIEW: PASS\n",
        ])
        r = self.fanout("submit", "--pane", "w1:p1", "--review-pane", "w1:p2",
                        "--prompt", "work")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        worker = [x for x in self.records() if x.get("kind") == "worker"][-1]
        self.assertEqual(self.record(worker["id"])["review_status"], "failed")

        self.rearm_pane("w1:p2")
        r = self.fanout("review", "--id", worker["id"])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("review started", r.stdout)
        row = self.record(worker["id"])
        self.assertEqual(row["review_status"], "passed")
        self.assertEqual(row["status"], "accepted")

    def test_manual_review_refuses_unknown_and_plain_records(self):
        r = self.fanout("review", "--id", "fnope0000")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found", r.stderr)
        r = self.fanout("submit", "--pane", "w1:p1", "--prompt", "no reviewer here")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rid = self.records()[-1]["id"]
        r = self.fanout("review", "--id", rid)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no review pane", r.stderr)


class CommTests(StubOverrides):
    """Worker -> orchestrator reports and orchestrator -> worker messages."""

    def set_report_output(self, pane, text):
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": [], "seq": 1}
        st.setdefault("report_override", {})[pane] = text
        p.write_text(json.dumps(st))

    def test_report_footer_injects_contract_and_tracks_reports(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "build it", "--report-footer")
        rec = self.records()[-1]
        self.assertTrue(rec["want_reports"])
        self.assertIn("FANOUT:STATUS", rec["effective_prompt"])

        self.set_report_output("w1:p1",
                               "working\nFANOUT:STATUS running\nFANOUT:NOTE halfway\n")
        s = self.fanout("status", "--id", rec["id"])
        self.assertEqual(s.returncode, 0, s.stderr + s.stdout)
        self.assertIn("REPORT", s.stdout)
        row = self.record(rec["id"])
        self.assertEqual(row["reports"]["STATUS"], "running")
        self.assertEqual(row["reports"]["NOTE"], "halfway")

    def test_message_delivers_and_rearms_the_worker(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "first")
        rec = self.records()[-1]
        self.assertEqual(rec["status"], "done")
        r = self.fanout("message", "--id", rec["id"], "--text", "keep going")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        row = self.record(rec["id"])
        self.assertEqual(row["status"], "working")
        self.assertEqual(len(row["messages"]), 1)
        self.assertEqual(row["messages"][0]["text"], "keep going")
        prompts = self.stub_state()["prompts"]
        self.assertTrue(any(p["text"] == "keep going" for p in prompts if p["pane_id"] == "w1:p1"))

    def test_message_refused_when_worker_is_blocked(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "first")
        rec = self.records()[-1]
        self.env["HERDR_STUB_FAIL_PROMPT_AFTER"] = "1"
        r = self.fanout("message", "--id", rec["id"], "--text", "second")
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        row = self.record(rec["id"])
        self.assertEqual(row["status"], "needs")
        self.assertEqual(row["reason"], "Message not delivered")
        self.assertIn("agent_blocked", row["evidence"])
        self.assertEqual(row.get("messages", []), [])

    def test_status_notify_toasts_records_needing_attention(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "A")
        rec = self.records()[-1]
        self.set_record(rec["id"], status="working")
        self.set_agent_override("w1:p1", agent_status="blocked")
        self.fanout("status", "--id", rec["id"])
        self.assertEqual(self.stub_state().get("notifications", []), [])
        self.fanout("status", "--id", rec["id"], "--notify")
        notifs = self.stub_state().get("notifications", [])
        self.assertTrue(any("herdr-fanout" in n["title"] for n in notifs))
        self.assertTrue(any(rec["id"] in (n.get("body") or "") for n in notifs))

    def test_wait_notify_flag_toasts(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "A")
        rec = self.records()[-1]
        self.set_record(rec["id"], status="working")
        self.set_agent_override("w1:p1", agent_status="blocked")
        r = self.fanout("wait", "--id", rec["id"], "--timeout", "2000", "--notify")
        self.assertIn(r.returncode, (0, 1), r.stderr + r.stdout)
        notifs = self.stub_state().get("notifications", [])
        self.assertTrue(any("herdr-fanout" in n["title"] for n in notifs))


class RelayTests(StubOverrides):
    """Worker -> worker relay via the `FANOUT:TO` trailer line."""

    def two_workers(self):
        self.submit_ok("--pane", "w1:p1", "--prompt", "A",
                       "--pane", "w2:p1", "--prompt", "B", "--report-footer")
        s1, s2 = self.by_pane("w1:p1"), self.by_pane("w2:p1")
        self.assertEqual(s1["batch_id"], s2["batch_id"])
        return s1, s2

    def set_report_output(self, pane, text):
        p = Path(self.env["HERDR_STUB_STATE"])
        st = json.loads(p.read_text()) if p.exists() else {
            "workspaces": [], "agents": [], "prompts": [], "seq": 1}
        st.setdefault("report_override", {})[pane] = text
        p.write_text(json.dumps(st))

    def test_relay_to_all_delivers_to_batch_peer(self):
        s1, s2 = self.two_workers()
        self.set_report_output("w1:p1", "FANOUT:TO @all peer heads-up\n")
        r = self.fanout("status", "--id", s1["id"])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        row = self.record(s2["id"])
        self.assertEqual(len(row["messages"]), 1)
        self.assertEqual(row["messages"][0]["from"], s1["id"])
        self.assertEqual(row["messages"][0]["source"], "relay")
        self.assertEqual(row["messages"][0]["text"], "peer heads-up")
        sender = self.record(s1["id"])
        self.assertEqual(sender["messages_sent"][0]["to"], "@all")
        self.assertEqual(sender["messages_sent"][0]["status"], "delivered")
        prompts = self.stub_state()["prompts"]
        self.assertTrue(any(p["pane_id"] == "w2:p1" and "peer heads-up" in p["text"]
                            for p in prompts))

    def test_relay_to_explicit_record_id(self):
        s1, s2 = self.two_workers()
        self.set_report_output("w1:p1", "FANOUT:TO %s ping\n" % s2["id"])
        r = self.fanout("status", "--id", s1["id"])
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.record(s2["id"])["messages"][0]["text"], "ping")
        self.assertEqual(self.record(s1["id"])["messages_sent"][0]["to"], s2["id"])

    def test_relay_is_deduped_across_passes(self):
        s1, s2 = self.two_workers()
        self.set_report_output("w1:p1", "FANOUT:TO @all once\nFANOUT:TO @all once\n")
        self.fanout("status", "--id", s1["id"])
        self.fanout("status", "--id", s1["id"])
        self.assertEqual(len(self.record(s2["id"])["messages"]), 1)
        self.assertEqual(len(self.record(s1["id"])["messages_sent"]), 1)

    def test_relay_held_when_peer_blocked_then_retried(self):
        s1, s2 = self.two_workers()
        self.set_agent_override("w2:p1", agent_status="blocked")
        self.set_report_output("w1:p1", "FANOUT:TO @all retry me\n")
        self.fanout("status", "--id", s1["id"])
        self.assertEqual(self.record(s2["id"])["messages"], [])
        self.assertEqual(self.record(s1["id"])["messages_sent"][0]["status"], "held")
        self.set_agent_override("w2:p1", agent_status="done")
        self.fanout("status", "--id", s1["id"])
        sent = self.record(s1["id"])["messages_sent"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["status"], "delivered")
        self.assertEqual(self.record(s2["id"])["messages"][0]["text"], "retry me")


class VersionTests(Base):
    ROOT = SCRIPT.parent.parent

    def script_version(self):
        r = self.fanout("--version")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r.stdout.strip()

    def test_version_flag_prints_name_and_version(self):
        self.assertRegex(self.script_version(), r"^herdr-fanout \d+\.\d+\.\d+$")

    def test_version_synced_across_skill_and_pyproject(self):
        script_ver = self.script_version().split()[-1]

        skill = (self.ROOT / "SKILL.md").read_text()
        m = re.search(r"^version:\s*(\S+)\s*$", skill, re.MULTILINE)
        self.assertIsNotNone(m, "SKILL.md frontmatter has no version: field")
        self.assertEqual(m.group(1), script_ver, "SKILL.md version out of sync with --version")

        project = (self.ROOT / "pyproject.toml").read_text()
        m2 = re.search(r'^version\s*=\s*"([^"]+)"\s*$', project, re.MULTILINE)
        self.assertIsNotNone(m2, "pyproject.toml [project] version missing")
        self.assertEqual(m2.group(1), script_ver, "pyproject.toml version out of sync with --version")


if __name__ == "__main__":
    unittest.main(verbosity=2)
