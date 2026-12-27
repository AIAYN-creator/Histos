"""Read-only vault health diagnostics (`histos doctor`).

Never acquires `.histos.lock`, never writes to the vault or `$HISTOS_HOME`, and never emits
events. Every finding reports a concise status (`ok`, `warn`, `fail`) and an actionable fix
command when something quietly disables a Histos feature.
"""
from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from . import branches, canvas, checks, config, evals, events, frontmatter, measure, operations, pauses, prices, validation

# The template's revision goes up only when its text changes, so a new Histos with the same rules
# doesn't ask anyone to copy the file again. Up to 4.0.2 the stamp was the version of Histos.
_TEMPLATE_REVISION_RE = re.compile(r"<!--\s*histos-template-revision:\s*(\d+)\s*-->")
_COPY_TEMPLATE = "copy the current src/histos/templates/AGENTS.md into this vault"


@dataclass(frozen=True)
class Finding:
    check: str
    status: str  # "ok" | "warn" | "fail"
    message: str
    fix: str | None = None

    def to_dict(self) -> dict:
        data: dict[str, str] = {"check": self.check, "status": self.status, "message": self.message}
        if self.fix:
            data["fix"] = self.fix
        return data


@dataclass(frozen=True)
class DoctorResult:
    vault_root: Path
    findings: list[Finding]

    @property
    def ok(self) -> bool:
        return not any(f.status == "fail" for f in self.findings)

    @property
    def counts(self) -> dict[str, int]:
        return {level: sum(1 for f in self.findings if f.status == level) for level in ("ok", "warn", "fail")}

    def to_dict(self) -> dict:
        return {
            "vault_root": str(self.vault_root),
            "ok": self.ok,
            "counts": self.counts,
            "findings": [f.to_dict() for f in self.findings],
        }


def _check_v3_config(vault_root: Path) -> Finding:
    missing = []
    if not config.config_path(vault_root).exists():
        missing.append(config.CONFIG_FILENAME)
    if not (vault_root / "evals").is_dir():
        missing.append("evals/")
    if not (vault_root / "evals" / "guides.yaml").exists():
        missing.append("evals/guides.yaml")
    if missing:
        return Finding("v3_config", "fail", f"missing {', '.join(missing)}", "histos init --add-config")
    message = "v3 config and evals are present"
    if not config.validate(vault_root):
        fast = config.load(vault_root).tiers.get("fast")
        if fast and not any(c.name == "done_when_items" for c in fast.heuristics):  # a tip, not a warning
            message += ("; tip: add - \"done_when_items <= 4\" to the fast tier in histos.config.yaml, "
                        "so a short card that asks for many things isn't classified fast")
    return Finding("v3_config", "ok", message)


def _revision(text: str) -> int | None:
    match = _TEMPLATE_REVISION_RE.search(text)
    return int(match.group(1)) if match else None


def _check_agents_md(vault_root: Path) -> Finding:
    path = vault_root / "AGENTS.md"
    if not path.exists():
        return Finding("agents_md", "fail", "AGENTS.md is missing", "histos init (or copy src/histos/templates/AGENTS.md)")
    text = path.read_text(encoding="utf-8", errors="replace")
    installed = _revision(resources.files("histos").joinpath("templates", "AGENTS.md").read_text(encoding="utf-8"))
    found = _revision(text)
    if found is None:
        return Finding("agents_md", "warn", f"AGENTS.md has no revision stamp (current rules: revision {installed})",
                       _COPY_TEMPLATE)
    if found < installed:
        return Finding("agents_md", "warn", f"AGENTS.md is revision {found}, the current rules are revision {installed}",
                       _COPY_TEMPLATE)
    return Finding("agents_md", "ok", f"AGENTS.md has the current rules (revision {found})")


def _check_prices() -> Finding:
    try:
        listed = prices.load()
    except canvas.HistosError as e:
        return Finding("prices", "warn", str(e), "histos prices update")
    if listed is None:
        return Finding("prices", "ok", "token prices: the built-in table (histos prices update downloads newer ones)")
    age = prices.age_days(listed)
    if age > prices.STALE_DAYS:
        return Finding("prices", "warn", f"the token prices were downloaded {age} days ago", "histos prices update")
    return Finding("prices", "ok", f"token prices of {listed.fetched_at[:10]}")


