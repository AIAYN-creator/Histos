"""Commands that shape the board: init, add-card, link, assign, describe, status, arrange, validate."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import archive, branches, canvas, config, doctor, estimates, evals, events, frontmatter, guides, human_only, measure, mirror, operations, pauses, plans, private, tokens, undo, validation, vault_sync, yolo, yolo_next
from ._shared import _all_registered_sources, _sync_permissions_deny, _vault_root, _with_vault_lock


def cmd_init(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    if args.add_config:
        try:
            warnings = operations.add_config(vault_root)
        except canvas.HistosError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        try:
            sources = _all_registered_sources(vault_root, operations._load_valid(vault_root))
        except canvas.HistosError:
            sources = []  # the deny rules for config/evals don't depend on a valid canvas
        _sync_permissions_deny(vault_root, sources)
        print("v3 config checked: histos.config.yaml and evals/ are in place")
        return 0
    try:
        result = operations.init_vault(vault_root)
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for warning in result.template_warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(f"vault initialized at {result.vault_root}")
    return 0


def _condition(args: argparse.Namespace) -> str | None:
    return canvas.condition_label(args.condition) if args.condition else None


@_with_vault_lock
def cmd_add_card(args: argparse.Namespace) -> int:
    if not canvas.is_valid_card_id(args.id):
        print(
            f"error: id '{args.id}' is not valid -- only letters, numbers, '_' and '-' "
            "(used as-is as the file name; can't contain '/', '\\', or '..')",
            file=sys.stderr,
        )
        return 1

    vault_root = _vault_root()
    try:
        data = operations._load_valid(vault_root)
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if canvas.find_card(data, args.id) is not None:
        print(f"error: a card with id '{args.id}' already exists", file=sys.stderr)
        return 1

    depends_on = args.depends_on or []
    if args.condition and not depends_on:
        print("error: --if goes with --depends-on", file=sys.stderr)
        return 1
    if depends_on and not args.authorized:
        print(
            "error: --depends-on touches the dependency graph and needs explicit human "
            "authorization -- only add --authorized if you already got it in the conversation",
            file=sys.stderr,
        )
        return 1

    by_id = {c["id"]: c for c in canvas.cards(data)}
    for dep in depends_on:
        if dep not in by_id:
            print(f"error: dependency '{dep}' doesn't exist", file=sys.stderr)
            return 1

    undo.stage(vault_root, [canvas.vault_canvas_path(vault_root), vault_root / "content" / f"{args.id}.md"])
    try:
        node = operations.create_card(
            vault_root, data, args.id, args.title, description=args.description, depends_on=depends_on,
            done_when=args.done_when, label=_condition(args),
        )
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    canvas.save(vault_root, data)

    print(f"card '{args.id}' created ({operations.STATE_NAMES[node['color']]}) -> {node['file']}")
    return 0


@_with_vault_lock
def cmd_link(args: argparse.Namespace) -> int:
    """Adds dependencies to an ALREADY existing card -- add-card --depends-on only covers
    creation; this covers discovering a dependency after the card was already created.
    """
    vault_root = _vault_root()
    try:
        data = operations._load_valid(vault_root)
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if canvas.find_card(data, args.id) is None:
        print(f"error: card '{args.id}' doesn't exist", file=sys.stderr)
        return 1

    if args.condition and not args.depends_on:
        print("error: --if goes with --depends-on", file=sys.stderr)
        return 1

    if not args.authorized:
        print(
            "error: 'link' touches the dependency graph and needs explicit human "
            "authorization -- only add --authorized if you already got it in the conversation",
            file=sys.stderr,
        )
        return 1

    if bool(args.depends_on) == bool(args.remove):
        print("error: pass --depends-on to add dependencies or --remove to take them away (not both)", file=sys.stderr)
        return 1
    if args.remove:
        return _unlink(vault_root, data, args.id, args.remove)

    by_id = {c["id"]: c for c in canvas.cards(data)}
    for dep in args.depends_on:
        if dep == args.id:
            print(f"error: '{args.id}' can't depend on itself", file=sys.stderr)
            return 1
        if dep not in by_id:
            print(f"error: dependency '{dep}' doesn't exist", file=sys.stderr)
            return 1

    for dep in args.depends_on:
        canvas.add_edge(data, dep, args.id, _condition(args))

    cycle = canvas.detect_cycle(data)
    if cycle:
        print(f"error: that dependency would form a cycle: {' -> '.join(cycle)}", file=sys.stderr)
        return 1

    undo.stage(vault_root, [canvas.vault_canvas_path(vault_root)])
    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)
    label = _condition(args)
    events.emit("dependency_added", card=args.id, depends_on=list(args.depends_on), **({"condition": label} if label else {}))
    print(f"'{args.id}' now depends on: {', '.join(args.depends_on)}" + (f" ({label})" if label else ""))
    return 0


def _unlink(vault_root, data: dict, card_id: str, removed: list[str]) -> int:
    """Takes dependencies away: the arrow, or the implied dependency arrange moved into the
    frontmatter. An Approved card keeps its dependencies -- they're part of what was approved --
    except one on a card that isn't Approved itself, which can only be a mistake."""
    by_id = {c["id"]: c for c in canvas.cards(data)}
    card = by_id[card_id]
    md_path = canvas.card_file_path(vault_root, card)
    meta, _ = frontmatter.read(md_path)
    implied = list(meta.get(operations.IMPLIED_DEPENDENCIES_KEY) or [])
    arrows = {e["fromNode"] for e in canvas.incoming_edges(data, card_id)}
    for dep in removed:
        if dep not in arrows and dep not in implied:
            print(f"error: '{card_id}' doesn't depend on '{dep}'", file=sys.stderr)
            return 1
        if card["color"] == canvas.APPROVED and by_id.get(dep, {}).get("color") == canvas.APPROVED:
            print(f"error: '{card_id}' is Approved and so is '{dep}' -- that dependency is part of what "
                  "was approved", file=sys.stderr)
            return 1

    undo.stage(vault_root, [canvas.vault_canvas_path(vault_root), md_path])
    operations.remove_dependencies(vault_root, data, card_id, removed)
    print(f"'{card_id}' no longer depends on: {', '.join(removed)}")
    return 0


