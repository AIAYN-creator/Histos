# Usage guide

For the full design see [how-it-works.md](how-it-works.md); this is a practical "how this actually gets used day to day" guide. For how to organize the work itself — card size, rhythm, when to use subagents — see [workflow.md](workflow.md).

## Install

See [install.md](install.md) — covers the terminal tool, the desktop app, or both.

## Terminal or desktop app — your choice

Histos has two front ends for the parts you do yourself, and they're genuinely interchangeable: both call the exact same code underneath (`operations.py`), so approving a card from the app and running `histos approve` do the identical thing to your project. Pick whichever you're more comfortable with, switch anytime, even mix them.

| What | Terminal | Desktop app |
|---|---|---|
| Set up a new project | `histos init` | Choose the folder → **Start project here** |
| See where things stand | `histos status` | The overview screen |
| Review a proposal | `histos diff <id>` | Click the card under "Proposal pending review" |
| Accept it | `histos approve <id>` | **Approve** |
| Send it back | `histos reject <id> --feedback "..."` | **Reject** (same optional feedback) |
| Open the board in Obsidian | (open Obsidian yourself) | **Open in Obsidian**, or **Show folder** if that doesn't work — Obsidian's own folder links are unreliable on Windows |
| Tidy up the whole board | `histos arrange` | — |
| Bring an older vault to v3 | `histos init --add-config` | — |
| Give a card more attempts after failed evals | `histos retry <id>` | **Retry** button on the card |
| Accept your own hand edits to a card | `histos accept-edit <id>` | **Accept edit** button on the card |
| Approve proposed models (single or queue) | `histos model <id> --approved "..." --authorized` | **Approve** / **Approve all proposed** in the models panel |
| Accept or refuse a change to `PROJECT.md`/`ARCHITECTURE.md` | `histos guide approve/reject <file>` | **Guides** panel (diff + Approve / Reject) |
| Accept or refuse a proposed `plan.yaml` | `histos plan approve/reject` | **Plan** panel (table, warnings + Approve / Reject) |
| Pause the review clock across all vaults | `histos pause` | **Pause reviewing** toggle |
| Undo the last reversible command | `histos undo` | — |
| Desktop notifications | `histos notify [--on \| --off \| --status]` | — |

The desktop app covers your entire review workflow — including estimates, the critical path, card tiers/models/evals, batch model approval, guides, plans, `pause`, `retry`, and `accept-edit` — while `arrange`, `init --add-config`, `undo`, and `notify` live in the terminal. Everything else (`add-card`, `link`, `describe`, `assign`, `classify`, `model --proposed`, `context`, `eval`, `propose`, `guide propose`, `validate`) is what the agent runs on your behalf.

## Starting a project

1. **Create a new folder** for the project, separate from any existing vault — e.g. `C:\Users\you\Projects\MyProject`.

2. **Set up the vault**, *before* opening the agent — terminal or desktop app, same result:

   ```bash
   cd /path/to/your/project
   histos init
   ```

   Or in the desktop app: open it, choose this folder, click **Start project here**.

   Either way, this creates `project.canvas` (with the color legend already in place), `content/`, the agent instructions (`AGENTS.md`, `CLAUDE.md`), `histos.config.yaml` and an `evals/` folder. Order matters: until these files exist, a new agent has no way of knowing this is a Histos project.

3. **Open that same folder as a vault in Obsidian** — Canvas is a native feature, no plugin needed — and you'll see the board with the legend at the top. **Important:** the folder you open has to be exactly the one containing `project.canvas`, never one above it — otherwise Obsidian can't find the cards' `.md` files and you'll see them as "Create new note" instead of with content.

4. **Open a new agent session** (a different window/conversation) with that folder as the working directory. Claude Code loads `CLAUDE.md` automatically on startup (which imports `AGENTS.md`), and Antigravity discovers `AGENTS.md` natively — you don't need to explain anything about Histos to either. If you use a parent wrapper folder as the workspace for a sandboxed agent (see [workflow.md](workflow.md#5-code-projects-the-repository-lives-next-to-the-vault)), still open only the vault folder in Obsidian and tell the agent where `AGENTS.md` lives if it starts in the parent directory.

5. **Tell it what the project is about**, in your own words — "I want to organize my thesis on X." The agent then interviews you (`AGENTS.md` tells it how): questions in short rounds, then its objections and alternatives, each with a reason. Answer them; it's how the idea gets across.