def _check_legend(data: dict) -> Finding:
    legend = next((n for n in data.get("nodes", []) if n.get("id") == canvas.LEGEND_ID), None)
    if legend is None or legend.get("type") != "text":
        return Finding(
            "legend", "warn", "status legend node is missing in project.canvas",
            "check or restore the 'legend' text node in project.canvas",
        )
    text = legend.get("text")
    if text != canvas.LEGEND_TEXT and text not in canvas.OLDER_LEGEND_TEXTS:
        return Finding(
            "legend", "warn", "status legend text in project.canvas is unrecognized",
            "check or restore the 'legend' text node in project.canvas",
        )
    return Finding("legend", "ok", "status legend recognized")


def _read_cards_meta(vault_root: Path, data: dict) -> list[tuple[dict, dict]]:
    items: list[tuple[dict, dict]] = []
    for card in canvas.cards(data):
        md_path = canvas.card_file_path(vault_root, card)
        if not md_path.exists():
            continue
        try:
            meta, _ = frontmatter.read(md_path)
        except canvas.HistosError:
            continue
        items.append((card, meta))
    return items


def _check_unclassified(vault_root: Path, cards_meta: list[tuple[dict, dict]]) -> Finding:
    if not config.config_path(vault_root).exists():
        return Finding("unclassified_cards", "ok", "no histos.config.yaml (tiers not active)")
    missing = [card["id"] for card, meta in cards_meta
               if card.get("color") not in canvas.CLOSED and not meta.get("proposed_tier")
               and not measure.has_spec(meta)]
    if missing:
        fix = f"histos classify {' '.join(missing)}" if len(missing) <= 4 else "histos classify --all"
        return Finding("unclassified_cards", "warn", f"{len(missing)} open card(s) without proposed_tier: {', '.join(missing)}", fix)
    return Finding("unclassified_cards", "ok", "all open cards have a tier")


def _check_content_untouched(vault_root: Path, data: dict) -> Finding:
    outcome = checks.content_untouched(checks.CheckInput("", {}, vault_root, data, {}))
    if outcome.passed:
        return Finding("content_untouched", "ok", outcome.detail)
    changed = re.findall(r"content/([^\s,]+)\.md", outcome.detail)
    fix = f"histos accept-edit {' '.join(changed)}" if changed else "histos accept-edit <id>"
    return Finding("content_untouched", "fail", outcome.detail, fix)


def _check_in_progress_model(cards_meta: list[tuple[dict, dict]]) -> Finding:
    missing = [card["id"] for card, meta in cards_meta
               if card.get("color") == canvas.IN_PROGRESS and not meta.get("approved_model") and not measure.has_spec(meta)]
    if missing:
        return Finding(
            "in_progress_model", "warn",
            f"{len(missing)} In progress card(s) without approved_model: {', '.join(missing)}",
            f'histos model {" ".join(missing)} --approved "<model>" --authorized',
        )
    return Finding("in_progress_model", "ok", "all In progress cards have an approved_model")


def _check_done_when(cards_meta: list[tuple[dict, dict]]) -> Finding:
    missing = [card["id"] for card, meta in cards_meta
               if card.get("color") not in canvas.CLOSED and not str(meta.get(operations.DONE_WHEN_KEY) or "").strip()]
    if missing:
        return Finding(
            "done_when_missing", "warn",
            f"{len(missing)} open card(s) missing done_when: {', '.join(missing)}",
            f"add done_when to content/<id>.md and run: histos accept-edit {' '.join(missing)}",
        )
    return Finding("done_when_missing", "ok", "all open cards define done_when")


def _check_branches(data: dict, cards_meta: list[tuple[dict, dict]]) -> Finding:
    """A branch waits for ever if the card it hangs from was approved without saying what came out."""
    silent = [card["id"] for card, meta in cards_meta if card.get("color") == canvas.APPROVED
              and branches.decides_a_branch(data, card["id"]) and meta.get(branches.OUTCOME_KEY) not in canvas.OUTCOMES]
    if silent:
        return Finding("branches", "warn", f"the plan branches at {', '.join(silent)}, approved without an outcome: "
                       "what hangs from there waits for ever",
                       "take the condition off with histos link <id> --remove, and link it again without --if")
    return Finding("branches", "ok", "every branch of the plan has its answer, or is still waiting for it")


def _check_parked_notes(cards_meta: list[tuple[dict, dict]]) -> Finding:
    """Approving removes the note yolo leaves on a card it sets aside; before 4.0.3 it stayed."""
    stale = [card["id"] for card, meta in cards_meta
             if card.get("color") == canvas.APPROVED and frontmatter.is_parked_note(meta)]
    if stale:
        return Finding("parked_notes", "warn", f"{len(stale)} approved card(s) still say yolo set them aside: {', '.join(stale)}",
                       f"histos describe {stale[0]} --clear-note" + (" (one by one)" if len(stale) > 1 else ""))
    return Finding("parked_notes", "ok", "no approved card says yolo set it aside")


