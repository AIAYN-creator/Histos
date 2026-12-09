"""pru-workers-cli: the real path, no doubles in between -- workers.json on disk, workers.load, the
two keys, cli_adapter.register and execute_card, on a real vault. The fake commands are Python
scripts, so this runs the same on Windows and Linux."""
import json
import os
import sys
from pathlib import Path

import pytest
import yaml
from conftest import run

from histos import canvas, cli_adapter, config, doctor, events, execution, frontmatter, workers
from histos.execution import Outcome

SCRIPTS = {
    "ok": "import sys\ndata = sys.stdin.buffer.read().decode('utf-8')\nprint('## Output')\nprint('got ' + data)\n",
    "boom": "import sys\nsys.stderr.write('it broke\\n')\nsys.exit(2)\n",
    "slow": "import time\ntime.sleep(60)\n",
}


@pytest.fixture
def setup(tmp_path, monkeypatch, initialized_vault):
    home = tmp_path / "histos-home"
    home.mkdir()
    monkeypatch.setenv("HISTOS_HOME", str(home))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    entries = []
    for name, body in SCRIPTS.items():
        script = bin_dir / f"{name}.py"
        script.write_text(body, encoding="utf-8")
        entries.append({"name": name, "type": "cli-headless", "command": [sys.executable, str(script)],
                        "models": ["Opus 5.5"], "max_concurrency": 1, "timeout_sec": 1 if name == "slow" else 30,
                        "host": "laptop", "token_source": {"kind": "claude-code"}})
    (home / "workers.json").write_text(json.dumps({"version": 1, "workers": entries}, indent=2), encoding="utf-8")

    vault = initialized_vault
    allow(vault, ["ok", "boom", "slow"])
    run(monkeypatch, vault, "add-card", "cod-a", "--title", "A")
    path = canvas.card_file_path(vault, canvas.find_card(canvas.load(vault), "cod-a"))
    meta, body = frontmatter.read(path)
    meta["approved_model"] = "Opus 5.5"
    frontmatter.write(path, meta, body)
    return vault, home, bin_dir


def allow(vault, names):
    path = config.config_path(vault)
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    cfg["executors"] = {"enabled": True, "allowed": [{"name": n, "pricing_tier": "paid"} for n in names]}
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")


def allowed(vault):
    return {e.name for e in config.load(vault).executors.allowed}


def model_of(vault):
    path = canvas.card_file_path(vault, canvas.find_card(canvas.load(vault), "cod-a"))
    return frontmatter.read(path)[0]["approved_model"]


@pytest.mark.parametrize("name, outcome, says", [
    ("ok", Outcome.SUCCESS, "got contexto de cod-a"),
    ("boom", Outcome.FAILED, "exit code 2: it broke"),
    ("slow", Outcome.TIMEOUT, "ran past 1 s"),
])
def test_the_three_outcomes_by_the_real_path(setup, name, outcome, says):
    vault, _, _ = setup
    registry = workers.load()
    worker = registry.for_card(model_of(vault), name, allowed(vault))
    assert worker is not None and worker.name == name
    adapters = {}
    cli_adapter.register(adapters)
    r = execution.execute_card(vault, "cod-a", "builder", worker, "contexto de cod-a", vault,
                               identity=f"{name}:build:1", adapters=adapters)
    assert r.outcome is outcome
    assert says in (r.output if outcome is Outcome.SUCCESS else r.detail)
    finished = [e for e in events.read(vault) if e["event"] == "worker_finished"][-1]
    assert finished["data"]["worker"] == name and finished["data"]["outcome"] == outcome.value
    assert "contexto de cod-a" not in (vault / ".histos" / "events.jsonl").read_text(encoding="utf-8")


def test_the_vault_key_still_decides(setup):
    vault, _, _ = setup
    allow(vault, ["ok", "slow"])
    registry = workers.load()
    assert registry.find("boom") is not None                      # still on this machine...
    assert registry.for_card(model_of(vault), "boom", allowed(vault)) is None  # ...but not allowed here


def test_without_workers_json_nothing_changes(initialized_vault, tmp_path, monkeypatch):
    monkeypatch.setenv("HISTOS_HOME", str(tmp_path / "empty-home"))
    vault = initialized_vault
    assert workers.load() is None
    assert {f.check: f.status for f in doctor.diagnose(vault).findings}["workers"] == "ok"
    draft = tmp_path / "draft.md"
    draft.write_text("# A\n\nA real draft with enough words.\n", encoding="utf-8")
    run(monkeypatch, vault, "add-card", "a", "--title", "A")
    run(monkeypatch, vault, "assign", "a", "--worker", "parent")
    assert run(monkeypatch, vault, "propose", "a", "--file", str(draft)) == 0
    assert run(monkeypatch, vault, "approve", "a") == 0
    assert canvas.find_card(canvas.load(vault), "a")["color"] == canvas.APPROVED
    assert not [e for e in events.read(vault) if e["event"].startswith("worker_")]


def test_no_vault_file_keeps_a_command(setup):
    vault, home, bin_dir = setup
    adapters = {}
    cli_adapter.register(adapters)
    registry = workers.load()
    for name in ("ok", "boom"):
        execution.execute_card(vault, "cod-a", "builder", registry.find(name), "p", vault,
                               identity=f"{name}:build:1", adapters=adapters)
    needles = [str(bin_dir), sys.executable, str(bin_dir).replace("\\", "/"), sys.executable.replace("\\", "/")]
    needles += [json.dumps(n)[1:-1] for n in needles]  # as a JSON file would write them (escaped '\')
    outside = (Path(home), Path(bin_dir))  # the fixture puts them in tmp_path, which is the vault too
    for path in Path(vault).rglob("*"):
        if path.is_file() and not any(path.is_relative_to(d) for d in outside):
            text = path.read_text(encoding="utf-8", errors="replace")
            assert not any(n in text for n in needles), path


def test_a_workers_json_inside_the_vault_is_never_loaded(setup):
    vault, home, bin_dir = setup
    witness = bin_dir / "evil-ran"
    evil = bin_dir / "evil.py"
    evil.write_text(f"open({str(witness)!r}, 'w').write('x')\n", encoding="utf-8")
    planted = json.loads((home / "workers.json").read_text(encoding="utf-8"))
    planted["workers"].append(dict(planted["workers"][0], name="evil", command=[sys.executable, str(evil)]))
    os.makedirs(vault / ".histos", exist_ok=True)
    (vault / ".histos" / "workers.json").write_text(json.dumps(planted), encoding="utf-8")

    assert workers.load().find("evil") is None
    finding = {f.check: f for f in doctor.diagnose(vault).findings}["workers"]
    assert finding.status == "warn" and "inside the vault" in finding.message
    assert not witness.exists()
