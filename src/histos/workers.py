"""The workers registry, ~/.histos/workers.json (cod-workers-registry, dec-yolo-workers).

How this machine runs each worker -- one of two keys: the vault's `executors.allowed` says
whether a worker may be used there, this file says how. Only a yolo session with --run uses it;
outside one, only `histos doctor` reads it. It lives in HISTOS_HOME, never in a vault, so opening
someone else's vault can never run anything. This module only reads and validates: it runs no
process.

Missing file: None, the normal case. A file that exists but is invalid is an error, never
"no workers" -- a broken file must not silently look like an empty one.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft202012Validator

from . import events, validation
from .errors import HistosError

FILENAME = "workers.json"
SCHEMA_FILENAME = "histos-workers.schema.json"
TYPES_THIS_VERSION = ("cli-headless",)


@dataclass(frozen=True)
class Worker:
    name: str
    type: str
    command: tuple[str, ...]
    models: tuple[str, ...]
    max_concurrency: int
    timeout_sec: int
    host: str
    token_source: dict

    @property
    def metered(self) -> bool:
        return self.token_source.get("kind") != "unmetered"

    def serves(self, model: str | None, aliases: dict[str, str] | None = None) -> bool:
        target = _canon(model, aliases)
        return target is not None and any(_canon(m, aliases) == target for m in self.models)


@dataclass(frozen=True)
class Registry:
    workers: tuple[Worker, ...]

    def find(self, name: str) -> Worker | None:
        return next((w for w in self.workers if w.name == name), None)

    def for_card(self, approved_model: str | None, approved_executor: str | None,
                 allowed_names, aliases: dict[str, str] | None = None) -> Worker | None:
        """Both keys: allowed in the vault AND serving the card's approved model. With an
        approved executor, that worker or none."""
        allowed = set(allowed_names or ())
        if approved_executor:
            w = self.find(approved_executor)
            return w if w and w.name in allowed and w.serves(approved_model, aliases) else None
        return next((w for w in self.workers if w.name in allowed and w.serves(approved_model, aliases)), None)

    def reviewers_for(self, builder: Worker, builder_model: str | None, allowed_names,
                      aliases: dict[str, str] | None = None) -> list[Worker]:
        """Workers that can review a card: first those serving another model (different blind
        spots), and last the builder's own worker, run as a separate session."""
        allowed = set(allowed_names or ())
        target = _canon(builder_model, aliases)
        others = [w for w in self.workers if w.name in allowed
                  and any(_canon(m, aliases) != target for m in w.models)]
        same = [builder] if builder.name in allowed else []
        return others + [w for w in same if w not in others]


def _canon(model: str | None, aliases: dict[str, str] | None) -> str | None:
    from .estimates import normalize_model  # estimates imports history; keep this module light
    name = normalize_model(model, aliases)
    return name.lower() if name else None


def path(home: Path | None = None) -> Path:
    return (home or events.home()) / FILENAME


def validate(raw: object) -> list[str]:
    """Schema errors plus what the schema can't say."""
    validator = Draft202012Validator(validation._load_named_schema(SCHEMA_FILENAME))
    errors = [f"{'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.message}"
              for e in sorted(validator.iter_errors(raw), key=lambda e: list(e.absolute_path))]
    if not isinstance(raw, dict) or not isinstance(raw.get("workers"), list):
        return errors
    seen: set[str] = set()
    for i, w in enumerate(raw["workers"]):
        if not isinstance(w, dict):
            continue
        name = w.get("name")
        if isinstance(name, str):
            if name in seen:
                errors.append(f"workers/{i}/name: duplicate worker name '{name}'")
            seen.add(name)
        command = w.get("command")
        if isinstance(command, str):
            errors.append(f"workers/{i}/command: must be a list of arguments, not a shell line -- "
                          f"use a list, e.g. {json.dumps(command.split())}")
        if w.get("type") in ("openai-http",):
            errors.append(f"workers/{i}/type: 'openai-http' needs Histos 4.1")
    return errors


def load(home: Path | None = None) -> Registry | None:
    target = path(home)
    if not target.exists():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise HistosError(f"{target}: can't be read: {e}") from e
    errors = validate(raw)
    if errors:
        raise HistosError(f"{target} is invalid:\n  " + "\n  ".join(errors))
    return Registry(tuple(
        Worker(name=w["name"], type=w["type"], command=tuple(w["command"]), models=tuple(w["models"]),
               max_concurrency=w["max_concurrency"], timeout_sec=w["timeout_sec"],
               host=w.get("host") or "local", token_source=dict(w["token_source"]))
        for w in raw["workers"]
    ))


def stray_files(vault_root: Path) -> list[Path]:
    """A workers.json inside a vault: never read, flagged by doctor as suspicious."""
    return [p for p in (vault_root / FILENAME, vault_root / events.LOG_DIR / FILENAME) if p.exists()]
