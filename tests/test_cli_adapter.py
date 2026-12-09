"""The headless CLI adapter (cod-cli-adapter). The fake command is a Python script launched as
[sys.executable, script], so the same tests run on Windows and Linux."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import run

from histos import cli_adapter, execution
from histos.execution import Outcome
from histos.workers import Worker


def worker(*command, timeout=30):
    return Worker(name="cli", type="cli-headless", command=tuple(command), models=("M",), max_concurrency=1,
                  timeout_sec=timeout, host="local", token_source={"kind": "claude-code"})


def script(tmp_path, body, name="fake.py"):
    p = tmp_path / name
    p.write_text("import sys, os, time, subprocess\n" + body, encoding="utf-8")
    return str(p)


ECHO = ("data = sys.stdin.buffer.read().decode('utf-8')\n"
        "sys.stdout.buffer.write(('got:' + data + '|' + os.environ.get('HISTOS_YOLO', '') + '|' + "
        "'|'.join(sys.argv[1:])).encode('utf-8'))\n")


def go(w, tmp_path, prompt="hola"):
    return cli_adapter.CliAdapter().run(w, prompt, tmp_path)


def test_the_prompt_goes_in_through_stdin_in_utf8(tmp_path):
    r = go(worker(sys.executable, script(tmp_path, ECHO)), tmp_path, "contexto con acentos: áéñ €")
    assert r.outcome is Outcome.SUCCESS
    assert r.output.startswith("got:contexto con acentos: áéñ €|1|")  # and HISTOS_YOLO=1


def test_a_non_zero_exit_is_failed_with_the_last_stderr_line(tmp_path):
    body = "sys.stderr.write('warming up\\nreal problem here\\n')\nsys.exit(3)\n"
    r = go(worker(sys.executable, script(tmp_path, body)), tmp_path)
    assert r.outcome is Outcome.FAILED and r.detail == "exit code 3: real problem here"


def test_a_slow_worker_times_out_quickly(tmp_path):
    started = time.monotonic()
    r = go(worker(sys.executable, script(tmp_path, "print('partial', flush=True)\ntime.sleep(60)\n"), timeout=1),
           tmp_path)
    assert r.outcome is Outcome.TIMEOUT and "ran past 1 s" in r.detail
    assert time.monotonic() - started < 15


def test_a_timeout_kills_the_children_too(tmp_path):
    marker = tmp_path / "child-still-alive"
    child = f"import time, pathlib; time.sleep(3); pathlib.Path({str(marker)!r}).write_text('x')"
    body = f"subprocess.Popen([sys.executable, '-c', {child!r}])\ntime.sleep(60)\n"
    r = go(worker(sys.executable, script(tmp_path, body), timeout=1), tmp_path)
    assert r.outcome is Outcome.TIMEOUT
    time.sleep(4)
    assert not marker.exists()


def test_a_missing_executable_fails_without_raising(tmp_path):
    r = go(worker("definitely-not-a-histos-worker-xyz"), tmp_path)
    assert r.outcome is Outcome.FAILED and "executable not found" in r.detail


def test_never_through_a_shell(tmp_path, monkeypatch):
    seen = {}
    real = subprocess.Popen

    def spy(argv, **kwargs):
        seen["argv"], seen["shell"] = argv, kwargs.get("shell")
        return real(argv, **kwargs)

    monkeypatch.setattr(cli_adapter, "POPEN", spy)
    r = go(worker(sys.executable, script(tmp_path, ECHO), "; echo HACK", "$(whoami)"), tmp_path)
    assert seen["shell"] is False and isinstance(seen["argv"], list)
    assert r.output.endswith("|; echo HACK|$(whoami)")  # arrived as plain text, nothing ran


@pytest.mark.skipif(os.name != "nt", reason=".cmd shims only exist on Windows")
def test_a_cmd_shim_refuses_cmd_metacharacters(tmp_path):
    shim = tmp_path / "gemini.cmd"
    shim.write_text("@echo off\r\necho hi\r\n", encoding="utf-8")
    r = go(worker(str(shim), "a&b"), tmp_path)
    assert r.outcome is Outcome.FAILED and "cmd.exe" in r.detail
    assert go(worker(str(shim), "--yolo"), tmp_path).outcome is Outcome.SUCCESS


def test_huge_output_is_cut_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_adapter, "MAX_OUTPUT_BYTES", 1000)
    r = go(worker(sys.executable, script(tmp_path, "sys.stdout.write('x' * 5000)\n")), tmp_path)
    assert r.outcome is Outcome.SUCCESS and len(r.output) == 1000 and "output cut" in r.detail


def test_execute_card_uses_it_once_registered(initialized_vault, monkeypatch, tmp_path):
    run(monkeypatch, initialized_vault, "add-card", "cod-a", "--title", "A")
    adapters = {}
    cli_adapter.register(adapters)
    r = execution.execute_card(initialized_vault, "cod-a", "builder", worker(sys.executable, script(tmp_path, ECHO)),
                               "ctx", tmp_path, identity="cli:build:1", adapters=adapters)
    assert r.outcome is Outcome.SUCCESS and r.output.startswith("got:ctx")
    assert "cli-headless" not in execution.ADAPTERS  # registering into a given dict leaves the global alone
