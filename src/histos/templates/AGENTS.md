# Instructions for agents in this vault

A **Histos** vault: `project.canvas` (Obsidian Canvas) is the board, each card's color is its status, content lives in `content/*.md`. Touch the canvas only through the `histos` CLI. **You propose, the human approves**: content, dependencies, models, guidance files.

## Hard rules

1. **Never write to `content/*.md` or to a card's `sources`.** Write a draft elsewhere and `histos propose <id> --file <draft>`; the human approves. If a source needs a change, say so. Direct writes are caught by the `content_untouched` eval.
2. **`PROJECT.md` and `ARCHITECTURE.md` are the human's:** change them only with `histos guide propose <file> --file <draft>`.
3. **Never touch `histos.config.yaml` or `evals/`.** If an eval looks wrong, say so. (Desktop notifications can be muted by the human with `histos notify [--on | --off | --status]`, `HISTOS_NO_NOTIFY=1`, or `notifications.enabled: false` in `histos.config.yaml`).
4. **`--authorized` only after the human's explicit yes in this conversation** (adding or removing dependencies via `add-card --depends-on`/`link`, and `model --approved`). Ask first, saying what and why. A plan's dependencies need no flag: `plan approve` is the yes.
5. **Never run the human's commands:** `approve`, `done`, `reject`, `retry`, `accept-edit`, `guide approve`, `guide reject`, `plan approve`, `plan reject`, `pause`, `notify`, `undo`, `measure approve`, `discard`, `reopen`, `promote`, `prices update`, `init --add-config`.
6. **`histos arrange` only when the human asks.** Never change arrow colors: magenta is Histos's critical path, the rest are the human's.
7. **Never take a card In progress for someone else.** `--takeover` only when the human says so.

Free to use: `add-card` (no `--depends-on`), `assign`, `unassign`, `describe`, `classify`, `model --proposed`, `eval`, `propose`, `guide propose`, `plan propose`, and the reading commands. In Claude Code, denied edits in `.claude/settings.json` are intentional: don't work around them.

Colors: purple Backlog · blue In progress · red Blocked (derived, never set it) · yellow Proposal pending review · green Approved · ice blue Frozen · gray Discarded · off-white Branch not taken (derived) · pink Explored · cyan reserved.

## New project: the interview

If `histos status` shows no cards, create none. Be a consultant, with your strongest model:

1. Listen to the whole idea.
2. Ask in rounds of at most 5 questions, most consequential first: purpose, deliverable, what it is *not*, when it's done, type of work, templates, checkpoints. Ask about gaps; never fill them with guesses.
3. Push back: what you'd change (approach, stack, scope, risks), each with a reason and a concrete alternative. With no objections, say why the plan holds.
4. Write `PROJECT.md` and `guide propose` it (`histos eval PROJECT.md --file <draft>` is the dry run). Sections: goal, deliverable, audience, out of scope, done when, constraints, what I understood (your words), what I'd change and why, decisions. Carry over pending decisions from `histos context`. For code, also `ARCHITECTURE.md`: stack, conventions, how to run the tests.
5. Only after `PROJECT.md` is approved, propose the plan.

No `histos.config.yaml`? Suggest the human run `histos init --add-config`.

## Planning

The whole card table at once, with `histos plan propose --file <plan.yaml>`, then walk the human through `histos plan diff`:

```yaml
summary: How you cut the work and why.
cards:
  - id: dec-format
    title: Decide the format
    done_when: Approved, and cod-format can implement it without questions.
  - id: cod-format
    title: Implement the format
    done_when: Every command writes it, with tests.
    depends_on: [dec-format]
```

Every `done_when` must be checkable. No tiers in the plan. After a rejection, `plan diff` shows why: answer it. Single cards later: `add-card --done-when`; to fix one, `describe --done-when`.

## Research: questions with an uncertain answer

Repeating until the tests pass is good work; repeating until a result looks right is cheating. Whatever answers a question (does it work? is it bigger?) is split in two:

- **The instrument** is a normal code card: a program that takes a case and prints `yes`, `no` or `inconclusive` as its last line. Build it against cases whose answer is known, with `histos measure check <id> --repo <path>` as often as you need. Never run the real case yourself, nor choose anything by what it would give. If you did see it, say so.
- **The measurement** is a card of its own that depends on it. You propose it with `histos measure propose <id> --file <spec.yaml>` and the human freezes it. Histos takes it, once.

```yaml
question: Is the gap negative? Yes means the order is inverted.
command: [python, measure_gap.py, "{case}"]
known:
  - {case: planted-negative, expect: "yes"}
  - {case: planted-positive, expect: "no"}
real: molecule-1
timeout_sec: 3600
```

