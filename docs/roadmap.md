# Roadmap

What's coming, what shipped, and the ideas and questions behind it. Every release in detail: [CHANGELOG.md](../CHANGELOG.md).

## Next

### v4.2: a home server works the queue

The code shipped in v4.0.3 as experimental: it has automated tests, but it hasn't run yet against a real llama-server, nor between two machines over ssh. v4.2 is that trial, what it asks for, and the guide.

An old desktop with no GPU, on 24/7, running an open model with llama.cpp: tokens without a quota, at the speed of a CPU. The design, settled in `dec-remote-host`: **move the orchestrator, not the work.** Histos runs `yolo start --run` on the server; the laptop is where the human plans, reviews and merges, and it can be closed or asleep the whole night.

- **One writer of the vault: the server.** Histos commits and pushes the vault after every step, so git is its history, backup and transport, never a database with two writers (`events.jsonl` stays conflict-free). The human and their agent write through `ssh <server> histos ...`; starting yolo still needs `ssh -t` and the vault's name typed in, so no agent can do it. On the laptop the vault is a read-only mirror — [Syncthing](https://syncthing.net/) (send-only on the server, receive-only on the laptop) to watch the canvas move live in Obsidian, git for the history — and a `.histos/remote.json` marker makes every Histos command there refuse to write and point to `ssh`.
- **The local model has no tools: it answers in text.** A multi-turn tool-using agent would crawl on a CPU, and a model that can't run anything is also the safe one. Histos builds a closed context (`cod-context-pack`: the card, the files it names, its dependencies, the previous error, with a size cap) and the model answers with SEARCH/REPLACE edit blocks in `## Output` (`cod-diff-apply`), which small models get right far more often than unified diffs with line numbers. Histos applies them only when each search text matches exactly once, all or none; otherwise the attempt is spent and the feedback says which block failed. The files it is about to change are saved first, so a failed or interrupted attempt is undone without touching git.
- **An `openai-http` worker** (`cod-http-adapter`) for llama-server on `127.0.0.1`: `unmetered`, long timeouts, `--cache-reuse` so the fixed part of the prompt isn't recomputed. The builder and the reviewer each have their own llama-server, both loaded at once: reviews aren't batched. By default it only takes `cod-` cards. The default model is a non-abliterated coder model, picked by measuring on the real machine; an uncensored one is just a card's `approved_model`, nothing new.
- **The oracle is a step of `yolo --run`** (`cod-oracle-eval`), after the evals: a command in `histos.config.yaml` (`oracle:` with `command`, `timeout_sec` and `writable`), so only the human defines it — never a request, never a card. It runs on the card's branch, outside the vault lock. `writable` lists what the model may change: a model that edits a test loses the attempt; a failure's last lines become the next attempt's feedback. The oracle is the one thing that runs model-written code, so the server guide runs it as an unprivileged user with no network (`systemd-run`), a server setting, not a Histos sandbox.
- **Review:** the oracle first, a second local model of another family as reviewer, the human's `yolo` → `main` pull request last. What the server can't get through is parked for a frontier model on the laptop.
- **GitHub locks `main`:** the server pushes with a deploy key, and a repository ruleset lets nobody but the human update `main`.
- **A server guide** (`doc-v420`): building llama.cpp, systemd units, Tailscale, the deploy key, the ruleset, the oracle's user. Realistic numbers for 24 GB of DDR3 without AVX2: a 7B model at a few tokens per second, 5–8 minutes per attempt, small well-cut cards.

### v4.3: end-of-session notifications

For leaving the loop running overnight: if it stops at 1 a.m., hear about it then, not at breakfast. Planned, not built.

v4.0.2 already shows a desktop notification when a session stops, with why; what follows is for when you're not at the computer.

