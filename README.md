<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/histos-logo-dark.svg">
    <img src="docs/assets/histos-logo-light.svg" alt="Histos" width="320">
  </picture>
</h1>

<p align="center">
  <b>Your AI agent proposes. You approve.</b><br>
  A project board on Obsidian Canvas for working with AI agents on theses, papers, reports and code,
  where every change waits for your yes.
</p>

<p align="center">
  <a href="https://github.com/AIAYN-creator/Histos/releases/latest">Download</a> ·
  <a href="docs/install.md">Install</a> ·
  <a href="docs/usage.md">Usage</a> ·
  <a href="docs/workflow.md">Workflow</a> ·
  <a href="docs/roadmap.md">Roadmap</a>
</p>

![The v3 cycle on a sample paper: a tier with its reason, a model you approve, a parent and a subagent working two cards, evals filtering a draft, and your review](docs/assets/histos-demo.gif)

<sub>Every line in the terminal is real `histos` output — [`scripts/make_demo_gif.py`](scripts/make_demo_gif.py) runs the commands on a throwaway vault to draw it.</sub>

## Why

Working with an agent on something long goes wrong in quiet ways: it rewrites a chapter you'd already settled, it loses track of what depends on what, and after an afternoon away you can't tell what it changed. Histos puts a board between you and the agent:

