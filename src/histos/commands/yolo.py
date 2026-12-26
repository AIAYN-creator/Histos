"""`histos yolo ...`: start, stop, status, next, park, resume (and review, in review.py).

start and resume are the human's and need an interactive terminal where the vault's name is
typed: an agent session runs commands without a TTY, so it can't start yolo by accident (a
barrier, not an OS guarantee -- see docs/trust-model.md). stop needs no TTY: stopping must
always be easy.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .. import canvas, config, events, frontmatter, gitops, human_only, lock, mirror, notify, operations, oracle, pauses, replan, vault_sync, workers
from .. import yolo, yolo_budget, yolo_edits, yolo_next, yolo_ops, yolo_schedule, yolo_summary, yolo_time
from ..errors import HistosError
from ..hostqueue import REPO_TYPES
from ._shared import _vault_root, typed_confirmation

TIERS = ("fast", "exec", "reasoning")


def _confirm(vault_root: Path) -> bool:
    return typed_confirmation("the vault's name", vault_root.name, "yolo start/resume", "nothing started")


CONFIRM = _confirm  # tests swap it


def _models(pairs: list[str]) -> dict[str, str]:
    models = {}
    for pair in pairs or []:
        tier, sep, model = pair.partition("=")
        if not sep or tier.strip() not in TIERS or not model.strip():
            raise HistosError(f"--model takes TIER=MODEL with TIER one of {', '.join(TIERS)} (got '{pair}')")
        models[tier.strip()] = model.strip()
    return models


def _budget(args, existing: dict | None = None) -> dict:
    budget = dict(existing or {})
    if args.budget_tokens is not None:
        budget["tokens"] = args.budget_tokens
    if args.budget_usd is not None:
        budget["usd"] = args.budget_usd
    if getattr(args, "reserve_pct", None) is not None:
        budget["reserve_pct"] = args.reserve_pct
    return budget


def _allowed_workers(vault_root: Path) -> list[workers.Worker]:
    registry = workers.load()
    if registry is None:
        raise HistosError(f"--run needs workers: write {workers.path()} (see docs/canvas-schema.md)")
    cfg = config.load(vault_root)
    allowed = {e.name for e in cfg.executors.allowed} if cfg and cfg.executors.enabled else set()
    usable = [w for w in registry.workers if w.name in allowed]
    if not usable:
        raise HistosError("--run: no worker in workers.json is allowed in this vault (executors.allowed)")
    return usable


def _announce_oracle(settings: dict | None) -> None:
    """The only command that comes from the vault: the human sees it before typing its name."""
    if (settings or {}).get("command"):
        print(f"this session will run, from {config.CONFIG_FILENAME}: {subprocess.list2cmdline(settings['command'])}")


def _announce_until(until: str | None) -> None:
    """Before confirming: the full date, and what the limit is not."""
    if until:
        at = yolo_time.show(events.parse_ts(until))
        print(f"time limit: no new cards after {at}; cards under way may run longer")


def _check_reviewer_model(vault_root: Path, model: str) -> None:
    """With --run: someone must be able to review with it, or no card would ever be reviewed."""
    cfg = config.load(vault_root)
    if not workers.serving(_allowed_workers(vault_root), model, cfg.model_aliases if cfg else {}):
        raise HistosError(f"--reviewer-model: no allowed worker can be asked for '{model}' -- it must serve it, "
                          "and either use {model} in its command or declare a single model")


def _recover_edits(vault_root: Path) -> None:
    if lock.is_held(vault_root / yolo_edits.RUN_LOCK):
        raise HistosError("another terminal is running this yolo session")
    with lock.vault_lock(vault_root, "yolo recover", actor="human"):
        for line in yolo_edits.recover(vault_root):
            print(line)


def _oracle(vault_root: Path, args) -> dict | None:
    """The session keeps its own copy: changing the config halfway has no effect on it."""
    cfg = config.load(vault_root)
    if args.run and not (cfg and cfg.oracle and cfg.oracle.writable):
        for w in _allowed_workers(vault_root):
            if w.type == workers.HTTP and any(w.takes(f"{prefix}-x") for prefix in REPO_TYPES):
                raise HistosError(f"--run: '{w.name}' has no tools and changes files through Histos, which needs to know "
                                  "which ones: add oracle.writable to histos.config.yaml, like [\"src/**\"]")
    return asdict(cfg.oracle) if cfg and cfg.oracle else None


def _check_oracle(repo: Path, branch: str, settings: dict, came_from: str) -> None:
    """It has to pass before anyone changes anything: otherwise every card would fail."""
    print(f"checking that '{' '.join(settings['command'])}' passes on '{branch}'...", flush=True)
    result = oracle.run(settings["command"], settings["timeout_sec"], repo)
    left = gitops.changed_paths(repo)
    if result.passed and not left:
        return
    if left:
        raise HistosError(f"the oracle leaves files that git doesn't ignore: {', '.join(left[:5])} -- "
                          f"add them to .gitignore (you're now on '{branch}')")
    if came_from != "HEAD":
        gitops.switch_back(repo, came_from)
    raise HistosError(f"yolo not started: before any change, {result.explain()}")


def _prepare(vault_root: Path, args, begins: datetime, *, scheduled: bool = False) -> dict:
    """Every check of a start, and what it needs. A scheduled one runs it twice: when the human
    confirms and when the time comes."""
    existing = yolo.load(vault_root)
    if existing is not None:
        raise HistosError(f"a yolo session already exists ({existing.status}) -- 'histos yolo resume', "
                          "or 'histos yolo stop --finish' to close it")
    if not scheduled and pauses.current() is not None:  # scheduled: you're away, that's the point
        raise HistosError("a review pause is on -- end it before starting yolo")
    if args.run and args.allow_replan is not None:
        raise HistosError("--allow-replan is for sessions without --run: Histos's own workers can't change the board")
    changes = replan.allowance(args.allow_replan)
    if args.branch in gitops.PROTECTED:
        raise HistosError(f"'{args.branch}' can't be the yolo branch")
    repo = Path(args.repo).resolve()
    until = yolo_time.parse(args.until, begins, "--until").isoformat() if args.until else None
    models = _models(args.model)
    budget = _budget(args)
    if args.run:
        usable = _allowed_workers(vault_root)
        if any(w.metered for w in usable) and not (budget.get("tokens") or budget.get("usd")):
            raise HistosError("--run with measured workers needs --budget-tokens or --budget-usd")
        if args.reviewer_model:
            _check_reviewer_model(vault_root, args.reviewer_model)
        roles = {"orchestrator": ["histos"], "builder": [], "reviewer": []}
        _check_sync(vault_root)
    else:
        if not (args.builder and args.reviewer and args.orchestrator):
            raise HistosError("without --run, declare --orchestrator, --builder and --reviewer")
        if not (budget.get("tokens") or budget.get("usd")):
            raise HistosError("yolo needs --budget-tokens or --budget-usd: without it nothing stops the loop")
        if not yolo_budget.sources_for(vault_root, config.load(vault_root)):
            raise HistosError("no token source to measure the budget with (no_token_source)")
        roles = {"orchestrator": args.orchestrator, "builder": args.builder, "reviewer": args.reviewer}
    oracle = _oracle(vault_root, args)
    _recover_edits(vault_root)
    gitops.assert_clean(repo)
    base = gitops.head(repo)
    return {"repo": repo, "base": base, "models": models, "budget": budget, "roles": roles, "until": until,
            "oracle": oracle, "replan": changes}


def _open(vault_root: Path, args, plan: dict, humans: tuple[str, ...], record: dict | None = None) -> dict:
    """Creates the branch and the session. `record`: the schedule it comes from, if any."""
    state = {
        "version": yolo.FORMAT_VERSION, "session_id": yolo.new_session_id(), "status": yolo.STATUS_RUNNING,
        "stop_reason": None, "started_at": yolo.now(), "started_by": "human", "resumed_at": [],
        "repo": str(plan["repo"]), "branch": args.branch, "base_commit": plan["base"], "run": bool(args.run),
        "roles": plan["roles"], "models": plan["models"], "budget": plan["budget"], "cards": {}, "parked": [],
        "repo_card": None, "push_pending": False,
        human_only.KEY: list(dict.fromkeys([*humans, *human_only.patterns(vault_root)])),
    }
    fixed = {k: v for k, v in (("reviewer_model", args.reviewer_model), ("until", plan["until"])) if v}
    if plan["oracle"]:
        state["oracle"] = plan["oracle"]
    if plan["replan"]:
        state[replan.KEY] = plan["replan"]
        fixed["allow_replan"] = plan["replan"]["max"]
    state.update({k: v for k, v in fixed.items() if k != "allow_replan"})
    came_from = gitops.current_branch(plan["repo"])
    gitops.ensure_session_branch(plan["repo"], args.branch, plan["base"])
    if args.run and (plan["oracle"] or {}).get("command"):
        _check_oracle(plan["repo"], args.branch, plan["oracle"], came_from)
    with lock.vault_lock(vault_root, "yolo start", actor="human"):
        if record is not None and not yolo_schedule.still_on(vault_root, record):
            raise yolo_schedule.Cancelled("the scheduled start was cancelled")
        yolo.save(vault_root, state)
        events.emit("yolo_started", session=state["session_id"], branch=args.branch, run=bool(args.run),
                    budget=plan["budget"], models=plan["models"], **fixed)
    return state


def _go(vault_root: Path, args, state: dict) -> int:
    print(f"yolo session {state['session_id']} started on branch '{args.branch}'"
          + (" -- Histos runs it (--run)" if args.run else " -- your agent walks it with 'histos yolo next --as <id>'"))
    if args.run:
        from .. import yolo_run
        return yolo_run.run(vault_root)
    return 0


def _start_later(vault_root: Path, args, at: datetime, confirmed: dict | None) -> int:
    """Waits in this terminal and then does a normal start, from the HEAD of that moment."""
    humans = human_only.patterns(vault_root)  # as confirmed: loosening them meanwhile has no effect
    with yolo_schedule.awake():
        try:
            with yolo_schedule.held(vault_root, at, args.branch) as record:
                print(f"waiting until {yolo_time.show(at)} -- Ctrl+C or 'histos yolo stop' cancels it", flush=True)
                try:
                    yolo_schedule.wait(vault_root, record)
                    plan = _prepare(vault_root, args, at, scheduled=True)
                    if plan["oracle"] != confirmed:
                        raise HistosError(f"oracle in {config.CONFIG_FILENAME} changed since you confirmed this start")
                    state = _open(vault_root, args, plan, humans, record)
                except yolo_schedule.Cancelled:
                    raise
                except (HistosError, OSError) as e:
                    yolo_schedule.failed(vault_root, record, str(e))
                    notify.notify(f"Histos yolo: {vault_root.resolve().name}",
                                  f"The scheduled start didn't happen: {e}", vault_root=vault_root)
                    raise
                yolo_schedule.clear(vault_root)
        except KeyboardInterrupt:
            print("cancelled: nothing started")
            return 1
        except (HistosError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        return _go(vault_root, args, state)


def _check_sync(vault_root: Path) -> None:
    problem = vault_sync.problem(vault_root) if vault_sync.enabled(vault_root) else None
    if problem:
        raise HistosError(problem)


def _announce_sync(vault_root: Path) -> list[str]:
    """Said before the human types the vault's name: that confirms these lines too."""
    if not vault_sync.enabled(vault_root):
        return []
    print("sync: after each step, the vault is committed and pushed to its own repository's 'main'")
    missing = vault_sync.missing_ignores(vault_root)
    if missing:
        print("sync: these lines will be added to the vault's .gitignore: " + ", ".join(missing))
    return missing


