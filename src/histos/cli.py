"""Histos CLI. Each subcommand is a cmd_xxx(args) -> int, testable without going through argparse."""
from __future__ import annotations

import argparse
import sys

from . import __version__, canvas, context, mirror, replan
from .commands._shared import _permission_path  # noqa: F401  (tests and the docs refer to it here)
from .commands.board import (
    cmd_add_card,
    cmd_archive,
    cmd_arrange,
    cmd_assign,
    cmd_describe,
    cmd_doctor,
    cmd_init,
    cmd_link,
    cmd_unassign,
    cmd_pause,
    cmd_status,
    cmd_undo,
    cmd_validate,
)
from .commands.estimate import cmd_estimate, cmd_report
from .commands.review import (
    cmd_accept_edit,
    cmd_approve,
    cmd_diff,
    cmd_eval,
    cmd_notify,
    cmd_propose,
    cmd_reject,
    cmd_retry,
)
from .commands.plans import cmd_plan
from .commands.yolo import cmd_yolo
from .commands.prices import cmd_prices
from .commands.routing import cmd_classify, cmd_context, cmd_guide, cmd_implement, cmd_model
from .commands.measure import cmd_measure
from .commands.research import cmd_discard, cmd_freeze, cmd_promote, cmd_reopen
from .commands.tasks import cmd_done


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="histos", description="Histos CLI (see docs/canvas-schema.md)")
    parser.add_argument("--version", action="version", version=f"histos {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="creates project.canvas + content/ in the current directory")
    p.add_argument(
        "--add-config", action="store_true",
        help="existing vault: only add histos.config.yaml and evals/ if they're missing, touch nothing else",
    )
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("add-card", help="creates a new card")
    p.add_argument("id")
    p.add_argument("--title", required=True)
    p.add_argument("--description", default=None, help="one line, goes into the frontmatter and the initial body")
    p.add_argument("--done-when", default=None, help="one line: a checkable criterion for when the card is done")
    p.add_argument("--depends-on", nargs="+", default=[], metavar="ID")
    p.add_argument("--if", dest="condition", nargs="+", choices=canvas.OUTCOMES, default=None,
                   help="the card only goes ahead if that's what its dependency answers")
    p.add_argument(
        "--authorized", action="store_true",
        help="confirms a human authorized touching the dependency graph",
    )
    p.set_defaults(func=cmd_add_card)

    p = sub.add_parser("link", help="adds (or with --remove takes away) dependencies of an existing card")
    p.add_argument("id")
    p.add_argument("--depends-on", nargs="+", default=None, metavar="ID")
    p.add_argument("--if", dest="condition", nargs="+", choices=canvas.OUTCOMES, default=None,
                   help="with --depends-on: the arrow only opens if that's what the dependency answers")
    p.add_argument("--remove", nargs="+", default=None, metavar="ID",
                   help="dependencies to take away (not on an Approved card, unless the dependency isn't Approved)")
    p.add_argument(
        "--authorized", action="store_true",
        help="confirms a human authorized touching the dependency graph",
    )
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("unassign", help="(agent) lets go of your In progress card: back to Backlog")
    p.add_argument("ids", nargs="+", metavar="ID")
    p.add_argument("--worker", default=None, help="who holds it (default: parent)")
    p.add_argument("--takeover", action="store_true", help="let go of another worker's card (only if the human says so)")
    p.set_defaults(func=cmd_unassign)

    p = sub.add_parser("assign", help="moves one or more cards to In progress")
    p.add_argument("ids", nargs="+", metavar="ID")
    p.add_argument("--by", choices=["agent", "human"], default="agent")
    p.add_argument("--worker", help="who works it, e.g. 'parent' or 'sub-cap3' -- tells parent and subagents apart")
    p.add_argument(
        "--takeover", action="store_true",
        help="take a card that's already In progress for someone else (e.g. its subagent died)",
    )
    p.set_defaults(func=cmd_assign)

    p = sub.add_parser("describe", help="updates description, sources and/or done_when (frontmatter) of an existing card")
    p.add_argument("id")
    p.add_argument("--text", default=None, help="one-line description")
    p.add_argument("--done-when", default=None, help="the checkable condition for the card to be done (not on Approved cards)")
    p.add_argument(
        "--sources", nargs="+", default=None, metavar="PATH",
        help="paths to external files (txt/md/tex/docx) relevant to this card -- replaces the previous list entirely",
    )
    p.add_argument("--clear-note", action="store_true",
                   help="removes the note yolo left when it set the card aside (never a rejection's feedback)")
    p.set_defaults(func=cmd_describe)

    p = sub.add_parser("propose", help="uploads a content proposal for review")
    p.add_argument("id")
    p.add_argument("--file", required=True, help="path to the draft with the proposed content")
    p.set_defaults(func=cmd_propose)

    p = sub.add_parser("diff", help="shows the diff between the current content and the pending proposal")
    p.add_argument("id")
    p.add_argument("--no-evals", action="store_true", help="only the diff, without the evals summary on top")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("classify", help="assigns a tier (fast/exec/reasoning) to cards from their context, with the reason")
    p.add_argument("ids", nargs="*", metavar="ID")
    p.add_argument("--all", action="store_true", help="every card that isn't Approved")
    p.add_argument("--dry-run", action="store_true", help="print tiers and a summary, write nothing")
    p.set_defaults(func=cmd_classify)

    p = sub.add_parser("model", help="records the concrete model (and opt-in executor) for cards: --proposed or --approved")
    p.add_argument("ids", nargs="+", metavar="ID")
    p.add_argument("--proposed", metavar="MODEL", help="the model the agent proposes, e.g. 'Sonnet 5.5'")
    p.add_argument("--approved", metavar="MODEL", help="the model the human approved (may differ from the proposed one)")
    p.add_argument("--executor", metavar="EXECUTOR", help="opt-in executor paired with --proposed or --approved (requires executors.enabled in histos.config.yaml)")
    p.add_argument("--proposed-executor", metavar="EXECUTOR", help="propose only an opt-in executor without changing the model")
    p.add_argument("--approved-executor", metavar="EXECUTOR", help="approve only an opt-in executor (requires --authorized)")
    p.add_argument("--authorized", action="store_true", help="the human said yes to --approved / --approved-executor in this conversation")
    p.add_argument("--clear", action="store_true", help="remove both models and any executors")
    p.add_argument("--clear-executor", action="store_true", help="remove only proposed_executor and approved_executor")
    p.set_defaults(func=cmd_model)

    p = sub.add_parser(
        "eval",
        help="runs the vault's evals on a draft without proposing it -- no state change, no attempt spent",
    )
    p.add_argument("id", help="a card id, or PROJECT.md / ARCHITECTURE.md for a guide draft")
    p.add_argument("--file", required=True, help="the draft to check")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("context", help="bundles description+approved dependencies+sources+PROJECT.md+ARCHITECTURE.md to work the card")
    p.add_argument("id")
    p.add_argument(
        "--for-subagent", action="store_true",
        help="self-contained brief for a subagent that starts from zero: adds AGENTS.md and what to do when done",
    )
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("approve", help="applies the pending proposal to the real .md")
    p.add_argument("id")
    p.add_argument("--outcome", choices=canvas.OUTCOMES, default=None,
                   help="what came out, for a card where the plan branches")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("measure", help="an experiment's measurement: the human freezes it, Histos takes it once")
    measure_sub = p.add_subparsers(dest="measure_action", required=True)
    g = measure_sub.add_parser("propose", help="the agent proposes command, known cases and real case (YAML)")
    g.add_argument("id")
    g.add_argument("--file", required=True, help="the specification, see docs/canvas-schema.md")
    g = measure_sub.add_parser("show", help="the measurement of a card, and what each answer opens (read only)")
    g.add_argument("id")
    g = measure_sub.add_parser("approve", help="(human, needs a terminal) freeze the measurement; asks for the card's name")
    g.add_argument("id")
    g = measure_sub.add_parser("check", help="runs only the known cases, as often as needed, to build the instrument")
    g.add_argument("id")
    g.add_argument("--repo", default=None, help="where the instrument is (default: the yolo session's repository)")
    g = measure_sub.add_parser("run", help="Histos takes the measurement: the known cases and, once, the real one")
    g.add_argument("id")
    g.add_argument("--repo", default=None, help="where the instrument is (default: the yolo session's repository)")
    p.set_defaults(func=cmd_measure)

    p = sub.add_parser("freeze", help="sets a line of the plan aside for the human; the rest goes on")
    p.add_argument("id")
    p.add_argument("--reason", required=True)
    p.add_argument("--as", dest="as_identity", default=None, metavar="ID", help="in a yolo session: the orchestrator's identity")
    p.set_defaults(func=cmd_freeze)

    p = sub.add_parser("discard", help="(human, needs a terminal) declares a hypothesis or a line of the plan dead")
    p.add_argument("id")
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_discard)

    p = sub.add_parser("reopen", help="(human, needs a terminal) a frozen or discarded card goes on; or measure again")
    p.add_argument("id")
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_reopen)

    p = sub.add_parser("promote", help="(human, needs a terminal) lets the plan rest on what a card explored")
    p.add_argument("id")
    p.set_defaults(func=cmd_promote)

    p = sub.add_parser(
        "done",
        help="(human) closes a task you did yourself, with no document to propose; asks for the card's name",
    )
    p.add_argument("id")
    p.add_argument("--note", help="what came out of it; added to the card as '## Done (date)'")
    p.add_argument("--hours", type=float, metavar="N", help="what it took you; without it, 'no data'")
    p.set_defaults(func=cmd_done)

    p = sub.add_parser("prices", help="the token prices in force; 'prices update' (human) downloads the public list")
    p.add_argument("action", nargs="?", choices=["update"],
                   help="download the list, see what changes and confirm; the only command that uses the network")
    p.set_defaults(func=cmd_prices)

    p = sub.add_parser("reject", help="discards the pending proposal")
    p.add_argument("id")
    p.add_argument("--feedback", default=None)
    p.set_defaults(func=cmd_reject)

    p = sub.add_parser(
        "retry",
        help=f"(human) give a card whose proposals failed the evals {context.MAX_ATTEMPTS} times a fresh set of attempts",
    )
    p.add_argument("id")
    p.set_defaults(func=cmd_retry)

    p = sub.add_parser(
        "accept-edit",
        help="(human) accept your own hand edits to content/<id>.md, so the content_untouched eval stops flagging them",
    )
    p.add_argument("ids", nargs="+", metavar="ID")
    p.set_defaults(func=cmd_accept_edit)

    p = sub.add_parser("status", help="lists cards grouped by status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser(
        "estimate",
        help="read only: how many closed cards each estimate group has (needs --coverage)",
    )
    p.add_argument(
        "--coverage", action="store_true",
        help="per group: closed cards, and whether there are enough to estimate; open cards with an estimate now",
    )
    p.add_argument("--include-outliers", action="store_true",
                   help="also count the closed cards left out for being too far from their estimate")
    p.set_defaults(func=cmd_estimate)

    p = sub.add_parser(
        "report",
        help="generates a Markdown project report with metrics, Mermaid Gantt, and 3-point PERT",
    )
    p.add_argument("--output", default=None, help="output file relative to the vault (default: REPORT.md)")
    p.add_argument("--include-archived", action="store_true", help="include cards moved to archive canvases")
    p.add_argument("--stdout", action="store_true", help="print the report instead of writing the file")
    p.add_argument("--include-outliers", action="store_true",
                   help="also count the closed cards left out for being too far from their estimate")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser(
        "implement",
        help="(agent) start, or with --done finish, implementing an approved card; the time counts as agent time",
    )
    p.add_argument("id")
    p.add_argument("--done", action="store_true", help="the implementation is finished")
    p.set_defaults(func=cmd_implement)

    p = sub.add_parser(
        "pause",
        help="(human) you're away: the review clock stops in every vault until your next decision",
    )
    p.set_defaults(func=cmd_pause)

    p = sub.add_parser(
        "notify",
        help="(human) desktop notifications: --on, --off, or --status (default: show current status)",
    )
    g_notify = p.add_mutually_exclusive_group()
    g_notify.add_argument("--on", action="store_true", help="turn desktop notifications on (unmute)")
    g_notify.add_argument("--off", action="store_true", help="turn desktop notifications off (mute)")
    g_notify.add_argument("--status", action="store_true", help="show current notification status (default)")
    p.set_defaults(func=cmd_notify)

    p = sub.add_parser(
        "guide",
        help="changes to PROJECT.md / ARCHITECTURE.md: the agent proposes, the human approves (like a card)",
    )
    guide_sub = p.add_subparsers(dest="guide_action", required=True)
    g = guide_sub.add_parser("propose", help="the agent proposes a new version of the file")
    g.add_argument("name", help="PROJECT.md or ARCHITECTURE.md")
    g.add_argument("--file", required=True, help="draft with the whole new file")
    g = guide_sub.add_parser("diff", help="what the pending change would change")
    g.add_argument("name", help="PROJECT.md or ARCHITECTURE.md")
    g = guide_sub.add_parser("approve", help="(human) write the pending change; the old version is kept in approved/guides/")
    g.add_argument("name", help="PROJECT.md or ARCHITECTURE.md")
    g = guide_sub.add_parser("reject", help="(human) discard the pending change")
    g.add_argument("name", help="PROJECT.md or ARCHITECTURE.md")
    g.add_argument("--feedback", help="why -- the agent sees it in 'histos context'")
    p.set_defaults(func=cmd_guide)

    p = sub.add_parser(
        "plan",
        help="the whole card table as one plan: the agent proposes it, the human approves it, then the cards exist",
    )
    plan_sub = p.add_subparsers(dest="plan_action", required=True)
    g = plan_sub.add_parser("propose", help="the agent proposes a plan (YAML: summary + cards)")
    g.add_argument("--file", required=True, help="the plan, see docs/canvas-schema.md")
    plan_sub.add_parser("diff", help="what the pending plan would create")
    plan_sub.add_parser("approve", help="(human) create every card of the pending plan, all or nothing")
    g = plan_sub.add_parser("reject", help="(human) discard the pending plan")
    g.add_argument("--feedback", help="why -- the agent sees it in 'histos plan diff'")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("validate", help="validates project.canvas against the formal schema")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("doctor", help="read-only health check of the vault, reporting fixes for any issues")
    p.add_argument("--json", action="store_true", help="output findings as JSON")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser(
        "arrange",
        help="re-lays out the whole board, moving every card -- only when the human asks for it",
    )
    p.add_argument(
        "--set-aside-done", action=argparse.BooleanOptionalAction, default=True,
        help="moves approved cards with nothing pending depending on them into a separate 'Done' group (default: on)",
    )
    p.add_argument(
        "--prune-redundant", action=argparse.BooleanOptionalAction, default=True,
        help="removes arrows already implied by a longer path, keeping them in the card's "
             "implied_dependencies so 'context' still sees them (default: on)",
    )
    p.set_defaults(func=cmd_arrange)

    p = sub.add_parser(
        "archive",
        help="moves closed Approved cards off project.canvas into an archive canvas, keeping history intact",
    )
    p.add_argument("ids", nargs="*", metavar="ID")
    p.add_argument("--all-done", action="store_true", help="archive every Approved card with no open dependents")
    p.add_argument("--name", default="archive.canvas", help="target canvas file inside the vault (default: archive.canvas)")
    p.add_argument("--dry-run", action="store_true", help="preview cards that would be archived without writing")
    p.set_defaults(func=cmd_archive)

    p = sub.add_parser(
        "yolo",
        help="yolo mode: unattended work, started only by the human (v4.0)",
    )
    yolo_sub = p.add_subparsers(dest="yolo_action", required=True)
    g = yolo_sub.add_parser(
        "review",
        help="(agent reviewer, yolo only) approve or reject a card you didn't build; refused otherwise, with no bypass",
    )
    g.add_argument("id")
    g.add_argument("--reviewer", required=True, help="your reviewer identity, as the human declared it at yolo start")
    decision = g.add_mutually_exclusive_group(required=True)
    decision.add_argument("--approve", action="store_true")
    decision.add_argument("--reject", action="store_true")
    g.add_argument("--feedback", default=None, help="required with --reject: what the builder has to change")

    g = yolo_sub.add_parser("start", help="(human, needs a terminal) start a yolo session on a separate branch")
    g.add_argument("--repo", required=True, help="the code repository the cards change (its working tree must be clean)")
    g.add_argument("--branch", default="yolo", help="the yolo branch (never main/master; default: yolo)")
    g.add_argument("--model", action="append", default=[], metavar="TIER=MODEL",
                   help="the model authorized for a tier (fast, exec, reasoning); repeatable")
    g.add_argument("--budget-tokens", type=int, default=None, help="stop after this many tokens")
    g.add_argument("--budget-usd", type=float, default=None, help="stop after this cost (needs token_pricing)")
    g.add_argument("--reserve-pct", type=float, default=None, help="stop taking new cards at this %% left (default 10)")
    g.add_argument("--reviewer-model", type=str.strip, default=None, metavar="MODEL", help="the model that reviews every card")
    g.add_argument("--at", default=None, metavar="HH:MM",
                   help='start later: this terminal waits until then (or "YYYY-MM-DD HH:MM")')
    g.add_argument("--until", default=None, metavar="HH:MM",
                   help='no new cards after this time, the first one after the start (or "YYYY-MM-DD HH:MM")')
    g.add_argument("--run", action="store_true", help="Histos runs the loop itself with the workers in ~/.histos/workers.json")
    g.add_argument("--orchestrator", action="append", default=[], metavar="ID", help="without --run: the orchestrator identity")
    g.add_argument("--builder", action="append", default=[], metavar="ID", help="without --run: a builder identity; repeatable")
    g.add_argument("--reviewer", action="append", default=[], metavar="ID", help="without --run: a reviewer identity; repeatable")
    g.add_argument("--allow-replan", type=int, nargs="?", const=replan.DEFAULT_MAX, default=None, metavar="N",
                   help="without --run: the orchestrator may add up to N cards that explore, and prove nothing until "
                        f"you promote them (default {replan.DEFAULT_MAX})")

    g = yolo_sub.add_parser("stop", help="(human) stop the yolo session; it can be resumed")
    g.add_argument("--finish", action="store_true", help="close it for good (kept as .histos/yolo-<id>.json)")

    yolo_sub.add_parser("status", help="the yolo session: cards, budget, branch, what's running (read only)")

    yolo_sub.add_parser("wait-start", help="(agent, without --run) block until the scheduled session starts; fails if it's cancelled")

    g = yolo_sub.add_parser("next", help="(agent, without --run) the one next action: build, review, wait or stop")
    g.add_argument("--as", dest="as_identity", required=True, metavar="ID", help="your identity in the session")

    g = yolo_sub.add_parser("park", help="(builder) set a card aside for the human, e.g. it needs a protected file")
    g.add_argument("id")
    g.add_argument("--as", dest="as_identity", required=True, metavar="ID", help="your builder identity")
    g.add_argument("--reason", required=True)

    g = yolo_sub.add_parser(
        "replan",
        help="(orchestrator, only with --allow-replan) add a card that explores what nobody foresaw",
    )
    g.add_argument("id")
    g.add_argument("--as", dest="as_identity", required=True, metavar="ID", help="your orchestrator identity")
    g.add_argument("--reason", required=True, help="what changed in the project; the human reads it")
    g.add_argument("--depends-on", nargs="+", metavar="ID", help="what it starts from")
    g.add_argument("--title", required=True)
    g.add_argument("--done-when", required=True)
    g.add_argument("--description", default=None)

    g = yolo_sub.add_parser("resume", help="(human, needs a terminal) pick a stopped or cut session up again")
    g.add_argument("--budget-tokens", type=int, default=None, help="raise the token budget")
    g.add_argument("--budget-usd", type=float, default=None, help="raise the USD budget")
    g.add_argument("--reviewer-model", type=str.strip, default=None, metavar="MODEL", help="change the model that reviews")
    g.add_argument("--allow-replan", type=int, default=None, metavar="N",
                   help="a new total of cards to add in the session, those already added included")
    limit = g.add_mutually_exclusive_group()
    limit.add_argument("--until", default=None, metavar="HH:MM", help="a new time limit")
    limit.add_argument("--no-until", action="store_true", help="go on without a time limit")
    p.set_defaults(func=cmd_yolo)

    p = sub.add_parser(
        "undo",
        help="(human) reverts the last reversible command (never reverts human approvals or rejections)",
    )
    p.set_defaults(func=cmd_undo)

    return parser


def main(argv: list[str] | None = None) -> int:
    # Card content is arbitrary UTF-8, but Windows encodes piped output (how agents read it) as cp1252.
    if (sys.stdout.encoding or "").lower().replace("-", "") != "utf8" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    mirror.COMMAND = list(sys.argv[1:] if argv is None else argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
