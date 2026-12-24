"""The yolo state machine and the budget (cod-yolo-runner, part 2)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import run

from histos import canvas, frontmatter, operations, tokens, yolo, yolo_budget
from histos.yolo_next import Action, decide, to_park

T0 = "2026-12-09T10:00:00+01:00"


def state(**kw):
    s = {"version": 1, "session_id": "s1", "status": "running", "started_at": T0, "started_by": "human",
         "branch": "yolo", "roles": {"orchestrator": ["o1"], "builder": ["b1", "b2"], "reviewer": ["r1"]},
         "cards": {}, "parked": []}
    s.update(kw)
    return s


@pytest.fixture
def vault(initialized_vault, monkeypatch):
    for c in ("cod-a", "cod-b", "dec-c"):
        run(monkeypatch, initialized_vault, "add-card", c, "--title", c)
    return initialized_vault


def paint(vault, **colors):
    data = canvas.load(vault)
    for cid, color in colors.items():
        canvas.find_card(data, cid.replace("_", "-"))["color"] = color
    canvas.save(vault, data)


def set_worker(vault, card_id, worker):
    path = canvas.card_file_path(vault, canvas.find_card(canvas.load(vault), card_id))
    meta, body = frontmatter.read(path)
    meta[operations.WORKER_KEY] = worker
    frontmatter.write(path, meta, body)


def test_stops_first(vault):
    assert decide(vault, state(status="stopped", stop_reason="human")) == Action("stop", reason="human")
    assert decide(vault, state(), budget=yolo_budget.EXHAUSTED) == Action("stop", reason="budget")


def test_builds_in_order_and_review_comes_first(vault):
    s = state()
    assert decide(vault, s).kind == "build"
    paint(vault, cod_b=canvas.PENDING_REVIEW)
    s["cards"]["cod-b"] = {"builders": ["b1"]}
    assert decide(vault, s) == Action("review", "cod-b")
    assert decide(vault, s, as_identity="b1").kind == "build"     # b1 built it: never reviews it
    assert decide(vault, s, as_identity="r1") == Action("review", "cod-b")


def test_one_code_card_owns_the_tree(vault):
    s = state(repo_card="cod-a", cards={"cod-a": {"builders": ["b1"]}})
    paint(vault, cod_a=canvas.PENDING_REVIEW)
    got = {decide(vault, s, busy={"cod-a"}).card}
    assert got == {"dec-c"}  # cod-b waits for cod-a; the decision doesn't


def test_in_progress_cards_go_on_with_their_holder(vault):
    s = state(cards={"cod-a": {"builders": ["b1"]}})
    paint(vault, cod_a=canvas.IN_PROGRESS)
    set_worker(vault, "cod-a", "b1")
    assert decide(vault, s) == Action("build", "cod-a")
    assert decide(vault, s, as_identity="b1") == Action("build", "cod-a")
    assert decide(vault, s, as_identity="b2").card != "cod-a"


def test_the_reserve_lets_only_cards_under_way_go_on(vault):
    s = state(cards={"cod-b": {"builders": ["b1"]}})  # cod-b was rejected: back in Backlog, still ours
    assert decide(vault, s, budget=yolo_budget.RESERVE) == Action("build", "cod-b")
    s["cards"] = {}
    assert decide(vault, s, budget=yolo_budget.RESERVE) == Action("stop", reason="budget")


def test_wait_and_the_natural_end(vault):
    paint(vault, cod_a=canvas.APPROVED, cod_b=canvas.APPROVED, dec_c=canvas.APPROVED)
    assert decide(vault, state()) == Action("stop", reason="backlog_empty")
    paint(vault, dec_c=canvas.PENDING_REVIEW)
    s = state(cards={"dec-c": {"builders": ["b1"]}})
    assert decide(vault, s, busy={"dec-c"}) == Action("wait")


def test_parked_cards_are_skipped(vault):
    s = state(parked=[{"card": "cod-a", "reason": "no_worker"}, {"card": "cod-b", "reason": "x"}])
    assert decide(vault, s) == Action("build", "dec-c")


def test_three_attempts_or_three_rejections_park(vault, monkeypatch):
    s = state(cards={"cod-a": {}, "cod-b": {}})
    paint(vault, cod_a=canvas.IN_PROGRESS)
    log = [{"event": "worker_finished", "card": "cod-a", "ts": "2026-12-09T11:00:00+01:00",
            "data": {"role": "builder", "outcome": "failed"}}] * 3
    log += [{"event": "rejected", "card": "cod-b", "ts": "2026-12-09T11:00:00+01:00",
             "data": {"rejected_by": "agent:r1"}}] * 3
    log += [{"event": "rejected", "card": "cod-b", "ts": "2026-12-09T09:00:00+01:00",
             "data": {"rejected_by": "agent:r1"}}]  # before the session: doesn't count
    monkeypatch.setattr("histos.yolo_next.events.read", lambda v: log)
    assert sorted(to_park(vault, s, canvas.load(vault))) == [("cod-a", "attempts"), ("cod-b", "rejections")]


class Source:
    def __init__(self, *records):
        self.records = records

    def read_records(self):
        return list(self.records)


def rec(ts, n, model="Opus 5.5"):
    return tokens.UsageRecord(ts=ts, provider="x", model=model, session_id=None, input_tokens=n, output_tokens=0,
                              cache_creation_tokens=0, cache_read_tokens=0)


def test_budget_counts_only_since_the_start(vault):
    start = datetime(2026, 12, 9, 10, tzinfo=timezone(timedelta(hours=1)))
    src = Source(rec(start - timedelta(hours=1), 1000), rec(start + timedelta(minutes=5), 300))
    usage = yolo_budget.measure(vault, start.isoformat(), [src])
    assert usage.tokens == 300
    assert yolo_budget.check({"tokens": 1000}, usage) == yolo_budget.OK
    assert yolo_budget.check({"tokens": 330}, usage) == yolo_budget.RESERVE      # 91 % >= 90 %
    assert yolo_budget.check({"tokens": 300}, usage) == yolo_budget.EXHAUSTED
    assert yolo_budget.check({"tokens": 1000, "reserve_pct": 80}, usage) == yolo_budget.RESERVE
    assert yolo_budget.check(None, usage) == yolo_budget.OK                      # only unmetered workers


def test_a_run_session_counts_only_where_its_workers_ran(vault, tmp_path, monkeypatch):
    """pru-v400-clis-reales: the budget counted every Claude Code session on the machine -- the
    conversation supervising the test was 60 % of it. With --run only the repository's and the yolo
    scratch folders' transcripts count."""
    import json
    import tempfile
    claude = tmp_path / "claude" / "projects"
    repo = tmp_path / "repo"
    repo.mkdir()
    scratch = yolo_budget._claude_project(Path(tempfile.gettempdir()).resolve() / "histos-yolo-ab12cd")
    line = json.dumps({"timestamp": "2026-12-09T10:05:00+01:00", "sessionId": "s",
                       "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": 100, "output_tokens": 0}}})
    for folder in (yolo_budget._claude_project(repo.resolve()), scratch, "C--Users-me-another-project"):
        (claude / folder).mkdir(parents=True)
        (claude / folder / "t.jsonl").write_text(line + "\n", encoding="utf-8")
    (claude / scratch / "subagents").mkdir()
    (claude / scratch / "subagents" / "a.jsonl").write_text(line + "\n", encoding="utf-8")
    monkeypatch.setenv("HISTOS_CLAUDE_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("HISTOS_TOKEN_LOGS", raising=False)

    everything = yolo_budget.sources_for(vault, None)
    assert yolo_budget.measure(vault, T0, everything).tokens == 400
    workers_only = yolo_budget.sources_for(vault, None, run_repo=repo)
    assert yolo_budget.measure(vault, T0, workers_only).tokens == 300  # not another-project


def test_usd_only_with_unpriced_usage_stops(vault):
    start = datetime(2026, 12, 9, 10, tzinfo=timezone(timedelta(hours=1)))
    usage = yolo_budget.measure(vault, start.isoformat(),
                                [Source(rec(start + timedelta(minutes=1), 10, model="mystery-model-9"))])
    assert usage.unpriced
    assert yolo_budget.check({"usd": 100}, usage) == yolo_budget.EXHAUSTED
    assert yolo_budget.check({"usd": 100, "tokens": 1000}, usage) == yolo_budget.OK


def test_session_times_compare_as_times_not_text():
    """Events are in UTC (Z), the state in local time: 18:30Z is after 19:00+01:00."""
    from histos import contract, events
    since = "2026-12-09T19:00:00+01:00"
    assert events.at_or_after("2026-12-09T18:30:00.000Z", since)
    assert not events.at_or_after("2026-12-09T17:59:59.000Z", since)
    log = [{"event": "output_rejected", "card": "x", "ts": "2026-12-09T18:30:00.000Z", "data": {"role": "builder"}}]
    assert contract.attempts_used(log, "x", since=since) == 1


def usage_line(session, n):
    import json
    return json.dumps({"timestamp": "2026-12-09T10:05:00+01:00", "sessionId": session,
                       "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": n, "output_tokens": 0}}}) + "\n"