def cmd_yolo_start(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        mirror.refuse_if_mirror(vault_root)
        now = yolo_time.now()
        at = yolo_time.parse(args.at, now, "--at") if args.at else None
        if yolo_schedule.waiting(vault_root):
            raise HistosError(f"yolo is already {yolo_schedule.describe(vault_root)}")
        plan = _prepare(vault_root, args, at or now, scheduled=at is not None)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if at is not None:
        print(f"scheduled start: {yolo_time.show(at)}. This terminal waits for it: closing it cancels the start")
        if not args.run:
            print("without --run, this command ends when the session starts and no longer keeps the computer awake")
    if args.run:
        _announce_oracle(plan["oracle"])
    _announce_until(plan["until"])
    ignores = _announce_sync(vault_root) if args.run else []
    if not CONFIRM(vault_root):
        return 1
    if ignores:
        vault_sync.add_ignores(vault_root, ignores)
    if at is not None:
        return _start_later(vault_root, args, at, plan["oracle"])
    try:
        state = _open(vault_root, args, plan, ())
        yolo_schedule.clear(vault_root)  # one that failed, or whose terminal was closed
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return _go(vault_root, args, state)


def cmd_yolo_wait_start(args: argparse.Namespace) -> int:
    """Read only: an orchestrator without --run leaves it in the background until its session begins."""
    try:
        session_id = yolo_schedule.wait_for_session(_vault_root())
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"yolo session {session_id} started")
    return 0


