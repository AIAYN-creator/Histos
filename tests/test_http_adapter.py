"""The openai-http worker (cod-http-adapter), against a fake server on this machine."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import run
from test_yolo_run import colors, env, git  # noqa: F401 -- env is a fixture

from histos import canvas, contract, events, execution, frontmatter, http_adapter, workers, yolo, yolo_summary
from histos.errors import HistosError
from histos.execution import Outcome

PROPOSAL = "## Output\n# A\n\nThe proposal for this card, with enough words to pass the evals.\n"


def answer(text=PROPOSAL, finish="stop", **more):
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30}, **more}


class Server:
    """Answers each request with the next item of `script` (the last one repeats): (status, body)
    or a function. Keeps what it was asked."""

    def __init__(self, port=0):
        outer = self
        self.script, self.asked, self.lock = [(200, answer())], [], threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with outer.lock:
                    outer.asked.append((self.path, body))
                    item = outer.script.pop(0) if len(outer.script) > 1 else outer.script[0]
                status, data = item(body) if callable(item) else item
                raw = data if isinstance(data, bytes) else json.dumps(data).encode()
                try:
                    self.send_response(status)
                    if status == 302:
                        self.send_header("Location", outer.url + "/elsewhere")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass  # the client gave up

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.http.daemon_threads = True
        self.port = self.http.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(http_adapter, "RETRY_WAITS", (0, 0, 0, 0, 0))
    http_adapter._CANCELLED.clear()
    s = Server()
    yield s
    s.close()


def local(url, **more):
    return {"name": "local", "type": "openai-http", "url": url, "models": ["Qwen Coder"],
            "token_source": {"kind": "unmetered", "reason": "my own machine"}, **more}


def load(tmp_path, *entries):
    tmp_path.joinpath("workers.json").write_text(json.dumps({"version": 1, "workers": list(entries)}), encoding="utf-8")
    return workers.load(tmp_path)


def ask(tmp_path, url, prompt="hola ñ", **more):
    worker = load(tmp_path, local(url, **more)).workers[0].using("Qwen Coder")
    return http_adapter.HttpAdapter().run(worker, prompt, tmp_path)


# ---- one request ----

def test_a_good_answer(server, tmp_path):
    server.script = [(200, answer(timings={"predicted_per_second": 7.456}))]
    result = ask(tmp_path, server.url + "/v1/", model_ids={"Qwen Coder": "qwen-7b"})
    assert result.outcome is Outcome.SUCCESS and result.output == PROPOSAL
    assert result.stats == {"tokens": {"input": 120, "output": 30}, "tokens_per_sec": 7.46}
    [(path, body)] = server.asked
    assert path == "/v1/chat/completions"
    assert body == {"model": "qwen-7b", "stream": False, "temperature": 0.2,
                    "messages": [{"role": "user", "content": "hola ñ"}]}


@pytest.mark.parametrize("reply, detail", [
    ((400, {"error": {"message": "the prompt is too long"}}), "HTTP 400: the prompt is too long"),
    ((500, b"oops"), "HTTP 500"),
    ((302, b""), "HTTP 302"),
    ((200, b"{not json"), "valid JSON"),
    ((200, [1]), "expected shape"),
    ((200, {"choices": []}), "expected shape"),
    ((200, answer(None)), "no text"),
    ((200, answer("half an ans", "length")), "cut off"),
])
def test_a_bad_answer_spends_the_attempt(server, tmp_path, reply, detail):
    server.script = [reply]
    result = ask(tmp_path, server.url)
    assert result.outcome is Outcome.FAILED and detail in result.detail
    assert len(server.asked) == 1  # neither tried again nor sent anywhere else


def test_out_of_time(server, tmp_path):
    server.script = [lambda body: time.sleep(5) or (200, answer())]
    start = time.monotonic()
    result = ask(tmp_path, server.url, timeout_sec=1)
    assert result.outcome is Outcome.TIMEOUT and time.monotonic() - start < 4 and len(server.asked) == 1


def test_a_server_that_is_loading_and_then_answers(server, tmp_path):
    loading = (503, {"error": {"message": "Loading model"}})
    server.script = [loading, loading, (200, answer())]
    assert ask(tmp_path, server.url).outcome is Outcome.SUCCESS and len(server.asked) == 3
    server.script = [loading]
    result = ask(tmp_path, server.url)
    assert result.outcome is Outcome.UNAVAILABLE and "Loading model" in result.detail and len(server.asked) == 3 + 6


def test_a_server_that_is_down_and_comes_back(server, tmp_path, monkeypatch):
    port, url = server.port, server.url
    server.close()
    assert ask(tmp_path, url).outcome is Outcome.UNAVAILABLE
    monkeypatch.setattr(http_adapter, "RETRY_WAITS", (0.5, 0.5, 0.5, 0.5, 0.5))
    back = []
    timer = threading.Timer(0.3, lambda: back.append(Server(port)))
    timer.start()
    try:
        assert ask(tmp_path, url).outcome is Outcome.SUCCESS
    finally:
        timer.join()
        back[0].close()


def test_the_systems_proxy_is_ignored(server, tmp_path, monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    assert ask(tmp_path, server.url).outcome is Outcome.SUCCESS


def test_a_second_ctrl_c_cuts_the_request(server, tmp_path):
    server.script = [lambda body: time.sleep(5) or (200, answer())]
    threading.Timer(0.5, http_adapter.cancel_all).start()
    start = time.monotonic()
    assert ask(tmp_path, server.url).detail == "cancelled" and time.monotonic() - start < 4


# ---- workers.json ----

@pytest.mark.parametrize("url", ["http://192.168.1.5:8080", "https://127.0.0.1:8080", "http://example.com",
                                 "http://127.0.0.1@example.com/", "http://127.0.0.1.example.com", "ftp://localhost", "x",
                                 "http://localhost:notaport"])
def test_only_this_machine(tmp_path, url):
    with pytest.raises(HistosError, match="on this machine"):
        load(tmp_path, local(url))


def test_defaults_and_what_does_not_belong(tmp_path):
    w = load(tmp_path, local("http://localhost:8080")).workers[0]
    assert (w.timeout_sec, w.max_concurrency, w.card_types) == (1800, 1, ("cod",))
    for wrong in ({"command": ["x"]}, {"max_concurrency": 2}):
        with pytest.raises(HistosError, match=next(iter(wrong))):
            load(tmp_path, local("http://localhost:8080", **wrong))


def test_card_types_decide_who_builds_and_who_reviews(tmp_path):
    cli = {"name": "claude", "type": "cli-headless", "command": ["x"], "models": ["Opus 5.5"], "max_concurrency": 1,
           "timeout_sec": 60, "token_source": {"kind": "claude-code"}}
    registry = load(tmp_path, local("http://localhost:1"), cli)
    both = {"local", "claude"}
    assert registry.for_card("Qwen Coder", None, both, card_id="cod-a").name == "local"
    assert registry.for_card("Qwen Coder", None, both, card_id="dec-a") is None
    assert registry.for_card("Qwen Coder", "local", both, card_id="dec-a") is None
    claude = registry.find("claude")
    assert [w.name for w in registry.reviewers_for(claude, "Opus 5.5", both, card_id="cod-a")] == ["local", "claude"]
    assert [w.name for w in registry.reviewers_for(claude, "Opus 5.5", both, card_id="dec-a")] == ["claude"]


# ---- a whole session ----

def session(monkeypatch, env, server, card_types, model="Qwen Coder"):  # noqa: F811
    """yolo --run with two local models: one builds and the other reviews."""
    vault, repo, _ = env
    entries = [local(server.url, card_types=card_types),
               {**local(server.url, card_types=card_types), "name": "critic", "models": ["Gemma"]}]
    workers.path().write_text(json.dumps({"version": 1, "workers": entries}), encoding="utf-8")
    cfg = vault / "histos.config.yaml"
    text = cfg.read_text(encoding="utf-8").replace("name: claude", "name: local").replace("name: gemini", "name: critic")
    cfg.write_text(text, encoding="utf-8")
    run(monkeypatch, vault, "add-card", "doc-d", "--title", "D")
    for card in ("cod-a", "cod-b", "dec-c", "doc-d"):
        path = vault / "content" / f"{card}.md"
        meta, body = frontmatter.read(path)
        meta["approved_model"] = model
        frontmatter.write(path, meta, body)
    monkeypatch.setattr(execution, "ADAPTERS", {})  # the real ones register themselves
    return run(monkeypatch, vault, "yolo", "start", "--run", "--repo", str(repo))


def builds_and_reviews(body):
    prompt = body["messages"][0]["content"]
    return 200, answer("## Output\nverdict: approve" if prompt.startswith("You are the reviewer") else PROPOSAL)


def test_a_session_with_local_models(env, server, monkeypatch, capsys):  # noqa: F811
    vault, repo, _ = env
    server.script = [builds_and_reviews]
    assert session(monkeypatch, env, server, ["cod", "doc"]) == 0
    state = colors(vault)
    assert [c for c, color in state.items() if color == canvas.APPROVED] == ["cod-a", "cod-b", "doc-d"]
    assert state["dec-c"] == canvas.BACKLOG  # a decision never reaches it
    assert not any("dec-c" in body["messages"][0]["content"].splitlines()[1] for _, body in server.asked)
    log = events.read(vault)
    assert next(e for e in log if e["event"] == "yolo_parked")["data"]["reason"] == "no_worker"
    finished = next(e for e in log if e["event"] == "worker_finished")["data"]
    assert finished["outcome"] == "success" and finished["tokens"] == {"input": 120, "output": 30}
    assert run(monkeypatch, vault, "validate") == 0


def test_a_server_down_stops_the_session_without_spending_attempts(env, server, monkeypatch, capsys):  # noqa: F811
    vault, _, _ = env
    server.script = [(503, b"")]
    assert session(monkeypatch, env, server, ["cod"]) == 0
    state = yolo.load(vault).state
    assert state["status"] == "stopped" and state["stop_reason"] == "worker_down"
    assert "yolo resume" in yolo_summary.reason_text(state)
    assert contract.attempts_used(events.read(vault), "cod-a") == 0
    server.script = [builds_and_reviews]
    assert run(monkeypatch, vault, "yolo", "resume") == 0
    assert colors(vault)["cod-a"] == colors(vault)["cod-b"] == canvas.APPROVED


def test_a_card_without_an_output_section_is_set_aside_after_three_attempts(env, server, monkeypatch):  # noqa: F811
    vault, _, _ = env
    server.script = [(200, answer("I did it!"))]
    assert session(monkeypatch, env, server, ["doc"]) == 0
    log = [e for e in events.read(vault) if e.get("card") == "doc-d"]
    assert sum(e["event"] == "output_rejected" for e in log) == 3
    assert any(e["event"] == "yolo_parked" and e["data"]["reason"] == "attempts" for e in log)
