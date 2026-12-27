"""Measurements: Histos runs them, never an agent (docs/usage.md, "Research").

An agent that repeats until a check passes is doing good engineering; one that repeats until a
result looks right is cheating. So an experiment is split in two. The *instrument*, a program that
answers `yes`, `no` or `inconclusive`, is built like any code, as many times as it takes, against
cases whose answer is known (`check`). The *measurement* applies it to the real case, once.

The human approves beforehand the command, the known cases, the real case and which cards each
answer opens; `digest` ties the four together, and the approval in the event log is what counts,
not the card's frontmatter. When its turn comes, Histos runs the known cases again and then the
real one, from committed code. Whatever answer comes out closes the card. No answer (a known case
that fails, a crash, a time-out, a run cut short) freezes it. Another run needs the human's
`reopen`, and what came out before stays written.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import branches, canvas, cli_adapter, events, frontmatter, gitops, lock, operations, oracle, private, yolo
from .errors import HistosError
from .fsutil import write_text_atomic
from .lock import locked

SPEC_KEY = "measure"                # approved by the human
PROPOSED_KEY = "measure_proposed"
WORKER = "histos:measure"
BY_HISTOS = "histos"                # approved_by of a measurement
CASE = "{case}"
DEFAULT_TIMEOUT_SEC = 3600
RUN_LOCK = "measure.lock"
OUTPUT_DIR = "measures"
_KEYS = {"question", "command", "known", "real", "timeout_sec"}
_OPEN = (canvas.BACKLOG, canvas.BLOCKED, canvas.FROZEN)


# --- the specification ---

def parse(text: str) -> dict:
    """The specification in `text` (YAML), or HistosError listing everything wrong with it."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise HistosError(f"the measurement can't be parsed as YAML: {e}") from None
    if not isinstance(raw, dict):
        raise HistosError("a measurement is a mapping with question, command, known and real")
    for k in raw.get("known") if isinstance(raw.get("known"), list) else []:
        if isinstance(k, dict) and isinstance(k.get("expect"), bool):  # YAML reads a bare yes as true
            k["expect"] = "yes" if k["expect"] else "no"
    errors = problems(raw)
    if errors:
        raise HistosError("the measurement is not valid:\n" + "\n".join(f"  - {e}" for e in errors))
    return {"question": raw["question"].strip(), "command": list(raw["command"]),
            "known": [{"case": k["case"], "expect": k["expect"]} for k in raw["known"]],
            "real": raw["real"], "timeout_sec": raw.get("timeout_sec", DEFAULT_TIMEOUT_SEC)}


def problems(raw: dict) -> list[str]:
    def text(value) -> bool:
        return isinstance(value, str) and bool(value.strip())

    found = [f"unknown key '{k}' (allowed: {', '.join(sorted(_KEYS))})" for k in raw if k not in _KEYS]
    if not text(raw.get("question")):
        found.append("'question' is required: what a yes and a no mean")
    command = raw.get("command")
    if not isinstance(command, list) or not command or not all(text(a) for a in command):
        found.append("'command' must be a list of texts, never a shell line")
    elif not any(CASE in a for a in command[1:]):
        found.append(f"'command' must say where the case goes, with {CASE}")
    if not text(raw.get("real")):
        found.append("'real' is required: the case to measure")
    known = raw.get("known")
    if not isinstance(known, list) or not all(isinstance(k, dict) and set(k) == {"case", "expect"} and text(k["case"])
                                              and k["expect"] in canvas.OUTCOMES for k in known):
        found.append(f"'known' must be a list of {{case, expect}}, with expect one of {', '.join(canvas.OUTCOMES)}")
    else:
        for needed in ("yes", "no"):
            if not any(k["expect"] == needed for k in known):
                found.append(f"'known' has no case that must answer {needed}: an instrument that can't say it measures nothing")
        names = [k["case"] for k in known]
        if len(set(names)) != len(names):
            found.append("'known' repeats a case")
        if raw.get("real") in names:
            found.append("the real case can't be one of the known ones")
    limit = raw.get("timeout_sec", DEFAULT_TIMEOUT_SEC)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        found.append("'timeout_sec' must be a whole number of seconds, 1 or more")
    return found