def cmd_yolo_stop(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    target = None
    try:
        with lock.vault_lock(vault_root, "yolo stop", actor="human"):
            if yolo.load(vault_root) is None and yolo_schedule.clear(vault_root):
                print("scheduled start cancelled: nothing will start")
                return 0
            state = yolo_ops.read_state(vault_root)
            was_running = state["status"] == yolo.STATUS_RUNNING
            if was_running or args.finish:
                target = yolo_ops.end(vault_root, state, "human", finish=args.finish)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if was_running:
        yolo_ops.notify_stopped(vault_root, state)
    if target is not None:
        print(f"yolo session closed and kept in {target.name}")
        return 0
    print("yolo session stopped -- 'histos yolo resume' picks it up again")
    return 0


def _running_workers(vault_root: Path, since: str) -> list[str]:
    open_runs: dict[tuple, dict] = {}
    for e in events.read(vault_root):
        if not events.at_or_after(e.get("ts"), since) or e.get("event") not in ("worker_started", "worker_finished"):
            continue
        d = e.get("data") or {}
        key = (e.get("card"), d.get("identity"))
        if e["event"] == "worker_started":
            open_runs[key] = d
        else:
            open_runs.pop(key, None)
    return [f"{card} <- {d.get('identity')} on {d.get('host')}" for (card, _), d in open_runs.items()]


def _same_model_reviews(vault_root: Path, state: dict) -> list[str]:
    registry = workers.load() if state.get("run") else None
    if registry is None:
        return []
    known = state.get("identity_models") or {}  # 4.0.2 didn't record it: then, by worker

    def models(identities):
        return {(known.get(i) or {}).get("model") or i.split(":")[0] for i in identities or []}
    out = []
    for card_id, entry in (state.get("cards") or {}).items():
        built, reviewed = models(entry.get("builders")), models(entry.get("reviewers"))
        if built & reviewed:
            out.append(card_id)
    return out


def _print_summary(vault_root: Path, state: dict) -> None:
    summary = yolo_summary.build(vault_root, {**state, "usage": yolo_ops.spent(vault_root, state)})
    for line in yolo_summary.lines(summary):
        print(f"  {line}")
    decisions = {cid for cid in summary.approved if cid.startswith("dec-")}
    if decisions and state.get("status") == yolo.STATUS_FINISHED:
        print(f"  decisions approved by agents -- read them before merging: {', '.join(sorted(decisions))}")


def cmd_yolo_status(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        session = yolo.load(vault_root)
        scheduled = yolo_schedule.describe(vault_root) if session is None else None
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if scheduled:
        print(f"yolo: {scheduled}")
    if session is None:
        last = yolo_summary.last_finished(vault_root)
        if last is None:
            print("no yolo session")
            return 0
        print(f"no yolo session running -- the last one, {last.get('session_id')} on branch '{last.get('branch')}':")
        _print_summary(vault_root, last)
        return 0
    s = session.state
    data = canvas.load(vault_root)
    color = {c["id"]: c["color"] for c in canvas.cards(data)}
    print(f"yolo {s['session_id']}: {s['status']}" + (f" ({s.get('stop_reason')})" if s.get("stop_reason") else ""))
    print(f"  branch: {s.get('branch')} in {s.get('repo')}" + ("  [push pending]" if s.get("push_pending") else ""))
    print(f"  mode: {'--run (Histos runs the workers)' if s.get('run') else 'agent walks it with yolo next'}")
    if s["status"] != yolo.STATUS_RUNNING:
        _print_summary(vault_root, s)
    elif s.get("budget"):
        try:
            sources = yolo_ops.budget_sources(vault_root, s)
            u = yolo_budget.measure(vault_root, s["started_at"], sources)
            parts = []
            if s["budget"].get("tokens"):
                parts.append(f"{u.tokens:,} of {s['budget']['tokens']:,} tokens")
            if s["budget"].get("usd"):
                parts.append(f"${u.usd:.2f} of ${s['budget']['usd']:.2f}" + (" (some usage unpriced)" if u.unpriced else ""))
            print(f"  budget: {'; '.join(parts)} -- {yolo_budget.check(s['budget'], u)}")
        except HistosError as e:
            print(f"  budget: can't measure ({e})")
    for role in yolo.ROLES:
        if s["roles"].get(role):
            print(f"  {role}: {', '.join(s['roles'][role])}")
    if s.get("until") and s["status"] == yolo.STATUS_RUNNING:
        at = yolo_time.show(events.parse_ts(s["until"]))
        print(f"  time limit reached ({at}): finishing what's under way" if yolo_time.passed(s)
              else f"  time limit: no new cards after {at}")
    if s.get("reviewer_model"):
        print(f"  reviewer model: {s['reviewer_model']}")
    if s.get(replan.KEY) and s["status"] == yolo.STATUS_RUNNING:
        made = replan.changes(s)
        print(f"  board changes: {len(made)} of {s[replan.KEY]['max']}")
        for change in made:
            print(f"    - {replan.describe(change)}")
    if s.get("repo_card"):
        print(f"  working tree owned by: {s['repo_card']}")
    for card_id, entry in (s.get("cards") or {}).items():
        state_name = operations.STATE_NAMES.get(color.get(card_id), "?")
        print(f"  - {card_id}: {state_name}" + (f", commit {entry['commit'][:8]}" if entry.get("commit") else ""))
    for p in (s.get("parked") or []) if s["status"] == yolo.STATUS_RUNNING else []:
        print(f"  parked: {p['card']} ({p['reason']})")
    if s["status"] == yolo.STATUS_RUNNING:
        try:
            for card_id, branch in yolo_next.waiting_merge(data, s).items():
                print(f"  held: {card_id} waits for you to merge {branch} into {s['branch']}")
        except (HistosError, OSError) as e:
            print(f"  can't check the card branches ({e})")
    running = _running_workers(vault_root, s["started_at"])
    if running:
        print("  running now: " + "; ".join(running))
    decisions = [cid for cid in (s.get("cards") or {}) if cid.startswith("dec-") and color.get(cid) == canvas.APPROVED]
    if decisions:
        print(f"  decisions approved by agents -- read them before merging: {', '.join(decisions)}")
    same = _same_model_reviews(vault_root, s)
    if same:
        print(f"  warning: reviewed with the same model that built them: {', '.join(same)}")
    return 0


def cmd_yolo_next(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        state = yolo_ops.read_state(vault_root)
        if state.get("run"):
            raise HistosError("this session is run by Histos (--run): there's no 'next' to ask for")
        action = yolo_ops.step(vault_root, as_identity=args.as_identity)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(action)
    if action.kind == yolo_next.REVIEW and state.get("reviewer_model"):  # on stderr, like the list below
        print(f"reviewer model: {state['reviewer_model']}", file=sys.stderr)
    if action.reason == yolo.WAITING_FOR_HUMAN:  # on stderr: stdout is the one action, for whoever parses it
        print("left for the human: " + "; ".join(f"{x['card']} ({x['why']})" for x in action.left), file=sys.stderr)
    return 0


def cmd_yolo_park(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        with lock.vault_lock(vault_root, f"yolo park {args.id}", actor="agent"):
            state = yolo_ops.read_state(vault_root)
            if state["status"] != yolo.STATUS_RUNNING:
                raise HistosError("the yolo session isn't running")
            data = canvas.load(vault_root)
            card = canvas.find_card(data, args.id)
            if card is None:
                raise HistosError(f"card '{args.id}' doesn't exist")
            holder = frontmatter.read(canvas.card_file_path(vault_root, card))[0].get(operations.WORKER_KEY)
            if holder != args.as_identity:
                raise HistosError(f"only the builder working on '{args.id}' parks it (worker: {holder})")
            yolo_ops.park(vault_root, state, args.id, args.reason.strip(), data)
            yolo.save(vault_root, state)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"'{args.id}' parked for the human: {args.reason.strip()}")
    return 0


def cmd_yolo_replan(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    card_id, who, why = args.id, args.as_identity, args.reason.strip()
    try:
        if not args.new and (args.title or args.done_when or args.description):
            raise HistosError("--title, --done-when and --description are for a --new card")
        if args.depends_on and (args.retire or args.remove):
            raise HistosError("--depends-on doesn't go with --retire or --remove: one change at a time")
        if not (args.new or args.retire or args.remove or args.depends_on):
            raise HistosError("say what changes: --new, --depends-on, --remove or --retire")
        with lock.vault_lock(vault_root, f"yolo replan {card_id}", actor="agent"):
            state = yolo_ops.read_state(vault_root)
            if args.new:
                change = replan.add(vault_root, state, card_id, who, why, title=args.title, done_when=args.done_when,
                                    description=args.description, depends_on=args.depends_on)
            elif args.retire:
                change = replan.retire(vault_root, state, card_id, who, why)
            elif args.remove:
                change = replan.unlink(vault_root, state, card_id, who, why, args.remove)
            else:
                change = replan.link(vault_root, state, card_id, who, why, args.depends_on)
            yolo.save(vault_root, state)
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"{replan.describe(change)} (board change {len(replan.changes(state))} of {state[replan.KEY]['max']})")
    return 0


def cmd_yolo_resume(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        mirror.refuse_if_mirror(vault_root)
        state = yolo_ops.read_state(vault_root)
        repo = Path(state["repo"])
        _recover_edits(vault_root)
        if not gitops.is_clean(repo):
            raise HistosError(f"{repo} has uncommitted changes on '{gitops.current_branch(repo)}' -- "
                              "nothing was discarded: look at them, commit or stash, then resume")
        gitops.guard(repo, state["branch"], set(state.get("cards") or {}))
        until = None if args.no_until else state.get("until")
        if args.until:
            until = yolo_time.parse(args.until, yolo_time.now(), "--until").isoformat()
        elif yolo_time.passed({"until": until}):
            raise HistosError(f"the time limit has passed ({yolo_time.show(events.parse_ts(until))}) -- "
                              "resume with a new one (--until) or without it (--no-until)")
        reviewer_model = args.reviewer_model or state.get("reviewer_model")
        if state.get("run"):
            _allowed_workers(vault_root)
            _check_sync(vault_root)
            if reviewer_model:
                _check_reviewer_model(vault_root, reviewer_model)
        more = replan.allowance(args.allow_replan)
        if more and state.get("run"):
            raise HistosError("--allow-replan is for sessions without --run")
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if state.get("run"):
        _announce_oracle(state.get("oracle"))
    _announce_until(until)
    if not CONFIRM(vault_root):
        return 1

    try:
        with lock.vault_lock(vault_root, "yolo resume", actor="human"):
            state = yolo_ops.read_state(vault_root)
            state["budget"] = _budget(args, state.get("budget"))
            if more:
                state[replan.KEY] = {**more, "changes": replan.changes(state)}
            state["status"], state["stop_reason"] = yolo.STATUS_RUNNING, None
            state.pop("until", None)
            state.update({k: v for k, v in (("reviewer_model", reviewer_model), ("until", until)) if v})
            for key in ("ended_at", "left", "usage"):  # what the stop recorded
                state.pop(key, None)
            state.setdefault("resumed_at", []).append(yolo.now())
            yolo.save(vault_root, state)
        if not state.get("run"):
            _hand_over(vault_root, state)
        if state.get("push_pending"):
            pushed = gitops.push(repo, state["branch"])
            with lock.vault_lock(vault_root, "yolo resume", actor="human"):
                state = yolo_ops.read_state(vault_root)
                state["push_pending"] = not pushed
                yolo.save(vault_root, state)
        with lock.vault_lock(vault_root, "yolo resume", actor="human"):
            events.emit("yolo_resumed", session=state["session_id"])
    except HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"yolo session {state['session_id']} resumed")
    if state.get("run"):
        from .. import yolo_run
        return yolo_run.run(vault_root)
    return 0


def _hand_over(vault_root: Path, state: dict) -> None:
    """Without --run: the session's In progress cards go to a declared builder that hasn't
    touched them, with --takeover (the --run loop does the same on its own)."""
    data = canvas.load(vault_root)
    session = yolo.load(vault_root)
    for card_id in list(state.get("cards") or {}):
        card = canvas.find_card(data, card_id)
        if card is None or card["color"] != canvas.IN_PROGRESS:
            continue
        meta = frontmatter.read(canvas.card_file_path(vault_root, card))[0]
        hands = operations.hands_on(vault_root, card_id, meta, session)
        fresh = next((b for b in state["roles"]["builder"] if b not in hands), None)
        if fresh is None:
            continue  # every builder touched it: it waits for the human
        result = yolo_ops.cli(vault_root, "assign", card_id, "--worker", fresh, "--takeover")
        if result.code != 0:
            raise HistosError(result.err.strip() or f"can't hand '{card_id}' over")


def cmd_yolo(args: argparse.Namespace) -> int:
    from .review import cmd_yolo_review

    handlers = {"start": cmd_yolo_start, "stop": cmd_yolo_stop, "status": cmd_yolo_status, "next": cmd_yolo_next,
                "park": cmd_yolo_park, "replan": cmd_yolo_replan, "resume": cmd_yolo_resume, "wait-start": cmd_yolo_wait_start, "review": cmd_yolo_review}
    return handlers[args.yolo_action](args)
