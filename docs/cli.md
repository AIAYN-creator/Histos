# Command reference

Concrete, clearly named commands instead of having the agent hand-edit the canvas JSON, to avoid breaking the format and to limit the agent to a known set of safe operations (like an API). Agent-agnostic: works with any tool that can run shell commands and read/write files (tested with Claude Code and Antigravity; works with Codex, Gemini CLI...).

Every command operates on the current directory, which must be the root of a Histos vault (`histos init` creates it). No command blocks on an interactive prompt, so a queue of cards can be processed in AFK mode with a simple loop in the agent that invokes the CLI — no special flag or mode needed. `histos <command> --help` has every flag.

## The agent's commands

```bash
histos status                                           # cards by status, with tier, model, worker, estimates,
                                                        # and token/cost summary (when local transcripts exist)
histos estimate --coverage                              # read only: closed cards per estimate group, model,
                                                        # and executor (enough yet?) plus open card coverage
                                                        # --include-outliers: also count the ones left out
histos report [--output REPORT.md] [--include-archived] [--include-outliers]
                                                        # writes Markdown report with metrics, Gantt and PERT
                                                        # --stdout: prints it and writes no file
histos plan propose --file plan.yaml                    # the whole card table as one plan (nothing created yet)
histos plan diff                                        # the plan: cards, levels (what runs in parallel), warnings
histos add-card cap1 --title "Intro" [--description "..."] [--done-when "..."]
                                                        # standalone card -> Backlog
histos add-card cap2 --title "Cap 2" --depends-on cap1 --authorized
                                                        # --authorized is required as soon as the dependency
                                                        # graph is touched -- a flag the agent only sets after
                                                        # asking for permission in the conversation
histos link cap1 --depends-on cap0 --authorized         # adds a dependency to an ALREADY existing card
histos link cap2 --depends-on med1 --if no --authorized  # ...only if med1 answers no (yes|no|inconclusive, one or
                                                        # more); 'add-card' takes --if too
histos link cap1 --remove cap0 --authorized             # takes it away (not between two Approved cards)
histos describe cap1 --text "..." [--sources f1 f2] [--done-when "..."]  # description, external sources and/or done_when (no permission needed; done_when not on Approved cards)
histos describe cap1 --clear-note                      # removes the note yolo left when it set the card aside, never a rejection's feedback
histos assign cap1 [--worker NAME] [--takeover] [--by agent|human]
histos unassign cap1 [--worker NAME] [--takeover]        # back to Backlog; idle time since assign not counted
                                                        # -> In progress; refuses a card someone else has
histos classify cap1 [cap2...] | --all [--dry-run]      # tier (fast/exec/reasoning) and its reason
histos model cap1 --proposed "Sonnet 5.5" [--executor gemini-cli]
                                                        # the agent's model (and opt-in executor) proposal
histos model cap1 [cap2...] --approved "..." [--executor ...] --authorized
                                                        # the human's yes, recorded (--proposed-executor /
                                                        # --approved-executor set executor alone; --clear-executor clears it)
histos context cap1 [--for-subagent]                    # everything to work the card (or a subagent's brief)
histos eval cap1|PROJECT.md --file draft.md             # runs the evals on a draft, spends no attempt
histos propose cap1 --file draft.md                     # evals first; if they pass -> Proposal pending review
histos guide propose PROJECT.md --file new.md           # proposes a change to PROJECT.md / ARCHITECTURE.md
histos diff cap1                                        # evals passed + diff against the pending proposal
histos validate                                         # canvas, frontmatter, config, evals and the event log
histos doctor [--json]                                  # read-only vault health check and exact fix commands
histos yolo review cap1 --reviewer r1 --approve         # (v4.0, yolo only) an agent reviewer's decision on a card
histos yolo review cap1 --reviewer r1 --reject --feedback "..."
                                                        # it didn't build: refused, with no bypass, outside a
                                                        # running yolo session, for an identity the human didn't
                                                        # declare as reviewer, for any identity that worked on the
                                                        # card, without passing evals, with content/ changed by
                                                        # hand, or for a rejection without feedback
histos yolo next --as b1                                # (v4.0, yolo without --run) the one next action for
                                                        # you: build <card>, review <card>, measure <card>, wait
                                                        # or stop <reason>
histos yolo wait-start                                  # (yolo without --run) blocks until a session scheduled
                                                        # with --at starts; fails if it's cancelled
histos yolo park cap1 --as b1 --reason "..."            # (builder) sets your card aside for the human, e.g. it
                                                        # needs PROJECT.md or a protected file
histos yolo replan cap9 --as o1 --reason "..." --title "..." --done-when "..." [--depends-on ID...]
                                                        # (orchestrator, only in a session started with
                                                        # --allow-replan) adds a card that explores: it
                                                        # proves nothing until the human promotes it
histos freeze cap1 --reason "..." [--as o1]             # sets a line of the plan aside for the human; the rest
                                                        # goes on (in a yolo session, only the orchestrator)
histos measure propose med1 --file spec.yaml            # an experiment's command, known cases and real case
histos measure show med1                                # it, and what each answer opens (read only)
histos measure check med1 [--repo ../app]               # only the known cases, as often as needed: this is how
                                                        # the instrument is built
histos measure run med1 [--repo ../app]                 # Histos takes the approved measurement: the known cases
                                                        # and, once, the real one
histos yolo status                                      # the session: cards, budget, branch, what's running; once it's over, the last one's summary
```

