"""histos prices: what each token costs, on its day (cod-precios-auto)."""
import json
import socket
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import run

from histos import config, prices, tokens, yolo_budget
from histos.commands import prices as cmd
from histos.prices import Known, ModelPricing, PriceList


def entry(inp, out, provider="anthropic", mode="chat", **more):
    return {"litellm_provider": provider, "mode": mode, "input_cost_per_token": inp / 1e6,
            "output_cost_per_token": out / 1e6, **more}


def claude(inp, out):
    return entry(inp, out, cache_creation_input_token_cost=inp * 1.25 / 1e6,
                 cache_creation_input_token_cost_above_1hr=inp * 2 / 1e6, cache_read_input_token_cost=inp * 0.1 / 1e6)


LIST = {"sample_spec": {"mode": "one of: chat, embedding", "litellm_provider": "see docs"},
        "claude-opus-5-6": claude(4, 20), "gemini/gemini-4-argon": entry(4, 20, "gemini", cache_read_input_token_cost=2e-7),
        "gpt-x": entry(1, 2, "openai", "responses"), "some-image": entry(1, 2, "openai", "image_generation"),
        "replicate/other": entry(9, 9, "replicate")}


@pytest.fixture
def server(monkeypatch):
    """A price list served from this machine. `reply` is what it answers."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers))
            status, body, length = reply["status"], reply["body"], reply.get("length")
            self.send_response(status)
            if reply.get("location"):
                self.send_header("Location", reply["location"])
            self.send_header("Content-Length", str(len(body) if length is None else length))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    seen: list[dict] = []
    reply = {"status": 200, "body": json.dumps(LIST).encode(), "seen": seen}
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(prices, "URL", f"http://127.0.0.1:{httpd.server_port}/prices.json")
    monkeypatch.setattr(prices, "SCHEMES", ("https", "http"))
    monkeypatch.setattr(cmd, "TERMINAL", lambda: True)
    monkeypatch.setattr(cmd, "CONFIRM", lambda: True)
    yield reply
    httpd.shutdown()
    httpd.server_close()


def serve(reply, data):
    reply["body"] = json.dumps(data).encode()


def record(model="claude-opus-5-6", day=1, inp=0, out=0, write=0, hour=0, read=0, known=True):
    return tokens.UsageRecord(datetime(2026, 12, day, 12, tzinfo=timezone.utc), "x", model, None, inp, out, write, read,
                              cache_creation_1h_tokens=hour, cache_split_known=known)


# ---- update ----

def test_update_saves_the_prices_with_their_day_and_source(initialized_vault, monkeypatch, server, capsys):
    assert run(monkeypatch, initialized_vault, "prices", "update") == 0
    saved = prices.load()
    assert saved.source == prices.URL and prices.age_days(saved) == 0
    assert set(saved.models) == {"claude-opus-5-6", "gemini-4-argon", "gpt-x"}
    [known] = saved.models["claude-opus-5-6"]
    assert known.since == saved.fetched_at[:10] and known.pricing == ModelPricing(4, 20, 5, 0.4, 8)
    assert saved.models["gemini-4-argon"][0].pricing.cache_write_per_1m is None
    [headers] = server["seen"]  # nothing about the human or the project
    assert set(headers) <= {"Host", "User-Agent", "Accept-Encoding", "Connection"} and headers["User-Agent"] == "histos"
    capsys.readouterr()
    assert run(monkeypatch, initialized_vault, "prices") == 0
    out = capsys.readouterr().out
    assert "gemini-4-argon" in out and prices.URL in out and "claude-haiku-5-5" in out  # and the built-in ones


def test_a_price_that_changes_adds_an_entry_and_one_that_does_not_only_the_date(initialized_vault, monkeypatch, server, capsys):
    old = ModelPricing(5, 25, 6.25, 0.5, 10)
    prices.save(PriceList("x", "2026-01-01T00:00:00+00:00", {"claude-opus-5-6": (Known("2026-01-01", old),)}))
    assert run(monkeypatch, initialized_vault, "prices", "update") == 0
    out = capsys.readouterr().out
    assert "before: in $5" in out and "now:    in $4" in out
    assert [k.pricing.input_per_1m for k in prices.load().models["claude-opus-5-6"]] == [5, 4]
    monkeypatch.setattr(cmd, "CONFIRM", lambda: pytest.fail("nothing changes: nothing to confirm"))
    before = prices.load()
    assert run(monkeypatch, initialized_vault, "prices", "update") == 0
    assert prices.load().models == before.models


BROKEN = {
    "error 500": ({"status": 500}, "answered 500"),
    "cut off": ({"length": 10_000_000}, "cut off"),
    "not json": ({"body": b"<html>"}, "valid JSON"),
    "a list": ({"body": b"[1, 2]"}, "expected format"),
    "empty": ({"body": b"{}"}, "none of the models"),
    "to another scheme": ({"status": 302, "location": "ftp://example.test/x"}, "over https"),
}


@pytest.mark.parametrize("case", BROKEN)
def test_a_bad_download_changes_nothing(initialized_vault, monkeypatch, server, capsys, case):
    prices.save(PriceList("x", "2026-01-01T00:00:00+00:00", {}))
    before = prices.path().read_bytes()
    change, message = BROKEN[case]
    server.update(change)
    assert run(monkeypatch, initialized_vault, "prices", "update") == 1
    err = capsys.readouterr().err
    assert message in err and "still using the prices of 2026-01-01" in err
    assert prices.path().read_bytes() == before


def test_a_list_too_big(initialized_vault, monkeypatch, server, capsys):
    monkeypatch.setattr(prices, "MAX_BYTES", 100)
    assert run(monkeypatch, initialized_vault, "prices", "update") == 1
    assert not prices.path().exists()


def test_no_server(initialized_vault, monkeypatch, server, capsys):
    monkeypatch.setattr(prices, "URL", "http://127.0.0.1:1/x")
    assert run(monkeypatch, initialized_vault, "prices", "update") == 1
    assert "built-in prices" in capsys.readouterr().err


def test_odd_prices_are_skipped_and_said(initialized_vault, monkeypatch, server, capsys):
    serve(server, {**LIST, "claude-odd": entry(-1, 2), "claude-text": {**entry(1, 2), "input_cost_per_token": "free"}})
    assert run(monkeypatch, initialized_vault, "prices", "update") == 0
    assert "claude-odd, claude-text" in capsys.readouterr().out
    assert "claude-odd" not in prices.load().models


def logs(monkeypatch, tmp_path, *models):
    path = tmp_path.parent / f"{tmp_path.name}-usage.jsonl"
    now = datetime.now(timezone.utc).isoformat()
    path.write_text("".join(json.dumps({"ts": now, "model": m, "input_tokens": 1}) + "\n" for m in models), encoding="utf-8")
    monkeypatch.setenv(tokens.TOKEN_LOGS_ENV, str(path))


def test_a_list_without_a_model_you_use_is_refused(initialized_vault, monkeypatch, server, capsys, tmp_path):
    logs(monkeypatch, tmp_path, "claude-sonnet-5-6", "my-local-model")
    assert run(monkeypatch, initialized_vault, "prices", "update") == 1
    err = capsys.readouterr().err
    assert "claude-sonnet-5-6" in err and "my-local-model" not in err and not prices.path().exists()


def test_a_model_of_another_provider_is_kept_if_you_use_it(initialized_vault, monkeypatch, server, capsys, tmp_path):
    logs(monkeypatch, tmp_path, "replicate/other", "my-local-model")
    assert run(monkeypatch, initialized_vault, "prices", "update") == 0
    assert "replicate/other" in prices.load().models
    assert "without a price in the list: my-local-model" in capsys.readouterr().out


def test_only_the_human_updates(initialized_vault, monkeypatch, server, capsys):
    monkeypatch.setattr(cmd, "CONFIRM", lambda: False)
    assert run(monkeypatch, initialized_vault, "prices", "update") == 1 and not prices.path().exists()
    monkeypatch.setattr(cmd, "TERMINAL", cmd._terminal)  # pytest's stdin isn't a terminal
    server["seen"].clear()
    assert run(monkeypatch, initialized_vault, "prices", "update") == 1
    assert "interactive terminal" in capsys.readouterr().err and server["seen"] == []


def test_nothing_else_opens_the_network(initialized_vault, monkeypatch, capsys):
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("network"))
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: pytest.fail("network"))
    for command in ("status", "report", "prices", "doctor", "validate"):
        run(monkeypatch, initialized_vault, command)


# ---- the cost ----

def test_a_message_costs_what_its_day_did():
    listed = PriceList("x", "2026-12-20T00:00:00+00:00", {"claude-opus-5-6": (
        Known("2026-12-10", ModelPricing(5, 25)), Known("2026-12-20", ModelPricing(4, 20)))})
    book = prices.Book(listed=listed)
    assert book.cost(record(day=15, inp=1_000_000)) == prices.Cost(5, False)
    assert book.cost(record(day=20, inp=1_000_000)) == prices.Cost(4, False)
    assert book.cost(record(day=1, inp=1_000_000)) == prices.Cost(5, True)  # nobody knows that day's


def test_the_one_hour_cache_costs_more():
    book = prices.Book()
    assert book.cost(record(write=1_000_000)) == prices.Cost(5, False)
    assert book.cost(record(write=1_000_000, hour=1_000_000)) == prices.Cost(8, False)
    assert book.cost(record(write=1_000_000, known=False)) == prices.Cost(5, True)


def test_haiku_costs_more_past_100k_tokens():
    book = prices.Book()
    assert book.cost(record("claude-haiku-5-5", inp=100_000)).usd == pytest.approx(0.01)
    assert book.cost(record("claude-haiku-5-5", inp=50_000, read=50_001)).usd == pytest.approx(0.02500 + 0.0025, abs=1e-6)
    found, _ = prices.read_list({"m": entry(0.1, 0.5, input_cost_per_token_above_100k_tokens=5e-7,
                                            output_cost_per_token_above_100k_tokens=2.5e-6)})
    assert [(limit, p.input_per_1m, p.output_per_1m) for limit, p in found["m"].above] == [(100_000, 0.5, 2.5)]


def test_the_humans_own_price_wins():
    listed = PriceList("x", "2026-12-01T00:00:00+00:00", {"claude-opus-5-6": (Known("2026-12-01", ModelPricing(4, 20)),)})
    prices.save(listed)
    own = {"claude-opus-5-6": config.TokenPricingConfig(1.0, 1.0, 1.0, 1.0)}
    book = prices.book(own)
    assert book.cost(record(inp=1_000_000)) == prices.Cost(1, False)
    assert book.cost(record(write=1_000_000, hour=1_000_000)) == prices.Cost(1, True)  # no 1-hour rate given
    assert prices.book().cost(record("gemini-4-argon", inp=1)) is None


def test_the_transcript_says_which_cache(tmp_path):
    usage = {"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 0}
    lines = [{"timestamp": "2026-12-01T10:00:00Z", "message": {"id": i, "model": "claude-opus-5-6", "usage": {**usage, **more}}}
             for i, more in (("a", {"cache_creation": {"ephemeral_5m_input_tokens": 30, "ephemeral_1h_input_tokens": 70}}), ("b", {}))]
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "s.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    new, old = tokens.ClaudeCodeSource(tmp_path).read_records()
    assert (new.cache_creation_tokens, new.cache_creation_1h_tokens, new.cache_split_known) == (100, 70, True)
    assert (old.cache_creation_1h_tokens, old.cache_split_known) == (0, False)


def test_report_and_status_with_downloaded_prices(initialized_vault, monkeypatch, server, capsys, tmp_path):
    v = initialized_vault
    assert run(monkeypatch, v, "prices", "update") == 0
    run(monkeypatch, v, "add-card", "a", "--title", "A")
    run(monkeypatch, v, "assign", "a", "--worker", "parent")
    log = tmp_path.parent / f"{tmp_path.name}-g.jsonl"
    log.write_text(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "model": "gemini-4-argon",
                               "input_tokens": 1_000_000}) + "\n", encoding="utf-8")
    monkeypatch.setenv(tokens.TOKEN_LOGS_ENV, str(log))
    monkeypatch.setattr(prices, "URL", "http://127.0.0.1:1/x")  # no network from here on
    day = prices.load().fetched_at[:10]
    capsys.readouterr()
    run(monkeypatch, v, "status")
    assert f"$4.0000 API-equivalent (prices of {day})" in capsys.readouterr().out
    run(monkeypatch, v, "report")
    assert f"**Token cost (API-equivalent):** $4.0000 (prices of {day})" in (v / "REPORT.md").read_text(encoding="utf-8")


def test_a_yolo_budget_in_dollars_knows_the_5x_models(initialized_vault):
    class Source:
        def read_records(self):
            return [record(inp=1_000_000)]
    usage = yolo_budget.measure(initialized_vault, "2026-11-01T00:00:00+00:00", [Source()])
    assert usage.usd == 4 and not usage.unpriced
    assert yolo_budget.check({"usd": 100}, usage) == yolo_budget.OK


# ---- doctor ----

def test_doctor_says_when_the_prices_are_old_or_broken(initialized_vault):
    from histos import doctor

    def finding():
        return next(f for f in doctor.diagnose(initialized_vault).findings if f.check == "prices")
    assert finding().status == "ok"
    prices.save(PriceList("x", "2026-01-01T00:00:00+00:00", {}))
    assert finding().status == "warn" and "days ago" in finding().message
    prices.path().write_text("{", encoding="utf-8")
    assert finding().status == "warn" and "histos prices update" in finding().fix
    assert prices.book().cost(record(inp=1_000_000)).usd == 4  # the built-in table still works