_WORK_EVENTS = frozenset({"proposed", "proposal_refused", "implementation_started"})


def _idle_since_assigned(vault_root, card_id: str) -> bool:
    """True if nothing was done on the card since it was last assigned: no proposal, no
    refused attempt, no implementation started."""
    for e in reversed(events.read(vault_root)):
        if e.get("card") != card_id:
            continue
        if e.get("event") in _WORK_EVENTS:
            return False
        if e.get("event") == "assigned":
            return True
    return True


@_with_vault_lock
def cmd_unassign(args: argparse.Namespace) -> int:
    """The agent lets go of a card it won't work on now: back to Backlog (or Blocked). If
    nothing was done on it, its agent time since the assignment isn't counted."""
    vault_root = _vault_root()
    data = operations._load_valid(vault_root)
    worker = args.worker or "parent"
    for card_id in args.ids:
        card = canvas.find_card(data, card_id)
        if card is None:
            print(f"error: card '{card_id}' doesn't exist", file=sys.stderr)
            return 1
        if card["color"] != canvas.IN_PROGRESS:
            print(f"error: '{card_id}' isn't In progress -- nothing to let go of", file=sys.stderr)
            return 1
        if measure.is_measure(vault_root, card):
            print(f"error: Histos is measuring '{card_id}': nobody lets go of it", file=sys.stderr)
            return 1
        holder = frontmatter.read(canvas.card_file_path(vault_root, card))[0].get(operations.WORKER_KEY)
        if holder != worker and not args.takeover:
            print(f"error: '{card_id}' is worked by {holder or 'nobody recorded'}, not {worker} -- "
                  "'--takeover' only if the human says so", file=sys.stderr)
            return 1

    undo.stage(vault_root, [canvas.vault_canvas_path(vault_root),
                            *(canvas.card_file_path(vault_root, canvas.find_card(data, c)) for c in args.ids)])
    for card_id in args.ids:
        card = canvas.find_card(data, card_id)
        md_path = canvas.card_file_path(vault_root, card)
        meta, body = frontmatter.read(md_path)
        holder = meta.pop(operations.WORKER_KEY, None)
        meta.pop("assigned_to", None)
        frontmatter.write(md_path, meta, body)
        card["color"] = canvas.BACKLOG
        idle = _idle_since_assigned(vault_root, card_id)
        events.emit("unassigned", card=card_id, worker=holder, takeover=holder != worker, idle=idle)
        print(f"'{card_id}' -> Backlog{' (no work done: its time since the assignment is not counted)' if idle else ''}")
    branches.recompute(vault_root, data)
    canvas.save(vault_root, data)
    return 0