## The human's commands

```bash
histos init [--add-config]                              # new vault (canvas, content/, proposals/, approved/,
                                                        # config, evals, agent instructions) -- or bring an
                                                        # existing one to v3
histos approve cap1                                     # applies the proposal to the real .md -> Approved
histos approve cap1 --outcome yes|no|inconclusive        # the same, where the plan branches: what came out
histos measure approve med1                             # freezes a measurement; asks you to type the card's name,
                                                        # like the three below
histos discard hyp1 --reason "..."                      # a hypothesis or a line of the plan is dead: what needed
                                                        # it isn't taken, and its 'if no' arrows open
histos reopen cap1 --reason "..."                       # a frozen or discarded card goes on; or a measurement may
                                                        # be taken once more
histos promote cap9                                     # lets the plan rest on what a card explored
histos done lab1 [--note "..."] [--hours 2.5]            # closes a task you did yourself (assigned with --by human):
                                                        # no document; asks you to type the card's name
histos reject cap1 [--feedback "..."]                   # discards the proposal -> Backlog, feedback in status_note
histos prices [update]                                  # the token prices in force; 'update' downloads the public
                                                        # list, shows what changes and asks you to confirm
histos retry cap1                                       # 3 more attempts after the evals failed 3 times
histos accept-edit cap1 [cap2...]                       # accepts your own hand edits to a card's .md
histos guide approve|reject PROJECT.md [--feedback ".."]
                                                        # a rejection's feedback goes to PROJECT.md's decisions
histos plan approve                                     # creates every card of the plan, all or nothing
histos plan reject [--feedback "..."]                   # discards it; the feedback goes to PROJECT.md's decisions
histos pause                                            # you're away: the review clock stops in every vault
                                                        # until your next decision (no resume command)
histos notify [--on | --off | --status]                 # desktop notifications: enable, mute, or check status
                                                        # (HISTOS_NO_NOTIFY=1 mutes via environment)
histos arrange [--no-set-aside-done] [--no-prune-redundant]
                                                        # re-lays out the WHOLE board: dependency columns, no
                                                        # arrow across a card, "Not connected" and "Done" groups,
                                                        # redundant arrows removed; old layout -> project.canvas.bak
histos yolo start --repo ../app --budget-tokens 2000000 --run [--model reasoning="Opus 5.5"]
                                                        # (v4.0, needs a terminal: type the vault's name) Histos
                                                        # works the Backlog itself with ~/.histos/workers.json on
                                                        # the branch 'yolo', never main: builds, has another model
                                                        # review, integrates with trailers, pushes; stops at the
                                                        # budget. Without --run, declare --orchestrator, --builder
                                                        # and --reviewer and your agent walks it with 'yolo next'.
                                                        # --reviewer-model "Opus 5.5" fixes who reviews;
                                                        # --until 07:00 hands out no new card after that time;
                                                        # --at 23:30 starts later: this terminal waits;
                                                        # --allow-replan [N] (without --run) lets the
                                                        # orchestrator add up to N cards that explore (20)
histos yolo stop [--finish]                             # stops it, or cancels a scheduled start (no terminal
                                                        # needed); --finish closes it for good
histos yolo resume [--budget-tokens N] [--reviewer-model M]
                  [--until HH:MM | --no-until]
                                                        # (needs a terminal) picks a stopped or cut session up:
                                                        # never discards uncommitted work, hands cards to a fresh
                                                        # builder, retries a pending push
histos archive [ID...] [--all-done] [--name archive.canvas] [--dry-run]
                                                        # moves Approved cards with no open dependents into an
                                                        # archive canvas while keeping content and history intact
histos undo                                             # reverts the last reversible command atomically; never
                                                        # reverts human approve/reject or guide/plan decisions
histos --version
```

The desktop app does the human's side with buttons: [usage.md](usage.md#terminal-or-desktop-app--your-choice).
