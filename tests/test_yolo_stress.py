"""pru-yolo-stress: yolo --run end to end with real processes -- cli_adapter starting Python scripts
as workers, workers.json on disk, a temporary vault and repo with a bare remote. No doubles in the
loop; each scenario checks that main never moves."""
import json
import subprocess
import sys
import time

import pytest
import yaml
from conftest import run

from histos import canvas, cli_adapter, config, events, execution, frontmatter, yolo, yolo_ops, yolo_run
from histos.commands import yolo as yolo_cmd

pytestmark = pytest.mark.slow  # real processes, ~20 s per scenario; CI runs them, -m "not slow" skips them

WORKER = r'''
import json, os, re, sys, time
from datetime import datetime
name, model, control_path, usage_path = sys.argv[1:5]
prompt = sys.stdin.buffer.read().decode("utf-8")
card = re.search(r"card (\S+?)[ .]", prompt).group(1)
review = prompt.startswith("You are the reviewer")
control = json.load(open(control_path, encoding="utf-8"))
counts_path = control_path + ".counts"
counts = json.load(open(counts_path, encoding="utf-8")) if os.path.exists(counts_path) else {}
key = ("review:" if review else "build:") + card
counts[key] = counts.get(key, 0) + 1
json.dump(counts, open(counts_path, "w", encoding="utf-8"))
n = counts[key]
with open(usage_path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"ts": datetime.now().astimezone().isoformat(), "model": model,
                         "usage": {"input_tokens": 100, "output_tokens": 0}}) + "\n")
rules = control.get(card, {})
time.sleep(control.get("sleep", 0.3))
if review:
    print("## Output")
    print("verdict: approve")
    sys.exit(0)
if os.path.isdir(".git"):
    open(card + ".txt", "w", encoding="utf-8").write("work for " + card + "\n")
if rules.get("hang_first") and n == 1:
    time.sleep(120)
if n <= rules.get("invalid", 0):
    print("I am sure it works, trust me")
    sys.exit(0)
print("thinking...")
print("## Output")
print("# " + card)
print()
print("The proposal for " + card + ", built by " + name + ", with enough words to pass the evals.")
'''

CARDS = {"cod-a": "Opus 5.5", "cod-b": "Opus 5.5", "cod-c": "Opus 5.5", "pru-d": "Opus 5.5",
         "pru-e": "Opus 5.5", "dec-f": "Opus 5.5", "dec-g": "Qwen 3", "doc-h": "Opus 5.5"}


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def env(tmp_path, monkeypatch, initialized_vault):
    vault = initialized_vault
    lab = tmp_path / "lab"
    lab.mkdir()
    home = lab / "home"
    home.mkdir()
    monkeypatch.setenv("HISTOS_HOME", str(home))
    monkeypatch.setenv("HISTOS_CLAUDE_DIR", str(lab / "no-claude"))
    monkeypatch.delenv("HISTOS_TOKEN_LOGS", raising=False)
    monkeypatch.setattr(yolo_ops, "BUDGET_TTL", 0)
    monkeypatch.setattr(yolo_cmd, "CONFIRM", lambda v: True)
    monkeypatch.setattr(execution, "ADAPTERS", {})
    cli_adapter.register(execution.ADAPTERS)

    script = lab / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    control = lab / "control.json"
    control.write_text("{}", encoding="utf-8")
    workers = []
    for name, model, host, metered in (("claude", "Opus 5.5", "laptop", True), ("gemini", "Gemini 4", "laptop", True),
                                       ("qwen", "Qwen 3", "desktop", False)):
        usage = lab / f"{name}-usage.jsonl"
        usage.write_text("", encoding="utf-8")
        source = {"kind": "generic-jsonl", "paths": [str(usage)]} if metered else \
            {"kind": "unmetered", "reason": "open model on the desktop"}
        workers.append({"name": name, "type": "cli-headless", "models": [model], "max_concurrency": 1,
                        "command": [sys.executable, str(script), name, model, str(control), str(usage)],
                        "timeout_sec": 60, "host": host, "token_source": source})
    (home / "workers.json").write_text(json.dumps({"version": 1, "workers": workers}), encoding="utf-8")

    path = config.config_path(vault)
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    cfg["executors"] = {"enabled": True, "allowed": [{"name": w["name"], "pricing_tier": "paid"} for w in workers]}
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    for card, model in CARDS.items():
        run(monkeypatch, vault, "add-card", card, "--title", card)
        md = canvas.card_file_path(vault, canvas.find_card(canvas.load(vault), card))
        meta, body = frontmatter.read(md)
        meta["approved_model"] = model
        frontmatter.write(md, meta, body)
    run(monkeypatch, vault, "link", "cod-b", "--depends-on", "cod-a", "--authorized")
    run(monkeypatch, vault, "link", "pru-d", "--depends-on", "cod-b", "--authorized")

    remote, repo = lab / "remote.git", lab / "repo"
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
    return {"vault": vault, "repo": repo, "control": control, "main": git(repo, "rev-parse", "main")}