def test_without_run_only_the_projects_sessions_count(vault, tmp_path_factory, monkeypatch):
    """Without --run the budget used to count every Claude Code session on the machine."""
    from histos import yolo_ops
    outside = tmp_path_factory.mktemp("outside")  # tmp_path is the vault itself
    claude = outside / "claude" / "projects"
    repo = outside / "project" / "repo"
    repo.mkdir(parents=True)
    name = yolo_budget._claude_project
    for folder, session, n in (
        (name(vault.resolve()), "in-vault", 1),
        (name(repo.resolve()), "in-repo", 10),
        (name(repo.resolve() / "src"), "in-a-subfolder", 100),
        (name(repo.parent.resolve()), "supervising", 1000),   # the human's own conversation
        ("C--Users-me-another-project", "other", 10000),
        ("C--Users-me-somewhere", "orchestrating", 100000),   # took part from another folder
    ):
        (claude / folder).mkdir(parents=True)
        (claude / folder / f"{session}.jsonl").write_text(usage_line(session, n), encoding="utf-8")
    subagents = claude / "C--Users-me-somewhere" / "orchestrating" / "subagents"
    subagents.mkdir(parents=True)
    (subagents / "agent-1.jsonl").write_text(usage_line("orchestrating", 1000000), encoding="utf-8")
    monkeypatch.setenv("HISTOS_CLAUDE_DIR", str(outside / "claude"))
    monkeypatch.delenv("HISTOS_TOKEN_LOGS", raising=False)

    s = state(repo=str(repo), run=False)
    assert yolo_budget.measure(vault, T0, yolo_ops.budget_sources(vault, s)).tokens == 111
    s["claude_sessions"] = ["orchestrating"]
    assert yolo_budget.measure(vault, T0, yolo_ops.budget_sources(vault, s)).tokens == 1100111


def test_the_sessions_that_take_part_are_noted(monkeypatch):
    s = state(run=False)
    assert not yolo.note_claude_session(s, "b1")  # not inside Claude Code
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc")
    assert not yolo.note_claude_session(s, "stranger") and not yolo.note_claude_session(s, None)
    assert yolo.note_claude_session(s, "b1") and not yolo.note_claude_session(s, "o1")
    assert s["claude_sessions"] == ["abc"] and yolo.validate_state(s) == []
    assert not yolo.note_claude_session(state(run=True), "b1")