def _check_agent_approvals(vault_root: Path, cards_meta: list[tuple[dict, dict]]) -> Finding:
    """An approved_by: agent:<id> must match an approved event by that agent in the log."""
    claimed = {card["id"]: meta["approved_by"] for card, meta in cards_meta
               if isinstance(meta.get("approved_by"), str) and meta["approved_by"].startswith("agent:")}
    if not claimed:
        return Finding("agent_approvals", "ok", "no cards approved by agents")
    logged = {(e.get("card"), (e.get("data") or {}).get("approved_by"))
              for e in events.read(vault_root) if e.get("event") == "approved" and e.get("actor") == "agent"}
    unmatched = sorted(cid for cid, by in claimed.items() if (cid, by) not in logged)
    if unmatched:
        return Finding(
            "agent_approvals", "warn",
            f"approved_by says an agent approved {', '.join(unmatched)}, but events.jsonl has no such approval",
            "check the card's history ('histos diff <id>', .histos/events.jsonl) -- the field may have been edited by hand",
        )
    return Finding("agent_approvals", "ok", f"{len(claimed)} agent approval(s), all in the event log")


def _check_project_brief(vault_root: Path, data: dict) -> Finding:
    if canvas.cards(data) and not (vault_root / "PROJECT.md").exists():
        return Finding(
            "project_brief", "warn", "PROJECT.md is missing while the board has cards",
            "histos guide propose PROJECT.md --file <draft>",
        )
    return Finding("project_brief", "ok", "PROJECT.md present (or empty board)")


def _is_writable_dir(target: Path) -> bool:
    probe = target
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.is_dir():
        return False
    try:
        with tempfile.TemporaryFile(dir=probe):
            return True
    except OSError:
        return False


def _check_histos_home(vault_root: Path) -> Finding:
    home_dir = events.home()
    if not _is_writable_dir(home_dir):
        return Finding(
            "histos_home", "warn",
            f"$HISTOS_HOME ({home_dir}) is not writable from this environment",
            "run 'histos status' outside the sandbox or set HISTOS_HOME to a writable directory",
        )
    vault_id_path = vault_root / events.LOG_DIR / events.VAULT_ID_FILENAME
    if vault_id_path.exists():
        try:
            vault_id = json.loads(vault_id_path.read_text(encoding="utf-8")).get("id")
        except (OSError, ValueError):
            vault_id = None
        resolved = str(vault_root.resolve())
        registered = events._read_registry(home_dir / events.REGISTRY_FILENAME)
        if not any(v.get("id") == vault_id and v.get("path") == resolved for v in registered):
            return Finding(
                "histos_home", "warn",
                f"vault is not registered in {home_dir / events.REGISTRY_FILENAME}",
                "histos status",
            )
    return Finding("histos_home", "ok", f"$HISTOS_HOME ({home_dir}) is writable and up to date")


def _check_workers(vault_root: Path) -> Finding:
    """~/.histos/workers.json, read only: only a yolo --run session uses it."""
    from . import workers
    stray = workers.stray_files(vault_root)
    if stray:
        return Finding("workers", "warn",
                       f"{stray[0].relative_to(vault_root)} is inside the vault: Histos never reads it there",
                       f"move it to {workers.path()} if it's yours, or delete it")
    try:
        registry = workers.load()
    except canvas.HistosError as e:
        return Finding("workers", "fail", str(e).splitlines()[0] + " (see histos doctor --json)",
                       f"fix {workers.path()}")
    if registry is None:
        return Finding("workers", "ok", "no workers.json: yolo --run unavailable, everything else unaffected")
    cfg = config.load(vault_root)
    allowed = {e.name for e in cfg.executors.allowed} if cfg and cfg.executors.enabled else set()
    pricing = set((cfg.token_pricing or {}).keys()) if cfg else set()
    notes = []
    for w in registry.workers:
        if w.name not in allowed:
            notes.append(f"{w.name} isn't in this vault's executors.allowed (it won't run here)")
        if w.type == workers.HTTP and not w.fixed_model:
            notes.append(f"{w.name} declares several models: its server decides which one answers")
        elif not w.fixed_model:
            notes.append(f"{w.name} declares several models but its command doesn't say which: use {{model}} and model_ids")
        if not w.metered and any(m in pricing for m in w.models):
            notes.append(f"{w.name} is unmetered but serves a model with a price in token_pricing")
    summary = ", ".join(f"{w.name} ({'metered' if w.metered else 'unmetered'})" for w in registry.workers)
    if notes:
        return Finding("workers", "warn", f"workers: {summary}; " + "; ".join(notes))
    return Finding("workers", "ok", f"workers: {summary}")