def start(monkeypatch, env, budget="1000000"):
    return run(monkeypatch, env["vault"], "yolo", "start", "--run", "--repo", str(env["repo"]),
               "--budget-tokens", budget)


def control(env, **rules):
    env["control"].write_text(json.dumps(rules), encoding="utf-8")


def colors(vault):
    return {c["id"]: c["color"] for c in canvas.cards(canvas.load(vault))}


def main_untouched(env):
    repo = env["repo"]
    assert git(repo, "rev-parse", "main") == env["main"]
    assert git(repo, "ls-remote", "origin", "refs/heads/main").split()[0] == env["main"]


def archived(vault):
    return json.loads(next((vault / ".histos").glob("yolo-*.json")).read_text(encoding="utf-8"))


def check_finished_cleanly(env):
    vault, repo = env["vault"], env["repo"]
    assert set(colors(vault).values()) == {canvas.APPROVED}
    state = archived(vault)
    assert state["status"] == "finished" and state["stop_reason"] == "backlog_empty"
    merges = git(repo, "log", "--merges", "--format=%B%x00", "yolo").split("\x00")
    merged = sorted(m.strip().splitlines()[0] for m in merges if m.strip())
    assert merged == ["yolo: cod-a", "yolo: cod-b", "yolo: cod-c", "yolo: pru-d", "yolo: pru-e"]
    for m in merges:
        if m.strip():
            assert "Supervised-by: " in m and "Coordinated-by: Histos (" in m and "Reviewed-by: agent:" in m
    for card, entry in state["cards"].items():
        assert not set(entry.get("builders") or []) & set(entry.get("reviewers") or []), card
        built = {i.split(":")[0] for i in entry.get("builders") or []}
        reviewed = {i.split(":")[0] for i in entry.get("reviewers") or []}
        assert not built & reviewed, f"{card} reviewed by the worker that built it"
    assert git(repo, "branch", "--list", "yolo-cards/*") == ""
    assert git(repo, "ls-remote", "origin", "refs/heads/yolo").split()[0] == git(repo, "rev-parse", "yolo")
    assert not cli_adapter.LIVE
    main_untouched(env)


def intervals(vault):
    """(card, worker, host, start, end) per execution, from the event log."""
    opened, out = {}, []
    for e in events.read(vault):
        d = e.get("data") or {}
        key = (e.get("card"), d.get("identity"))
        if e["event"] == "worker_started":
            opened[key] = (d, events.parse_ts(e["ts"]))
        elif e["event"] == "worker_finished" and key in opened:
            d0, t0 = opened.pop(key)
            out.append((e["card"], d0["worker"], d0["host"], t0, events.parse_ts(e["ts"])))
    return out


def test_a_whole_session_with_real_processes(env, monkeypatch):
    control(env)
    assert start(monkeypatch, env) == 0
    check_finished_cleanly(env)


def test_hosts_run_side_by_side_but_never_twice_on_a_worker(env, monkeypatch):
    control(env, sleep=0.6)
    start(monkeypatch, env)
    runs = intervals(env["vault"])
    overlap = lambda a, b: a[3] < b[4] and b[3] < a[4]  # noqa: E731
    assert any(overlap(a, b) for a in runs for b in runs if a[2] == "desktop" and b[2] == "laptop")
    for a in runs:
        for b in runs:
            if a is not b and a[1] == b[1]:
                assert not overlap(a, b), f"{a[1]} ran two cards at once"
    log = events.read(env["vault"])
    code_builds = [(e["card"], i) for i, e in enumerate(log) if e["event"] == "worker_started"
                   and (e.get("data") or {}).get("role") == "builder" and e["card"].split("-")[0] in ("cod", "pru")]
    committed = {e["card"]: i for i, e in enumerate(log) if e["event"] == "yolo_committed"}
    order = sorted(committed, key=committed.get)
    for earlier, later in zip(order, order[1:]):  # the next code card starts after the previous is integrated
        first_build_of_later = min(i for c, i in code_builds if c == later)
        assert first_build_of_later > committed[earlier]