_DECIDED = frozenset({canvas.FROZEN, canvas.DISCARDED, canvas.BRANCH_NOT_TAKEN, canvas.EXPLORED})


@_with_vault_lock
def cmd_assign(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        data = operations._load_valid(vault_root)
        session = yolo.active_session(vault_root)  # a broken yolo state stops here, before any write
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    branches.recompute(vault_root, data)

    for card_id in args.ids:
        card = canvas.find_card(data, card_id)
        if card is None:
            print(f"error: card '{card_id}' doesn't exist", file=sys.stderr)
            return 1
        if card["color"] == canvas.BLOCKED:
            print(f"error: '{card_id}' is Blocked, can't be assigned yet", file=sys.stderr)
            return 1
        if card["color"] in _DECIDED:
            print(f"error: '{card_id}' is {operations.STATE_NAMES[card['color']]}, can't be assigned", file=sys.stderr)
            return 1
        if measure.is_measure(vault_root, card):
            print(f"error: '{card_id}' is a measurement: Histos takes it, nobody works it "
                  f"(histos measure run {card_id})", file=sys.stderr)
            return 1
        if card["color"] == canvas.IN_PROGRESS and not args.takeover:
            holder = frontmatter.read(canvas.card_file_path(vault_root, card))[0].get(operations.WORKER_KEY)
            if args.worker is None or holder != args.worker:
                who = f"worker: {holder}" if holder else "no worker recorded"
                print(
                    f"error: '{card_id}' is already In progress ({who}) -- "
                    "'--takeover' if it's really free (e.g. its subagent died)",
                    file=sys.stderr,
                )
                return 1

    # Checked and written under the same vault lock: of two simultaneous assigns, exactly one wins.
    undo.stage(
        vault_root,
        [canvas.vault_canvas_path(vault_root), *(canvas.card_file_path(vault_root, canvas.find_card(data, cid)) for cid in args.ids)],
    )
    for card_id in args.ids:
        card = canvas.find_card(data, card_id)
        md_path = canvas.card_file_path(vault_root, card)
        meta, body = frontmatter.read(md_path)
        previous = meta.get(operations.WORKER_KEY) if card["color"] == canvas.IN_PROGRESS else None
        if previous is not None and previous == args.worker:
            print(f"'{card_id}' is already yours ({args.worker}) -- nothing to do")
            continue
        card["color"] = canvas.IN_PROGRESS
        meta["assigned_to"] = args.by
        if args.worker:
            meta[operations.WORKER_KEY] = args.worker
        else:
            meta.pop(operations.WORKER_KEY, None)
        frontmatter.write(md_path, meta, body)
        events.emit("assigned", card=card_id, by=args.by, takeover=previous is not None, previous_worker=previous)
        yolo.record_builder(vault_root, session, card_id, args.worker)
        worker = f", worker={args.worker}" if args.worker else ""
        taken = f" -- taken over from {previous}" if previous else ""
        print(f"'{card_id}' -> In progress (assigned_to={args.by}{worker}){taken}")

    canvas.save(vault_root, data)
    return 0


@_with_vault_lock
def cmd_describe(args: argparse.Namespace) -> int:
    """Updates description and/or sources in the frontmatter -- never touches the body, so
    it doesn't need to go through propose/approve (it's metadata, like assigned_to in 'assign').
    """
    done_when = getattr(args, "done_when", None)
    if args.text is None and args.sources is None and done_when is None and not args.clear_note:
        print("error: pass --text, --sources, --done-when and/or --clear-note", file=sys.stderr)
        return 1

    vault_root = _vault_root()
    try:
        data = operations._load_valid(vault_root)
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    card = canvas.find_card(data, args.id)
    if card is None:
        print(f"error: card '{args.id}' doesn't exist", file=sys.stderr)
        return 1

    md_path = canvas.card_file_path(vault_root, card)
    if not md_path.exists():
        print(f"error: can't find {md_path}", file=sys.stderr)
        return 1

    if done_when is not None:
        if card["color"] == canvas.APPROVED:
            print(f"error: '{args.id}' is already Approved -- its done_when was what got approved", file=sys.stderr)
            return 1
        if not done_when.strip():
            print("error: --done-when can't be empty", file=sys.stderr)
            return 1

    if args.sources is not None:
        missing = [s for s in args.sources if not Path(s).expanduser().exists()]
        if missing:
            print(f"error: can't find these source files: {', '.join(missing)}", file=sys.stderr)
            return 1

    meta, body = frontmatter.read(md_path)
    if args.clear_note and not frontmatter.clear_parked_note(meta):
        print(f"error: '{args.id}' has no note from yolo -- a rejection's feedback isn't removed", file=sys.stderr)
        return 1
    undo.stage(vault_root, [canvas.vault_canvas_path(vault_root), md_path])
    if args.text is not None:
        meta["description"] = args.text
    if args.sources is not None:
        meta["sources"] = args.sources
    if done_when is not None:
        meta["done_when"] = done_when.strip()
    frontmatter.write(md_path, meta, body)

    card["width"], card["height"] = canvas.estimate_card_size(meta.get("description"))
    canvas.save(vault_root, data)
    events.emit("described", card=args.id,
                fields=[f for f, given in (("description", args.text), ("sources", args.sources),
                                                     ("done_when", done_when),
                                                     ("status_note", args.clear_note or None)) if given is not None])
    _sync_permissions_deny(vault_root, _all_registered_sources(vault_root, data))

    print(f"'{args.id}': updated")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        result = operations.get_status(vault_root)
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    hidden = private.patterns(vault_root)
    humans = human_only.current(vault_root)
    for group in result.groups:
        if not group.cards and group.color in _DECIDED:
            continue  # only boards that branch or explore have these
        by_agents = sum(1 for c in group.cards if (c.approved_by or "").startswith(operations.AGENT_PREFIX))
        agents_note = f", {by_agents} by agents" if by_agents else ""
        print(f"{group.label} ({len(group.cards)}{agents_note})")
        for c in group.cards:
            if private.matches(c.id, hidden):
                print(f"  - {c.id}  (private)")
                continue
            desc = f"  -- {c.description}" if c.description else ""
            worker = f" [{c.worker}]" if c.worker else ""
            routing = _routing_label(c)
            routing = f"  {{{routing}}}" if routing else ""
            mark = "  (human only)" if human_only.matches(c.id, humans) else ""
            mark += f"  = {c.outcome}" if c.outcome else ""
            print(f"  - {c.id}{worker}{mark}  ({c.file}){routing}{desc}")

    open_cards = [c for g in result.groups if g.color not in canvas.CLOSED for c in g.cards]
    if any(c.tier for c in open_cards):
        counts = {t: sum(c.tier == t for c in open_cards) for t in ("fast", "exec", "reasoning")}
        unclassified = sum(c.tier is None for c in open_cards)
        print("Tiers: " + " · ".join(f"{t} {n}" for t, n in counts.items()) + f" · unclassified {unclassified}")
    awaiting = [
        c for c in open_cards
        if (c.proposed_model and not c.approved_model) or (c.proposed_executor and not c.approved_executor)
    ]
    if awaiting:
        entries = []
        for c in awaiting:
            bits = [c.tier] if c.tier else []
            if c.proposed_model and not c.approved_model:
                bits.append(f"proposed {c.proposed_model}")
            if c.proposed_executor and not c.approved_executor:
                bits.append(f"proposed executor {c.proposed_executor}")
            entries.append(f"{c.id} ({', '.join(bits)})")
        print(f"Waiting for your model approval: {', '.join(entries)}")
    unapproved = yolo_next.unapproved_measurements(vault_root, canvas.load(vault_root))
    if unapproved:
        print(f"Measurements waiting for you: {', '.join(unapproved)}  ('histos measure approve <id>' to read and freeze one)")
    path = result.critical_path
    if path is not None and path.cards:
        size = f"{len(path.cards)} card{'s' if len(path.cards) != 1 else ''}"
        how = f"{size}, no estimates yet" if path.by_count else f"{estimates.format_hours(path.hours)} · {size}"
        print(f"Critical path ({how}): {' -> '.join(path.cards)}")
    if mirror.is_mirror(vault_root):
        remote = mirror.load(vault_root)
        print("Read-only copy" + (f" of {remote.ssh}:{remote.path}" if remote else ""))
    unsent = vault_sync.pending_text(vault_root)
    if unsent:
        print(f"Sync: {unsent}")
    paused = pauses.current()
    if paused:
        since = paused.start.astimezone().strftime("%Y-%m-%d %H:%M")
        print(f"Paused since {since} -- the review clock is stopped until the human's next decision")
    waiting = guides.pending(vault_root)
    if waiting:
        print(f"Guides pending review: {', '.join(waiting)}  ('histos guide diff <file>' to review)")
    if plans.plan_path(vault_root).exists():
        try:
            size = f" ({len(plans.pending(vault_root).cards)} cards)"
        except canvas.HistosError:
            size = ""
        print(f"Plan pending review{size}  ('histos plan diff' to review)")
    tok = result.tokens
    if tok is not None and tok.status != tokens.STATUS_NO_TRANSCRIPTS:
        print(
            f"Tokens: {tokens.format_token_count(tok.total_tokens)} "
            f"({tokens.format_token_count(tok.input_tokens)} in · "
            f"{tokens.format_token_count(tok.output_tokens)} out · "
            f"{tokens.format_token_count(tok.cache_write_tokens)} cache write · "
            f"{tokens.format_token_count(tok.cache_read_tokens)} cache read) · "
            f"{tokens.format_cost(tok.cost_usd, tok.approximate)}"
            + (f" API-equivalent ({tok.prices_from})" if tok.cost_usd is not None else "")
        )
    else:
        print("Tokens: no data")
    return 0


def cmd_pause(args: argparse.Namespace) -> int:
    """(Human) "I'm away": stops the review clock in every vault until the human's next decision."""
    try:
        mirror.refuse_if_mirror(_vault_root())  # the clock that counts is the one over there
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    paused, new = pauses.pause()
    since = paused.start.astimezone().strftime("%Y-%m-%d %H:%M")
    if new:
        print(f"paused at {since} -- in every vault, the time cards wait for your review stops counting.")
        print("It ends by itself with your next decision (approve, reject, retry...). The agent can keep working.")
    else:
        print(f"already paused since {since}")
    return 0


def _routing_label(c: operations.CardSummary) -> str:
    """'exec · Sonnet 5.5', 'reasoning · proposed Opus 5.5?' (no yes from the human yet) or 'fast',
    then -- for an open card -- its estimates: 'exec · Sonnet 5.5 · agent ~25 min (≤50 min) ·
    review ~3 h (≤1 d)'. An open card without a tier says 'unclassified'."""
    parts = [c.tier] if c.tier else []
    if c.approved_model:
        parts.append(c.approved_model)
    elif c.proposed_model:
        parts.append(f"proposed {c.proposed_model}?")
    if c.approved_executor:
        parts.append(f"executor {c.approved_executor}")
    elif c.proposed_executor:
        parts.append(f"proposed executor {c.proposed_executor}?")
    if c.estimate is not None:
        if not c.tier and not isinstance(c.estimate.agent, estimates.Human):
            parts.insert(0, "unclassified")
        parts += estimates.status_parts(c.estimate)
    if c.token_usage is not None and c.token_usage.status != tokens.STATUS_NO_TRANSCRIPTS:
        parts.append(f"{tokens.format_token_count(c.token_usage.total_tokens)} tok")
        parts.append(tokens.format_cost(c.token_usage.cost_usd, c.token_usage.approximate))
    if c.approved_by and c.approved_by.startswith(operations.AGENT_PREFIX):
        parts.append(f"approved by {c.approved_by}")  # what yolo closed, for the human to look at
    return " · ".join(parts)


def cmd_arrange(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        result = operations.arrange(
            vault_root, set_aside_done=args.set_aside_done, prune_redundant=args.prune_redundant,
        )
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    details = [f"{result.unconnected} not connected"]
    if args.set_aside_done:
        details.append(f"{result.set_aside_done} set aside as done")
    if args.prune_redundant:
        details.append(f"{result.pruned} redundant {'arrow' if result.pruned == 1 else 'arrows'} removed")
    print(f"board rearranged: {result.cards} cards in {result.columns} columns ({', '.join(details)})")
    print(f"previous layout saved to {result.backup_path.name} -- reload the canvas in Obsidian (Ctrl+R) to see it")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        data = canvas.load(vault_root)
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    errors = validation.validate_all(data)
    if not errors:  # card paths are only trustworthy once the canvas itself is valid
        errors += validation.validate_frontmatter(vault_root, data)
    config_errors = config.validate(vault_root)
    errors += [f"config: {e}" for e in config_errors]
    if not config_errors:  # where evals/ lives comes from the config
        errors += [f"evals: {e}" for e in evals.validate(vault_root, config.load(vault_root))]
    log_errors, log_warnings = events.check_log(vault_root)
    errors += log_errors
    for warning in log_warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if errors:
        for e in errors:
            print(f"  - {e}")
        return 1
    print("OK")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    result = doctor.diagnose(_vault_root())
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return 0 if result.ok else 1

    for finding in result.findings:
        print(f"{finding.status.upper():<4}  {finding.check:<18}  {finding.message}")
        if finding.fix:
            print(f"      fix: {finding.fix}")
    counts = result.counts
    if counts["warn"] == 0 and counts["fail"] == 0:
        print(f"\nOK ({len(result.findings)} checks passed)")
    else:
        print(f"\n{len(result.findings)} checks: {counts['ok']} ok, {counts['warn']} warn, {counts['fail']} fail")
    return 0 if result.ok else 1


@_with_vault_lock
def cmd_archive(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        result = archive.archive_cards(
            vault_root,
            args.ids,
            all_done=args.all_done,
            target_name=args.name,
            dry_run=args.dry_run,
        )
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if not result.archived:
        print("nothing to archive (no eligible Approved cards)")
        return 0
    rel = result.target.relative_to(vault_root.resolve()).as_posix()
    prefix = "dry run -- would archive" if result.dry_run else "archived"
    print(f"{prefix} {len(result.archived)} card(s) to {rel} ({result.edges_moved} internal edge(s)): {', '.join(result.archived)}")
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    vault_root = _vault_root()
    try:
        result = undo.undo_last(vault_root)
    except canvas.HistosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    target = f" on '{result.card}'" if result.card else ""
    print(f"undone {result.reverted_event}{target} ({result.reverted_ts})")
    return 0
