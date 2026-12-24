"""yolo start --run (cod-yolo-runner, part 4): Histos walks the loop with workers. Fake adapters in
memory, a temporary repo with a bare remote, a fake token log -- no processes, no network."""
import json
import re
import subprocess
import threading
from datetime import datetime

import pytest
import yaml
from conftest import run

from histos import canvas, config, events, execution, frontmatter, gitops, yolo, yolo_ops, yolo_run
from histos.commands import yolo as yolo_cmd
from histos.execution import Outcome, Run

PROPOSAL = "## Output\n# {card}\n\nThe proposal for {card}, with enough words to pass the evals.\n"


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


class Fake:
    """Builder: writes <card>.txt in the repo (if it's there) and proposes. Reviewer: approves,
    unless `verdicts` says otherwise for that card. Every run logs some tokens."""

    def __init__(self, usage_log, verdicts=None, builds=None, tokens=10):
        self.usage_log, self.verdicts, self.builds, self.tokens = usage_log, verdicts or {}, builds or {}, tokens
        self.lock = threading.Lock()
        self.calls = []

    def run(self, worker, prompt, cwd):
        card = re.search(r"card (\S+?)[ .]", prompt).group(1)
        review = prompt.startswith("You are the reviewer")
        with self.lock:
            self.calls.append(("review" if review else "build", card, worker.name))
            with open(self.usage_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": datetime.now().astimezone().isoformat(), "model": "Opus 5.5",
                                     "usage": {"input_tokens": self.tokens, "output_tokens": 0}}) + "\n")
        if review:
            queue = self.verdicts.get(card)
            out = queue.pop(0) if queue else "verdict: approve"
            return Run(Outcome.SUCCESS, "## Output\n" + out, 0.1)
        custom = self.builds.get(card)
        if custom:
            result = custom(cwd)
            if result is not None:
                return result
        if (cwd / ".git").exists():
            (cwd / f"{card}.txt").write_text(f"work for {card}\n", encoding="utf-8")
        return Run(Outcome.SUCCESS, PROPOSAL.format(card=card), 0.1)


@pytest.fixture
def env(tmp_path, monkeypatch, initialized_vault):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HISTOS_HOME", str(home))
    monkeypatch.setenv("HISTOS_CLAUDE_DIR", str(tmp_path / "no-claude"))
    monkeypatch.setattr(yolo_ops, "BUDGET_TTL", 0)
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: True)
    usage = tmp_path / "usage.jsonl"
    usage.write_text("", encoding="utf-8")
    entries = [{"name": name, "type": "cli-headless", "command": ["x"], "models": [model], "max_concurrency": 1,
                "timeout_sec": 60, "host": "laptop", "token_source": {"kind": "generic-jsonl", "paths": [str(usage)]}}
               for name, model in (("claude", "Opus 5.5"), ("gemini", "Gemini 4"))]
    (home / "workers.json").write_text(json.dumps({"version": 1, "workers": entries}), encoding="utf-8")

    vault = initialized_vault
    path = config.config_path(vault)
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    cfg["executors"] = {"enabled": True, "allowed": [{"name": "claude", "pricing_tier": "paid"},
                                                     {"name": "gemini", "pricing_tier": "free"}]}
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    for card in ("cod-a", "cod-b", "dec-c"):
        run(monkeypatch, vault, "add-card", card, "--title", card)
        md = canvas.card_file_path(vault, canvas.find_card(canvas.load(vault), card))
        meta, body = frontmatter.read(md)
        meta["approved_model"] = "Opus 5.5"
        frontmatter.write(md, meta, body)

    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for k, v in (("user.email", "h@example.com"), ("user.name", "H"), ("commit.gpgsign", "false")):
        git(repo, "config", k, v)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "origin", "main")
    return vault, repo, usage


def go(monkeypatch, vault, repo, fake, budget="1000000"):
    monkeypatch.setattr(execution, "ADAPTERS", {"cli-headless": fake})
    return run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo), "--budget-tokens", budget)


def colors(vault):
    return {c["id"]: c["color"] for c in canvas.cards(canvas.load(vault))}


def archived(vault):
    return json.loads(next((vault / ".histos").glob("yolo-*.json")).read_text(encoding="utf-8"))


def test_a_whole_session_integrates_every_card_on_the_parallel_branch(env, monkeypatch):
    vault, repo, usage = env
    main_before = git(repo, "rev-parse", "main")
    fake = Fake(usage)
    assert go(monkeypatch, vault, repo, fake) == 0

    assert set(colors(vault).values()) == {canvas.APPROVED}
    state = archived(vault)
    assert state["status"] == "finished" and state["stop_reason"] == "backlog_empty"
    assert run(monkeypatch, vault, "validate") == 0
    assert yolo.load(vault) is None
    assert git(repo, "rev-parse", "main") == main_before
    assert git(repo, "ls-remote", "origin", "refs/heads/main").split()[0] == main_before
    merges = git(repo, "log", "--merges", "--format=%s", "yolo").splitlines()
    assert sorted(merges) == ["yolo: cod-a", "yolo: cod-b"]  # one integration per code card; dec-c changes no code
    body = git(repo, "log", "-1", "--format=%B", "--grep=yolo: cod-a", "yolo")
    assert "Supervised-by: Opus 5.5" in body and "Coordinated-by: Histos (cod-a)" in body
    assert "Reviewed-by: agent:gemini:review:" in body  # reviewed by the other model
    assert git(repo, "ls-remote", "origin", "refs/heads/yolo").split()[0] == git(repo, "rev-parse", "yolo")
    assert git(repo, "branch", "--list", "yolo-cards/*") == ""
    assert all(w == "gemini" for kind, _, w in fake.calls if kind == "review")