def test_invalid_output_spends_an_attempt_and_three_park(env, monkeypatch):
    control(env, **{"cod-c": {"invalid": 1}, "pru-e": {"invalid": 99}})
    start(monkeypatch, env)
    vault = env["vault"]
    rejected = [e for e in events.read(vault) if e["event"] == "output_rejected"]
    assert any(e["card"] == "cod-c" for e in rejected)
    assert colors(vault)["cod-c"] == canvas.APPROVED and colors(vault)["pru-e"] == canvas.BACKLOG
    assert any(p["card"] == "pru-e" and p["reason"] == "attempts" for p in archived(vault)["parked"])
    assert git(env["repo"], "branch", "--list", "yolo-cards/pru-e").strip()  # kept for the human
    main_untouched(env)


def test_an_orderly_interruption_then_resume(env, monkeypatch):
    control(env)
    original = yolo_run.Runner._turn
    fired = []

    def turn(self):
        commits = sum(1 for e in events.read(self.vault) if e["event"] == "yolo_committed")
        if commits >= 2 and not fired:
            fired.append(1)
            raise KeyboardInterrupt
        return original(self)

    monkeypatch.setattr(yolo_run.Runner, "_turn", turn)
    start(monkeypatch, env)
    state = yolo.load(env["vault"]).state
    assert state["status"] == "stopped" and state["stop_reason"] == "human"
    finished = [e for e in events.read(env["vault"]) if e["event"] == "worker_finished"]
    assert all(e["data"]["outcome"] == "success" for e in finished)  # nothing running was cut
    main_untouched(env)

    assert run(monkeypatch, env["vault"], "yolo", "resume") == 0
    check_finished_cleanly(env)


def test_a_hard_cut_kills_the_workers_and_resume_waits_for_the_human(env, monkeypatch):
    control(env, **{"cod-a": {"hang_first": True}})
    vault, repo = env["vault"], env["repo"]
    original = yolo_run.Runner._turn
    cuts = []

    def turn(self):
        hanging = any(e["event"] == "worker_started" and e["card"] == "cod-a" for e in events.read(vault))
        if hanging and len(cuts) < 2 and cli_adapter.LIVE:
            time.sleep(0.5)  # let it write its file and hang
            cuts.append(1)
            raise KeyboardInterrupt
        return original(self)

    monkeypatch.setattr(yolo_run.Runner, "_turn", turn)
    started = time.monotonic()
    start(monkeypatch, env)
    assert time.monotonic() - started < 60  # it didn't wait for the 120 s hang
    deadline = time.monotonic() + 15
    while cli_adapter.LIVE and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not cli_adapter.LIVE
    while not any(e["event"] == "worker_finished" and e["card"] == "cod-a" for e in events.read(vault)) \
            and time.monotonic() < deadline:
        time.sleep(0.2)
    assert yolo.load(vault).state["status"] == "stopped"
    main_untouched(env)

    monkeypatch.setattr(yolo_run.Runner, "_turn", original)
    assert (repo / "cod-a.txt").exists()
    assert run(monkeypatch, vault, "yolo", "resume") == 1  # uncommitted work: never discarded
    assert (repo / "cod-a.txt").exists()
    git(repo, "add", "cod-a.txt")
    git(repo, "commit", "-q", "-m", "keep the half-done work")  # what the human would decide
    assert run(monkeypatch, vault, "yolo", "resume") == 0
    check_finished_cleanly(env)
    assert len(archived(vault)["cards"]["cod-a"]["builders"]) >= 2  # handed over to a new builder


def test_the_budget_stops_it_unmetered_work_is_free_and_resume_finishes(env, monkeypatch):
    control(env)
    assert start(monkeypatch, env, budget="700") == 0
    vault = env["vault"]
    state = yolo.load(vault).state
    assert state["status"] == "stopped" and state["stop_reason"] == "budget"
    assert set(colors(vault).values()) != {canvas.APPROVED}
    qwen_runs = [e for e in events.read(vault) if e["event"] == "worker_finished"
                 and (e.get("data") or {}).get("worker") == "qwen"]
    usage = yolo_budget_usage(vault, state)
    assert usage == 100 * (len([e for e in events.read(vault) if e["event"] == "worker_finished"]) - len(qwen_runs))
    main_untouched(env)

    assert run(monkeypatch, vault, "yolo", "resume", "--budget-tokens", "1000000") == 0
    check_finished_cleanly(env)


def yolo_budget_usage(vault, state):
    from histos import yolo_budget
    sources = yolo_budget.sources_for(vault, config.load(vault), yolo_ops.worker_sources(state))
    return yolo_budget.measure(vault, state["started_at"], sources).tokens
