import pytest
import yaml
from conftest import run

from histos import canvas, frontmatter, validation

GOOD_EVALS = {
    "passed": False,
    "attempt": 2,
    "at": "2026-10-15T16:40:00+02:00",
    "checks": [
        {"name": "min_word_count", "passed": False, "error": "Too short", "detail": "212 words"},
        {"name": "content_untouched", "passed": True},
    ],
}


@pytest.fixture
def vault(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    return tmp_path


def set_meta(vault, **fields):
    md = vault / "content" / "cap1.md"
    meta, body = frontmatter.read(md)
    meta.update(fields)
    frontmatter.write(md, meta, body)


def errors(vault):
    return validation.validate_frontmatter(vault, canvas.load(vault))


def test_new_cards_pass_and_dont_get_the_new_fields(vault):
    assert errors(vault) == []
    meta, _ = frontmatter.read(vault / "content" / "cap1.md")
    for field in ("proposed_tier", "proposed_model", "approved_model", "eval_results"):
        assert field not in meta


def test_all_four_fields_well_formed(vault):
    set_meta(vault, proposed_tier="exec", proposed_model="Sonnet 5.5", approved_model="Opus 5.5",
             eval_results=GOOD_EVALS)
    assert errors(vault) == []


@pytest.mark.parametrize("fields, fragment", [
    ({"proposed_tier": "medium"}, "proposed_tier"),
    ({"proposed_model": ""}, "proposed_model"),
    ({"approved_model": 5}, "approved_model"),
    ({"eval_results": {"checks": []}}, "'passed' is a required property"),
    ({"eval_results": {"passed": True, "checks": [{"passed": True}]}}, "'name' is a required property"),
    ({"eval_results": {"passed": True, "checks": [], "attempt": 0}}, "attempt"),
    ({"sources": "notes.docx"}, "sources"),
    ({"assigned_to": "robot"}, "assigned_to"),
    ({"implied_dependencies": ["../etc"]}, "implied_dependencies"),
])
def test_bad_fields_are_reported_with_the_card_id(vault, fields, fragment):
    set_meta(vault, **fields)
    errs = errors(vault)
    assert errs and all(e.startswith("frontmatter: cap1: ") for e in errs)
    assert any(fragment in e for e in errs), errs


def test_unknown_fields_are_yours(vault):
    set_meta(vault, mi_etiqueta="x", tags=["tesis"])
    assert errors(vault) == []


def test_broken_yaml_is_reported_not_raised(vault):
    md = vault / "content" / "cap1.md"
    md.write_text("---\ndescription: [unclosed\n---\nbody\n", encoding="utf-8")
    errs = errors(vault)
    assert len(errs) == 1 and "can't be parsed as YAML" in errs[0]


def test_validate_command_reports_it(vault, monkeypatch, capsys):
    set_meta(vault, proposed_tier="medium")
    capsys.readouterr()
    assert run(monkeypatch, vault, "validate") == 1
    assert "frontmatter: cap1: proposed_tier" in capsys.readouterr().out


def test_odd_frontmatter_does_not_block_other_commands(vault, monkeypatch):
    set_meta(vault, proposed_tier="medium")
    assert run(monkeypatch, vault, "status") == 0
    assert run(monkeypatch, vault, "assign", "cap1") == 0


# ---- dates written without quotes by something else (cod-validate-fechas) ----

UNQUOTED = """---
description: Una
sources: []
estimate:
  agent_hours: {median: 0.06, p80: 0.3, basis: exec}
  review_hours: {median: 0.19, p80: 0.63, basis: all}
  at: 2026-12-15
eval_results:
  passed: true
  attempt: 1
  at: 2026-12-16T17:02:45+01:00
  checks: []
---
Cuerpo
"""


def test_unquoted_dates_validate_and_get_their_quotes_back(vault):
    md = vault / "content" / "cap1.md"
    md.write_text(UNQUOTED, encoding="utf-8")
    assert errors(vault) == []
    meta, body = frontmatter.read(md)
    assert meta["estimate"]["at"] == "2026-12-15"
    assert meta["eval_results"]["at"] == "2026-12-16T17:02:45+01:00"  # as written, not converted to UTC
    frontmatter.write(md, meta, body)
    text = md.read_text(encoding="utf-8")
    assert "at: '2026-12-15'" in text and "at: '2026-12-16T17:02:45+01:00'" in text
    assert frontmatter.read(md) == (meta, body)


@pytest.mark.parametrize("base", sorted({yaml.SafeLoader, getattr(yaml, "CSafeLoader", yaml.SafeLoader)},
                                         key=lambda c: c.__name__))
def test_only_dates_change_and_only_in_our_loader(base):
    text = "a: 1\nb: 0.5\nc: true\nd: null\ne: 2026-12-15\nf: '7'\ng: [1, x]\n"
    ours, theirs = yaml.load(text, Loader=frontmatter._dates_as_text(base)), yaml.load(text, Loader=base)
    assert ours == {"a": 1, "b": 0.5, "c": True, "d": None, "e": "2026-12-15", "f": "7", "g": [1, "x"]}
    assert not isinstance(theirs["e"], str)  # PyYAML's own loader is untouched
    assert {k: v for k, v in ours.items() if k != "e"} == {k: v for k, v in theirs.items() if k != "e"}