def _check_sync(vault_root: Path) -> list[Finding]:
    """Only for a vault that is a copy, or that is kept in its own git repository."""
    from . import mirror, vault_sync
    if mirror.is_mirror(vault_root):
        if mirror.load(vault_root) is None:
            return [Finding("mirror", "warn", f"{mirror.PATH.as_posix()} doesn't say where the real vault is",
                            'write {"ssh": "<host>", "path": "<folder>"} in it')]
        changed = vault_sync.changed_by_hand(vault_root)
        if changed is None:
            return [Finding("mirror", "ok", "read-only copy (the server hasn't sent its list of files yet)")]
        if changed:
            return [Finding("mirror", "warn", f"{len(changed)} file(s) in this copy aren't as the server left them: "
                            + ", ".join(changed[:5]),
                            "if it's still copying, wait and look again; if you edited them here, do it on the server")]
        return [Finding("mirror", "ok", "read-only copy, the same as the server's")]
    try:
        if not vault_sync.enabled(vault_root):
            return []
    except canvas.HistosError:
        return []  # vault_valid already says the config is wrong
    problem = vault_sync.problem(vault_root) or vault_sync.pending_text(vault_root)
    if problem:
        return [Finding("sync", "warn", problem, "git status, in the vault's folder")]
    missing = vault_sync.missing_ignores(vault_root)
    if missing:
        return [Finding("sync", "warn", f"the vault's .gitignore lacks {', '.join(missing)}",
                        "yolo start --run offers to add them")]
    return [Finding("sync", "ok", "the vault is kept in its own git repository")]


def _check_pause() -> Finding:
    paused = pauses.current()
    if paused is not None:
        since = paused.start.astimezone().strftime("%Y-%m-%d %H:%M")
        return Finding(
            "pause_active", "warn", f"review pause is active since {since}",
            "ends automatically on your next human decision (approve, reject, retry...)",
        )
    return Finding("pause_active", "ok", "no active review pause")


def diagnose(vault_root: Path) -> DoctorResult:
    findings: list[Finding] = []
    canvas_path = canvas.vault_canvas_path(vault_root)
    if not canvas_path.exists():
        findings.append(Finding("vault_valid", "fail", f"missing {canvas.CANVAS_FILENAME}", "histos init"))
        findings.append(_check_v3_config(vault_root))
        findings.append(_check_agents_md(vault_root))
        findings.append(_check_histos_home(vault_root))
        findings.append(_check_pause())
        return DoctorResult(vault_root=vault_root, findings=findings)

    try:
        data = canvas.load(vault_root)
    except (canvas.HistosError, json.JSONDecodeError, OSError) as e:
        findings.append(Finding("vault_valid", "fail", f"can't parse {canvas.CANVAS_FILENAME}: {e}", "histos validate"))
        findings.append(_check_v3_config(vault_root))
        findings.append(_check_agents_md(vault_root))
        findings.append(_check_histos_home(vault_root))
        findings.append(_check_pause())
        return DoctorResult(vault_root=vault_root, findings=findings)

    errors = validation.validate_all(data)
    if not errors:
        errors += validation.validate_frontmatter(vault_root, data)
    config_errors = config.validate(vault_root)
    errors += [f"config: {e}" for e in config_errors]
    if not config_errors:
        errors += [f"evals: {e}" for e in evals.validate(vault_root, config.load(vault_root))]
    log_errors, _ = events.check_log(vault_root)
    errors += log_errors
    if errors:
        findings.append(Finding("vault_valid", "fail", f"{len(errors)} validation issue(s): {errors[0]}", "histos validate"))
    else:
        findings.append(Finding("vault_valid", "ok", "canvas, frontmatter, config, evals and event log are valid"))

    findings.append(_check_v3_config(vault_root))
    findings.append(_check_agents_md(vault_root))
    findings.append(_check_legend(data))

    cards_meta = _read_cards_meta(vault_root, data)
    findings.append(_check_unclassified(vault_root, cards_meta))
    findings.append(_check_content_untouched(vault_root, data))
    findings.append(_check_in_progress_model(cards_meta))
    findings.append(_check_done_when(cards_meta))
    findings.append(_check_branches(data, cards_meta))
    findings += _check_sync(vault_root)
    findings.append(_check_parked_notes(cards_meta))
    findings.append(_check_agent_approvals(vault_root, cards_meta))
    findings.append(_check_project_brief(vault_root, data))
    findings.append(_check_histos_home(vault_root))
    findings.append(_check_workers(vault_root))
    findings.append(_check_prices())
    findings.append(_check_pause())
    return DoctorResult(vault_root=vault_root, findings=findings)