- **One trigger: the `yolo_stopped` event**, which already exists. The loop sends nothing itself; one `dispatch(summary)` reacts to the event, for every real stop reason: `backlog_empty`, `waiting_for_human`, `budget`, `human`, `branch_guard`. A card that gets blocked or runs out of attempts doesn't stop the loop — it's parked and the loop moves on — so it goes in the summary, not in the reason. New: an unexpected exception in the loop itself, recorded as `fatal_error` before the process exits, so it gets a notification too.
- **No spam:** only when the whole session stops, never per retry or parked card. Possibly one extra alert when three cards in a row get parked, since a loop parking everything is spending budget for nothing.
- **Settings in `~/.histos/notify.json`**, outside the vault and the repository like `workers.json`, so someone else's vault can't plant a webhook. The file already holds the desktop notifications' mute; it gains a `channels` list. Secrets (a Gmail app password, a Telegram bot token) are never stored in it: it names the environment variable that holds them.
- **Channels, Python's standard library only:** [ntfy](https://ntfy.sh) for a phone push with no account (anyone who knows a public topic's name can read it, so use a long random topic or a self-hosted ntfy; `detail: "minimal"` sends only the reason and the counts); Gmail over SMTP for a longer, searchable summary; Telegram.
- **Never breaks the session:** with no network, the notification fails quietly, `notify_failed` goes into `events.jsonl`, and neither the state nor git is touched. A 10-second timeout per channel.
- **Readable in ten seconds from a phone:** the stop reason and branch; cards integrated, parked and pending; total time and tokens against the budget; and for the last failed card, its id, outcome, `detail` and the last 15 lines of its output. `events.jsonl` never stores a worker's output, on purpose; v4.0 already keeps the last refused output of each card in `.histos/yolo/rejected/`, and v4.3 would do the same for the last failed run.

### v4.4: the model ladder

- **Escalation:** a 7B model, then a 14B one on what it couldn't do, then parked as `frontier` for the laptop — each rung with its own attempts.
- **Batch review** when the human opens the laptop: the proposals and parked cards of the night, one sitting.
- **The desktop app on a remote vault:** it shows the mirror today, but its approve and reject buttons write locally; they would go over `ssh` instead.
- **Gemini as a worker** through Antigravity CLI (`agy`), whose print mode takes the prompt as an argument: a small wrapper sends it as `stream-json` on stdin and records its usage for `generic-jsonl`.

### v4.5: long calculations

For cards whose result is a computation, not code — quantum chemistry first (Gaussian), but nothing in Histos knows what Gaussian is.

- **On top of v4.1's measurements**, not a second mechanism: a long calculation is a measure card whose command takes hours. The model writes its input from a template a `dec-` card fixed; a fast static check (a parser, RDKit) runs before the long job; a parser turns the output into JSON; and what remains for the model is reading it.
- **Exclusive workers:** a worker can declare `"exclusive": true`, and the host queue runs nothing else on that machine meanwhile, waiting for what's running to finish (stopping llama-server mid-answer would just lose the attempt). Oracles that take hours and survive a `resume`.
- **Numbers with a source:** an eval that checks every figure in a proposal against the results JSON, with its unit. The model never writes a number; it copies one.
- **Outside Histos, in a separate `histos-qc` repository:** the Gaussian wrapper (it stops and restarts llama-server through a polkit rule for that one unit, runs `g09` under `systemd-run`, keeps scratch in `tmpfs` only for small jobs and on the SSD with `MaxDisk` otherwise); input templates; a table of known errors fixed deterministically before any model is asked, with a retry cap and **separate rules for minima and transition states** (a minimum's fix applied to an oscillating TS slides it down to a reactant or product and still ends in `Normal termination`); and a [cclib](https://cclib.github.io/)-based parser that stores values already converted and rounded with their units (Hartree, kcal/mol, cm⁻¹; cclib's own energies are in eV) and checks the expected number of imaginary frequencies — 0 for a minimum, 1 for a TS, whose mode should also follow the reaction coordinate. Checkpoint and scratch files never go into git; logs go compressed or outside it, with their hash.

## Future directions

Ideas for later versions, none committed yet — roughly from most to least likely:

