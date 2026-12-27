"""`histos yolo start --run`: Histos walks the yolo state machine itself (dec-yolo-workers).

One main thread decides and writes -- every vault command, every git call, the state. Worker
threads only run execute_card. Each turn: collect finished runs and act on them, ask
yolo_ops.step for the next action, and start it if its worker (hostqueue) has room.

Ctrl+C once: no new work, wait for what's running, stopped/human. Twice: kill the workers too.
"""
from __future__ import annotations

import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import (canvas, checks, cli_adapter, config, context_pack, contract, events, execution, frontmatter, gitops, http_adapter, lock,
               edit_blocks, measure, operations, oracle, vault_sync, workers, yolo, yolo_budget, yolo_edits, yolo_ops)
from .errors import HistosError
from .execution import Outcome, Run
from .hostqueue import Slots, submit, uses_repo
from .yolo_next import BUILD, MEASURE, REVIEW, STOP, WAIT

ORACLE = "oracle"  # a job's third kind: the tests of a build, before it's proposed

BUILDER_RULES = """You are a builder in a Histos yolo session. Histos runs this session, not you.
- Work only on card {card}. {where}
- Do NOT run git and do NOT run histos: Histos commits, proposes and integrates your work.
- Do NOT edit the vault (project.canvas, content/, .histos/).
- When you're done, end your answer with a line that reads exactly `## Output`, followed by the
  proposal for the card in markdown: what you did, why, and how it meets its "Done when".
"""

REVIEWER_RULES = """You are the reviewer of card {card} in a Histos yolo session. Another agent built it.
- Read the proposal{and_diff}. {tools}
- Do NOT run git and do NOT run histos: Histos records your verdict.
- End your answer with a line that reads exactly `## Output`, followed by plain lines, no
  markdown around them. Either:

verdict: approve

  or:

verdict: reject
feedback: what the builder has to change
"""

CAN_READ = "You may read files and run the tests; change nothing."
NO_TOOLS = "You have no tools: judge with what is written below."


@dataclass
class Job:
    kind: str
    card: str
    worker: workers.Worker | None   # None: Histos itself, measuring
    identity: str
    model: str | None
    snapshot: gitops.Snapshot | None = None
    scratch: tempfile.TemporaryDirectory | None = field(default=None, repr=False)
    draft: contract.Draft | None = field(default=None, repr=False)  # ORACLE: what will be proposed
    shot: measure.Shot | None = field(default=None, repr=False)      # MEASURE
    held: object = field(default=None, repr=False)                   # MEASURE: its lock, until it's written down
    tested: dict = field(default_factory=dict, repr=False)          # ORACLE: the content it runs on


