# Changelog

All notable changes to Histos. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/). Each released version has its [GitHub Release](https://github.com/AIAYN-creator/Histos/releases) with the desktop app attached.

## [Unreleased]

## [4.1.0] - 2026-12-27

Yolo for research. Repeating until the tests pass is good engineering; repeating until a result looks right is cheating. Histos now tells them apart, and a night isn't lost because the answer was no. How to use it: [Yolo for research](docs/usage.md#yolo-for-research).

**Update the terminal tool and the desktop app together.** Boards get new colors the first time this version saves them, and older versions refuse them.

### Added

- **Measurements** (`histos measure propose | show | approve | check | run`, `measure.py`). You freeze the command, the cases whose answer is known, the real case and what each answer opens. Agents build the program with `check`, which only runs the known cases. Then Histos, and no agent, runs the real one once, from committed code. `yes`, `no` and `inconclusive` all close the card; no answer freezes it. Yolo does it by itself, with and without `--run`, and goes on without waiting for you.
- **Arrows with a condition** (`branches.py`): `if yes`, `if no`, `if inconclusive`, or several. With `link` and `add-card --if`, or `if:` in a plan. The branch not taken doesn't hold up what comes after both. `arrange` moves those cards, but never removes those arrows.
- **`histos approve <id> --outcome yes|no|inconclusive`**, needed for a card where the plan branches; the desktop app asks for it too. No agent reviewer can close such a card.
- **Four states:** Frozen (ice blue), Discarded (gray), Branch not taken (off-white) and Explored (pink). They only show up on boards that use them.
- **`histos freeze`**, for agents and for you, sets a line of the plan aside while the rest goes on. **`histos discard`**, **`reopen`** and **`promote`** are only yours: they need a terminal and the card's name.
- **`yolo start --allow-replan [N]`** (`replan.py`): in a session without `--run`, the orchestrator may add up to N cards (20) that explore what nobody foresaw, each with a reason. They prove nothing until you promote them, and it can't change or retire what was planned.
- **`doctor`** points out a branch waiting on a card approved without an outcome.

### Changed

- **In progress is blue**, no longer orange, which was too close to the yellow of a pending review. Existing boards change on their own.
- **`AGENTS.md`, revision 3**, explains how to work a question with an uncertain answer. `doctor` asks vaults to copy it.
- A session with nothing left says "no card is left to work on" instead of "every card is approved".

## [4.0.3] - 2026-12-26

Token counts that match reality, yolo sessions with a schedule, and a first look at local models and a home server.

### Added

- **Cards only you approve** (`human_only.py`): `human_only: ["dec-*"]` in `histos.config.yaml`. Yolo builds them, but no agent reviewer can approve or reject one: the proposal waits for you and the session goes on. Loosening the setting halfway through a session has no effect until the next one.
- **`yolo start --reviewer-model "Opus 5.5"`** fixes the model that reviews; `yolo resume` can change it. Each agent decision records it, and `report` shows it, as `requested` or only `declared`.
- **`{model}` in a worker's command** (`workers.json`, with `model_ids`): Histos tells the CLI which model to use, for building and for reviewing. Until now a worker with several models ran its command as it was, and nobody knew which one worked. `doctor` points those out. Existing files keep working.
- **`yolo start --at 23:30`** schedules a session: you confirm now, and that terminal waits. `yolo status` shows it and `yolo stop` cancels it. Without `--run`, `yolo wait-start` lets the orchestrator wait for it.
- **`yolo start --until 07:00`**: past that time no new card is handed out, what's under way finishes, and the session stops with `deadline`. `yolo resume` takes `--until` or `--no-until`.
- **`histos describe --clear-note`** removes the note a parked card kept, and `histos doctor` points out the ones left by earlier versions. It never removes a rejection's note.
- **`histos done <id> [--note] [--hours]`**: closes a task you did yourself, such as a lab experiment, without a document to propose. Only for cards assigned with `--by human`, and it asks you to type the card's name. `status`, `estimate --coverage` and `report` list these tasks apart from the agents'.
- **`histos prices update`** downloads the public price list of the Claude, Gemini and OpenAI models, shows what changes and asks you to confirm; `histos prices` shows the ones in force. Each message is priced with the price of its day. It is the only command that uses the network.
- **Prices of the Claude 5 models**, built in: their cost no longer comes out empty, and a yolo budget only in dollars works with them.
- **Closed cards too far from their estimate no longer count for the next ones**, such as one left In progress overnight. `estimate --coverage` and `report` list them with the reason, and `--include-outliers` puts them back.
- **A builder is told why its previous attempt was refused.**
- **`histos report --stdout`** prints the report and writes no file.

### Experimental

The groundwork for v4.1. It's off unless you configure it, and it has automated tests, but it hasn't run yet against a real llama-server, nor between two machines over ssh. It may change.

- **Workers of type `openai-http`**: `yolo start --run` can use a model served on this machine (llama-server and the like). Only on `127.0.0.1`, one request at a time. If its server is down the session stops with `worker_down` and the card loses no attempt.
- **A local model can change code**: it writes SEARCH/REPLACE blocks and Histos applies them, all or none, only in the files `oracle.writable` allows. A power cut halfway is undone on resume.
- **A local model is given the files it needs**: the ones the card names and the ones its dependencies changed, up to `max_context_tokens`. What doesn't fit is left out whole, and the prompt says so.
- **Your tests decide, with `oracle.command`**: in `yolo start --run`, a code card is only proposed if they pass, and a worker that changes files outside `oracle.writable` loses the attempt. Without `oracle` in the config, nothing changes.
- **`sync: {git: true}`** keeps the vault in its own git repository: a `yolo start --run` session commits and pushes it after each step. It never forces nor merges.
- **Read-only copies of a vault**: with `.histos/remote.json`, a copy on another computer shows the board, and every command that writes gives you the `ssh` line to run instead. `doctor` points out what was changed by hand.
- **`card_types`** in `workers.json`: which cards a worker takes. A local model gets only `cod-` unless you say otherwise.

### Changed

- **The cost tells the 1-hour cache from the 5-minute one**, which is cheaper, and is labelled `API-equivalent`, with `~` when part of it is assumed. `token_pricing` takes `cache_write_1h_per_1m`.
- **`classify` looks at how much a card asks for:** a short card with five or more things in its `done_when` no longer comes out `fast`, and `classify` suggests splitting it (`done_when_items`). New vaults have the rule; in the others, `histos doctor` gives you the line to add.
- **The `AGENTS.md` template no longer names model versions**, and carries its own revision number. `histos doctor` asks you to copy it only when its text changes, not with every version of Histos; it asks once more this time.
- **A card assigned with `--by human` gets no tokens**: an agent working on something else at the same time no longer charges them to it.
- **With `yolo --run`, a card that depends on a code card waits until that card's branch is merged.** Before, approving one by hand let the next card start without its code. `histos yolo status` names the branch to merge.

### Fixed

- **With `yolo --run`, what a card set aside had left uncommitted went into the next card's commit.** Now it stays on its own branch.
- **On Windows, a `yolo --run` reviewer got the diff with its accents broken.**
- **After a `yolo --run` session, `histos validate` failed**: it refused the reviewer's name in the cards it had approved (`agent:gemini:review:1`).
- **Tokens were counted several times.** Claude Code writes one line per block of an answer and repeats its usage on each, and Histos added them all: about 2.5 times the real figure on the machine where it was found. Each answer now counts once in `status`, `report`, the cost and the yolo budget. **A `--budget-tokens` you tuned with the old figures now lasts about twice as long: lower it.** Yolo sessions that already ended keep the figure they recorded.
- **Without `--run`, a session that reached the budget reserve never stopped:** with nothing under way, `yolo next` answered `wait` for ever. It now stops with `budget`.
- **Transcripts with a path over 260 characters were skipped on Windows**, without a word.
- **Dates without quotes in a card's frontmatter were refused.** Another program can rewrite a card and drop the quotes; `validate` then failed and Histos kept saving it that way. They're read as text now.
- **The "parked" note stayed on a card after it was finished**, and `histos context` showed it to the next agent as if it were a rejection. It goes away when the card is proposed or approved.

## [4.0.2] - 2026-12-24

What the first real yolo sessions without `--run` asked for.

### Added

- **Private cards** (`private.py`): `private: ["eva-*"]` in `histos.config.yaml`. `histos status` and `histos context` show only the id and state of those cards, and yolo never hands them out. The human still sees them in Obsidian, the desktop app and `histos diff`.
- **`histos yolo status` shows the last session once it's over** (`yolo_summary.py`): why it stopped, time running, tokens, cards approved and parked, rejections and what's left. It works for earlier sessions too.
- **A desktop notification when a yolo session stops**, with why. `histos notify --off` mutes it.

### Changed

- **A new stop reason, `waiting_for_human`:** cards are left, but only you can unblock them. `backlog_empty` now means every card is approved. Both close the session, and `histos yolo next` lists what's left. Instructions that wait for `stop backlog_empty` should accept `stop waiting_for_human` too.

### Fixed

- **Without `--run`, the budget counted every Claude Code session on the machine.** It now counts the sessions opened in the vault or the repository, and those that take part in the yolo session from another folder.

## [4.0.1] - 2026-12-24

### Fixed

- **`histos yolo next` no longer ends a session while a card is under way.** Without `--run` nothing recorded which cards belonged to the session, so with one card in progress or waiting for review and the rest blocked, `next` answered `stop backlog_empty` and closed it for good. `histos assign` now records the card and its builder when a session identity takes it. A proposal left by an earlier session with the same identities is picked up too. Cards held by anyone else still aren't the session's.
- **Attempts and rejections count without `--run`.** Three of either park the card, as documented; until now that only happened with `--run`. For the same reason `yolo resume` now hands cards in progress over to another builder.

## [4.0.0] - 2026-12-09

Yolo mode: agents build *and* review the whole backlog, on a separate branch, until it's empty or a token budget runs out. A major version because it changes the trust model — for the first time someone other than the human approves, inside a session only the human can start. Outside a yolo session nothing changes: vaults from 3.5 need no migration.

### Added

- **`histos yolo`** (`yolo.py`, `yolo_next.py`, `yolo_ops.py`, `commands/yolo.py`): `start`, `stop [--finish]`, `resume`, `status`, `next --as`, `park --as --reason` and `review`. `start` and `resume` need an interactive terminal and the vault's name typed in; the state lives in `.histos/yolo.json`, with `yolo_started`, `yolo_resumed`, `yolo_stopped` and `yolo_parked` events. Two ways to run it: your agent session walks the loop with `yolo next` (no `--run`), or Histos does it itself with workers (`--run`).
- **Workers for `--run`** (`workers.py`, `schema/histos-workers.schema.json`): `~/.histos/workers.json`, written by the human outside any vault, says *how* each worker runs (an argument list, never a shell line); the vault's `executors.allowed` says *whether*. A worker whose tokens can't be measured is refused unless marked `unmetered` with a reason. `histos doctor` checks the file.
- **The runner** (`yolo_run.py`, `execution.py`, `cli_adapter.py`, `hostqueue.py`): runs headless CLI workers (prompt on stdin, no shell, the process tree killed on timeout), one execution per worker slot and host; one code card owns the working tree at a time, decision and doc cards run in parallel in a scratch folder. One Ctrl+C lets running workers finish; a second kills them.
- **Review by another model:** the builder never reviews its own card (every identity that built it is barred), and the review goes to a worker on another model whenever one is allowed — waiting for it if it's busy. Approvals record `approved_by: agent:<reviewer>`; `yolo status` lists the decision cards an agent approved.
- **The output contract** (`contract.py`): a worker's answer ends with `## Output` and the proposal or the verdict; anything else is `output_rejected` and spends an attempt. Three spent attempts or three rejections park a card for the human; a proposal with no valid review in three tries stays a proposal for the human. The last refused output of each card is kept in `.histos/yolo/rejected/`.
- **Git, only on the yolo branch** (`gitops.py`): each code card on a local `<branch>-cards/<card>` branch, integrated with `--no-ff` and its trailers (`Supervised-by`, `Coordinated-by`, `Reviewed-by`), then pushed. An allowlist of git subcommands, no `--force`, and a branch guard before every merge, commit or push: never `main` or `master`.
- **A token budget with a reserve** (`yolo_budget.py`): at 90 % no new card starts, at 100 % the session stops. With `--run` it counts only the workers' own usage.
- **`resume` after a cut:** picks a stopped or interrupted session up, never discards uncommitted work, hands half-built cards to a fresh builder and retries a pending push.
- **Tests with real processes** (`tests/test_yolo_stress.py`, marked `slow`): Python scripts as workers on two hosts, interruptions, invalid output and budget stops, `main` untouched in every scenario.

### Changed

- **Trust model, `AGENTS.md` and the docs:** when an agent may approve and what stops it; a Yolo section in `AGENTS.md` (template stamp `4.0.0`, so `histos doctor` flags vaults with older instructions); a "Yolo mode" guide in `docs/usage.md`; the roadmap with v4.1 (workers over HTTP) and v4.2 (end-of-session notifications).

### Fixed

Found while building and testing it, before release:

- **UTC event times against local session times** were compared as text, so attempts and rejections were never counted and a card could be rebuilt forever.
- **The branch guard** ran after switching branches, so a working tree moved to `main` went unnoticed.
- **Found with `claude -p` for real:** reviewers' verdicts decorated with markdown were refused, invalid reviews had no limit, and the budget counted every Claude Code session on the machine (the conversation supervising the test was 60 % of it).

## [3.5.3] - 2026-12-09

### Fixed

- **Desktop notifications show the Histos logo.** On Windows they used the legacy text-only template, so the toast showed the name alone. They now use the modern template with the Histos mark beside the text. On Linux, `notify-send` gets the same icon. The mark ships inside the package (`histos/assets/histos-mark.png`) and in the desktop app. macOS can't set an icon through `osascript`, so it is unchanged.

## [3.5.2] - 2026-12-09

### Added

- **`histos unassign <id>`.** The agent lets go of an In progress card it won't work on now, and the card goes back to Backlog, or to Blocked if a dependency is open. It only releases the caller's own card (`--worker`, default `parent`), or another worker's with `--takeover` when the human says so. If nothing was done on the card since `assign` (no proposal, no refused attempt, no implementation started), the event carries `idle: true` and history doesn't count that stretch. Until now a card assigned too early stayed In progress with its agent clock running.
- **`histos link <id> --remove ID... --authorized`.** It takes a dependency away: the arrow, or the implied dependency `arrange` moved into the frontmatter. It needs the human's yes, like adding one. Two Approved cards keep their dependency, because it's part of what was approved. The one exception is an Approved card that depends on a card that isn't approved, since that can only be a mistake. Recorded as `dependency_removed`.
- `histos undo` reverts both commands.

## [3.5.1] - 2026-12-09

### Added

- **`histos describe <id> --done-when "..."`** rewrites the checkable condition of a card that already exists, the same way `--text` rewrites its description. Before this, a card's condition could only be set when the card was created, so reorganizing a backlog left it out of date.
  - It changes only the frontmatter field: the content is untouched, and the `**Done when:**` line written into the body at creation stays as it was. `histos context` shows the new condition.
  - It refuses Approved cards, whose condition is what was approved, and an empty condition.
  - It is recorded in `events.jsonl` as `described` with `fields: [done_when]`.

## [3.5.0] - 2026-11-26

Opt-in external executors per vault with free-tier privacy warnings, separate executor/model estimation and reporting metrics, and contributor guidelines.

### Added

- **Opt-in external executors (`config.py`, `schema/`, `cli.py`, `commands/routing.py`):** optional `executors:` section in `histos.config.yaml` (`enabled: false` by default, `allowed` entries with unique no-space `name`, optional `provider`, and `pricing_tier: free | paid`), `proposed_executor` / `approved_executor` frontmatter fields, reversible `executor_proposed` / `executor_approved` / `executor_cleared` events, and `histos model` flags (`--executor`, `--proposed-executor`, `--approved-executor` requiring `--authorized`, and `--clear-executor`).
- **Free-tier privacy warning & opt-in guard:** `histos model` refuses executor operations cleanly when `executors.enabled` is false/absent and warns explicitly whenever a `pricing_tier: free` executor is proposed or approved.
- **Executor-aware history, estimates & reports (`history.py`, `estimates.py`, `operations.py`, `metrics.py`, `report.py`):** reconstructs `Sample.executor`, resolves agent time estimates across `(executor, model) -> executor -> model -> global`, renders `Agent time by executor` in `histos estimate --coverage`, shows executors in `histos status`, and adds `### By Executor` (`by_executor`, `no data` when unused) in `histos report` (covered by `tests/test_executors.py`).
- **Contributor guide ([CONTRIBUTING.md](CONTRIBUTING.md)):** added project principles, local dev/test setup, schema/docs sync conventions, and PR guidelines linked from `README.md` and checked by `scripts/check_links.py`.

### Changed

- **Documentation & template (`docs/canvas-schema.md`, `docs/cli.md`, `docs/usage.md`, `docs/roadmap.md`, `README.md`, `src/histos/templates/AGENTS.md`):** documented `executors` configuration, frontmatter/event schema, privacy guidance for free tiers, updated roadmap status, and bumped the `AGENTS.md` template version stamp to `3.5.0`.

## [3.4.0] - 2026-11-25

Token consumption and USD cost tracking, muteable desktop notifications, atomic `histos undo` with human-approval protection, model-aware estimation with alias normalization, and full desktop app parity.

### Added

- **Token cost per card (`src/histos/tokens.py`):** extensible local transcript reading (`TranscriptSource`, `ClaudeCodeSource` with `HISTOS_CLAUDE_DIR`, and opt-in `GenericJsonlSource` via `HISTOS_TOKEN_LOGS` / `token_logs`), matched against `events.jsonl` working windows, with configurable `token_pricing` in `histos.config.yaml` and totals integrated into `histos status` and `histos report`.
- **Desktop notifications (`src/histos/notify.py` & `histos notify`):** non-blocking Windows/macOS/Linux notifications on `Proposal pending review` and on the 3rd failed eval attempt, with persistent global mute (`histos notify --off | --on | --status` stored in `$HISTOS_HOME/notify.json`), per-vault `notifications.enabled: false` in `histos.config.yaml`, and `HISTOS_NO_NOTIFY=1`.
- **Atomic single-level rollback (`src/histos/undo.py` & `histos undo`):** reverts reversible vault commands atomically inside `.histos.lock`, emits the append-only `"undone"` event (`events.jsonl` and `histos-events.schema.json`), detects external Obsidian drift, and strictly blocks any rollback of `approved`, `rejected`, `guide_*`, or `plan_*` decisions.
- **Model-aware agent estimates & alias normalization (`estimates.py`, `metrics.py`):** uses each card's `approved_model` history first (falling back across all models below 5 samples), adds `"Agent time by model"` to `histos estimate --coverage`, normalizes vendor prefixes/whitespace (`'Opus 5.5'` ↔ `'Claude Opus 5.5'`), and supports `model_aliases` in `histos.config.yaml` without altering stored history.
- **Desktop app v3.4 catch-up (`src/histos/gui/` & `operations.py`):** exposes `histos pause`, critical path highlights, agent/review estimates, tier/model/eval badges, direct-edit detection (`accept-edit`), `retry`, batch model approval, and review panels for `PROJECT.md`/`ARCHITECTURE.md` guides and `plan.yaml`.

### Changed

- **`AGENTS.md` template & commit linking:** updated the commit trailer rule to `Coordinated-by: Histos (<card-id>)` (linking code commits to cards and documenting how to remove it), added `notify` and `undo` to rule 5, and bumped template stamp to `3.4.0`.
- **Documentation & packaging:** updated `docs/cli.md`, `docs/usage.md`, `docs/workflow.md`, `docs/canvas-schema.md`, `docs/roadmap.md`, `README.md`, and `packaging/histos-gui.spec` (covered by `tests/test_tokens.py`, `tests/test_notify.py`, `tests/test_undo.py`, `tests/test_model_aliases.py`, and expanded `tests/test_gui_app.py`).

## [3.3.0] - 2026-11-25

Project metrics, archival of finished cards, Markdown project reports with Mermaid Gantt and 3-point PERT, commit attribution rules in `AGENTS.md`, and automated tag releases.

### Added

- **Deterministic project metrics (`src/histos/metrics.py`):** computes actual-vs-estimated duration error and `p80` hit rate, per-tier and per-model rejection rates and average eval attempts, critical path drift (`initial` vs. remaining/slipped cards), and 3-point PERT estimates (`p20`, `p50`, `p80`) from the vault's history and optional archive canvases.
- **`histos archive [ID...] [--all-done] [--name archive.canvas] [--dry-run]` (`src/histos/archive.py`):** moves eligible Done cards without open dependents off `project.canvas` into an archive canvas while preserving `implied_dependencies`, `content/*.md`, `approved/*.md`, `.histos/events.jsonl`, and historical estimates.
- **`histos report [--output REPORT.md] [--include-archived]` (`src/histos/report.py`):** writes a read-only Markdown report with all six sections (executive summary, estimate accuracy, rejections & eval attempts, critical path drift, Mermaid Gantt timeline, and remaining-work PERT) without acquiring `.histos.lock` or writing events.
- **End-to-end validation (`tests/test_v33_e2e.py`):** exercises `histos report` and `histos archive` over synthetic multi-vault histories (`scripts/make_history.py`) and `examples/sample-paper/`.
- **Automated release workflow (`.github/workflows/release.yml`):** builds and selftests `histos-gui.exe` on `windows-latest` and publishes the GitHub Release whenever a `v*` tag is pushed.

### Changed

- **`AGENTS.md` template (`src/histos/templates/AGENTS.md`):** documented keeping the human as sole commit author (never `Co-Authored-By`) with `Supervised-by:` and `Coordinated-by: Histos` trailers, plus `histos archive` / `histos report` usage; template version stamp updated to `3.3.0`.
- **Documentation synced for `v3.3.0`:** updated `docs/cli.md`, `docs/usage.md`, `docs/roadmap.md`, and `README.md`.

## [3.2.2] - 2026-11-25

Read-only vault health diagnostics, template version tracking, and Antigravity workflow docs.

### Added

- **`histos doctor [--json]`** (`src/histos/doctor.py`): read-only health check across 11 vault and environment checks (`vault_valid`, `v3_config`, `agents_md`, `legend`, `unclassified_cards`, `content_untouched`, `in_progress_model`, `done_when_missing`, `project_brief`, `histos_home`, `pause_active`) that never takes a vault lock, emits events, or writes files, and reports an actionable `fix:` command for every issue.
- **Version stamp in `AGENTS.md`:** `<!-- histos-template-version: 3.2.2 -->` added at the end of the template so `histos doctor` detects vaults still using older agent instructions.

### Changed

- **Antigravity support documented:** verified agent-agnostic workflow with Antigravity (native `AGENTS.md` discovery and the parent wrapper folder layout for sandboxed agents alongside sibling code repositories) in `README.md`, `docs/cli.md`, `docs/usage.md`, `docs/workflow.md`, and `docs/trust-model.md`.
- **`docs/roadmap.md` synced:** moved the shipped `v3.2.1` and `v3.2.2` features from `Next` into `Shipped`.

## [3.2.1] - 2026-11-20

Fewer tokens every session, agent estimates for every card, and the real work of code cards measured.

### Changed

- **`AGENTS.md` is half as long** (1779 → about 850 words), with the same rules. The agent reads it whole at the start of every session in every vault, so this saves tokens every day. Copy it into your vaults: `init` never overwrites it.
- **Cards without a tier get an agent estimate.** Cards created before tiers existed used to show only a review estimate. They now fall back to the groups across every tier: card type and dependencies, then type, then all cards.

### Added

- **`histos implement <id>` and `histos implement <id> --done`.** In a code project the approved proposal is a spec, and the real work comes after it, where Histos couldn't see it. The agent marks the start and end of the implementation of an approved card, and that time counts as the card's agent time in history and estimates. It's only recorded: it doesn't change the card's color. `actual_duration_hours`, written on approval, doesn't include it.

## [3.2.0] - 2026-11-08

Each person trains their own Histos: time estimates learned from *your* closed cards -- never the agent's guess -- and the critical path drawn on the canvas arrows. Planned, specified and approved card by card in a Histos vault, the first one built with v3.1's interview and `plan propose`.

### Added

- **Estimates in `histos status`**, two per open card, kept apart: the agent's working time and the time the card waits for your review -- your *active* time, without the hours you were paused. `agent ~25 min (≤50 min) · review ~3 h (≤1 d)`: the median, and the 80th percentile as the "if it goes badly". They come from your closed cards in all your vaults: the agent's grouped by tier, card type and number of dependencies, the review's by card type, falling back to broader groups; at least 5 cards, the 30 most recent. Below that, "no data (N more needed)" -- never an invented number. A card's type is its id prefix, only in vaults that really use prefixes.
- **Measured fairly** (`history.py`): an agent works one card at a time, so a batch assigned before you leave isn't counted as parallel work; subagents are; a takeover doesn't stop the clock; waiting for your `retry` is review time; time in Backlog or Blocked counts for neither. Three figures per closed card: agent, review on the calendar, and active review.
- **In the frontmatter**: `estimate` (both estimates and what they're based on) and `estimated_duration_hours` on open cards; `actual_duration_hours` filled on approval with what the card really took (agent + active review) -- the two fields reserved since v1.
- **`histos estimate --coverage`**: how many closed cards each group has and how many it still needs, and how many of your open cards would get an estimate right now. Read-only.
- **The critical path on the canvas arrows**, in magenta (off the six status colors), repainted after every command that changes the board, and named on the last line of `histos status`. Each card weighs what it still needs; with no history yet it's the longest chain of cards. Histos notes the arrows it paints (`.histos/critical-path.json`) and never touches one you colored. `histos.config.yaml` gets an optional `critical_path` section: `enabled`, `color`, and `review: active | calendar`. The canvas legend gains a line for it; a legend you edited is left alone.
- `scripts/make_history.py`: synthetic histories with known times, to try estimates and the critical path without waiting for real data -- it refuses to write anywhere but an empty folder.

### Changed

- `AGENTS.md`: the agent never estimates time itself (`histos status` has the estimates, or says there's no data yet) and never touches arrow colors.
- `histos status` shows each open card's estimates; approving a card fills `actual_duration_hours`; every command that changes the canvas may repaint arrows on the critical path.

### Notes

- **Built for starting with no data.** Every new user starts with an empty history: estimates say "no data (N more needed)" instead of guessing, fill in by themselves as cards close, and fall back to broader groups to appear sooner; the critical path works from day one by counting cards; `--coverage` shows how close each group is. Released with 11 closed cards in its author's history -- enough for review estimates and for `exec` agent estimates; checking how accurate the estimates are on real data comes with use.
- **Caught before release by the scale tests:** with 2000 closed cards in 5 vaults, `histos status` took 18 s and `--coverage` 6 s. Now under 1 s: each estimate group's cards are sorted once, pauses are looked up by bisection, the history is read once per command, and frontmatter is parsed with PyYAML's C loader when available.
- **What the first numbers showed:** in a code project, a card's measured agent time is the *proposal* (the spec), not the implementation, which happens after approval -- so the agent's times there are minutes. In writing projects, where the approved text is the result, they measure the real work. A measured implementation phase for code cards is an idea for v3.3.

## [3.1.2] - 2026-11-08

### Added

- **`histos pause`: you're away.** Going to sleep, onto something else, leaving the agent an AFK queue -- run it once, from any vault. Until your next decision (`approve`, `reject`, `retry`, `accept-edit`, a guide's or a plan's approve/reject, `arrange`, from the terminal or the desktop app), the time cards wait for your review isn't your reviewing time, in any vault. There's no resume command: deciding something means you're back. Commands the agent runs too (`status`, `context`...) never end a pause, and the agent's own time keeps counting. The pauses are kept in `~/.histos/pauses.jsonl`, next to the vault registry, so the estimates coming in 3.2 can tell the hours you reviewed from the hours you were away. `histos status` shows when you're paused; `AGENTS.md` makes `pause` a human-only command and has the agent remind you of it before an AFK queue.

## [3.1.1] - 2026-11-08

### Fixed

- **`histos model <id> --approved ... --authorized` now works on a card that's already Approved, as long as it has no approved model yet.** The human often says yes to the model and approves the card in the same message, so the card could turn green before the agent recorded that yes -- and the model was lost. Now it's recorded (with its `model_approved` event), so the history v3.2 learns from knows which model did each card. Once a card has an approved model, it stays as it is; `--proposed` and `--clear` are still refused on approved cards. `AGENTS.md` says so in step 5 of "Working a card".

## [3.1.0] - 2026-11-08

A stricter start to every project, and history recorded from day one. Projects went back and forth because the idea never got across well at the start: the agent now interviews like a consultant, the brief has a required structure, and the cards are proposed as one plan you approve or reject as a whole. And the estimates, critical path and reports planned for the next versions need history, so every change to the vault is now recorded.

### Added

- **Event log.** Every command that changes the vault -- from the terminal or the desktop app -- appends what it did to `.histos/events.jsonl`: who, when, which card, and every status change it caused in *any* card (approving a card records the dependents it unblocked). Colors changed by hand in Obsidian are recorded by the next command, with the time Histos saw them. One JSON object per line, written inside the vault lock with `fsync`; the format is in `histos-events.schema.json` and `docs/canvas-schema.md`, and `histos validate` checks it. Read-only commands record nothing.
- **Plans.** `histos plan propose --file plan.yaml` proposes the whole card table at once -- a summary, and per card its title, dependencies and a `done_when` -- and no card exists until the human runs `histos plan approve`, which creates them all in one canvas save, all or nothing. `histos plan diff` shows the table, the plan by levels (what can run in parallel) and warnings: loose cards, a card depending on more than 5, a `done_when` nobody could check. Plans that can't be created -- cycles, unknown dependencies, repeated or existing ids, a typo in a key -- are refused on propose with every error at once. `histos plan reject --feedback "..."` sends it back.
- **`done_when`**, a checkable criterion for when a card is done: in the plan, or `add-card --done-when "..."`. It goes into the card's frontmatter and initial body, and `histos context` shows it.
- **Evals on guide proposals.** `histos guide propose` runs the evals whose `only` names the file (`only: ["PROJECT.md"]`); a failing draft isn't saved, and `guide diff` shows what the evals said. `histos eval PROJECT.md --file <draft>` is the dry run. Evals without `only` never apply to a guide, so existing vaults behave the same.
- **`evals/guides.yaml`**: the required sections of `PROJECT.md` -- goal, deliverable, audience, out of scope, done when, constraints, *what I understood*, *what I'd change and why*, decisions -- in Spanish or English, with a minimum of words in the two sections the agent writes itself.
- **The `min_section_words` check**, and alternatives in `required_headings` (`["## Objetivo", "## Goal"]`, any one counts). Headings now compare without accents too.
- **The decisions log.** Rejecting a plan or a guide change *with* `--feedback` appends a dated line to the decisions section of `PROJECT.md` -- only the human's own text, only appended, the previous version kept in `approved/guides/` -- so no agent proposes again what was already turned down. Without that section, it goes to `.histos/decisions.md`, which `histos context` shows until the agent carries it into `PROJECT.md`.
- A test that fails if `AGENTS.md` or the command reference name a command or flag that doesn't exist, and the concurrency stress test now checks the event log too.

### Changed

- **`AGENTS.md`: the interview.** On an empty vault the agent listens, asks in rounds of at most five questions (the ones that could sink the project first), pushes back on the approach, pipeline, stack or scope with a reason and a concrete alternative for each objection, writes `PROJECT.md` for the human to approve, and only then proposes the plan. `plan approve` and `plan reject` join the human-only commands. `init` never overwrites an existing `AGENTS.md`: copy the new one into older vaults by hand.
- `histos guide propose` can now refuse a draft that fails the evals.
- `histos init --add-config` adds `evals/guides.yaml` to an `evals/` folder that already exists -- it only applies to the guides, so it can't change how any card is checked.
- The README is now a short front page; the detail moved to `docs/how-it-works.md`, `docs/cli.md`, `docs/trust-model.md` and `docs/roadmap.md`.

### Notes

- **What Histos writes outside the vault:** `~/.histos/vaults.json`, the list of vaults that recorded events, so later versions can learn from all your projects. Set `HISTOS_HOME` to keep it elsewhere. Nothing leaves your machine. If a vault is in git, commit its `.histos/` folder: it's the project's history.
- Concurrency stress test with the new event-log invariants, on Windows: 8 agents × 20 rounds, 160 commands, nothing lost, duplicated or interleaved, and the logged transitions rebuild the final board exactly.
- The tests on Linux caught a bug before it shipped: on Linux, recording a decision would have rewritten a `PROJECT.md` made on Windows with Unix line endings. `PROJECT.md` is now edited byte for byte on every OS. And the end-to-end test of the whole start cycle -- brief, rejections, plans, approval -- caught `histos context` showing a decision twice once the agent had carried it into `PROJECT.md`; fixed before release too. And the packaged desktop app's selftest caught a circular import that only appeared when `histos.config` was imported first, as the app does; every module is now tested importing on its own.
- Like v3, this release was specified, reviewed and approved card by card in a Histos vault.

## [3.0.0] - 2026-10-17

Model routing by tier, subagents with an isolated context, and deterministic evals as a filter before human review. The core rule doesn't change: the agent proposes, the human approves.

### Added

- **Tiers.** `histos classify <id>` puts a card in one of three fixed tiers (`fast`, `exec`, `reasoning`) from its context -- its description, dependencies and sources, never a draft -- and says why, rule by rule. The rules live in a new per-vault `histos.config.yaml`: a closed catalog of named conditions (`token_count >= 3000`, `code_blocks_present`, `architecture_terms_present`...), no `eval()`. The defaults were calibrated on ~400 real cards, writing and code. `--dry-run` measures without writing.
- **Model approval.** `histos model <id> --proposed "..."` records the agent's proposal; `--approved "..." --authorized` records the human's yes, like `--authorized` for dependencies. Several cards at once, to approve a whole queue before leaving the agent alone. Histos never knows which models exist: the agent translates tier to model for its platform.
- **Subagents.** `histos context <id> --for-subagent` gives a self-contained brief for a subagent that inherits nothing from its parent: what to do and when to stop, `AGENTS.md`, the card, its approved dependencies, and the guidance files. `histos assign <id> --worker <name>` records who works a card.
- **Evals.** YAML files in `evals/` run on every `propose` before a card reaches review: `word_count`, `no_placeholders`, `required_headings` and `content_untouched`, each with `only`/`except` card id patterns. A failed eval keeps the card In progress with the reason; three failed attempts and it waits for the human (`histos retry <id>` gives three more). `histos eval <id> --file <draft>` checks a draft without spending an attempt, and `histos diff` shows which evals the proposal passed.
- **Direct-write detection.** Every legitimate write of a card's body (`add-card`, `approve`) records a `content_hash`; the `content_untouched` eval catches anything that changed `content/` behind Histos's back, whatever the agent. `histos accept-edit <id>` accepts the human's own hand edits.
- **`ARCHITECTURE.md`**, an optional guidance file next to `PROJECT.md`, included in `histos context`.
- **`histos guide propose|diff|approve|reject`** for `PROJECT.md` and `ARCHITECTURE.md`: the agent proposes changes, the human approves them, and each replaced version is kept in `approved/guides/`.
- **`histos init --add-config`** brings an existing vault to v3 (adds `histos.config.yaml` and `evals/`, touches nothing else).
- `histos status` shows each card's tier and model, and lists the models still waiting for approval.
- `histos validate` also checks the cards' frontmatter, `histos.config.yaml` and `evals/`.
- A complete sample vault in `examples/sample-paper/`, a v3 demo GIF in the README, a logo, and `docs/workflow.md`.
- Scripts: `make_example_vault.py`, `make_demo_gif.py`, `make_logo.py`, `calibrate_tiers.py`, `stress_parallel.py`, `check_links.py`.
- CI: the tests run on Windows and Linux, Python 3.10 and 3.12, on every push and pull request.

### Changed

- **Concurrent agents are safe.** Every command that changes the vault holds an OS file lock (`.histos.lock`) from before it reads to after it saves, so a parent and a subagent working at the same time never overwrite each other's changes; the lock is released by the OS even if a process dies. Every file is written atomically (temp file + replace).
- `histos assign` refuses a card that is already In progress for someone else; `--takeover` takes it over explicitly.
- `AGENTS.md` describes the v3 workflow; `histos.config.yaml`, `evals/`, `PROJECT.md` and `ARCHITECTURE.md` are added to Claude Code's deny list. `init` never overwrites an existing `AGENTS.md`: copy the new one by hand into older vaults.
- The command implementations moved from `cli.py` into `histos/commands/`; the code and its comments are now English throughout.

- `histos --version`; the version now lives only in `histos/__init__.py` (it said `0.1.0` there since v1).
- `histos validate` reports cards whose `.md` file is missing; a missing or malformed card file is a clear error in every command, never a traceback.

### Fixed

- Term conditions now match plurals ("trade-offs" for "trade-off").
- A failed eval no longer repeats its detail twice on the same line.

### Security

Found in the v3 audit (dependency scan, static analysis, manual review of every path and file the CLI touches):

- **A card's file could point outside the vault on Windows.** The schema only forbade `/` in the file name, but a backslash is a separator on Windows too: a hand-edited canvas with `content/..\..\x.md` passed `validate`, and `approve` wrote the draft there. The schema now refuses `/`, `\` and `:`, and every command checks that a card's resolved path is directly inside `content/`.
- **The vault lock file is never followed through a symbolic link** — a symlinked `.histos.lock` would have had its target truncated and overwritten. It's refused, and opened with `O_NOFOLLOW` where available.
- **The desktop app only ever passes folders to `os.startfile`**, which would run a file if given one. (The app inserts all agent-written text with `textContent`, never as HTML, so there was no injection path to it; this is defense in depth.)
- Dependencies: no known vulnerabilities (`pip-audit`).

## [2.1.1] - 2026-10-15

### Added

- `histos context` shows the card's own rejection feedback (`status_note`).

### Changed

- Docs match the code: the cyan "Dependency change request" state and the two duration fields are reserved, nothing sets them yet.

## [2.1.0] - 2026-09-24

### Added

- `histos arrange` re-lays out the whole board on request: dependency columns ordered to minimize crossings, a free corridor wherever an arrow skips a column (no arrow is ever drawn across a card), "Not connected" and "Done" groups, and redundant arrows removed into `implied_dependencies`. The previous layout is saved as `project.canvas.bak`.
- `AGENTS.md` rule: never run `arrange` unless asked.

### Changed

- Arrows always leave a card's right side and enter the next card's left side.
- New cards land next to their dependencies instead of in the first free slot.

### Fixed

- `histos context` no longer crashes on Windows when its output is piped and a card has characters outside cp1252.

## [2.0.0] - 2026-08-20

### Added

- Desktop app (`histos-gui`, downloadable `.exe`) for the human side: pick a vault, start one, a status overview, approve or reject with a plain before/after comparison. Built on `operations.py`, the same code the CLI calls.

### Changed

- Adding, linking or describing a card never moves the cards already on the board.
- Claude Code's deny list also covers `project.canvas` and every registered source file.
- Code, docs and agent templates translated to English; new vaults use `proposals/` and `approved/` (older ones keep their folder names).

### Security

- Dependency scan, path-traversal review, and no `eval`/`pickle`/unsafe YAML anywhere; one risk deliberately left open and documented in the README's Trust model.

## 1.0 - 2026-08-06 (not tagged)

First version: the formal `.canvas` schema, card frontmatter, the CLI (`init`, `add-card`, `link`, `describe`, `assign`, `context`, `propose`, `diff`, `approve`, `reject`, `status`, `validate`) and the agent instructions (`AGENTS.md`/`CLAUDE.md`).

[4.1.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v4.1.0
[4.0.3]: https://github.com/AIAYN-creator/Histos/releases/tag/v4.0.3
[4.0.2]: https://github.com/AIAYN-creator/Histos/releases/tag/v4.0.2
[4.0.1]: https://github.com/AIAYN-creator/Histos/releases/tag/v4.0.1
[4.0.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v4.0.0
[3.5.3]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.5.3
[3.5.2]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.5.2
[3.5.1]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.5.1
[3.5.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.5.0
[3.4.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.4.0
[3.3.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.3.0
[3.2.2]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.2.2
[3.2.1]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.2.1
[3.2.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.2.0
[3.1.2]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.1.2
[3.1.1]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.1.1
[3.1.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.1.0
[3.0.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v3.0.0
[2.1.1]: https://github.com/AIAYN-creator/Histos/releases/tag/v2.1.1
[2.1.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v2.1.0
[2.0.0]: https://github.com/AIAYN-creator/Histos/releases/tag/v2.0.0