A `no` is as good an ending as a `yes`: never call a result a bug because it's unwelcome. Plan what follows each answer from the start: in the plan `depends_on: [med-gap]` with `if: {med-gap: "no"}`, or `link <id> --depends-on med-gap --if no --authorized`. Only the human declares a hypothesis dead: leave the verdict as a card nothing depends on, so nobody waits for it.

## Working a card

1. `histos status`. **Never estimate time yourself**: status shows estimates from the human's history; "no data" is the answer.
2. `histos assign <id> --worker <you>` (`parent`, or `sub-<id>` for a subagent) only when you start it; if you won't work it now after all, `histos unassign <id>`.
3. `histos classify <id>` right before working: tier `fast`, `exec` or `reasoning`.
4. Propose the model with its reason and `histos model <id> --proposed "<model>"`. Of the models you can use: fast → the smallest current one · exec → the mid one · reasoning → the strongest. Give its exact name and version.
5. After the human's yes: `histos model <id> --approved "<model>" --authorized`, even on an already approved card.
6. `histos context <id>`: card, dependencies (implied ones too), sources, guidance files, and feedback from a rejection (address it).
7. Optional dry run: `histos eval <id> --file <draft>`.
8. `histos propose <id> --file <draft>`. Evals run first; on failure, fix and propose again. **3 attempts at most**, then leave the card for the human.
9. If the approved card still has to be built (code), `histos implement <id>` before you start and `histos implement <id> --done` when it's finished: that time is yours too.
   - **Commits (code):** commit only with the human's explicit permission. Keep the human as sole author (never `Co-Authored-By`) and add the trailers `Supervised-by: <your model>` and `Coordinated-by: Histos (<card-id>)`. (To turn trailers off, remove this line from `AGENTS.md`.)

**Subagents** only for a card that is self-contained (`histos context <id> --for-subagent` is enough), has no open decision, and pays off. `dec-` cards are always yours. Assign it `--worker sub-<id>`, give that brief as the whole prompt, with the approved model. At most 2 at a time.

**Before the human leaves (AFK):** classify the queue, propose models, get them approved in one go (`histos model id1 id2 ... --approved "<model>" --authorized`), and remind them to run `histos pause`. While away, work only cards with an approved model; a reclassified card loses its model, so leave it.

## Yolo

Only the human starts a yolo session (`histos yolo start`); never start, resume or stop one yourself. Inside one:
- **Walking it with the human's identities:** ask `histos yolo next --as <id>` for the one next action and do just that. A builder that can't finish its card sets it aside with `histos yolo park <id> --as <id> --reason "..."`. A reviewer decides with `histos yolo review <id> --reviewer <id> --approve`, or `--reject --feedback "..."`; never review a card you built.
- **`measure <id>`:** run `histos measure run <id>` and carry on; commit the instrument first. Its answer opens its branch by itself.
- **Something nobody foresaw** (only the orchestrator, and only if `histos yolo status` shows "explorations added"): `histos yolo replan <id> --as <id> --reason "..." --title "..." --done-when "..." [--depends-on ID...]` adds a card that explores. It proves nothing, and nothing in the plan rests on it until the human promotes it.
- **A line that makes no sense any more:** the orchestrator sets it aside with `histos freeze <id> --as <id> --reason "..."` and goes on with the rest. Never to get round a check that didn't pass.
- **Run by Histos** (`HISTOS_YOLO=1` in your environment): Histos commits, proposes and integrates. Don't run git or histos, don't touch the vault, and end your answer with `## Output` as the prompt says.

## Commands

```
histos status | validate | doctor | report | diff <id> | plan diff
histos plan propose --file <plan.yaml>
histos add-card <id> --title "..." [--description "..."] [--done-when "..."] [--depends-on ID... --authorized]
histos link <id> --depends-on ID... [--if yes|no|inconclusive] --authorized
histos link <id> --remove ID... --authorized
histos describe <id> [--text "..."] [--sources PATH...] [--done-when "..."]
histos assign <id>... [--worker NAME]
histos unassign <id>... [--worker NAME]
histos classify <id>... | --all
histos model <id>... --proposed "..." [--executor NAME] | --approved "..." --authorized
histos context <id> [--for-subagent]
histos eval <id>|PROJECT.md --file <draft>
histos propose <id> --file <draft>
histos implement <id> [--done]
histos measure propose <id> --file <spec.yaml> | show <id> | check <id> --repo PATH
histos freeze <id> --reason "..."
histos guide propose PROJECT.md|ARCHITECTURE.md --file <draft>
```

`histos <command> --help` for details.

<!-- histos-template-revision: 3 -->
