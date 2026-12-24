"""`private` in histos.config.yaml: agents see only the id and state of those cards."""
import pytest
from conftest import run

from histos import canvas, config, operations, private
from histos.yolo_next import decide

SECRET = "the-hidden-criterion"


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    run(monkeypatch, initialized_vault, "add-card", "eva-a", "--title", "Eval", "--description", SECRET,
        "--done-when", SECRET)
    run(monkeypatch, initialized_vault, "add-card", "cod-b", "--title", "Code", "--description", "open text")
    return initialized_vault


def setting(vault, text):
    path = config.config_path(vault)
    path.write_text(path.read_text(encoding="utf-8") + "\n" + text + "\n", encoding="utf-8")


def output(monkeypatch, vault, capsys, *argv):
    capsys.readouterr()
    assert run(monkeypatch, vault, *argv) == 0
    return capsys.readouterr().out


def test_without_the_setting_nothing_changes(vault, monkeypatch, capsys):
    assert SECRET in output(monkeypatch, vault, capsys, "status")
    assert SECRET in output(monkeypatch, vault, capsys, "context", "eva-a")


def test_status_and_context_show_only_id_and_state(vault, monkeypatch, capsys):
    setting(vault, 'private: ["eva-*"]')
    status = output(monkeypatch, vault, capsys, "status")
    assert "  - eva-a  (private)" in status and SECRET not in status and "open text" in status
    context = output(monkeypatch, vault, capsys, "context", "eva-a")
    assert "eva-a (Backlog)" in context and SECRET not in context


def test_hidden_as_a_dependency_and_in_a_subagent_brief(vault, monkeypatch, capsys):
    data = canvas.load(vault)
    card = canvas.find_card(data, "eva-a")
    card["color"] = canvas.APPROVED
    canvas.save(vault, data)
    run(monkeypatch, vault, "link", "cod-b", "--depends-on", "eva-a", "--authorized")
    run(monkeypatch, vault, "assign", "cod-b", "--worker", "w1")
    setting(vault, 'private: ["eva-*"]')
    for extra in ([], ["--for-subagent"]):
        out = output(monkeypatch, vault, capsys, "context", "cod-b", *extra)
        assert "eva-a (Approved)" in out and SECRET not in out and "open text" in out


def test_the_human_still_sees_it_in_the_app(vault):
    setting(vault, 'private: ["eva-*"]')
    cards = [c for g in operations.get_status(vault).groups for c in g.cards]
    assert next(c for c in cards if c.id == "eva-a").description == SECRET


def test_yolo_never_hands_it_out(vault):
    state = {"version": 1, "session_id": "s", "status": "running", "started_at": "2026-12-24T10:00:00+01:00",
             "started_by": "human", "roles": {"orchestrator": ["o"], "builder": ["b"], "reviewer": ["r"]}}
    assert decide(vault, state).card == "eva-a"
    setting(vault, 'private: ["eva-*"]')
    assert decide(vault, state).card == "cod-b"


@pytest.mark.parametrize("text", ["private: eva-*", "private: [1]", "private: [eva-*", 'private: ["eva *"]'])
def test_validate_reports_a_bad_setting(vault, monkeypatch, text):
    setting(vault, text)
    assert run(monkeypatch, vault, "validate") == 1


@pytest.mark.parametrize("text", ["private: eva-*", "private: [1]", "private: [eva-*"])
def test_an_unreadable_setting_hides_everything_but_status_works(vault, monkeypatch, capsys, text):
    setting(vault, text)
    out = output(monkeypatch, vault, capsys, "status")
    assert SECRET not in out and "cod-b  (private)" in out


def test_a_mistake_elsewhere_doesnt_uncover_the_cards(vault):
    setting(vault, 'private: ["eva-*"]\nunknown: 1')
    assert config.validate(vault)
    assert private.is_private(vault, "eva-a") and not private.is_private(vault, "cod-b")
