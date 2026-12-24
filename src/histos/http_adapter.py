"""The HTTP adapter (cod-http-adapter): a model served on this machine by llama-server or anything
else that speaks OpenAI's `/v1/chat/completions`.

One request per run, with no tools and no streaming: the model answers in text. It only ever talks
to 127.0.0.1. It uses http.client, which follows no redirect and reads no proxy setting: either one
could send the code somewhere else.

A server that is down, loading its model or busy (503) isn't the card's fault: after RETRY_WAITS
the run comes back as UNAVAILABLE, which spends no attempt, and the runner stops the session.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import threading
import time
from pathlib import Path

from . import execution
from .execution import Outcome, Run
from .workers import HTTP, Worker, local_port_and_path

TYPE = HTTP
TEMPERATURE = 0.2
MAX_ANSWER_BYTES = 4 * 1024 * 1024
DETAIL_CHARS = 300
RETRY_WAITS = (5, 15, 30, 60, 120)  # seconds; tests shorten them

_LIVE: set = set()  # sockets waiting for an answer, so a second Ctrl+C can cut them
_LIVE_LOCK = threading.Lock()
_CANCELLED = threading.Event()


class _Unavailable(Exception):
    pass


class _Refused(Exception):
    """The server answered, but not with something usable: the attempt is spent."""


class HttpAdapter:
    def run(self, worker: Worker, prompt: str, cwd: Path) -> Run:
        start = time.monotonic()
        body = json.dumps({"model": worker.model_id or worker.models[0], "stream": False, "temperature": TEMPERATURE,
                           "messages": [{"role": "user", "content": prompt}]}).encode("utf-8")
        reason = ""
        for pause in (0, *RETRY_WAITS):
            if _CANCELLED.wait(pause):
                return Run(Outcome.FAILED, "", _since(start), "cancelled")
            asked = time.monotonic()
            try:
                answer = _post(worker, body, asked + worker.timeout_sec)
                text, stats = _read(answer, time.monotonic() - asked)
                return Run(Outcome.SUCCESS, text, _since(asked), "", stats)
            except _Unavailable as e:
                reason = str(e)
            except _Refused as e:
                return Run(Outcome.FAILED, "", _since(asked), str(e)[:DETAIL_CHARS])
            except TimeoutError:
                return Run(Outcome.TIMEOUT, "", _since(asked), f"no answer in {worker.timeout_sec} s; connection closed")
        return Run(Outcome.UNAVAILABLE, "", _since(start), f"{worker.url}: {reason}"[:DETAIL_CHARS])


def _since(start: float) -> float:
    return round(time.monotonic() - start, 3)


def _post(worker: Worker, body: bytes, deadline: float) -> dict:
    port, base = local_port_and_path(worker.url)
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=max(0.001, deadline - time.monotonic()))
    sock = None
    try:
        try:
            connection.connect()
            sock = connection.sock  # http.client lets go of it when the server closes, and it's needed until the end
            with _LIVE_LOCK:
                _LIVE.add(sock)
            connection.request("POST", f"{base}/v1/chat/completions", body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            raw = _read_body(sock, response, deadline)
        except TimeoutError:
            raise
        except (OSError, http.client.HTTPException) as e:
            if _CANCELLED.is_set():
                raise _Refused("cancelled") from None
            raise _Unavailable(f"{type(e).__name__}: {e}") from None
    finally:
        with _LIVE_LOCK:
            _LIVE.discard(sock)
        connection.close()
    if response.status == 503:
        raise _Unavailable(f"HTTP 503{_message(raw)}")
    if response.status != 200:
        raise _Refused(f"HTTP {response.status}{_message(raw)}")
    try:
        answer = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise _Refused("the answer isn't valid JSON") from None
    if not isinstance(answer, dict):
        raise _Refused("the answer doesn't have the expected shape")
    return answer


def _read_body(sock, response, deadline: float) -> bytes:
    """The whole body, within the deadline however slowly it arrives."""
    parts, size = [], 0
    while not response.isclosed():  # it closes itself, and the socket, at the end of the body
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        sock.settimeout(left)
        part = response.read1(65536)
        if not part:
            break
        parts.append(part)
        size += len(part)
        if size > MAX_ANSWER_BYTES:
            raise _Refused(f"the answer is over {MAX_ANSWER_BYTES // 1024 // 1024} MB")
    if response.length:  # Content-Length promised more
        raise http.client.IncompleteRead(b"", response.length)
    return b"".join(parts)


def _message(raw: bytes) -> str:
    """What the server says went wrong, if it says so in the usual shape."""
    try:
        message = json.loads(raw.decode("utf-8"))["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return ""
    return f": {message}" if isinstance(message, str) else ""


def _read(answer: dict, seconds: float) -> tuple[str, dict]:
    try:
        choice = answer["choices"][0]
        text = choice["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise _Refused("the answer doesn't have the expected shape") from None
    if choice.get("finish_reason") == "length":
        raise _Refused("the answer was cut off: it reached the model's length limit")
    if not isinstance(text, str):
        raise _Refused("the answer has no text")
    usage = answer.get("usage") if isinstance(answer.get("usage"), dict) else {}
    timings = answer.get("timings") if isinstance(answer.get("timings"), dict) else {}  # llama-server's own
    stats: dict = {}
    tokens = {name: usage[key] for name, key in (("input", "prompt_tokens"), ("output", "completion_tokens"))
              if _is_count(usage.get(key))}
    if tokens:
        stats["tokens"] = tokens
    speed = timings.get("predicted_per_second")
    if not isinstance(speed, (int, float)) and tokens.get("output") and seconds > 0:
        speed = tokens["output"] / seconds
    if isinstance(speed, (int, float)) and not isinstance(speed, bool):
        stats["tokens_per_sec"] = round(speed, 2)
    return text, stats


def _is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def cancel_all() -> int:
    """Cuts every request still waiting. Returns how many. The server may go on computing: a
    session started right after can find it busy, and waits for it."""
    _CANCELLED.set()
    with _LIVE_LOCK:
        live = list(_LIVE)
    for sock in live:
        try:
            sock.shutdown(socket.SHUT_RDWR)
            if os.name == "nt":  # there, a thread waiting to read only wakes up when the socket closes
                socket.close(sock.detach())
        except OSError:
            pass
    return len(live)


def register(adapters: dict | None = None) -> None:
    _CANCELLED.clear()
    (adapters if adapters is not None else execution.ADAPTERS)[TYPE] = HttpAdapter()
