"""Closed cards too far from their estimate say nothing about what is usual (cod-filtro-atipicos)."""
import dataclasses

import pytest
from conftest import run
from test_estimates import sample

from histos import estimates, events, frontmatter, history, operations


def cards(count, estimated=1.0):
    """Normal ones: they took between 0.5 and 2 times their estimate."""
    return [dataclasses.replace(sample(n=n, card=f"cod-{n}", agent=0.5 + 1.5 * (n % 10) / 9, review=0.0),
                                estimated_hours=estimated) for n in range(count)]


def night(estimated=1.0, hours=60.0, card="cod-night"):
    return dataclasses.replace(sample(n=99, card=card, agent=hours, review=0.0), estimated_hours=estimated)


def test_a_forgotten_night_is_left_out_with_its_reason():
    kept, [out] = estimates.typical(cards(25) + [night()])
    assert len(kept) == 25 and out.sample.card == "cod-night"
    assert (out.real_hours, out.estimated_hours) == (60.0, 1.0) and out.mads > estimates.MAX_MADS
    assert out.reason.startswith("60 times its estimate, ") and "MAD" in out.reason


def test_with_19_cards_nothing_is_left_out():
    data = cards(18) + [night()]
    assert estimates.typical(data) == (data, [])
    assert len(estimates.typical(cards(19) + [night()])[1]) == 1


def test_a_card_without_an_estimate_is_never_left_out_nor_counted():
    data = cards(19) + [night(estimated=None), night(estimated=None, card="cod-other")]
    assert estimates.typical(data) == (data, [])
    kept, out = estimates.typical(cards(25) + [night(estimated=None)])
    assert out == [] and kept[-1].card == "cod-night"


def test_a_mad_of_zero_leaves_nothing_out():
    data = [night(card=f"c{n}", hours=1.0) for n in range(25)] + [night()]
    assert estimates.typical(data)[1] == []


def test_seconds_count_as_a_minute():
    [out] = estimates.typical(cards(25, estimated=1.0) + [night(hours=0.0)])[1]
    assert out.real_hours == 0.0 and out.reason.startswith("1/60 of its estimate")


def test_the_estimate_is_read_from_the_card(tmp_path):
    path = tmp_path / "x.md"
    for value, expected in ((1.25, 1.25), (0, None), (None, None), (3, 3.0)):
        half = {"median": value, "p80": 9.0, "basis": "x"}
        frontmatter.write(path, {"description": "a", "estimate": {"agent_hours": half, "review_hours": dict(half)}}, "# x\n")
        assert history._estimated_hours(path) == expected
    path.write_text("# x\n\nestimate:\n  agent_hours:\n    median: 4\n", encoding="utf-8")
    assert history._estimated_hours(path) is None
    assert history._estimated_hours(tmp_path / "gone.md") is None


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    """A vault whose history is 25 normal cards and a forgotten one."""
    run(monkeypatch, initialized_vault, "add-card", "cod-open", "--title", "Open")
    here = history._vault_id(initialized_vault)
    data = [dataclasses.replace(s, vault=here) for s in cards(25) + [night()]]
    monkeypatch.setattr(history, "read_all", lambda *a, **k: (list(data), {here: [s.card for s in data]}))
    monkeypatch.setattr(history, "vault_samples", lambda *a, **k: list(data))
    return initialized_vault


def test_estimate_and_report_list_it_and_the_option_puts_it_back(vault, monkeypatch, capsys):
    log = events.log_path(vault).read_bytes()
    capsys.readouterr()
    assert run(monkeypatch, vault, "estimate", "--coverage") == 0
    out = capsys.readouterr().out
    assert "Left out of the estimates (1;" in out and "cod-night: the agent took 60.00 h, estimated 1.00 h -- 60 times" in out
    assert "History: 26 closed cards" in out
    assert run(monkeypatch, vault, "estimate", "--coverage", "--include-outliers") == 0
    assert "Left out" not in capsys.readouterr().out

    def report(*options):
        assert run(monkeypatch, vault, "report", *options) == 0
        return (vault / "REPORT.md").read_text(encoding="utf-8")
    without, all_in = report(), report("--include-outliers")
    assert "| cod-night |" in without and "60 times its estimate" in without and "60 times" not in all_in
    total = sum(s.agent_hours for s in cards(25)) + 60
    assert operations.coverage().samples and round(total, 4) == round(sum(
        s.agent_hours for s in history.vault_samples(vault)), 4)
    from histos import metrics
    assert metrics.from_vault(vault).total_agent_hours == metrics.from_vault(vault, include_outliers=True).total_agent_hours
    assert events.log_path(vault).read_bytes() == log


def test_the_medians_and_percentiles_do_not_see_it():
    data = [dataclasses.replace(s, tier="exec") for s in cards(25)[-5:]]
    everything = cards(25) + [night(card=f"n{n}") for n in range(3)]
    kept, out = estimates.typical(everything)
    assert len(out) == 3 and data
    groups = estimates.review_groups(None)
    with_them = estimates.estimate(estimates.typed(everything, {}), groups, estimates.agent_value)
    without = estimates.estimate(estimates.typed(kept, {}), groups, estimates.agent_value)
    assert without.p80 <= 2 and without.median <= with_them.median and without.n <= with_them.n