class Runner:
    def __init__(self, vault_root: Path, adapters=None, max_threads: int = 4, poll: float = 0.2) -> None:
        self.vault = vault_root
        if adapters is None:
            for adapter in (cli_adapter, http_adapter):
                if adapter.TYPE not in execution.ADAPTERS:
                    adapter.register()
            adapters = execution.ADAPTERS
        self.adapters = adapters
        self.registry = workers.load()
        if self.registry is None:
            raise HistosError(f"--run needs {workers.path()}")
        cfg = config.load(vault_root)
        self.allowed = {e.name for e in cfg.executors.allowed} if cfg and cfg.executors.enabled else set()
        self.aliases = cfg.model_aliases if cfg else {}
        self.slots = Slots()
        self.pool = ThreadPoolExecutor(max_threads, thread_name_prefix="histos-worker")
        self.running: dict[Future, Job] = {}
        self.poll = poll
        self.stopping = False
        self.sync: vault_sync.Syncer | None = None

    # --- state helpers (main thread, under the vault lock) ---
    def _state(self) -> dict:
        return yolo_ops.read_state(self.vault)

    def _edit(self, what: str, fn) -> dict:
        with lock.vault_lock(self.vault, f"yolo run: {what}", actor="agent"):
            state = self._state()
            fn(state)
            yolo.save(self.vault, state)
            return state

    def _meta(self, card_id: str) -> dict:
        card = canvas.find_card(canvas.load(self.vault), card_id)
        path = canvas.card_file_path(self.vault, card)
        return frontmatter.read(path)[0] if path.exists() else {}

    def _park(self, card_id: str, reason: str) -> None:
        def go(state):
            yolo_ops.park(self.vault, state, card_id, reason)
        self._edit(f"park {card_id}", go)

    def _model(self, state: dict, card_id: str) -> str | None:
        meta = self._meta(card_id)
        if meta.get("approved_model"):
            return meta["approved_model"]
        tier = meta.get("proposed_tier")
        if not tier:
            yolo_ops.cli(self.vault, "classify", card_id)
            tier = self._meta(card_id).get("proposed_tier")
        return (state.get("models") or {}).get(tier) if tier else None

    # --- the loop ---
    def run(self) -> int:
        held = self.vault / yolo_edits.RUN_LOCK
        held.parent.mkdir(parents=True, exist_ok=True)
        if lock.is_held(held):
            raise HistosError("another terminal is running this yolo session")
        with lock.file_lock(held, "yolo --run"):
            self.sync = vault_sync.Syncer(self.vault) if vault_sync.enabled(self.vault) else None
            self._sync("session started")
            try:
                return self._loop()
            finally:
                if self.sync is not None:
                    self.sync.close("yolo: session over")

    def _sync(self, step: str) -> None:
        """Commits and pushes the vault, if it's kept in git. Never while holding its lock."""
        if self.sync is not None:
            self.sync.step(f"yolo: {step}")

    def _loop(self) -> int:
        interrupted = 0
        try:
            while True:
                try:
                    if not self._turn():
                        break
                except KeyboardInterrupt:
                    interrupted += 1
                    if interrupted == 1:
                        print("stopping: no new work; waiting for what's running (Ctrl+C again kills it)")
                        self.stopping = True
                        self._stop_session("human")
                    else:
                        killed = cli_adapter.kill_all()
                        cut = http_adapter.cancel_all()
                        print(f"killed {killed} worker process(es)" + (f", cut {cut} request(s)" if cut else ""))
                        break
        finally:
            self.pool.shutdown(wait=interrupted < 2, cancel_futures=True)
        state = yolo.load(self.vault)
        print(f"yolo session {'ended' if state is None else state.status} -- 'histos yolo status' for the summary")
        return 0

    def _stop_session(self, reason: str) -> None:
        with lock.vault_lock(self.vault, "yolo run: stop", actor="agent"):
            session = yolo.load(self.vault)
            stopped = session is not None and session.running
            if stopped:
                yolo_ops.end(self.vault, session.state, reason)
        if stopped:
            yolo_ops.notify_stopped(self.vault, session.state)

    def _turn(self) -> bool:
        """One turn. False when the loop is over."""
        done = [f for f in self.running if f.done()]
        for f in done:
            job = self.running.pop(f)
            self._finish(job, f)
            self._sync(f"{job.card}, {job.kind} finished")
        if self.stopping or yolo.active_session(self.vault) is None:
            if self.running:
                wait(list(self.running), return_when=FIRST_COMPLETED)
                return True
            return False

        deferred: set[str] = set()  # chosen this turn, but its worker has no room right now
        launched = False
        while True:
            busy = frozenset(j.card for j in self.running.values()) | deferred
            action = yolo_ops.step(self.vault, busy=busy)
            if action.kind == STOP:
                if self.running:
                    break
                return False
            if action.kind == WAIT:
                break
            start = {BUILD: self._start_build, REVIEW: self._start_review, MEASURE: self._start_measure}[action.kind]
            if start(action.card):
                launched = True
                self._sync(f"{action.card}, {action.kind} started")
            else:
                deferred.add(action.card)
            if yolo.active_session(self.vault) is None:
                break
        if self.running and not launched:
            wait(list(self.running), return_when=FIRST_COMPLETED)
        elif not self.running:
            time.sleep(self.poll)
        return True

    # --- build ---
    def _start_build(self, card_id: str) -> bool:
        state = self._state()
        model = self._model(state, card_id)
        if model is None:
            self._park(card_id, "no_model")
            return True
        worker = self.registry.for_card(model, self._meta(card_id).get(operations.APPROVED_EXECUTOR_KEY),
                                        self.allowed, self.aliases, card_id=card_id)
        if worker is None:
            self._park(card_id, "no_worker")
            return True
        repo_card = uses_repo(card_id)
        if repo_card and state.get("repo_card") != card_id and not gitops.is_clean(Path(state["repo"])):
            # Somebody else's: they would end up in this card's commit.
            self._dirty_tree(f"{state['repo']} has uncommitted changes that aren't from '{card_id}'")
            return True
        lease = self.slots.try_acquire(worker, repo_card)
        if lease is None:
            return False

        def claim(st):
            identity = yolo.next_identity(st, worker.name, "builder")
            yolo.card_entry(st, card_id)["builders"].append(identity)
            st.setdefault("identity_models", {})[identity] = worker.model_record(model)
            if repo_card:
                st["repo_card"] = card_id
            claim.identity = identity
        state = self._edit(f"build {card_id}", claim)
        identity = claim.identity
        result = yolo_ops.cli(self.vault, "assign", card_id, "--worker", identity, "--takeover")
        if result.code != 0:
            self.slots.release(lease)
            raise HistosError(f"can't assign '{card_id}': {result.err.strip()}")

        repo = Path(state["repo"])
        job = Job(BUILD, card_id, worker, identity, model)
        try:
            if repo_card:
                job.snapshot = gitops.start_card(repo, state["branch"], card_id)
                self._edit(f"branch {card_id}", lambda st: yolo.card_entry(st, card_id).update(
                    branch=gitops.card_branch(st["branch"], card_id)))
                cwd = repo
                where = f"You are in its repository, {repo}, on the card's own branch. Write files there."
            else:
                job.scratch = tempfile.TemporaryDirectory(prefix=yolo_budget.SCRATCH_PREFIX)
                cwd = Path(job.scratch.name)
                where = (f"This card doesn't change code: read the repository at {repo} if you need to, "
                         "but write nothing there.")
        except gitops.BranchGuardError as e:
            self.slots.release(lease)
            self._stop_session("branch_guard")
            print(f"stopped: {e}")
            return True
        if worker.type == workers.HTTP:
            try:
                prompt = context_pack.build(self.vault, repo, card_id, self._writable(state), worker.max_context_tokens).text
            except context_pack.TooBig as e:
                self.slots.release(lease)
                if job.scratch is not None:
                    job.scratch.cleanup()
                self._park(card_id, "context_too_big")
                print(f"set aside: {e}")
                return True
        else:
            context = yolo_ops.cli(self.vault, "context", card_id, "--for-subagent").out
            prompt = BUILDER_RULES.format(card=card_id, where=where) + "\n" + context
            notice = contract.read_notice(self.vault, card_id)
            if notice:
                prompt += f"\n# Your previous attempt was refused\n\n{notice}\n"
        future = submit(self.pool, self.slots, lease, execution.execute_card, self.vault, card_id, "builder",
                        worker.using(model, self.aliases), prompt, cwd, identity=identity, adapters=self.adapters, snapshot=job.snapshot)
        self.running[future] = job
        return True

    # --- measure ---
    def _start_measure(self, card_id: str) -> bool:
        """The program runs in a thread like a worker, but it's Histos's own: no agent takes part."""
        if measure.is_running(self.vault):
            return False  # somebody is taking one by hand
        held = measure.only_one(self.vault, card_id)
        held.__enter__()
        try:
            shot = measure.begin(self.vault, card_id, Path(self._state()["repo"]))
        except HistosError as e:
            held.__exit__(None, None, None)
            self._dirty_tree(str(e))
            return True
        if shot is None:
            held.__exit__(None, None, None)
            print(f"'{card_id}' frozen: its measurement was cut short")
            return True
        job = Job(MEASURE, card_id, None, measure.WORKER, None, shot=shot, held=held)
        self.running[self.pool.submit(measure.execute, shot)] = job
        return True

    def _after_measure(self, job: Job, future: Future) -> None:
        try:
            result = future.result()
        except Exception as e:  # noqa: BLE001 -- the shot is spent whatever went wrong
            result = measure.Result(problem=f"{type(e).__name__}: {e}")
        try:
            measure.finish(self.vault, job.shot, result)
        finally:
            job.held.__exit__(None, None, None)
        print(f"'{job.card}' measured: {result.outcome}" if result.outcome else f"'{job.card}' frozen: {result.problem}")

    # --- review ---
    def _start_review(self, card_id: str) -> bool:
        state = self._state()
        entry = yolo.card_entry(state, card_id)
        model = self._model(state, card_id)
        builder_worker = self.registry.find((entry.get("builders") or ["?:"])[-1].split(":")[0])
        candidates = self.registry.reviewers_for(builder_worker, model, self.allowed, self.aliases, card_id=card_id) \
            if builder_worker else [w for w in self.registry.workers if w.name in self.allowed and w.takes(card_id)]
        fixed = state.get("reviewer_model")
        if fixed:
            candidates = workers.serving([w for w in self.registry.workers if w.name in self.allowed and w.takes(card_id)],
                                         fixed, self.aliases)
        if not candidates:
            self._park(card_id, "no_worker")
            return True
        others = [w for w in candidates if builder_worker is None or w.name != builder_worker.name]
        if others:
            # Another model when there is one (the human's decision 1): if it's busy, the review
            # waits for it rather than falling back to the builder's own model.
            candidates = others
        for worker in candidates:
            lease = self.slots.try_acquire(worker, False)
            if lease is None:
                continue
            asked = fixed or worker.review_model(model, self.aliases)

            def claim(st):
                identity = yolo.next_identity(st, worker.name, "reviewer")
                st.setdefault("identity_models", {})[identity] = worker.model_record(asked)
                yolo.card_entry(st, card_id).setdefault("reviewers", []).append(identity)
                claim.identity = identity
            state = self._edit(f"review {card_id}", claim)
            identity = claim.identity
            repo = Path(state["repo"])
            proposal = yolo_ops.cli(self.vault, "diff", card_id).out
            branch_diff = gitops.diff(repo, state["branch"], card_id) if uses_repo(card_id) else ""
            prompt = REVIEWER_RULES.format(card=card_id, and_diff=" and the diff of its branch" if branch_diff else "",
                                           tools=NO_TOOLS if worker.type == workers.HTTP else CAN_READ)
            if worker.type == workers.HTTP:
                prompt += "\n" + context_pack.card_text(self.vault, card_id) + "\n"
            prompt += "\n# Proposal\n\n" + proposal
            if branch_diff:
                prompt += "\n# Diff of the card's branch\n\n```diff\n" + branch_diff + "\n```\n"
            job = Job(REVIEW, card_id, worker, identity, model)
            if uses_repo(card_id):
                cwd = repo  # where its tests run; the reviewer must leave git as it found it, too
                job.snapshot = gitops.Snapshot(gitops.current_branch(repo), gitops.head(repo))
            else:
                job.scratch = tempfile.TemporaryDirectory(prefix=yolo_budget.SCRATCH_PREFIX)
                cwd = Path(job.scratch.name)
            future = submit(self.pool, self.slots, lease, execution.execute_card, self.vault, card_id, "reviewer",
                            worker.using(asked, self.aliases), prompt, cwd, identity=identity, adapters=self.adapters, snapshot=job.snapshot)
            self.running[future] = job
            return True
        return False

    # --- results (main thread) ---
    def _finish(self, job: Job, future: Future) -> None:
        if job.kind == MEASURE:
            self._after_measure(job, future)
            return
        if job.kind == ORACLE:
            self._after_oracle(job, future)
            return
        try:
            run = future.result()
        except Exception as e:  # noqa: BLE001 -- a bug on our side: record it as a failed run
            run = Run(Outcome.FAILED, detail=f"{type(e).__name__}: {e}")
        finally:
            if job.scratch is not None:
                job.scratch.cleanup()
        if run.outcome is Outcome.UNAVAILABLE:
            self._stop_session("worker_down")
            print(f"stopped: {job.worker.name} isn't available ({run.detail})")
            return
        if run.outcome is not Outcome.SUCCESS:
            return  # worker_finished already says so: that attempt is spent
        if not self._vault_untouched(job):
            return
        try:
            if job.kind == BUILD:
                self._after_build(job, run)
            else:
                self._after_review(job, run)
        except gitops.BranchGuardError as e:
            self._stop_session("branch_guard")
            print(f"stopped: {e}")

    def _vault_untouched(self, job: Job) -> bool:
        result = checks.content_untouched(checks.CheckInput("", {}, self.vault, canvas.load(self.vault), {}))
        if result.passed:
            return True
        with lock.vault_lock(self.vault, "yolo run: vault touched", actor="agent"):
            events.emit("output_rejected", card=job.card, role="reviewer" if job.kind == REVIEW else "builder",
                        identity=job.identity, reason="touched_vault")
        self._stop_session("human")  # content/ changed behind histos: the human has to look
        print(f"stopped: {job.identity} changed content/ ({result.detail})")
        return False

    @staticmethod
    def _writable(state: dict) -> list[str]:
        return (state.get("oracle") or {}).get("writable") or []

    @staticmethod
    def _edits(job: Job) -> bool:
        """Its worker has no tools: its changes come in the answer, and Histos can undo them."""
        return job.snapshot is not None and job.worker.type == workers.HTTP

    def _refuse(self, job: Job, error: contract.ContractError, output: str | None = None) -> None:
        contract.reject_output(self.vault, job.card, "builder", job.identity, error, output)
        contract.write_notice(self.vault, job.card, str(error))

    def _after_build(self, job: Job, run: Run) -> None:
        state = self._state()
        repo = Path(state["repo"])
        edits, writable = self._edits(job), self._writable(state)
        if edits and not gitops.is_clean(repo):
            self._dirty_tree(f"{repo} has changes that aren't from this session")
            return
        try:
            if edits:
                answer = yolo_edits.read(run.output)
                draft = contract.parse_builder(answer.summary)
                files = yolo_edits.apply(self.vault, repo, job.card, answer.blocks, writable,
                                         job.snapshot, self._trailers(job))
                draft = contract.Draft(yolo_edits.with_files(draft.text, files))
            else:
                draft = contract.parse_builder(run.output)
                if job.snapshot is not None and writable:
                    outside = [p for p in gitops.changed_paths(repo) if not edit_blocks.is_writable(p, writable)]
                    if outside:
                        raise contract.ContractError("not_writable", (
                            f"these files can't be changed here: {', '.join(outside)}. Leave them as they were. "
                            f"What can: {', '.join(writable)}"))
        except contract.ContractError as e:
            self._refuse(job, e, run.output)
            return
        settings = state.get("oracle") or {}
        if job.snapshot is None or not settings.get("command"):
            self._propose(job, draft)
            return
        # The tests can take many minutes: in a worker thread, without the vault lock.
        waiting = replace(job, kind=ORACLE, draft=draft, scratch=None, tested=oracle.fingerprint(repo))
        self.running[self.pool.submit(oracle.run_and_record, self.vault, job.card, job.identity, settings["command"],
                                      settings["timeout_sec"], repo)] = waiting

    def _after_oracle(self, job: Job, future: Future) -> None:
        repo = Path(self._state()["repo"])
        try:
            result = future.result()
        except HistosError as e:  # it couldn't even be recorded: no attempt spent
            result = oracle.Result(oracle.FAILED, 0.0, detail=str(e))
        if not self._vault_untouched(job):
            return
        if not result.passed:
            contract.write_notice(self.vault, job.card, result.explain())
            if self._edits(job):
                self._undo_edits(job.card, repo)
            return
        try:
            gitops.check_worker_untouched(repo, job.snapshot)
            now = oracle.fingerprint(repo)
            changed = sorted(p for p in {*job.tested, *now} if job.tested.get(p) != now.get(p))
            problem = f"these files changed while the tests ran: {', '.join(changed)}" if changed else ""
        except gitops.WorkerTouchedGit as e:
            problem = str(e)
        if problem:
            self._refuse(job, contract.ContractError("changed_in_tests", problem))
            if self._edits(job):
                self._undo_edits(job.card, repo)
            return
        try:
            self._propose(job, job.draft)
        except gitops.BranchGuardError as e:
            self._stop_session("branch_guard")
            print(f"stopped: {e}")

    @staticmethod
    def _trailers(job: Job) -> list[str]:
        return gitops.trailers_for(job.model or job.worker.name, job.card)

    def _propose(self, job: Job, draft: contract.Draft) -> None:
        repo, edits = Path(self._state()["repo"]), self._edits(job)
        path = contract.write_draft(self.vault, job.card, draft)
        result = yolo_ops.cli(self.vault, "propose", job.card, "--file", str(path))
        if result.code != 0:  # the evals refused it: proposal_refused counts the attempt
            contract.write_notice(self.vault, job.card, result.err.strip() or result.out.strip())
            if edits:
                self._undo_edits(job.card, repo)
            return
        contract.clear_notice(self.vault, job.card)
        if job.snapshot is not None:
            gitops.commit_card_work(repo, job.snapshot, job.card, self._trailers(job))
        if edits:
            edit_blocks.discard(yolo_edits.journal(self.vault, job.card))

    def _undo_edits(self, card_id: str, repo: Path) -> None:
        try:
            edit_blocks.restore(yolo_edits.journal(self.vault, card_id))
        except edit_blocks.ChangedSince as e:
            self._dirty_tree(str(e))
            return
        if not gitops.is_clean(repo):
            self._dirty_tree(f"{repo} has changes that aren't from this session")

    def _dirty_tree(self, why: str) -> None:
        self._stop_session("dirty_tree")
        print(f"stopped: {why}")

    def _after_review(self, job: Job, run: Run) -> None:
        try:
            verdict = contract.parse_review(run.output)
        except contract.ContractError as e:
            contract.reject_output(self.vault, job.card, "reviewer", job.identity, e, run.output)
            print(f"invalid review of '{job.card}' ({e.reason}): kept in "
                  f"{contract.rejected_path(self.vault, job.card, 'reviewer')}")
            return
        if not verdict.approve:
            r = yolo_ops.cli(self.vault, "yolo", "review", job.card, "--reviewer", job.identity, "--reject",
                             "--feedback", verdict.feedback)
            if r.code != 0:
                print(f"review of '{job.card}' not recorded: {r.err.strip()}")
            return
        r = yolo_ops.cli(self.vault, "yolo", "review", job.card, "--reviewer", job.identity, "--approve")
        if r.code != 0:
            print(f"approval of '{job.card}' not recorded: {r.err.strip()}")
            return
        if not uses_repo(job.card):
            return
        state = self._state()
        repo = Path(state["repo"])
        builder = (state["cards"][job.card].get("builders") or ["?"])[-1]
        builder_worker = self.registry.find(builder.split(":")[0])
        builder_model = self._model(state, job.card) or (builder_worker.name if builder_worker else builder)
        trailers = gitops.trailers_for(builder_model, job.card, job.identity)
        commit = gitops.integrate(repo, state["branch"], job.card, trailers)
        pushed = gitops.push(repo, state["branch"])

        def record(st):
            entry = yolo.card_entry(st, job.card)
            entry["commit"] = commit
            st["repo_card"] = None
            st["push_pending"] = not pushed
            events.emit("yolo_committed", card=job.card, commit=commit, branch=st["branch"],
                        push_pending=not pushed)
        self._edit(f"integrated {job.card}", record)


def run(vault_root: Path, adapters=None, **kwargs) -> int:
    try:
        return Runner(vault_root, adapters, **kwargs).run()
    except HistosError as e:
        print(f"error: {e}")
        return 1
