"""execute_card: the only door between the yolo loop and any worker (cod-execute-card,
dec-yolo-workers section 2).

The loop calls execute_card and never a concrete adapter: adapters (the CLI one in 4.0, the HTTP
one in 4.1) plug in underneath through `adapters`, a dict type -> Adapter. Only a yolo session
started with --run uses it.

It never raises because of the worker: every failure of the worker -- a non-zero exit, a crash, a
timeout, an adapter that blew up, a worker that ran git -- comes back as a Run. It only raises
HistosError when the caller is wrong (an unknown role, a card that doesn't exist). It doesn't read
the output either: validating `## Output` is cod-output-contract's job.
"""
from __future__ import annotations

import enum
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Protocol

from . import canvas, events, gitops, lock
from .errors import HistosError
from .workers import Worker
from .yolo import ROLES


class Outcome(enum.Enum):
    SUCCESS = "success"   # the worker finished and returned output
    FAILED = "failed"     # it finished badly: non-zero exit, crash, touched git, no adapter
    UNAVAILABLE = "unavailable"  # its server is down or loading: nobody worked, no attempt spent
    TIMEOUT = "timeout"   # it ran past timeout_sec and was stopped


@dataclass(frozen=True)
class Run:
    outcome: Outcome
    output: str = ""
    seconds: float = 0.0
    detail: str = ""                            # why it failed, in one line
    stats: dict = field(default_factory=dict)   # what the adapter measured, e.g. tokens_per_sec


class Adapter(Protocol):
    def run(self, worker: Worker, prompt: str, cwd: Path) -> Run: ...


# Filled in by the adapters as they arrive (cli_adapter: "cli-headless", http_adapter: "openai-http").
ADAPTERS: dict[str, Adapter] = {}


def execute_card(vault_root: Path, card_id: str, role: str, worker: Worker, prompt: str, cwd: Path, *,
                 identity: str, adapters: Mapping[str, Adapter] | None = None,
                 snapshot: gitops.Snapshot | None = None, slot: str | None = None) -> Run:
    """Runs `prompt` on `worker` for one card and records it. `snapshot` (a builder's, from
    gitops.start_card) makes it check afterwards that the worker left git alone. `slot` is the
    queue's ("repo" or "free"), recorded as is."""
    if role not in ROLES:
        raise HistosError(f"unknown role '{role}' (expected one of {', '.join(ROLES)})")
    if canvas.find_card(canvas.load(vault_root), card_id) is None:
        raise HistosError(f"card '{card_id}' doesn't exist")

    where = {"worker": worker.name, "role": role, "identity": identity, "host": worker.host}
    if slot:
        where["slot"] = slot
    _record(vault_root, "worker_started", card_id, prompt=events.size_of(prompt), **where)

    start = time.monotonic()
    run = _run(adapters if adapters is not None else ADAPTERS, worker, prompt, cwd)
    if snapshot is not None and run.outcome is not Outcome.TIMEOUT:
        try:
            gitops.check_worker_untouched(cwd, snapshot)
        except gitops.WorkerTouchedGit as e:
            run = Run(Outcome.FAILED, run.output, run.seconds, f"touched git: {e}", run.stats)
        except HistosError as e:  # git itself failed: can't tell, so don't trust the run
            run = Run(Outcome.FAILED, run.output, run.seconds, f"can't check git: {e}", run.stats)
    seconds = run.seconds or round(time.monotonic() - start, 3)

    finished = dict(where, outcome=run.outcome.value, seconds=seconds, output=events.size_of(run.output))
    if run.detail:
        finished["detail"] = run.detail
    if "tokens_per_sec" in run.stats:
        finished["tokens_per_sec"] = run.stats["tokens_per_sec"]
    if "tokens" in run.stats:
        finished["tokens"] = run.stats["tokens"]
    _record(vault_root, "worker_finished", card_id, **finished)
    return Run(run.outcome, run.output, seconds, run.detail, run.stats)


def _run(adapters: Mapping[str, Adapter], worker: Worker, prompt: str, cwd: Path) -> Run:
    adapter = adapters.get(worker.type)
    if adapter is None:
        return Run(Outcome.FAILED, detail=f"no adapter for worker type '{worker.type}'")
    try:
        run = adapter.run(worker, prompt, cwd)
    except Exception as e:  # noqa: BLE001 -- the loop must never receive a worker's exception
        return Run(Outcome.FAILED, detail=f"adapter crashed: {type(e).__name__}: {e}")
    if not isinstance(run, Run):
        return Run(Outcome.FAILED, detail=f"adapter returned {type(run).__name__}, not a Run")
    return run


def _record(vault_root: Path, event: str, card_id: str, **data) -> None:
    # Briefly takes the vault lock just to write the event: never held while a worker runs.
    with lock.vault_lock(vault_root, f"yolo {event}", actor="agent"):
        events.emit(event, card=card_id, **data)