def digest(data: dict, card_id: str, spec: dict) -> str:
    """The specification and which cards each answer opens: what the human approved."""
    whole = {"spec": spec, "branches": branches.branches_of(data, card_id)}
    return hashlib.sha256(json.dumps(whole, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _meta(vault_root: Path, card: dict) -> dict:
    path = canvas.card_file_path(vault_root, card)
    return frontmatter.read(path)[0] if path.exists() else {}


def has_spec(meta: dict) -> bool:
    return SPEC_KEY in meta or PROPOSED_KEY in meta


def is_measure(vault_root: Path, card: dict) -> bool:
    return has_spec(_meta(vault_root, card))


def not_ready(vault_root: Path, data: dict, card: dict, log: list[dict] | None = None) -> str | None:
    """Why Histos can't take this measurement on its own, whatever the state of its card."""
    card_id, spec = card["id"], _meta(vault_root, card).get(SPEC_KEY)
    log = events.read(vault_root) if log is None else log
    mine = [e for e in log if e.get("card") == card_id]
    approved = [e for e in mine if e.get("event") == "measure_approved"]
    if not isinstance(spec, dict) or not approved:
        return f"you haven't approved its measurement: histos measure approve {card_id}"
    if (approved[-1].get("data") or {}).get("digest") != digest(data, card_id, spec):
        return f"its measurement or its branches changed after you approved it: histos measure approve {card_id}"
    for e in reversed(mine):
        if e.get("event") == "reopened":
            break
        if e.get("event") == "measure_started":
            return f"it was already measured once: histos reopen {card_id} --reason \"...\" allows another"
    return None


# --- proposing and approving it ---

def instrument_note(vault_root: Path, data: dict, card_id: str) -> str | None:
    """What whoever builds a card has to know if a measurement will use it: the known cases to
    pass, and not to look at the real one."""
    notes = []
    for card in canvas.cards(data):
        if card_id not in {e["fromNode"] for e in canvas.incoming_edges(data, card["id"])} \
                or private.is_private(vault_root, card["id"]):
            continue
        meta = _meta(vault_root, card)
        spec = meta.get(SPEC_KEY) or meta.get(PROPOSED_KEY)
        if not isinstance(spec, dict) or problems(spec):
            continue
        known = "\n".join(f"  - `{k['case']}` must answer {k['expect']}" for k in spec["known"])
        notes.append(f"- **{card['id']}**: {spec['question']}\n  Run in the repository: "
                     f"`{subprocess.list2cmdline(spec['command'])}`, with a case in place of {CASE}. Its last line of "
                     f"output is only yes, no or inconclusive, with exit code 0, and it leaves no files behind.\n{known}\n"
                     f"  Never run the real case, `{spec['real']}`: Histos does, once, and any answer is good.")
    return "Measurements that will use this card:\n\n" + "\n".join(notes) if notes else None


def _find(data: dict, card_id: str) -> dict:
    card = canvas.find_card(data, card_id)
    if card is None:
        raise HistosError(f"card '{card_id}' doesn't exist")
    return card


@locked("measure propose", actor="agent")
def propose(vault_root: Path, card_id: str, text: str) -> dict:
    spec = parse(text)
    data = operations._load_valid(vault_root)
    card = _find(data, card_id)
    if card["color"] not in _OPEN:
        raise HistosError(f"'{card_id}' is {operations.STATE_NAMES[card['color']]}: a measurement is proposed "
                          "before the card starts")
    path = canvas.card_file_path(vault_root, card)
    meta, body = frontmatter.read(path)
    meta[PROPOSED_KEY] = spec
    frontmatter.write(path, meta, body)
    events.emit("measure_proposed", card=card_id)
    return spec


def pending(vault_root: Path, card_id: str) -> tuple[dict, dict[str, list[str]], bool]:
    """(specification, branches, whether it's a new proposal) for the human to read."""
    data = operations._load_valid(vault_root)
    meta = _meta(vault_root, _find(data, card_id))
    spec = meta.get(PROPOSED_KEY) or meta.get(SPEC_KEY)
    if not isinstance(spec, dict):
        raise HistosError(f"'{card_id}' has no measurement: histos measure propose {card_id} --file <spec.yaml>")
    return spec, branches.branches_of(data, card_id), PROPOSED_KEY in meta


@locked("measure approve")
def approve(vault_root: Path, card_id: str, seen: str) -> None:
    """(Human) freezes the proposed measurement. `seen` is the digest of what was on screen."""
    data = operations._load_valid(vault_root)
    card = _find(data, card_id)
    if card["color"] not in _OPEN:
        raise HistosError(f"'{card_id}' is {operations.STATE_NAMES[card['color']]}: too late to approve its measurement")
    path = canvas.card_file_path(vault_root, card)
    meta, body = frontmatter.read(path)
    spec = meta.pop(PROPOSED_KEY, None) or meta.get(SPEC_KEY)
    if not isinstance(spec, dict) or problems(spec):
        raise HistosError(f"'{card_id}' has no valid measurement to approve")
    if digest(data, card_id, spec) != seen:
        raise HistosError("the measurement changed while you were reading it: look at it again")
    meta[SPEC_KEY] = spec
    frontmatter.write(path, meta, body)
    events.emit("measure_approved", card=card_id, digest=seen)


# --- running it ---

@dataclass
class CaseResult:
    case: str
    outcome: str | None    # None: it gave no answer
    seconds: float
    detail: str = ""
    output: str = ""


@dataclass
class Result:
    known: list[tuple[CaseResult, str]] = field(default_factory=list)  # with what was expected
    real: CaseResult | None = None
    problem: str = ""      # why there's no answer

    @property
    def outcome(self) -> str | None:
        return self.real.outcome if self.real and not self.problem else None


@dataclass
class Shot:
    vault_root: Path
    card_id: str
    spec: dict
    repo: Path
    commit: str
    number: int


def _run_case(spec: dict, case: str, repo: Path) -> CaseResult:
    start = time.monotonic()
    argv, problem = cli_adapter.resolve([a.replace(CASE, case) for a in spec["command"]])
    if problem:
        return CaseResult(case, None, 0.0, problem)
    try:
        code, out, err = cli_adapter.capture(argv, repo, oracle.environment(), b"", spec["timeout_sec"])
    except OSError as e:
        return CaseResult(case, None, 0.0, f"can't start {argv[0]}: {e}")
    seconds = round(time.monotonic() - start, 1)
    shown = out.decode("utf-8", errors="replace")
    everything = shown + ("\n--- stderr ---\n" + err.decode("utf-8", errors="replace") if err.strip() else "")
    if code is None:
        return CaseResult(case, None, seconds, f"still running after {spec['timeout_sec']} s", everything)
    if code != 0:
        return CaseResult(case, None, seconds, f"exit code {code}", everything)
    lines = [ln.strip().lower() for ln in shown.splitlines() if ln.strip()]
    if not lines or lines[-1] not in canvas.OUTCOMES:
        return CaseResult(case, None, seconds, f"its last line isn't {', '.join(canvas.OUTCOMES)}", everything)
    return CaseResult(case, lines[-1], seconds, "", everything)


def run_known(spec: dict, repo: Path) -> Result:
    result = Result()
    for k in spec["known"]:
        got = _run_case(spec, k["case"], repo)
        result.known.append((got, k["expect"]))
    wrong = [f"{got.case}: expected {expect}, got {got.outcome or got.detail}"
             for got, expect in result.known if got.outcome != expect]
    if wrong:
        result.problem = "the instrument failed its known cases (" + "; ".join(wrong) + ")"
    return result


def _changes(repo: Path, vault_root: Path) -> list[str]:
    """What isn't committed, apart from the board's own files if it's kept in the same repository."""
    own = [vault_root.resolve() / name for name in (canvas.CANVAS_FILENAME, "content", operations.PROPOSALS_DIR, events.LOG_DIR)]
    return [p for p in gitops.changed_paths(repo) if not any((repo / p).resolve().is_relative_to(o) for o in own)]


def execute(shot: Shot) -> Result:
    """The known cases and, only if they all come out as expected, the real one. It writes nothing
    in the vault, so it runs without its lock."""
    result = run_known(shot.spec, shot.repo)
    if result.problem:
        return result
    left = _changes(shot.repo, shot.vault_root)
    if left or gitops.head(shot.repo) != shot.commit:
        result.problem = "the known cases changed the repository" + (f": {', '.join(left[:5])}" if left else "")
        return result
    result.real = _run_case(shot.spec, shot.spec["real"], shot.repo)
    if result.real.outcome is None:
        result.problem = f"the real case gave no answer ({result.real.detail})"
    return result


def lock_path(vault_root: Path) -> Path:
    return vault_root / events.LOG_DIR / RUN_LOCK


def is_running(vault_root: Path) -> bool:
    return lock.is_held(lock_path(vault_root))


def only_one(vault_root: Path, card_id: str):
    """Held for the whole measurement: a card In progress with nobody holding this was cut short."""
    if is_running(vault_root):
        raise HistosError("another measurement is running in this vault")
    lock_path(vault_root).parent.mkdir(parents=True, exist_ok=True)
    return lock.file_lock(lock_path(vault_root), f"measure {card_id}")


def _attempts(log: list[dict], card_id: str) -> int:
    return sum(1 for e in log if e.get("card") == card_id and e.get("event") == "measure_started")


@locked("measure run", actor="agent")
def begin(vault_root: Path, card_id: str, repo: Path) -> Shot | None:
    """Everything that has to hold, and from here on the measurement is spent. None if a previous
    run was cut short: its answer may have been seen, so the card is frozen for the human."""
    data = operations._load_valid(vault_root)
    branches.recompute(vault_root, data)
    card = _find(data, card_id)
    meta, log = _meta(vault_root, card), events.read(vault_root)
    if not has_spec(meta):
        raise HistosError(f"'{card_id}' isn't a measurement")
    if card["color"] == canvas.IN_PROGRESS and meta.get(operations.WORKER_KEY) == WORKER:
        _close(vault_root, data, card, Result(problem="its run was cut short"), _attempts(log, card_id), None)
        return None
    if card["color"] != canvas.BACKLOG:
        raise HistosError(f"'{card_id}' is {operations.STATE_NAMES[card['color']]}: it can't be measured now")
    why = not_ready(vault_root, data, card, log)
    if why:
        raise HistosError(f"'{card_id}' can't be measured: {why}")
    session = yolo.active_session(vault_root)
    branch = session.state.get("branch") if session else None
    if not (repo / ".git").exists():
        raise HistosError(f"{repo} isn't the root of a git repository: a measurement needs committed code (--repo)")
    if branch and gitops.current_branch(repo) != branch:
        raise HistosError(f"{repo} is on '{gitops.current_branch(repo)}', not on the session's branch '{branch}'")
    dirty = _changes(repo, vault_root)
    if dirty:
        raise HistosError(f"{repo} has uncommitted changes ({', '.join(dirty[:5])}): a measurement needs committed code")
    shot = Shot(vault_root, card_id, meta[SPEC_KEY], repo, gitops.head(repo), _attempts(log, card_id) + 1)
    path = canvas.card_file_path(vault_root, card)
    _, body = frontmatter.read(path)
    frontmatter.write(path, {**meta, operations.ASSIGNED_KEY: None, operations.WORKER_KEY: WORKER}, body)
    card["color"] = canvas.IN_PROGRESS
    canvas.save(vault_root, data)
    events.emit("measure_started", card=card_id, attempt=shot.number, commit=shot.commit)
    return shot


@locked("measure finish", actor="agent")
def finish(vault_root: Path, shot: Shot, result: Result) -> None:
    data = operations._load_valid(vault_root)
    _close(vault_root, data, _find(data, shot.card_id), result, shot.number, shot.commit)


def _close(vault_root: Path, data: dict, card: dict, result: Result, number: int, commit: str | None) -> None:
    card_id = card["id"]
    kept = _keep_output(vault_root, card_id, number, result)
    path = canvas.card_file_path(vault_root, card)
    meta, body = frontmatter.read(path)
    body = f"{body.rstrip()}\n\n{_section(result, number, commit, kept)}\n"
    meta[frontmatter.CONTENT_HASH_KEY] = frontmatter.body_hash(body)
    meta.pop(operations.WORKER_KEY, None)
    if result.outcome:
        meta[branches.OUTCOME_KEY] = result.outcome
        meta[operations.APPROVED_BY_KEY] = BY_HISTOS
        meta["status_note"] = None
    else:
        meta["status_note"] = f"measurement {number}: {result.problem}"
    frontmatter.write(path, meta, body)
    card["color"] = canvas.APPROVED if result.outcome else canvas.FROZEN
    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)
    events.emit("measure_finished", card=card_id, attempt=number, outcome=result.outcome,
                **({"problem": result.problem} if result.problem else {}),
                known_passed=sum(got.outcome == expect for got, expect in result.known), known=len(result.known))


def _section(result: Result, number: int, commit: str | None, kept: str | None) -> str:
    lines = [f"## Measurement {number} ({operations._now().astimezone().date().isoformat()})", "",
             f"**Result:** {result.outcome or 'none: ' + result.problem}", ""]
    if commit:
        lines.append(f"- Commit: `{commit[:12]}`")
    lines += [f"- Known case `{got.case}`: expected {expect}, got {got.outcome or got.detail}"
              for got, expect in result.known]
    if result.real:
        lines.append(f"- Real case `{result.real.case}`: {result.real.outcome or result.real.detail} "
                     f"({result.real.seconds:g} s)")
    if kept:
        lines.append(f"- Full output: `{kept}`")
    return "\n".join(lines)


def _keep_output(vault_root: Path, card_id: str, number: int, result: Result) -> str | None:
    cases = [got for got, _ in result.known] + ([result.real] if result.real else [])
    if not cases:
        return None
    folder = vault_root / events.LOG_DIR / OUTPUT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{card_id}-{number}.txt"
    write_text_atomic(path, "\n".join(f"=== {c.case}: {c.outcome or c.detail} ({c.seconds:g} s)\n{c.output}" for c in cases))
    return path.relative_to(vault_root).as_posix()


def run(vault_root: Path, card_id: str, repo: Path) -> Result:
    """The whole measurement, in this process. One at a time in each vault."""
    with only_one(vault_root, card_id):
        shot = begin(vault_root, card_id, repo)
        if shot is None:
            return Result(problem="its run was cut short")
        result = execute(shot)
        finish(vault_root, shot, result)
        return result


def check(vault_root: Path, card_id: str, repo: Path) -> Result:
    """(Agent) the known cases alone, as many times as needed: this is how the instrument is built.
    The log keeps how many times."""
    spec, _, _ = pending(vault_root, card_id)
    errors = problems(spec)
    if errors:
        raise HistosError("; ".join(errors))
    result = run_known(spec, repo)
    with lock.vault_lock(vault_root, f"measure check {card_id}", actor="agent"):
        events.emit("measure_checked", card=card_id, passed=not result.problem,
                    known_passed=sum(got.outcome == expect for got, expect in result.known), known=len(result.known))
    return result