- **The plan is visible.** Every piece of work is a card in an Obsidian canvas, with arrows for what depends on what. The color tells you where it stands.
- **Nothing is written without you.** The agent never edits your content: it proposes a draft, and the change only happens when you approve it.
- **Junk is filtered before you see it.** Each draft passes your evals first (no leftover `TODO`, the required sections, nothing edited behind Histos's back).
- **The right model for each card.** Every card gets a tier (`fast`, `exec`, `reasoning`) with the reason, and you approve which model does it — or let a subagent take it with a clean context.
- **Your own estimates, and what decides the end.** Histos learns how long *your* cards take from your own history — never the agent's guess — and draws the critical path on the canvas arrows.
- **Local and agent-agnostic.** A plain folder and a CLI any agent can run (tested with Claude Code and Antigravity; works with Codex, Gemini CLI...). No server, no plugin, no account.

## How it works

```mermaid
flowchart LR
    A[🟪 Backlog] --> B[🟧 Working] --> E{evals}
    E -- pass --> C[🟨 Review] -- you approve --> D[🟩 Done]
    E -. fail .-> B
    C -. you reject .-> A
```

1. **You and the agent plan** the project: it interviews you and pushes back, proposes the brief (`PROJECT.md`), then the whole plan of cards — nothing is created until you approve it.
2. **The agent works a card** — itself or through a subagent — with everything it needs gathered by `histos context`.
3. **It proposes a draft.** The evals run; a failing draft goes back to the agent with the reason.
4. **You review when you can** — `histos diff`, or the desktop app — and approve or reject with feedback.

Because the agent can only propose, you can leave it working through a queue and come back to drafts waiting for you, never to content changed without permission. The full design: [docs/how-it-works.md](docs/how-it-works.md).

| | |
|---|---|
| **The agent does on its own** | interview you, propose the project brief and the plan of cards, pick up work, classify tiers, propose models and drafts |
| **Needs your yes in the conversation** | adding a dependency, the model a card is worked with |
| **Only you** | `approve`, `done`, `reject`, `retry`, `accept-edit`, approving the plan and changes to `PROJECT.md` / `ARCHITECTURE.md`, `arrange` |

How much of this is enforced and how much is a rule the agent follows: [docs/trust-model.md](docs/trust-model.md).

**Yolo mode (v4.0)** goes further when you want it to: you start a session in your terminal and agents build *and* review the whole backlog — the reviewer always a different identity, on another model when there is one — on a separate `yolo` branch, until the backlog is empty or a token budget runs out. Nothing lands on `main`: you read what yolo did and open one pull request. Either your usual agent session walks the loop, or `histos yolo start --run` runs headless CLI workers itself. See [Yolo mode](docs/usage.md#yolo-mode).

## Quick start

```bash
git clone https://github.com/AIAYN-creator/Histos.git
cd Histos && pip install -e .

mkdir ~/my-thesis && cd ~/my-thesis
histos init                 # the board, the folders, the config and the agent's instructions
```

Open that folder in Obsidian (*Open folder as vault*) and `project.canvas` is your board. Then start your agent there and tell it what the project is: the `AGENTS.md` that `init` created teaches it the rest.

Prefer buttons for your side? The desktop app (`histos-gui.exe`, on the [Releases](https://github.com/AIAYN-creator/Histos/releases/latest) page) does reviewing and approving without a terminal. Step-by-step install, including Python and Obsidian: [docs/install.md](docs/install.md).

## The board

| Color | Status | |
|---|---|---|
| 🟪 purple | Backlog | ready to start |
| 🟦 blue | In progress | the agent or a subagent is on it |
| 🟥 red | Blocked | waiting for a card it depends on |
| 🟨 yellow | Pending review | passed the evals, waiting for you |
| cyan | Dependency change request | reserved |
| 🟩 green | Approved | done |
| ice blue | Frozen | set aside for you |
| gray | Discarded | a hypothesis you declared dead |
| off-white | Branch not taken | the plan went the other way |
| pink | Explored | clues: nothing rests on them until you promote them |
| magenta arrow | Critical path | the remaining chain that takes longest — repainted on every change |

The canvas only holds the map — the content lives in `content/<id>.md`, with its metadata as frontmatter Obsidian shows as properties. `histos arrange` re-lays out a messy board when you ask it to:

![A sample Histos board before and after running histos arrange](docs/assets/histos-arrange.gif)

## Documentation

| | |
|---|---|
| [Install](docs/install.md) | Obsidian, Python, the CLI and the desktop app, step by step |
| [Usage](docs/usage.md) | the day-to-day cycle, terminal and desktop app side by side |
| [Workflow](docs/workflow.md) | how to work well with Histos: card size, rhythm, subagents, leaving it alone |
| [How it works](docs/how-it-works.md) | the full design: loops, tiers, models, evals, the board |
| [Commands](docs/cli.md) | every command, the agent's and yours |
| [Vault format](docs/canvas-schema.md) | the canvas, frontmatter, config and evals, with their schemas |
| [Trust model](docs/trust-model.md) | what's enforced, what's convention, and the honest limits |
| [Roadmap](docs/roadmap.md) | what's next, what shipped, future ideas and prior art |
| [Changelog](CHANGELOG.md) | every release in detail |

## Roadmap

| Version | | |
|---|---|---|
| **v3.0** | ✅ shipped | tiers and model approval, subagents, evals, safe concurrency |
| **v3.1** | ✅ shipped | a stricter project interview, plans reviewed as a whole, an event log from day one |
| **v3.2** | ✅ shipped | time estimates from your own history; the critical path drawn on the canvas |
| **v3.2.x** | ✅ shipped | a slimmer `AGENTS.md`, agent estimates for every card, the implementation phase of code cards measured, `histos doctor` |
| **v3.3** | ✅ shipped | project metrics and a final report with a Gantt chart and a PERT; archiving finished work |
| **v3.4** | ✅ shipped | token cost per card, "waiting for you" notifications, `histos undo`, the desktop app catches up |
| **v3.5** | ✅ shipped | other model providers (`--executor`), opt-in per vault with free-tier privacy warnings, measured like any other model |
| **v4.0** | ✅ shipped | yolo mode: agents build *and* review the whole backlog, on a separate branch, until a token budget runs out |
| **v4.1** | ✅ shipped | yolo for research: Histos takes the measurement, not an agent; plan B drawn on the board; exploring that proves nothing until you promote it |
| **v4.2** | 📋 planned | a home server works the queue: an open model on a CPU, 24/7, the vault mirrored to the laptop (the code is in v4.0.3, experimental) |
| **v4.3** | 📋 planned | a phone or email notification when a yolo session stops, with what to look at |
| **v4.4** | 📋 planned | a ladder of models (7B, 14B, frontier), batch review, the desktop app on a remote vault, Gemini as a worker |
| **v4.5** | 📋 planned | long calculations (quantum chemistry first), on top of v4.1's measurements: exclusive workers, numbers with a source |

Details and the ideas beyond: [docs/roadmap.md](docs/roadmap.md).

### Bugs found in v3.1, and how they were fixed

v3.1 was built and then used to plan v3.2, and both turned up bugs. Each fix came with a test that would have caught it:

| Bug | Caught by | Fix |
|---|---|---|
| The desktop app wouldn't start: a circular import, only when `histos.config` was imported first, as the app does | the packaged app's selftest, before release | the import moved inside the function that needs it; a new test imports every module on its own in a fresh interpreter |
| On Linux, recording a decision rewrote a `PROJECT.md` made on Windows with Unix line endings | CI on Linux, before release | `PROJECT.md` is now edited byte for byte, with tests for both line endings on every OS |
| `histos context` showed a decision twice once the agent had carried it into `PROJECT.md` | the end-to-end test of the whole start cycle, before release | decisions already in `PROJECT.md` are left out of the "not yet in PROJECT.md" section |
| Saying yes to a model and approving the card in the same message lost the model: an approved card refused it | using v3.1 to plan v3.2 — **fixed in 3.1.1** | `histos model --approved` now records the model on an approved card that has none yet |

And one gap the v3.2 design work exposed: review time counted the nights you were asleep as hours of reviewing. **3.1.2** adds `histos pause` — the review clock stops in every vault until your next decision. Every release in detail: [CHANGELOG.md](CHANGELOG.md).

## Development

Code in [`src/histos/`](src/histos/), tests in [`tests/`](tests/): `pytest` runs everything, `pytest -m "not slow"` skips the few that start real parallel processes. CI runs on Windows and Linux, Python 3.10 and 3.12. A complete sample vault: [`examples/sample-paper/`](examples/sample-paper/).

Scripts in [`scripts/`](scripts/), none of which touch your vaults: `make_example_vault.py` (rebuilds the sample vault with the real commands), `make_demo_gif.py` / `make_readme_gif.py` / `make_logo.py` (this page's images), `calibrate_tiers.py` (how a tier config would split your cards), `stress_parallel.py` (several agents hammering a throwaway vault) and `check_links.py` (no broken link in the docs).

Contributions welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for setup, conventions, and running checks.

Histos is open source under the [MIT license](LICENSE).
