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
import urllib.parse
from dataclasses import dataclass, field, replace
from pathlib import Path

from jsonschema import Draft202012Validator

from . import events, validation
from .errors import HistosError

FILENAME = "workers.json"
SCHEMA_FILENAME = "histos-workers.schema.json"
CLI, HTTP = "cli-headless", "openai-http"
HTTP_TIMEOUT_SEC = 1800  # a CPU takes minutes to answer
HTTP_CARD_TYPES = ("cod",)  # a small model isn't given decisions unless the human says so
HTTP_HOSTS = ("127.0.0.1", "localhost")
MODEL = "{model}"      # in a command: Histos puts there the id of the model it wants
REQUESTED = "requested"  # Histos named the model in the command
DECLARED = "declared"    # only what the configuration or the orchestrator says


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
    model_ids: dict = field(default_factory=dict)
    card_types: tuple[str, ...] = ()        # the card prefixes it takes; empty: any
    url: str = ""                           # openai-http: where its server listens
    max_context_tokens: int | None = None   # openai-http: the most its prompt may take
    model_id: str = ""                      # openai-http: what to call the model of this run (`using`)

    @property
    def metered(self) -> bool:
        return self.token_source.get("kind") != "unmetered"

    def serves(self, model: str | None, aliases: dict[str, str] | None = None) -> bool:
        target = _canon(model, aliases)
        return target is not None and any(_canon(m, aliases) == target for m in self.models)

    def takes(self, card_id: str | None) -> bool:
        return not self.card_types or card_id is None or card_id.split("-", 1)[0] in self.card_types

    @property
    def passes_model(self) -> bool:
        return any(MODEL in arg for arg in self.command)

    @property
    def fixed_model(self) -> bool:
        """It's known which model works: Histos names it, or there is only one."""
        return self.passes_model or len(self.models) == 1

    def using(self, model: str | None, aliases: dict[str, str] | None = None) -> "Worker":
        """This worker with {model} in its command replaced by the id its CLI understands. An HTTP
        one is told the model in its request."""
        if not self.passes_model and self.type != HTTP:
            return self
        name = next((m for m in self.models if _canon(m, aliases) == _canon(model, aliases)), None)
        if name is None:
            raise HistosError(f"worker '{self.name}' doesn't serve {model}")
        if self.type == HTTP:
            return replace(self, model_id=self.model_ids.get(name, name))
        return replace(self, command=tuple(arg.replace(MODEL, self.model_ids[name]) for arg in self.command))

    def model_record(self, model: str | None) -> dict:
        """What the state and the events say about an execution's model, and how it's known. Never
        more than that: Histos doesn't see which model answered."""
        if self.passes_model:
            return {"model": model, "source": REQUESTED}
        return {"model": " or ".join(self.models), "source": DECLARED}

    def review_model(self, builder_model: str | None, aliases: dict[str, str] | None = None) -> str:
        """The model to ask for in a review nobody fixed: another one than the builder's, if it has it."""
        target = _canon(builder_model, aliases)
        return next((m for m in self.models if _canon(m, aliases) != target), self.models[0])


@dataclass(frozen=True)
class Registry:
    workers: tuple[Worker, ...]

    def find(self, name: str) -> Worker | None:
        return next((w for w in self.workers if w.name == name), None)

    def for_card(self, approved_model: str | None, approved_executor: str | None,
                 allowed_names, aliases: dict[str, str] | None = None, *, card_id: str | None = None) -> Worker | None:
        """Both keys: allowed in the vault AND serving the card's approved model; and it must take
        cards of that type. With an approved executor, that worker or none."""
        allowed = set(allowed_names or ())
        if approved_executor:
            w = self.find(approved_executor)
            return w if w and w.name in allowed and w.serves(approved_model, aliases) and w.takes(card_id) else None
        return next((w for w in self.workers
                     if w.name in allowed and w.serves(approved_model, aliases) and w.takes(card_id)), None)

    def reviewers_for(self, builder: Worker, builder_model: str | None, allowed_names,
                      aliases: dict[str, str] | None = None, *, card_id: str | None = None) -> list[Worker]:
        """Workers that can review a card: first those serving another model (different blind
        spots), and last the builder's own worker, run as a separate session."""
        allowed = set(allowed_names or ())
        target = _canon(builder_model, aliases)
        others = [w for w in self.workers if w.name in allowed and w.takes(card_id)
                  and any(_canon(m, aliases) != target for m in w.models)]
        same = [builder] if builder.name in allowed and builder.takes(card_id) else []
        return others + [w for w in same if w not in others]


def serving(usable: list[Worker], model: str, aliases: dict[str, str] | None = None) -> list[Worker]:
    """The workers that can be asked for this exact model as reviewers (`--reviewer-model`)."""
    return [w for w in usable if w.fixed_model and w.serves(model, aliases)]


def _canon(model: str | None, aliases: dict[str, str] | None) -> str | None:
    from .estimates import normalize_model  # estimates imports history; keep this module light
    name = normalize_model(model, aliases)
    return name.lower() if name else None


def local_port_and_path(url: str) -> tuple[int, str]:
    """(port, path before /v1/...) of an openai-http worker. ValueError unless it's this machine."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in HTTP_HOSTS or "@" in parts.netloc or parts.query or parts.fragment:
        raise ValueError(url)
    return parts.port or 80, parts.path.rstrip("/").removesuffix("/v1")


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
        models, ids = w.get("models"), w.get("model_ids")
        if isinstance(command, list) and any(isinstance(a, str) and MODEL in a for a in command) \
                and isinstance(models, list):
            missing = [m for m in models if not isinstance(ids, dict) or m not in ids]
            if missing:
                errors.append(f"workers/{i}/model_ids: the command uses {MODEL}, so it needs the id its CLI "
                              f"understands for {', '.join(map(str, missing))}")
        foreign = ("command",) if w.get("type") == HTTP else ("url", "max_context_tokens")
        errors += [f"workers/{i}/{key}: a worker of type '{w.get('type')}' doesn't have it" for key in foreign if key in w]
        if w.get("type") == HTTP and isinstance(w.get("url"), str):
            try:
                local_port_and_path(w["url"])
            except ValueError:
                errors.append(f"workers/{i}/url: must be on this machine, like http://127.0.0.1:8080 -- "
                              "Histos sends your code there")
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
        Worker(name=w["name"], type=w["type"], command=tuple(w.get("command") or ()), models=tuple(w["models"]),
               max_concurrency=w.get("max_concurrency", 1), timeout_sec=w.get("timeout_sec", HTTP_TIMEOUT_SEC),
               host=w.get("host") or "local", token_source=dict(w["token_source"]),
               model_ids=dict(w.get("model_ids") or {}),
               card_types=tuple(w.get("card_types") or (HTTP_CARD_TYPES if w["type"] == HTTP else ())),
               url=w.get("url") or "", max_context_tokens=w.get("max_context_tokens"))
        for w in raw["workers"]
    ))


def stray_files(vault_root: Path) -> list[Path]:
    """A workers.json inside a vault: never read, flagged by doctor as suspicious."""
    return [p for p in (vault_root / FILENAME, vault_root / events.LOG_DIR / FILENAME) if p.exists()]