- **A bank of verified examples:** past solved cards retrieved (BM25, standard library) as few-shot examples for the local model, if the data show the same kinds of card coming back.
- **More eval checks**, still deterministic: citation keys that resolve against a `references.bib`, links and images that exist, a maximum length per section, and — opt-in, for code projects — running the project's own test command on a proposal.
- **Permissions for other agents.** Generate the equivalent of the Claude Code deny list for Codex CLI and Gemini CLI from the same rules.
- **An MCP server** exposing the Histos commands as structured tools, so agents call them directly instead of through a shell — clearer for the agent, and a narrower surface than shell access.
- **Project presets:** `histos init --preset thesis|paper|code` with a matching card table template, `histos.config.yaml` terms and evals.
- **The cyan state, for real:** a `histos link --request` that records a dependency change request on the board, for the human to accept, instead of only asking in the conversation.
- **Publishing on PyPI** (`pip install histos-cli`) and desktop app builds for macOS and Linux.
- **A read-only Obsidian plugin** that shows tier, model and eval badges on the canvas cards (Histos keeps writing the native Canvas).
- **Several human reviewers** with roles — who can approve which cards.
- Still open from earlier versions: git as an optional history backend for the content, calendar/date-based scheduling, pulling external context automatically (e.g. Overleaf's `.tex` via its Git integration), `content/` subfolder conventions, and a translated desktop app.

## Shipped

### v4.1.0 ([CHANGELOG](../CHANGELOG.md#410---2026-12-27))

Yolo for research. Iterating until the tests are green is good engineering. Iterating until a result looks right is cheating, and an agent does it without meaning to. In research the plan is a hypothesis too: a night shouldn't be lost because a result changed it. v4.1 tells the two kinds of work apart.

- **Build** is what yolo already does: a card is repeated until its checks pass. For an experiment, the thing to build is the *instrument*, a program that answers `yes`, `no` or `inconclusive`, and it's tested on cases whose answer is known.
- **Measure** is done by Histos, never by an agent. The human approves beforehand the command, the known cases, the real case and what each answer opens. When its turn comes, Histos checks the known cases again and runs the real one once. A `no` closes the card as well as a `yes`. Measuring again needs the human, and no attempt is erased.
- **Explore** is free and proves nothing. With `--allow-replan`, the orchestrator can add cards for what nobody foresaw. They end up pink, and nothing in the plan rests on them until the human promotes them. It can only add: never retire a card nor loosen a dependency.
- **Arrows with a condition** (`if yes`, `if no`, `if inconclusive`) draw plan B on the board from the start. The branch not taken goes off-white and doesn't hold up what comes after both.
- **Only the human declares a hypothesis dead** (`discard`). Agents may freeze a line and go on with the rest.

Known limits: an agent can run the real case on its own while it builds, a bad criterion is still bad once frozen, and a question with no known cases can be explored but not measured.

Left for later: building two independent instruments from the same specification and a third one when they disagree. Until then it's done by hand, with two build cards and a measurement that compares them.

### v4.0.0 ([CHANGELOG](../CHANGELOG.md#400---2026-12-09))

Yolo mode: unattended work from backlog to a branch ready to merge. A major version because it changes the trust model: for the first time someone other than the human approves.

- **Two ways to run it.** `histos yolo start --run`: Histos itself walks the loop and runs workers — headless CLIs such as `claude -p` — so no agent session has to stay open. Without `--run`: you tell your usual agent session (Claude Code, Antigravity…) to work in yolo, and its orchestrator asks `histos yolo next` for the one next action (`build`, `review`, `wait` or `stop`) and hands cards to builder and reviewer subagents. No headless CLI needed.
- **Only a human starts it**, in an interactive terminal, typing the vault's name (`yolo start`, `yolo resume`); `yolo stop` needs no terminal. The human fixes the repository, the budget and the authorized model per tier. Outside a session the v3 rules are unchanged.
- **Two keys for every worker:** `~/.histos/workers.json`, written by the human outside any vault, says *how* a worker runs (an argument list, never a shell line); the vault's `executors.allowed` says *whether* it may. No vault can declare a command. A worker whose tokens can't be measured is refused, unless the human marks it `unmetered` with a reason (an open model on their own hardware).
- **The builder never reviews its own card**, enforced in code: every identity that ever built a card is barred from reviewing it, and with `--run` the review goes to a worker on *another* model whenever one is allowed — if it's busy, the review waits for it. Every approval says who made it (`approved_by: human` or `agent:<reviewer>`), and `status` lists the decision (`dec-`) cards an agent approved so the human reads them before merging.
- **An output contract.** A worker's answer must end with `## Output` and the proposal (or, for a reviewer, a `verdict:`); anything else is recorded as `output_rejected` and spends one of the card's three attempts. Three spent attempts or three rejections park the card for the human, and the loop moves on.
- **Never on `main`.** Each code card is built on a local `<branch>-cards/<card>` branch (git can't hold `yolo` and `yolo/<card>` at once), reviewed against its diff, merged into the session branch with `--no-ff` and the card's trailers, and pushed; card branches are never pushed. Only `src/histos/gitops.py` runs git, from an allowlist, checking the active branch before every merge, commit or push. One code card owns the working tree at a time; decision and doc cards and reviews run in parallel, the former in an empty scratch folder. Yolo never touches `main` nor opens a pull request: the human opens one `yolo` → `main`, and can revert a single card's merge commit.
- **A token budget** is the stop condition: at 90 % no new card starts, at 100 % the session stops. Usage is measured from the workers' own logs; a model without a price stops a USD-only budget rather than counting as free.
- **Stops cleanly, resumes anywhere.** One Ctrl+C lets running workers finish; a second kills them with their child processes. `yolo resume` picks up a stopped or cut session, never discards uncommitted work (it stops for the human instead), hands half-built cards to a fresh builder and retries a pending push.
- **Tested with real processes:** Python scripts as workers on two hosts, interruptions, invalid output and budget stops, with `main` checked untouched in every scenario.

### v3.5.0 ([CHANGELOG](../CHANGELOG.md#350---2026-11-26))

- **Opt-in external executors per vault (`histos.config.yaml`):** `executors` (`enabled: false` by default, `allowed` entries with `name`, optional `provider`, and `pricing_tier: free | paid`), `proposed_executor` / `approved_executor` frontmatter fields, reversible `executor_*` events, and `histos model --executor` / `--proposed-executor` / `--approved-executor` / `--clear-executor`. Histos still never invokes models or APIs itself.
- **Free-tier privacy warning & separate metrics:** warns whenever a `pricing_tier: free` executor is proposed or approved, groups estimates along `(executor, model) -> executor -> model -> global`, adds `"Agent time by executor"` to `histos estimate --coverage`, and includes `### By Executor` in `histos report` (`no data` when unused).
- **Documentation & contributor guide:** documented executor schema and privacy rules in `docs/canvas-schema.md`, `docs/cli.md`, and `docs/usage.md`, and added [CONTRIBUTING.md](../CONTRIBUTING.md).

### v3.4.0 ([CHANGELOG](../CHANGELOG.md#340---2026-11-25))

- **Token usage & USD cost (`src/histos/tokens.py`):** extensible local transcript reader (`ClaudeCodeSource` + opt-in `GenericJsonlSource`) cross-referenced against `events.jsonl` windows, configurable `token_pricing`/`token_logs`, and summaries in `histos status` and `histos report` (clean `no data` without transcripts).
- **Notifications with full muting (`histos notify`):** non-blocking desktop alerts on `Proposal pending review` and exhausted eval attempts, easily muted globally (`histos notify --off`, `$HISTOS_HOME/notify.json`), per-vault (`notifications.enabled: false`), or via `HISTOS_NO_NOTIFY=1`.
- **Atomic rollback (`histos undo`):** reverts the last reversible vault mutation inside `.histos.lock` while logging an append-only `"undone"` event and strictly blocking any rollback of human approvals/rejections.
- **Model-aware estimates & alias normalization:** estimates agent duration per `approved_model` first (falling back `< 5` samples), unifies variants like `'Opus 5.5'` and `'Claude Opus 5.5'` via `normalize_model` + `model_aliases` without mutating raw history, and adds `"Agent time by model"` to `--coverage`.
- **Desktop app v3.4 (`histos-gui`):** exposes `pause`, critical path, estimates, tier/model/evals/tamper status, individual and batch model approval, guides, plans, `retry`, and `accept-edit`.

### v3.3.0 ([CHANGELOG](../CHANGELOG.md#330---2026-11-25))

- **`histos report [--output REPORT.md] [--include-archived]`:** writes a Markdown project report with executive totals, actual-vs-estimated accuracy, rejection rate and eval attempts per tier/model, critical path drift, a native Obsidian [Mermaid](https://mermaid.js.org/) Gantt timeline, and a three-point PERT (`p20`/`p50`/`p80`).
- **Deterministic project metrics (`histos.metrics`):** actual vs. estimated deviations, `p80` coverage, per-tier and per-model rejection/eval stats, and critical chain drift computed straight from `events.jsonl` and frontmatter.
- **Archiving finished work (`histos archive`):** moves eligible Done cards (and internal edges) off `project.canvas` into `archive.canvas` while preserving cross-canvas dependencies (`implied_dependencies`), `content/`, `approved/`, history, and estimates intact.
- **Commit attribution trailers in `AGENTS.md`:** documents keeping the human as sole author (never `Co-Authored-By`) with `Supervised-by:` and `Coordinated-by: Histos` trailers when committing code.

### v3.2.2 ([CHANGELOG](../CHANGELOG.md#322---2026-11-25))

- **`histos doctor [--json]`:** read-only health check covering 11 vault and `$HISTOS_HOME` checks (`vault_valid`, `v3_config`, `agents_md`, `legend`, `unclassified_cards`, `content_untouched`, `in_progress_model`, `done_when_missing`, `project_brief`, `histos_home`, `pause_active`) with exact repair commands.
- **`AGENTS.md` stamp:** the template carries `<!-- histos-template-revision: N -->`, raised only when its text changes, so `doctor` detects stale vault instructions (until 4.0.2 it was the version of Histos).
- **Antigravity workflow documented:** parent wrapper + sibling code repo layout and native `AGENTS.md` discovery verified and added to the docs.

### v3.2.1 ([CHANGELOG](../CHANGELOG.md#321---2026-11-20))

- **A slimmer `AGENTS.md`:** roughly half the words (1779 → ~850), keeping the same rules so every session uses fewer tokens.
- **Agent estimates for cards without a tier:** untiered cards fall back to broader groups across all tiers (`estimates.py`).
- **`histos implement <id>` / `--done`:** records post-approval implementation time on code cards as part of the card's agent time in history and estimates.

### v3.2 ([v3.2.0](https://github.com/AIAYN-creator/Histos/releases/tag/v3.2.0))

Each person trains their own Histos — the first version planned with v3.1's interview and `plan propose`.

- **Estimates from your own history:** the agent's time and your active review time (minus `histos pause`), each grouped its own way, median and 80th percentile, in `histos status` and the card's frontmatter; "no data" until 5 similar cards are closed. `actual_duration_hours` on approval.
- **Measured fairly:** one card at a time per worker, so AFK batches aren't parallel work; three figures per closed card (agent, calendar review, active review).
- **`histos estimate --coverage`:** how close each group is to having enough data.
- **The critical path on the arrows**, in magenta, repainted on every change, never over your own colors; configurable in `histos.config.yaml`.

### v3.1 ([v3.1.0](https://github.com/AIAYN-creator/Histos/releases/tag/v3.1.0))

A stricter start, and history recorded from day one — projects went back and forth because the idea never got across at the start, and the estimates and reports planned next need data that only exists once something records it.

- **The interview:** on an empty vault the agent asks in short rounds, pushes back with reasons and alternatives, and writes a `PROJECT.md` with a required structure — including the project in its own words — that the evals check before it reaches the human.
- **Plans:** `histos plan propose/diff/approve/reject` — the whole card table reviewed as one, with levels and warnings in `plan diff`, a checkable `done_when` per card, and nothing created until it's approved.
- **Decisions:** rejection reasons for plans and guides are kept, dated, in `PROJECT.md`, so no agent proposes the same thing again.
- **Event log:** every change to the vault, from the terminal or the desktop app, recorded in `.histos/events.jsonl` with every status change it caused — the history v3.2 and v3.3 are built from.

### v3 ([v3.0.0](https://github.com/AIAYN-creator/Histos/releases/tag/v3.0.0))

Model routing by tier, subagents with an isolated context, and deterministic evals as a filter before human review — the agent still proposes, the human still approves. Planned, specified and reviewed card by card in a Histos vault.

- **Tiers and model approval:** `classify` (heuristic, explained, calibrated on ~400 real cards), `model --proposed` / `--approved --authorized`, `histos.config.yaml`.
- **Subagents:** `context --for-subagent`, `assign --worker`/`--takeover`, and safe concurrency — an OS file lock around every command that changes the vault, atomic writes, verified by a stress test (8 agents × 20 rounds, nothing lost) — v2.1.1 lost 2–4 of 8 simultaneous `assign`s.
- **Evals:** `evals/` with four checks, run on `propose`, three attempts, `retry`, `eval` as a dry run, results in `diff`.
- **Direct-write detection** with `content_hash`, and `accept-edit` for the human's own edits.
- **Guidance files:** `ARCHITECTURE.md`, and `guide propose/approve/reject` for it and `PROJECT.md`.
- **Upgrading:** `init --add-config` for existing vaults.
- **Polish and audit:** CI on Windows and Linux, the code and its comments in English, `cli.py` split into `commands/`, a sample vault, docs rewritten, and a security and test audit: the Windows path-traversal fix below, the vault lock refusing symbolic links, the desktop app only ever opening folders, and test coverage from 93 % to 97 %.

### v2.1 ([v2.1.0](https://github.com/AIAYN-creator/Histos/releases/tag/v2.1.0), [v2.1.1](https://github.com/AIAYN-creator/Histos/releases/tag/v2.1.1))

- **`histos arrange`.** Born from a real 110-card board that had become unreadable: cards piled up in the first column, arrows frozen pointing up and down, and 643 cases of an arrow drawn across a card. It re-lays out the whole board on request — Sugiyama-style dependency columns, free corridors computed from the exact curve Obsidian draws (643 → 0 on that board, and 0 on every other real vault it was tried on), "Not connected" and "Done" groups, redundant arrows moved into `implied_dependencies`. Around it: arrows always go right side → left side, and new cards land next to their dependencies.
- **v2.1.1.** `histos context` shows the card's own rejection feedback; docs corrected to match the code.

### v2 ([v2.0.0](https://github.com/AIAYN-creator/Histos/releases/tag/v2.0.0))

1. **Desktop app for non-technical use.** A `pywebview` window over `src/histos/operations.py` (a structured, non-printing extraction of the human-facing commands), packaged with PyInstaller (`packaging/histos-gui.spec`). The terminal isn't going anywhere — the desktop app is a second front end onto the same `operations.py`. Screens: pick a project folder (remembered) → offer to start one if it isn't a Histos project yet → a status overview (all 6 states, with the cards waiting for review front and center) → approve/reject with a plain-language before/after comparison. Buttons to open the vault in Obsidian (best-effort — Obsidian's own `open?path=` URI handling has [longstanding](https://forum.obsidian.md/t/starting-obsidian-from-command-line-with-uri-open-path-is-not-working-under-windows/107025) [reliability](https://forum.obsidian.md/t/obsidian-uri-doesnt-work-with-absolute-path-when-running-from-chrome-or-windows-10/73480) issues on Windows) or in the file explorer (always reliable). It doesn't launch or manage agent sessions, so Histos stays agent-agnostic.
2. **Broader sandboxing convention** (tool-level, see the [trust model](trust-model.md)): Claude Code's `permissions.deny` also covers `project.canvas`, and `describe --sources` auto-registers each source's absolute path.
3. **Security hardening pass.** Dependency scan (`pip-audit`, clean), no `subprocess`/`shell=True`/`eval`/`pickle`/unsafe YAML anywhere, the `js_api` bridge reviewed, and one risk deliberately left open — limit 3 in the [trust model](trust-model.md#three-honest-limits). *Correction found in the v3 audit:* this pass stated that the schema's `^content/[^/]+\.md$` kept a card from pointing outside `content/`. On Windows it didn't — a backslash is a separator there too, so a hand-edited canvas could make `approve` write outside the vault. Fixed in 3.0.0.
4. **Stable card layout.** `add-card`, `link` and `describe` never move or resize existing cards; a new card is placed by collision-avoidance.

### v1

- Formal `.canvas` schema with the color and node-type conventions
- Frontmatter in the `.md` files for metadata Obsidian doesn't natively interpret
- Minimal CLI (Python, agent-agnostic): `init`, `add-card`, `link`, `describe`, `assign`, `context`, `propose`, `diff`, `approve`, `reject`, `status`, `validate`
- Non-interactive CLI mode for AFK work — solved: no command uses interactive prompts, no special flag needed
- Agent instructions documenting the schema, color legend, and the two loops' authorization rules — [`AGENTS.md`](../src/histos/templates/AGENTS.md) (single source, agent-agnostic) + `CLAUDE.md` (one line, `@AGENTS.md`), which `histos init` copies into every new vault
- Real-write approval flow via diff before touching a canonical `.md`
- Dogfooding on a real thesis project

## Open questions

- **How much signal the tier heuristics can get from one-line card descriptions.** The calibration shows a reasonable split with visible misses; richer descriptions help, and calibrating from real outcomes (metrics shipped in [v3.3.0](#v330-changelog)) is the likely next step.
- **Project brief format — mostly resolved:** `PROJECT.md` (what) and `ARCHITECTURE.md` (how) change only through `histos guide`, and since v3.1 `PROJECT.md` has a required structure; whether `ARCHITECTURE.md` needs one too is still open.
- **Answering `/resume` from a phone** (Telegram, after v4.3's notifications). Today `yolo start` and `yolo resume` need a terminal and the vault's name, precisely so that nothing but the human at their machine can start yolo; a remote `/resume` would break that, so it first needs a way to authenticate the human (a one-time code, say).
- **Folder structure — partially resolved:** cards live in `content/<id>.md` (see [canvas-schema.md](canvas-schema.md)); additional subfolders like `content/drafts/` remain open.

## Scope and prior art

**What this repo publishes** is the **tool** (CLI, desktop app, vault format, agent instructions, documentation) as an open-source project, with a ready-to-run `.exe` of the desktop app on the [Releases](https://github.com/AIAYN-creator/Histos/releases) page. Git/GitHub is not the version-history backend for each user's project content — that's outside Histos's scope and is each user's own decision.

- **Kanvas (XMihura)** — direct architectural reference. Same pattern but code-oriented: a prompt + Python CLI the agent uses to touch the canvas, plus the `.canvas` itself. No SaaS, no build step, agent-agnostic. Histos started from that pattern for writing projects, and v3 brings it back to code too.
- **claude-canvas (AgriciDaniel)** — reference only for the auto-layout algorithm (`dagre`) and the idea of visual zones/groups. Not the base architecture. Histos's own `histos arrange` ended up in that same family (a Sugiyama-style layered layout), written from scratch in plain Python so it adds no dependency.
- **JSON Canvas spec (jsoncanvas.org)** — the `.canvas` format is the open JSON Canvas standard, not Obsidian-proprietary. Available node types: `text` (embedded markdown), `file` (path to a real vault file), `link` (URL), `group` (a purely geometric container — a node "belongs" to a group only if its coordinates fall inside the group's rectangle; there's no `parent_id` in the data).
