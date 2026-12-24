"""~/.histos/workers.json (cod-workers-registry): read and validated, never run."""
import json

import pytest
import yaml
from conftest import run

from histos import config, doctor, workers
from histos.errors import HistosError


def worker(name="claude-cli", models=("Opus 5.5",), **kw):
    w = {"name": name, "type": "cli-headless", "command": ["claude", "-p"], "models": list(models),
         "max_concurrency": 1, "timeout_sec": 60, "token_source": {"kind": "claude-code"}}
    w.update(kw)
    return w


def write(home, *ws, raw=None):
    home.mkdir(parents=True, exist_ok=True)
    (home / "workers.json").write_text(json.dumps(raw if raw is not None else {"version": 1, "workers": list(ws)}),
                                       encoding="utf-8")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "histos-home"
    monkeypatch.setenv("HISTOS_HOME", str(h))
    return h


def test_no_file_is_not_an_error(home):
    assert workers.load() is None


def test_a_valid_file_loads(home):
    write(home, worker(), worker("gemini-cli", ("Gemini 4 Hydrogen (High)",),
                                 token_source={"kind": "generic-jsonl", "paths": ["~/g.jsonl"]}))
    reg = workers.load()
    assert [w.name for w in reg.workers] == ["claude-cli", "gemini-cli"]
    assert reg.find("claude-cli").command == ("claude", "-p") and reg.find("claude-cli").host == "local"


@pytest.mark.parametrize("change, message", [
    ({"surprise": 1}, "surprise"),
    ({"command": "claude -p"}, "use a list"),
    ({"command": []}, "command"),
    ({"command": [""]}, "command"),
    ({"max_concurrency": 0}, "max_concurrency"),
    ({"type": "openai-http"}, "url"),
    ({"url": "http://127.0.0.1:8080"}, "url"),
    ({"card_types": []}, "card_types"),
    ({"token_source": {"kind": "unmetered", "reason": "  "}}, "token_source"),
    ({"token_source": {"kind": "unmetered"}}, "token_source"),
])
def test_invalid_entries_give_a_clear_error(home, change, message):
    write(home, worker(**change))
    with pytest.raises(HistosError, match=message):
        workers.load()


def test_duplicate_names_and_unreadable_files(home):
    write(home, worker(), worker())
    with pytest.raises(HistosError, match="duplicate"):
        workers.load()
    (home / "workers.json").write_text("{nope", encoding="utf-8")
    with pytest.raises(HistosError, match="can't be read"):
        workers.load()


def test_for_card_needs_both_keys(home):
    write(home, worker("a", ("Opus 5.5",)), worker("b", ("Opus 5.5", "Sonnet 5.5")))
    reg = workers.load()
    assert reg.for_card("Opus 5.5", None, {"a", "b"}).name == "a"
    assert reg.for_card("Opus 5.5", None, {"b"}).name == "b"           # a isn't allowed in this vault
    assert reg.for_card("Opus 5.5", "b", {"a", "b"}).name == "b"        # the approved executor wins
    assert reg.for_card("Sonnet 5.5", "a", {"a", "b"}) is None          # a doesn't serve Sonnet
    assert reg.for_card("Opus 5.5", None, set()) is None                # nothing allowed: nothing runs
    assert reg.for_card("Claude Opus 5.5", None, {"a"}).name == "a"     # same model, another name


def test_reviewers_prefer_another_model_then_the_same_worker(home):
    write(home, worker("claude", ("Opus 5.5",)), worker("gemini", ("Gemini 4 Hydrogen (High)",)))
    reg = workers.load()
    claude = reg.find("claude")
    assert [w.name for w in reg.reviewers_for(claude, "Opus 5.5", {"claude", "gemini"})] == ["gemini", "claude"]
    assert [w.name for w in reg.reviewers_for(claude, "Opus 5.5", {"claude"})] == ["claude"]


def test_unmetered_needs_a_reason_and_is_not_metered(home):
    write(home, worker("qwen", ("Qwen 3",), token_source={"kind": "unmetered", "reason": "local on the desktop"}))
    assert workers.load().find("qwen").metered is False


def findings(vault):
    return {f.check: f for f in doctor.diagnose(vault).findings}


def test_doctor_reports_the_registry(initialized_vault, monkeypatch, home):
    v = initialized_vault
    assert findings(v)["workers"].status == "ok"                        # no file
    write(home, worker())
    f = findings(v)["workers"]
    assert f.status == "warn" and "executors.allowed" in f.message      # not allowed in this vault
    cfg_path = config.config_path(v)
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg["executors"] = {"enabled": True, "allowed": [{"name": "claude-cli", "pricing_tier": "paid"}]}
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert findings(v)["workers"].status == "ok"
    write(home, worker(command="claude -p"))
    assert findings(v)["workers"].status == "fail"


def test_a_workers_file_inside_the_vault_is_never_read(initialized_vault, home):
    v = initialized_vault
    write(v / ".histos", worker())                                      # a vault trying to declare commands
    assert workers.load() is None
    f = findings(v)["workers"]
    assert f.status == "warn" and "inside the vault" in f.message


def test_the_only_command_a_vault_can_declare_is_the_oracles():
    from histos import validation
    schema = validation._load_named_schema("histos-config.schema.json")
    assert "command" in schema["properties"].pop("oracle")["properties"]
    assert '"command"' not in json.dumps(schema)


TWO = {"models": ("Opus 5.5", "Sonnet 5.5"), "command": ["claude", "-p", "--model={model}"],
       "model_ids": {"Opus 5.5": "claude-opus-5-5", "Sonnet 5.5": "claude-sonnet-5-5"}}


def test_the_model_goes_into_the_command(home):
    write(home, worker("two", **TWO), worker("one"))
    two, one = workers.load().workers
    assert two.using("Claude Sonnet 5.5").command == ("claude", "-p", "--model=claude-sonnet-5-5")
    assert two.command[-1] == "--model={model}" and one.using("Opus 5.5") is one
    with pytest.raises(HistosError, match="doesn't serve"):
        two.using("Gemini 4")
    assert two.model_record("Sonnet 5.5") == {"model": "Sonnet 5.5", "source": "requested"}
    assert one.model_record("Opus 5.5") == {"model": "Opus 5.5", "source": "declared"}
    assert two.review_model("Opus 5.5") == "Sonnet 5.5" and one.review_model("Opus 5.5") == "Opus 5.5"


def test_every_model_needs_its_id(home):
    write(home, worker("two", **{**TWO, "model_ids": {"Opus 5.5": "claude-opus-5-5"}}))
    with pytest.raises(HistosError, match="model_ids.*Sonnet 5.5"):
        workers.load()


def test_only_workers_with_a_known_model_can_be_fixed_as_reviewers(home):
    write(home, worker("two", **TWO), worker("one"), worker("vague", ("Opus 5.5", "Sonnet 5.5")))
    usable = list(workers.load().workers)
    assert [w.name for w in workers.serving(usable, "Opus 5.5")] == ["two", "one"]
    assert [w.name for w in workers.serving(usable, "Sonnet 5.5")] == ["two"]


def test_doctor_points_out_a_worker_whose_model_is_unknown(initialized_vault, home):
    write(home, worker("vague", ("Opus 5.5", "Sonnet 5.5")), worker("two", **TWO))
    message = findings(initialized_vault)["workers"].message
    assert "vague declares several models" in message and "two declares" not in message