def test_one_code_card_owns_the_tree_until_it_is_integrated(env, monkeypatch):
    vault, repo, usage = env
    go(monkeypatch, vault, repo, Fake(usage))
    log = events.read(vault)
    first = next(e["card"] for e in log if e["event"] == "yolo_committed")
    other = "cod-b" if first == "cod-a" else "cod-a"
    end_first = next(i for i, e in enumerate(log) if e["event"] == "yolo_committed" and e["card"] == first)
    other_starts = [i for i, e in enumerate(log) if e["event"] == "worker_started" and e["card"] == other]
    assert min(other_starts) > end_first  # the second code card waited for the first to be integrated


def test_a_rejected_card_is_fixed_on_its_branch_and_three_rejections_park(env, monkeypatch):
    vault, repo, usage = env
    fake = Fake(usage, verdicts={"cod-a": ["verdict: reject\nfeedback:\nAdd a test."],
                                 "cod-b": ["verdict: reject\nfeedback:\nNo."] * 3})
    go(monkeypatch, vault, repo, fake)
    c = colors(vault)
    assert c["cod-a"] == canvas.APPROVED and c["cod-b"] == canvas.BACKLOG
    state = archived(vault)
    assert len(state["cards"]["cod-a"]["builders"]) == 2
    assert any(p["card"] == "cod-b" and p["reason"] == "rejections" for p in state["parked"])
    assert git(repo, "branch", "--list", "yolo-cards/cod-b").strip()  # kept for the human
    assert "yolo: cod-b" not in git(repo, "log", "--format=%s", "yolo")


def test_a_proposal_with_no_valid_review_in_three_tries_waits_for_the_human(env, monkeypatch):
    """pru-v400-clis-reales: invalid verdicts had no limit, and the loop reviewed one card 7 times
    until the budget ran out."""
    vault, repo, usage = env
    fake = Fake(usage, verdicts={"cod-a": ["looks good to me"] * 10})
    go(monkeypatch, vault, repo, fake)
    assert sum(1 for kind, card, _ in fake.calls if kind == "review" and card == "cod-a") == 3
    c = colors(vault)
    assert c["cod-a"] == canvas.PENDING_REVIEW  # still a proposal: the human reviews it
    assert c["cod-b"] == canvas.APPROVED and c["dec-c"] == canvas.APPROVED  # the tree was released
    state = archived(vault)
    assert state["status"] == "finished"
    assert any(p["card"] == "cod-a" and p["reason"] == "review_attempts" for p in state["parked"])
    assert git(repo, "branch", "--list", "yolo-cards/cod-a").strip()  # its work is kept
    kept = (vault / ".histos" / "yolo" / "rejected" / "cod-a.reviewer.txt").read_text(encoding="utf-8")
    assert "looks good to me" in kept and "bad_verdict" in kept  # why it was refused, for the human


@pytest.mark.parametrize("build", [
    lambda cwd: Run(Outcome.SUCCESS, "I did it, trust me", 0.1),                      # no ## Output
    lambda cwd: Run(Outcome.TIMEOUT, "", 60.0, "ran past 60 s"),
])
def test_three_failed_attempts_park_the_card(env, monkeypatch, build):
    vault, repo, usage = env
    go(monkeypatch, vault, repo, Fake(usage, builds={"cod-a": build}))
    state = archived(vault)
    assert any(p["card"] == "cod-a" and p["reason"] == "attempts" for p in state["parked"])
    assert colors(vault)["cod-a"] == canvas.BACKLOG and colors(vault)["cod-b"] == canvas.APPROVED


def test_a_worker_that_commits_loses_the_attempt(env, monkeypatch):
    vault, repo, usage = env
    tries = []

    def sneaky(cwd):
        tries.append(1)
        if len(tries) == 1:
            (cwd / "sneaky.txt").write_text("x", encoding="utf-8")
            git(cwd, "add", "sneaky.txt")
            git(cwd, "commit", "-q", "-m", "worker commit")
        return None

    go(monkeypatch, vault, repo, Fake(usage, builds={"cod-a": sneaky}))
    finished = [e for e in events.read(vault) if e["event"] == "worker_finished" and e["card"] == "cod-a"]
    assert "touched git" in finished[0]["data"]["detail"]
    assert colors(vault)["cod-a"] == canvas.APPROVED  # the next attempt did it right