6. **Review the brief.** The agent proposes `PROJECT.md` — goal, deliverable, audience, what it's *not*, when it's done, constraints, its own "what I understood" and "what I'd change and why", and decisions. The evals refuse a brief missing any of these before you see it.

   ```bash
   histos guide diff PROJECT.md                     # what it would write
   histos guide approve PROJECT.md                  # or: histos guide reject PROJECT.md --feedback "..."
   ```

7. **Review the plan.** Once the brief is approved, the agent proposes every card at once:

   ```bash
   histos plan diff                                 # the cards, what runs in parallel, warnings
   histos plan approve                              # creates them all -- or: histos plan reject --feedback "..."
   ```

   A rejection's `--feedback` is written into `PROJECT.md`'s decisions, so it isn't proposed again. Nothing is on the board until `plan approve`.

8. **Refresh Obsidian (`Ctrl+R`) after the cards are created.** The canvas gets edited from outside Obsidian, and Obsidian doesn't always notice on its own that `project.canvas` changed while you had it open.

## Reading the board

Each card's color is its status — the same colors and meaning whether you're looking at the canvas in Obsidian or at the desktop app's overview screen:

| Color | Status |
|---|---|
| purple | Backlog — ready to start |
| blue | In progress |
| red | Blocked (recalculates itself, don't touch it by hand) |
| yellow | Proposal pending review — **your turn to review** |
| cyan | Dependency change request — reserved: no command sets it yet |
| green | Approved |
| ice blue | Frozen — set aside for you, with the reason in its `status_note` |
| gray | Discarded — a hypothesis you declared dead |
| off-white | Branch not taken — the plan went the other way (recalculates itself) |
| pink | Explored — done, but it proves nothing until you promote it |

When you see a yellow card, it's your turn. When the agent needs a new dependency between cards, it doesn't color anything: it asks you in the conversation, and only adds it once you say yes.

`histos status` lists the same thing in the terminal, plus each card's tier and model and who's working it:

```
In progress (1)
  - intro [sub-intro]  (content/intro.md)  {fast · Haiku 5.5}  -- Motivate the problem and state the contributions
Proposal pending review (1)
  - related  (content/related.md)  {reasoning · Opus 5.5}  -- Compare the three main approaches and their trade-offs
...
Tiers: fast 2 · exec 0 · reasoning 1 · unclassified 2
Waiting for your model approval: method (fast, proposed Sonnet 5.5)
```

`[sub-intro]` is the card's worker (here, a subagent); `{fast · Haiku 5.5}` its tier and approved model; `proposed Sonnet 5.5?` a model the agent proposed that you haven't approved yet.

## The day-to-day cycle

1. **You say which card(s) to work on.** The agent assigns them (`histos assign`).
2. **It classifies each one** (`histos classify`): a tier — `fast`, `exec` or `reasoning` — with the reason, from the card's description, dependencies and sources.
3. **It proposes a model with that reason**, e.g. *"I'll do cap3 with Sonnet 5.5 (tier exec: it has code blocks)"*. You say yes, or pick another; it records your answer.
4. **It does the card itself or hands it to a subagent** (see [Subagents](#subagents)).
5. **It proposes the result** (`histos propose`). The evals run first: if the draft fails one — a leftover `TODO`, too short — the card stays blue and the agent fixes it and tries again, three times at most. Only a draft that passes turns the card **yellow**. **It hasn't touched the real `.md` yet.**
6. **You review it** — `histos diff <id>` shows which evals it passed and in which attempt, then the text diff; or open `proposals/<id>.md` in Obsidian like any other note (you can even tweak it before approving). In the desktop app, click the card for a plain before/after comparison.
7. **You decide.** `histos approve <id>` (or **Approve**) writes the real `.md` and archives the approved draft in `approved/<id>.md`. `histos reject <id> --feedback "what it's missing"` (or **Reject**) discards it, and the agent gets your feedback the next time it runs `histos context` on that card.

(Vaults created before Histos's English rename use `propuestas/`/`aprobados/` instead of `proposals/`/`approved/` — same folders, same behavior, just the old names. `histos` detects whichever one your vault already has and keeps using it.)

## Tasks you do yourself

Running a column in the lab leaves no document to propose. Assign the card to yourself and close it when you're done:

```bash
histos assign lab-column --by human
# ... run the column ...
histos done lab-column --note "Fractions 12-18, 340 mg" --hours 2.5
```

`done` shows the card and asks you to type its name, so it needs a real terminal: an agent can't close a card this way by accident. The note goes into the card under `## Done (date)`, the card turns green and whatever depended on it is unblocked. It can't be undone.

It only takes cards assigned with `--by human` that no agent has worked, and never during a yolo session. The hours are the ones you give: a column running overnight isn't a night of work, so without `--hours` Histos says "no data". `status`, `estimate --coverage` and `report` show these tasks as `human`, apart from the agents' figures, and no tokens are counted for them.

## What the tokens cost

`status` and `report` show what the tokens would have cost through the API. With a subscription it isn't what you pay, only a way to compare. Histos knows the prices of the Claude models; for newer ones, or Gemini and OpenAI, download the public list that [LiteLLM](https://github.com/BerriAI/litellm) keeps:

```bash
histos prices update   # downloads it, shows what changes and asks you to confirm
histos prices          # the prices in force, without the network
```

It is the only command that uses the network, and the request carries nothing about you or your project. If the download fails or looks wrong, nothing changes. `histos doctor` reminds you after 60 days. Your own rates go in `token_pricing` and always win.

A `~` before the cost means part of it was assumed: a message from before the first price you downloaded, a transcript that doesn't say which kind of cache it wrote to, or a rate nobody published.

## Desktop notifications

Histos triggers non-blocking desktop notifications when:
- A card passes evals and transitions to **Proposal pending review** (`<card_id> ready for review`).
- A card fails evals and exhausts its attempts (`attempt >= 3`, `<card_id> exhausted eval attempts (needs retry)`).

If you find pop-ups distracting, you can mute notifications at any level:

1. **Globally across all vaults:**
   ```bash
   histos notify --off    # mute notifications
   histos notify --on     # re-enable notifications
   histos notify          # show current status (or: histos notify --status)
   ```
   This writes persistent state to `~/.histos/notify.json`.

2. **Via environment variable:**
   Set `HISTOS_NO_NOTIFY=1` (or `true`, `yes`, `on`) in your shell to suppress all notifications without altering configuration.

3. **Per vault in `histos.config.yaml`:**
   ```yaml
   notifications:
     enabled: false
   ```

## Tiers and models

A **tier** is how demanding a card looks: `fast` (short, simple, little context), `exec` (the normal case, and the default), `reasoning` (decisions, design, debugging, synthesis, or a lot of context). `histos classify` explains every rule it checked:

```
method -> fast
  reasoning (any): no match -- no architecture terms; no debugging terms; no multi-step wording; token_count = 81
  exec (any): no match -- no code blocks; no file operations terms
  fast (all): match -- token_count = 81; dependency_count = 1; no code blocks; no file operations terms
```

Histos never picks the model: the agent translates the tier to a model of its platform and proposes it, and **you approve it**, like a dependency. For Claude Code, `AGENTS.md` suggests fast → Haiku 5.5, exec → Sonnet 5.5, reasoning → Opus 5.5 — change that table in `AGENTS.md` if you prefer others.

The tier is a suggestion with its reason, not a verdict — with one-line descriptions the heuristics have little to go on, so read the reason and overrule it freely. Richer descriptions give better tiers. The rules live in `histos.config.yaml` ([format](canvas-schema.md#histosconfigyaml)); only you edit it.

**Opt-in external executors (v3.5):** by default Histos tracks models without distinguishing which external CLI or runner produced the work. If you want separate estimates and `### By Executor` metrics (e.g. comparing `claude-code` vs `gemini-cli`), opt in under `executors:` in `histos.config.yaml` and pass `--executor <name>` (or `--proposed-executor` / `--approved-executor`) to `histos model`. **Privacy note:** entries marked `pricing_tier: free` trigger a CLI warning every time they are proposed or approved — free plans may train on your vault/repo contents, so keep them off private vaults.

## Evals

Evals are a filter that runs before a draft reaches you — they catch obvious junk, you still review everything that passes. A new vault comes with two active ones, in `evals/basics.yaml`:

- **`no_direct_writes`** — nothing changed `content/` behind Histos's back. It also fires if *you* edit a card's text by hand in Obsidian: that's fine, run `histos accept-edit <id>` and it accepts your version.
- **`no_placeholders`** — no leftover `TODO`, `TBD`, `lorem ipsum`, `[...]`.

`evals/examples.yaml` has two more, switched off because they depend on the project: a word minimum and required headings. Uncomment and adjust them when you want them; `only: ["cap*"]` / `except: ["cod-*"]` aim an eval at some cards only. The format and every check: [canvas-schema.md](canvas-schema.md#evals).

When a card has failed its evals three times in a row, the agent stops trying and leaves it blue, with the reasons in its frontmatter (`eval_results`). Look at them: either the draft needs your input, or an eval is too strict. `histos retry <id>` gives it three more attempts.

The agent can't edit `evals/` or `histos.config.yaml` — it would be grading its own homework.

## Subagents

A **subagent** is a second agent session the main one (the "parent") starts for a single card, with a clean context: it gets only `histos context <id> --for-subagent` — the rules, the card, its approved dependencies, `PROJECT.md`/`ARCHITECTURE.md`, and the approved model — and it proposes its draft itself. The parent only gets back a short summary, so its own context stays free for coordinating with you.

The agent uses one when a card is self-contained (nothing to ask you while it's worked), has no open decision, and is worth it (large, or able to run while the parent does another card) — at most two at a time, each on its own card. Decision cards stay with the parent, worked with you. In `status`, `[parent]` or `[sub-cap3]` after a card says who has it.

If a subagent dies halfway, its card stays blue under its name; `histos assign <id> --worker parent --takeover` hands it back — the agent only does that when you tell it to.

## PROJECT.md and ARCHITECTURE.md

The agent never edits them directly. When it thinks one should change, it proposes the whole new version with `histos guide propose`, and tells you. `histos status` shows "Guides pending review"; then:

```bash
histos guide diff PROJECT.md       # what would change
histos guide approve PROJECT.md    # write it; the previous version goes to approved/guides/
histos guide reject PROJECT.md --feedback "keep the scope as it is"
```

The evals check proposed guides too: a `PROJECT.md` missing a required section, or with an empty "What I understood", never reaches you ([details](canvas-schema.md#evals)). Rejecting with `--feedback` — a guide or a plan — writes your reason into `PROJECT.md`'s decisions section, dated, and keeps the previous version in `approved/guides/` ([details](canvas-schema.md#guidance-files)).

## The event log

Every command that changes the vault records what it did in `.histos/events.jsonl`: who, when, which card, and every status change it caused — including how long cards wait for your review. It's the history the estimates and the critical path below are built from, and it starts collecting from day one. It never leaves your machine. Format: [canvas-schema.md](canvas-schema.md#event-log).

**When you're away, `histos pause`.** Going to sleep, off to something else, leaving the agent an AFK queue: run it once, from any vault. Until your next decision — `approve`, `reject`, `retry`, a guide's or a plan's approve/reject, `arrange`, or the same from the desktop app — the time cards spend waiting for your review isn't counted as review time, in any vault. There's no resume command: deciding something means you're back. The agent keeps working meanwhile, and its own time keeps counting. `histos status` shows when you're paused.

## Estimates and the critical path

Histos learns how long *your* cards take from *your* closed cards — all your vaults, nothing shared, never the agent's guess. Each open card gets two estimates in `histos status`:

```
  - cod-camino  (content/cod-camino.md)  {exec · Sonnet 5.5 · agent ~25 min (≤50 min) · review ~3 h (≤1 d)}
  - doc-v32     (content/doc-v32.md)     {unclassified · review ~3 h (≤1 d)}
  - dec-x       (content/dec-x.md)       {reasoning · agent no data (3 more needed) · review ~3 h (≤1 d)}
```

- **agent** is the agent's working time, **review** the time the card waits for you — your *active* time, without the hours you were paused. The first figure is the usual one (the median), the one in brackets the "if it goes badly" (4 of 5 similar cards finished within it).
- **no data (N more needed)**: fewer than 5 similar closed cards yet. It fills in by itself as you approve cards. **unclassified**: the card has no tier yet, so there's no agent estimate (`histos classify` happens right before it's worked).
- The same figures go into each card's frontmatter (`estimate`, `estimated_duration_hours`), which Obsidian shows as properties; on approval, `actual_duration_hours` gets what it really took.

**How far along is the data?** `histos estimate --coverage` lists, for every group of similar cards, how many closed cards it has and how many it still needs — and how many of your open cards would get an estimate right now. It only reads.

**A card forgotten overnight doesn't spoil the estimates.** Histos compares each closed card's agent time with its estimate, and leaves out of the medians and percentiles the ones over 3.5 median absolute deviations (MAD) from the usual. It needs at least 20 closed cards with an estimate, and a card without one is never left out. `histos estimate --coverage` and `histos report` list what was left out and why, the project's totals still count it, and `--include-outliers` puts it back. The log never changes.

**The critical path** is the remaining chain of cards that takes longest: if any card on it slips, the end slips. `histos status` names it on its last line —

```
Critical path (~6 h · 2 cards): cod-a -> cod-b
```

— and the canvas draws it as **magenta arrows**, repainted after every command that changes the board. With no history yet it's simply the longest chain of cards (`3 cards, no estimates yet`). Histos only ever paints arrows that have no color: one you colored yourself is never touched, and if you recolor a magenta one it becomes yours. In `histos.config.yaml`:

```yaml
critical_path:
  enabled: true          # false removes Histos's colors and stops painting
  color: "#E83E8C"
  review: active         # or calendar: count review waits with the nights included
```

## Keeping the board tidy

**Nothing on the board moves on its own.** Approving a card only changes its color (and turns the cards that were waiting on it from red to purple). A new card lands one column to the right of its dependencies, at their height, without pushing anything else. Cards you dragged somewhere by hand stay exactly there. So as weeks go by, the board slowly drifts out of shape.

When that happens — or simply after a batch of approvals — tidy it up from the vault folder:

```bash
histos arrange
```

Then reload the canvas in Obsidian (`Ctrl+R`). What it does:

- **Columns by dependency**, left to right, with related cards next to each other so arrows cross as little as possible.
- **No arrow across a card:** wherever an arrow skips over a column, the cards in that column make room for it.
- **"Not connected" group:** cards with no arrows at all, in or out — often ideas for later, or a dependency nobody linked yet (worth a look).
- **"Done" group:** approved cards where everything that depends on them is approved too — finished history, out of the way of the active work.
- **Redundant arrows removed:** if a card depends on A both directly and through B, the direct arrow to A goes. Nothing is lost: the card keeps A in its `implied_dependencies`, and `histos context` still hands A to the agent.

Two switches, both on by default: `--no-set-aside-done` keeps finished cards among the rest, `--no-prune-redundant` keeps every arrow.

It's the only command that moves cards that already exist, including the ones you placed by hand — that's why it only ever runs when you ask. The previous layout is saved as `project.canvas.bak`: to undo, close the canvas in Obsidian and put the `.bak` back in place of `project.canvas`. It only keeps the layout from just before the *last* `arrange`.

To move finished cards from a completed phase off `project.canvas` into `archive.canvas` without losing history or estimates, run `histos archive --all-done` (or `histos archive <id>...`; pass `--dry-run` to preview first).

To write a Markdown project summary (`REPORT.md` — executive metrics, actual-vs-estimated accuracy, rejection/eval breakdowns, critical path drift, a Mermaid Gantt timeline, and a 3-point PERT for open work), run `histos report` (pass `--output <file>` for another relative path or `--include-archived` to include archived cards).

## Why it's safe to leave it working unsupervised

The agent can **never** write to `content/*.md` without going through `propose`/`approve`, can **never** touch the dependency graph or settle a model without your yes in the conversation (rules in `AGENTS.md`, backed by the `--authorized` flag), and its drafts go through the evals before they reach you.

Before you leave, let it get the queue ready: classify the cards, propose their models, and approve them all at once. `histos status` should show nothing under "Waiting for your model approval". While you're away it only works cards with an approved model. What you find when you get back:

- yellow cards that passed the evals, waiting for you;
- blue cards that used up their three attempts, with the reasons in `eval_results`;
- untouched cards that had no approved model;

— never content written without your permission, never a model you didn't approve. Several agents (a parent and its subagents) can work at once: every command that changes the vault holds a lock, so nobody overwrites anybody.

How much of this is enforced and how much is convention: see the [trust model](trust-model.md).

## Yolo mode

Yolo (v4.0) lets agents build *and* review the whole backlog without you, on a separate branch of your code repository, until the backlog is empty or a token budget runs out. You start it, you read what it did, you merge it. The rules it follows: [trust model](trust-model.md).

There are two ways to run it, and only the second needs anything installed:

- **Your agent session walks it** (no `--run`). Start the session in your terminal declaring its identities, then tell your usual agent (Claude Code, Antigravity…) to work in yolo. It asks `histos yolo next --as <id>` for the one next action and hands cards to its builder and reviewer subagents; reviewers decide with `histos yolo review`. The session has to stay open.
- **Histos walks it** (`--run`). Histos runs headless CLI workers itself, one process per card, so you can close everything and leave it overnight. That needs each CLI installed and signed in on this machine (Claude Code's `claude`, for instance — the same subscription as the desktop app). Gemini with a personal Google account now goes through Antigravity CLI (`agy`), whose print mode takes the prompt as an argument rather than on stdin; it needs a small wrapper that isn't part of v4.0 yet.

### 1. Tell Histos how to run each worker

`~/.histos/workers.json` — in your user folder, never in a vault, written only by you:

```json
{
  "version": 1,
  "workers": [
    {
      "name": "claude",
      "type": "cli-headless",
      "command": ["claude", "-p"],
      "models": ["Opus 5.5"],
      "max_concurrency": 1,
      "timeout_sec": 1800,
      "host": "laptop",
      "token_source": {"kind": "claude-code"}
    }
  ]
}
```

`command` is an argument list, never a shell line; the prompt arrives on stdin. Check your CLI's own `--help` for its non-interactive flags. Each worker needs a way to measure its tokens: `claude-code` reads Claude Code's transcripts, `generic-jsonl` reads a usage log you point it to (for a CLI with no transcripts, a small wrapper script can write one), and `unmetered` — with a `reason` — is for an open model on your own hardware. A worker that can't be measured and isn't `unmetered` is refused. The full format: [canvas-schema.md](canvas-schema.md). `histos doctor` checks the file.

### 2. Allow them in the vault

The same names under `executors.allowed` in `histos.config.yaml`, with `enabled: true`. Both keys are needed: `workers.json` says *how*, the vault says *whether*. Allow at least two workers on different models, so a card is never reviewed by the model that built it.

### 3. Start it

```
histos yolo start --run --repo ../app --budget-tokens 2000000 --model reasoning="Opus 5.5"
```

In a real terminal: it asks you to type the vault's name, so no agent can start one by accident. `--branch` picks the branch (default `yolo`, never `main` or `master`), `--budget-usd` a cost limit, `--reserve-pct` when to stop taking new cards (default: with 10 % left). Without `--run`, declare `--orchestrator`, `--builder` and `--reviewer` instead.

`--reviewer-model "Opus 5.5"` fixes the model that reviews. With `--run`, only workers that can be asked for that model review: those with `{model}` in their command ([canvas-schema.md](canvas-schema.md)) or with a single model. Without `--run`, `yolo next` tells the orchestrator which one to use, and it's up to the orchestrator to do it. Each decision records the model and whether Histos requested it or it was only declared.

`--until 07:00` is a time limit: the first 07:00 after the session starts, or `"2026-12-25 07:00"`. Past it no new card is handed out, and once nothing is under way the session stops (`deadline`); `histos yolo resume` needs a new `--until`, or `--no-until`. **It isn't when everything ends:** a card under way may still need its three attempts, its reviews and its corrections, and that can take hours.

`--at 23:30` starts later. You confirm now, and **this terminal waits**: closing it, Ctrl+C or `histos yolo stop` cancels it. Until then there is no session, so nothing can be approved, and `histos yolo status` says what's scheduled. At that time every check runs again and the session starts from the repository as it is then; if something fails (uncommitted changes, for example), it doesn't start and you get a notification. A review pause doesn't stop it. On Windows it keeps the computer from sleeping while it waits, but not if you close the lid; if it wakes up more than 30 minutes late, it doesn't start.

Without `--run`, open your agent first and have it run `histos yolo wait-start` in the background: it blocks until the session starts, without spending tokens on asking. The waiting terminal's command ends there, and from then on nothing keeps the computer awake.

### 4. Follow it, stop it, pick it up

- `histos yolo status`, from any terminal: cards, budget, branch, what's running right now. Once the session has stopped, its summary: why it stopped, time running, tokens, cards approved and parked, rejections and what's left. It keeps showing the last session until you start another.
- **A desktop notification** when the session stops, with why and how many cards were approved and parked. `histos notify --off` mutes it, like the rest.
- **What the budget counts:** with `--run`, the tokens of the workers' own runs, read from their logs (for Claude Code, only the transcripts of sessions that ran in the repository or in a yolo scratch folder, so your other Claude sessions don't count). Cache reads count as tokens like any other: a CLI agent re-reads its whole context on every turn, so a small card can take a few hundred thousand tokens. Without `--run`, Claude Code counts for the sessions opened in the vault or in the repository, plus any other session from which one of the yolo identities asks for work, takes a card or reviews one. Your other projects don't count, and neither does a conversation you follow the session from, as long as it's opened somewhere else and doesn't take part.
- **Ctrl+C** once: running workers finish, then it stops. Twice: they're killed, child processes included. `histos yolo stop` stops it from another terminal; `--finish` closes it for good.
- `histos yolo resume` (a terminal again) picks up a stopped or cut session, after a dead battery too. It never throws away uncommitted work: if a card branch has some, it stops and leaves the decision to you. Raise the budget with `--budget-tokens`.

### On another computer

If yolo runs on a server, `sync: {git: true}` in the vault's `histos.config.yaml` commits and pushes the vault after each step, and your laptop can have a copy that only reads: you see the board there, and Histos gives you the `ssh` command for everything that writes. [`canvas-schema.md`](canvas-schema.md) has the details of `sync` and `.histos/remote.json`.

### 5. Before you merge

- **The decision cards** (`dec-`) an agent approved: `histos yolo status` lists them apart. Read them first: they shape everything after.
- **The branch:** one merge commit per code card, with its trailers (`Reviewed-by: agent:…`). Open one pull request `yolo` → `main` and review it like any other.
- **A card you don't want:** `git revert -m 1 <its merge commit>` on the yolo branch before merging.

### Parked cards

When agents have nothing left to do, the session closes for one of two reasons: `backlog_empty`, every card is approved; or `waiting_for_human`, there are cards left but they wait for you: a parked one, the ones it blocks, or a proposal to review. `yolo next` lists them. Once you've dealt with them, start a new session for the rest.

A card yolo couldn't finish — three spent attempts, three rejections, or a change only you can make (a guide, the config, the evals, the plan) — goes back to Backlog with a `status_note` saying why, and the session leaves it alone. Its card branch is kept. Fix what it needed (`histos describe`, a guide change) and work it normally, or leave it for your next session.

A proposal that got no valid review in three tries (the reviewer's run failed, or its answer had no readable verdict) stays in **Proposal pending review** for you to review yourself; its work is on its card branch, which yolo didn't merge. Why an output was refused: `.histos/yolo/rejected/`.

### Yolo for research

Repeating until the tests pass is good engineering. Repeating until a result looks right is cheating, and an agent does it without meaning to: it changes a threshold, drops a point, calls the bad result a bug. So yolo treats three kinds of card differently.

| | Who | How many times | What it leaves |
|---|---|---|---|
| **Build** | agents | until the checks pass | code: also the *instrument*, the program that answers a question |
| **Measure** | Histos, no agent | once | `yes`, `no` or `inconclusive`: all three close the card |
| **Explore** | agents | as many as they like | clues: nothing rests on them until you promote them |

**Before the night**, with your agent:

1. Cut the experiment in cards: one that builds the instrument (`cod-gap`), one that measures (`med-gap`), and what follows each answer. Draw plan B from the start: `if: {med-gap: "no"}` in the plan, or `histos link cod-other --depends-on med-gap --if no`. Decide too what `inconclusive` opens.
2. The agent proposes the measurement with `histos measure propose med-gap --file spec.yaml`: the command, cases whose answer is already known (at least one that must say yes and one that must say no) and the real case. The format: [canvas-schema.md](canvas-schema.md#measurements).
3. You read it and freeze it: `histos measure approve med-gap`. It shows what each answer opens. Spend your time here: it's the only moment when nobody knows the result.
4. Leave the verdict on the hypothesis as a card of its own that nothing depends on, and list it in `human_only`. It waits for you in the morning and holds nothing up.

`yolo start` names the measurements you haven't approved: the session will stop there.

**During the night**, agents build the instrument against the known cases. When it's committed, Histos runs the known cases again and the real one once, writes what came out in the card, and goes on by the branch it opens. The other branch turns off-white and doesn't hold up what comes after both. If the instrument fails a known case, or gives no answer, the card freezes and the rest of the plan goes on.

**In the morning**, `histos yolo status` lists what each measurement answered. You sign the verdict, `histos discard` a hypothesis that is dead, or `histos reopen med-gap --reason "..."` to measure once more. Every measurement stays in the card, with its commit: a second one never hides the first.

**What nobody foresaw.** `histos yolo start --allow-replan` (without `--run`) lets the orchestrator add cards that explore, 20 per session at most (`--allow-replan 40` for more), always with a reason. They end up pink, and the plan doesn't rest on them until you run `histos promote`. It can only add: never retire a card, loosen a dependency or get round a check. A line that makes no sense any more it can `freeze`, for you to decide.

**An important result, twice.** Have two cards build the instrument from the same description without seeing each other's code, ideally on two models, and a measurement whose program compares them and prints `inconclusive` when they disagree.

**What this doesn't solve:**

- An agent can run the real case on its own while it builds. The instructions forbid it and the reviewer sees the code, but nothing stops it. What it can't do is choose which run counts.
- A bad criterion stays bad once frozen, and known cases that are too easy let a bad instrument through. Pick some near the threshold.
- An instrument can recognise the known cases instead of measuring them. Read its code before you trust a surprising result.
- A question with no known cases can be explored, not measured.

### Cards only you approve

List them in `histos.config.yaml`: `human_only: ["dec-*", "pru-t3-2-*"]`. Yolo builds them, then leaves the proposal in **Proposal pending review** for you and goes on with the rest. You can approve one while the session runs:

- **Without `--run`**, the cards that depend on it continue at once.
- **With `--run`**, a code card's work is on its own branch, and approving it doesn't merge it. The cards that depend on it wait until you do, so they aren't built without that code. `histos yolo status` names the branch. Stop the session first (`histos yolo stop`), since it uses that working tree; then, on the yolo branch, `git merge --no-ff yolo-cards/<card>` and `histos yolo resume`. If the session had already closed, merge it before starting the next one on the same branch.

## Upgrading a vault from v2

```bash
histos init --add-config
```

adds `histos.config.yaml` and `evals/` (and `evals/guides.yaml` to an `evals/` folder you already have) and touches nothing else. `init` never overwrites an existing `AGENTS.md`, so copy the new one over the old one by hand — from [`src/histos/templates/AGENTS.md`](../src/histos/templates/AGENTS.md) — or the agent won't know about tiers, models, evals, the interview or plans. Cards created before v3 have no `content_hash`; `content_untouched` compares them with their approved copy instead, so nothing breaks.

## Other useful commands

These are what the agent runs for itself — terminal/agent-only:

- `histos describe <id> [--text "..."] [--sources path1 path2 ...]` — sets or changes a card's description and/or its list of external reference files (`.txt`, `.md`, `.tex`, `.docx` — e.g. the Word doc with your bibliography). Paths can be anywhere on disk. `--sources` replaces the whole list. It doesn't touch content, so it doesn't need approval.
- `histos context <id>` — bundles into one block of text: the card's description, tier and model, sources and your rejection feedback; the same for each dependency (plus its approved content), including the ones `arrange` stopped drawing; and `PROJECT.md`/`ARCHITECTURE.md`. `--for-subagent` wraps it in a brief for a subagent.
- `histos eval <id> --file <draft>` — runs the evals on a draft without proposing it, so the agent can check its work without spending an attempt. `histos eval PROJECT.md --file <draft>` does the same for a guide.
- `histos add-card <id> --title "..." --done-when "..."` — a single card outside a plan, with a checkable criterion for when it's done.
- `histos link <id> --depends-on ID [ID...] --authorized` — for a dependency discovered after the card was created.

**Sources aren't picked up by location.** Having a Word doc or a `.tex` open in the vault folder doesn't make it get used: you register the path once with `describe --sources`, and `context` uses it from then on. That's deliberate — without the registration there's no reliable way to know which loose file belongs to which card.

## If something looks off

```bash
histos validate
```

Checks `project.canvas` against the formal schema (broken references, dependency cycles, malformed cards), every card's frontmatter (and that its `.md` exists), `histos.config.yaml` and the `evals/` folder, and tells you exactly what's wrong. Terminal-only.

## Full reference

Every command with its flags is in [cli.md](cli.md), or `histos <command> --help`. The vault format — canvas, frontmatter, config, evals — is in [canvas-schema.md](canvas-schema.md).