def test_the_budget_stops_the_session(env, monkeypatch):
    vault, repo, usage = env
    assert go(monkeypatch, vault, repo, Fake(usage, tokens=100), budget="250") == 0
    state = yolo.load(vault).state
    assert state["status"] == "stopped" and state["stop_reason"] == "budget"
    assert set(colors(vault).values()) != {canvas.APPROVED}  # it stopped before finishing everything
    assert len([e for e in events.read(vault) if e["event"] == "worker_started"]) <= 3


def test_recovery_after_a_cut_hands_the_card_to_a_new_builder(env, monkeypatch):
    vault, repo, usage = env
    monkeypatch.setattr(yolo_run.Runner, "run", lambda self: 0)       # the process "dies" right after start
    go(monkeypatch, vault, repo, Fake(usage))
    run(monkeypatch, vault, "assign", "dec-c", "--worker", "claude:build:1")
    with yolo_ops.lock.vault_lock(vault, "t", actor="agent"):
        s = yolo.load(vault).state
        s["roles"]["builder"].append("claude:build:1")
        s["counters"] = {"claude:build": 1}
        yolo.card_entry(s, "dec-c")["builders"].append("claude:build:1")
        yolo.save(vault, s)
    monkeypatch.undo()
    env_again = env  # same vault, repo and workers
    monkeypatch.setenv("HISTOS_HOME", str(vault / "home"))
    monkeypatch.setenv("HISTOS_CLAUDE_DIR", str(vault / "no-claude"))
    monkeypatch.setattr(yolo_ops, "BUDGET_TTL", 0)
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: True)
    monkeypatch.setattr(execution, "ADAPTERS", {"cli-headless": Fake(env_again[2])})

    assert run(monkeypatch, vault, "yolo", "resume") == 0
    state = archived(vault)
    assert state["cards"]["dec-c"]["builders"][:2] == ["claude:build:1", "claude:build:2"]
    approved_by = frontmatter.read(canvas.card_file_path(vault, canvas.find_card(canvas.load(vault), "dec-c")))[0]
    assert approved_by.get("approved_by", "").startswith("agent:gemini:review:")
    assert set(colors(vault).values()) == {canvas.APPROVED}


def test_the_branch_guard_stops_everything(env, monkeypatch):
    vault, repo, usage = env
    original = yolo_run.Runner._after_review

    def meddle(self, job, run_):
        if job.card.startswith("cod-"):
            git(repo, "switch", "-q", "main")  # someone moves the tree to main mid-session
        return original(self, job, run_)

    monkeypatch.setattr(yolo_run.Runner, "_after_review", meddle)
    main_before = git(repo, "rev-parse", "main")
    go(monkeypatch, vault, repo, Fake(usage))
    state = yolo.load(vault).state
    assert state["status"] == "stopped" and state["stop_reason"] == "branch_guard"
    assert git(repo, "rev-parse", "main") == main_before


def test_without_run_next_gives_the_same_first_action(env, monkeypatch, capsys):
    vault, repo, usage = env
    run(monkeypatch, vault, "yolo", "start", "--repo", str(repo), "--budget-tokens", "1000",
        "--orchestrator", "o1", "--builder", "b1", "--reviewer", "r1")
    capsys.readouterr()
    run(monkeypatch, vault, "yolo", "next", "--as", "o1")
    by_agent = capsys.readouterr().out.strip()
    s = yolo.load(vault).state
    assert by_agent == str(yolo_ops.decide(vault, s))


def test_a_busy_reviewer_of_another_model_is_waited_for(env, monkeypatch):
    """Two reviews at once and gemini takes one at a time: the second waits for it, never claude."""
    vault, repo, usage = env
    gate = threading.Event()
    fake = Fake(usage)
    original = fake.run

    def slow_reviews(worker, prompt, cwd):
        if prompt.startswith("You are the reviewer"):
            gate.wait(0.5)
        return original(worker, prompt, cwd)

    fake.run = slow_reviews
    go(monkeypatch, vault, repo, fake)
    assert set(colors(vault).values()) == {canvas.APPROVED}
    assert {w for kind, _, w in fake.calls if kind == "review"} == {"gemini"}


def test_yolo_status_names_the_branch_to_merge(env, monkeypatch, capsys):
    vault, repo, _ = env
    run(monkeypatch, vault, "link", "cod-b", "--depends-on", "cod-a", "--authorized")
    git(repo, "switch", "-q", "-c", "yolo")
    git(repo, "switch", "-q", "-c", "yolo-cards/cod-a")
    git(repo, "commit", "-q", "--allow-empty", "-m", "work")
    git(repo, "switch", "-q", "yolo")
    data = canvas.load(vault)
    canvas.find_card(data, "cod-a")["color"] = canvas.APPROVED
    canvas.find_card(data, "cod-b")["color"] = canvas.BACKLOG
    canvas.save(vault, data)
    monkeypatch.setattr(yolo_run.Runner, "run", lambda self: 0)
    assert run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo), "--budget-tokens", "1000") == 0
    capsys.readouterr()
    run(monkeypatch, vault, "yolo", "status")
    assert "held: cod-b waits for you to merge yolo-cards/cod-a into yolo" in capsys.readouterr().out
    assert str(yolo_ops.decide(vault, yolo.load(vault).state)) == "build dec-c"
