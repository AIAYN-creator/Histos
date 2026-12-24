"""What a token costs: the vault's `token_pricing`, then the list the human downloaded with
`histos prices update` (~/.histos/prices.json), then the table below (decision dec-precios-auto).

Each price in prices.json says from what day it is known, and a message is priced with the one of
its day: a new price is added, the previous one stays. `update` is the only thing in Histos that
opens the network, it is the human's, and the request carries nothing about them or the project.
"""
from __future__ import annotations

import http.client
import json
import math
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable

from . import events
from .errors import HistosError
from .fsutil import write_text_atomic

FILENAME = "prices.json"
URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
SCHEMES = ("https",)
TIMEOUT_SEC = 30
MAX_BYTES = 32 * 1024 * 1024
STALE_DAYS = 60
PROVIDERS = ("anthropic", "gemini", "openai")
MODES = ("chat", "responses")


@dataclass(frozen=True)
class ModelPricing:
    """USD per 1M tokens. A None cache rate isn't known: the cost that needs it is approximate."""
    input_per_1m: float
    output_per_1m: float
    cache_write_per_1m: float | None = 0.0
    cache_read_per_1m: float | None = 0.0
    cache_write_1h_per_1m: float | None = None
    # Dearer when the prompt passes a size: ((tokens, prices), ...), smallest first.
    above: tuple[tuple[int, "ModelPricing"], ...] = ()

    def for_prompt(self, tokens: int) -> "ModelPricing":
        found = self
        for limit, pricing in self.above:
            if tokens > limit:
                found = pricing
        return found


# Built in, so there is a cost without downloading anything. Checked on 2026-12-24 against
# https://platform.claude.com/docs/en/about-claude/pricing (from the 4.5 family on).
DEFAULT_PRICING: dict[str, ModelPricing] = {
    "claude-fable-5-2": ModelPricing(8.0, 40.0, 10.0, 0.20, 16.0),
    "claude-fable-5-1": ModelPricing(10.0, 50.0, 12.5, 0.25, 20.0),
    "claude-fable-5": ModelPricing(10.0, 50.0, 12.5, 1.0, 20.0),
    "claude-opus-5-6": ModelPricing(4.0, 20.0, 5.0, 0.20, 8.0),
    "claude-opus-5-5": ModelPricing(4.0, 20.0, 5.0, 0.20, 8.0),
    "claude-opus-5": ModelPricing(5.0, 25.0, 6.25, 0.50, 10.0),
    "claude-opus-4-8": ModelPricing(5.0, 25.0, 6.25, 0.50, 10.0),
    "claude-opus-4-7": ModelPricing(5.0, 25.0, 6.25, 0.50, 10.0),
    "claude-opus-4-6": ModelPricing(5.0, 25.0, 6.25, 0.50, 10.0),
    "claude-opus-4-5": ModelPricing(5.0, 25.0, 6.25, 0.50, 10.0),
    "claude-opus-4-1": ModelPricing(15.0, 75.0, 18.75, 1.50, 30.0),
    "claude-opus-4": ModelPricing(15.0, 75.0, 18.75, 1.50, 30.0),
    "claude-sonnet-5-6": ModelPricing(2.0, 10.0, 2.5, 0.10, 4.0),
    "claude-sonnet-5-5": ModelPricing(2.0, 10.0, 2.5, 0.10, 4.0),
    "claude-sonnet-5": ModelPricing(2.0, 10.0, 2.5, 0.20, 4.0),
    "claude-sonnet-4-6": ModelPricing(3.0, 15.0, 3.75, 0.30, 6.0),
    "claude-sonnet-4-5": ModelPricing(3.0, 15.0, 3.75, 0.30, 6.0),
    "claude-sonnet-4": ModelPricing(3.0, 15.0, 3.75, 0.30, 6.0),
    "claude-3-7-sonnet": ModelPricing(3.0, 15.0, 3.75, 0.30, 6.0),
    "claude-3-5-sonnet": ModelPricing(3.0, 15.0, 3.75, 0.30, 6.0),
    "claude-haiku-5-5": ModelPricing(0.10, 0.50, 0.125, 0.01, 0.20,
                                     above=((100_000, ModelPricing(0.50, 2.50, 0.625, 0.05, 1.0)),)),
    "claude-haiku-4-5": ModelPricing(1.0, 5.0, 1.25, 0.10, 2.0),
    "claude-3-5-haiku": ModelPricing(0.80, 4.0, 1.00, 0.08, 1.6),
    "claude-3-haiku": ModelPricing(0.25, 1.25, 0.30, 0.03, 0.50),
}

_DATE_SUFFIX_RE = re.compile(r"-(?:20\d{6}|latest)$")
_BEDROCK_SUFFIX_RE = re.compile(r"-v\d+:\d+$")
_PROVIDER_PREFIX_RE = re.compile(r"^(?:(?:us|eu|global)\.)?anthropic\.")


def names(model: str | None) -> list[str]:
    """What a model may be called in a price table, the most exact name first."""
    norm = (model or "").strip().lower()
    if not norm:
        return []
    stripped = _BEDROCK_SUFFIX_RE.sub("", _PROVIDER_PREFIX_RE.sub("", norm))
    return list(dict.fromkeys([norm, stripped, _DATE_SUFFIX_RE.sub("", stripped)]))


@dataclass(frozen=True)
class Known:
    """A price and the first day it was seen."""
    since: str  # YYYY-MM-DD
    pricing: ModelPricing


@dataclass(frozen=True)
class PriceList:
    """prices.json."""
    source: str
    fetched_at: str
    models: dict[str, tuple[Known, ...]]  # each model's prices, oldest first


@dataclass(frozen=True)
class Cost:
    usd: float
    approximate: bool


@dataclass(frozen=True)
class Book:
    """Every price in force, in order of priority."""
    overrides: dict[str, ModelPricing] = field(default_factory=dict)
    listed: PriceList | None = None

    def find(self, model: str | None, day: str) -> tuple[ModelPricing, bool] | None:
        """(the price on that day, whether it's from before we knew one) or None."""
        candidates = names(model)
        for name in candidates:
            if name in self.overrides:
                return self.overrides[name], False
        for name in candidates:
            known = self.listed.models.get(name) if self.listed else None
            if known:
                in_force = [k for k in known if k.since <= day]
                return (in_force[-1].pricing, False) if in_force else (known[0].pricing, True)
        for name in candidates:
            if name in DEFAULT_PRICING:
                return DEFAULT_PRICING[name], False
        return None

    def cost(self, record) -> Cost | None:
        """What a tokens.UsageRecord costs through the API. None if its model has no price."""
        found = self.find(record.model, record.ts.astimezone(timezone.utc).date().isoformat())
        if found is None:
            return None
        pricing, approximate = found
        writes, reads, hour = record.cache_creation_tokens, record.cache_read_tokens, record.cache_creation_1h_tokens
        rate = pricing.for_prompt(record.input_tokens + writes + reads)
        write_rate = rate.input_per_1m if rate.cache_write_per_1m is None else rate.cache_write_per_1m
        hour_rate = write_rate if rate.cache_write_1h_per_1m is None else rate.cache_write_1h_per_1m
        read_rate = rate.input_per_1m if rate.cache_read_per_1m is None else rate.cache_read_per_1m
        approximate = (approximate or not record.cache_split_known
                       or (writes > hour and rate.cache_write_per_1m is None)
                       or (hour > 0 and rate.cache_write_1h_per_1m is None)
                       or (reads > 0 and rate.cache_read_per_1m is None))
        usd = (record.input_tokens * rate.input_per_1m + record.output_tokens * rate.output_per_1m
               + (writes - hour) * write_rate + hour * hour_rate + reads * read_rate) / 1_000_000
        return Cost(usd, approximate)

    def origin(self) -> str:
        return f"prices of {self.listed.fetched_at[:10]}" if self.listed else "built-in prices"


def book(overrides=None, home: Path | None = None) -> Book:
    """`overrides` is the config's token_pricing. A prices.json that can't be read counts as none
    (`histos doctor` says so): a cost must never break a report."""
    own = {
        name.strip().lower(): ModelPricing(float(r.input_per_1m), float(r.output_per_1m), float(r.cache_write_per_1m),
                                           float(r.cache_read_per_1m), r.cache_write_1h_per_1m)
        for name, r in (overrides or {}).items() if name.strip()
    }
    try:
        listed = load(home)
    except HistosError:
        listed = None
    return Book(own, listed)


# ---- prices.json ----------------------------------------------------------------------------

_RATES = ("input_per_1m", "output_per_1m", "cache_write_per_1m", "cache_read_per_1m", "cache_write_1h_per_1m")


def path(home: Path | None = None) -> Path:
    return (home or events.home()) / FILENAME


def _dump(p: ModelPricing) -> dict:
    data = {name: getattr(p, name) for name in _RATES if getattr(p, name) is not None}
    if p.above:
        data["above"] = [{"tokens": limit, **_dump(dear)} for limit, dear in p.above]
    return data


def _parse(data: dict) -> ModelPricing:
    rates = {name: data.get(name) for name in _RATES}
    if not all(_is_rate(v) or (v is None and name.startswith("cache")) for name, v in rates.items()):
        raise ValueError("bad price")
    return ModelPricing(**rates, above=tuple(sorted(((int(a["tokens"]), _parse(a)) for a in data.get("above") or []),
                                                    key=lambda a: a[0])))


def _is_rate(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def load(home: Path | None = None) -> PriceList | None:
    """None if nothing was ever downloaded; HistosError if the file is broken."""
    target = path(home)
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        datetime.fromisoformat(data["fetched_at"].replace("Z", "+00:00"))
        models = {name: tuple(Known(date.fromisoformat(e["from"]).isoformat(), _parse(e)) for e in entries)
                  for name, entries in data["models"].items()}
        return PriceList(str(data["source"]), data["fetched_at"], models)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise HistosError(f"can't read {target} ({e}) -- run: histos prices update") from None


def save(prices: PriceList, home: Path | None = None) -> None:
    target = path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = {"v": 1, "source": prices.source, "fetched_at": prices.fetched_at,
            "models": {name: [{"from": k.since, **_dump(k.pricing)} for k in known]
                       for name, known in sorted(prices.models.items())}}
    write_text_atomic(target, json.dumps(data, indent=1) + "\n")


def age_days(prices: PriceList, now: datetime | None = None) -> int:
    fetched = datetime.fromisoformat(prices.fetched_at.replace("Z", "+00:00"))
    return ((now or datetime.now(timezone.utc)) - fetched).days


# ---- update ---------------------------------------------------------------------------------

class _SameScheme(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_scheme(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_scheme(url: str) -> None:
    if url.split(":", 1)[0].lower() not in SCHEMES:
        raise HistosError(f"the price list isn't served over https: {url}")


def download() -> dict:
    """The public list, as it is. HistosError on any problem."""
    _check_scheme(URL)
    request = urllib.request.Request(URL, headers={"User-Agent": "histos"})
    try:
        with urllib.request.build_opener(_SameScheme).open(request, timeout=TIMEOUT_SEC) as response:
            raw = response.read(MAX_BYTES + 1)
            expected = response.headers.get("Content-Length")
    except urllib.error.HTTPError as e:
        raise HistosError(f"the price list's server answered {e.code}") from None
    except (OSError, http.client.HTTPException) as e:
        raise HistosError(f"couldn't download the price list: {getattr(e, 'reason', None) or e}") from None
    if len(raw) > MAX_BYTES:
        raise HistosError(f"the price list is over {MAX_BYTES // 1024 // 1024} MB")
    if expected and expected.isdigit() and len(raw) < int(expected):
        raise HistosError("the download of the price list was cut off")
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise HistosError("the price list isn't valid JSON") from None
    if not isinstance(data, dict):
        raise HistosError("the price list doesn't have the expected format")
    return data


_FIELDS = {"input_per_1m": "input_cost_per_token", "output_per_1m": "output_cost_per_token",
           "cache_write_per_1m": "cache_creation_input_token_cost",
           "cache_read_per_1m": "cache_read_input_token_cost",
           "cache_write_1h_per_1m": "cache_creation_input_token_cost_above_1hr"}
_ABOVE_RE = re.compile(r"input_cost_per_token(_above_(\d+)k_tokens)")


def _from_list(entry: dict, suffix: str = "") -> ModelPricing:
    rates = {}
    for name, key in _FIELDS.items():
        value = entry.get(key + suffix)
        if value is None and name.startswith("cache"):
            rates[name] = None
        elif _is_rate(value):
            rates[name] = round(value * 1_000_000, 6)  # the list is per token
        else:
            raise ValueError(key + suffix)
    above = [] if suffix else sorted((int(m[2]) * 1000, m[1]) for k in entry if (m := _ABOVE_RE.fullmatch(k)))
    return ModelPricing(**rates, above=tuple((limit, _from_list(entry, s)) for limit, s in above))


def read_list(data: dict, used: Iterable[str] = ()) -> tuple[dict[str, ModelPricing], list[str]]:
    """(the prices Histos keeps, the entries it skipped because they make no sense): the models of
    Anthropic, Google and OpenAI, and any other the human's logs name."""
    wanted = {name for model in used for name in names(model)}
    found: dict[str, ModelPricing] = {}
    odd: list[str] = []
    for key, entry in data.items():
        if not isinstance(entry, dict):
            continue
        ours = entry.get("litellm_provider") in PROVIDERS and entry.get("mode") in MODES
        name = key.lower().removeprefix("gemini/") if ours else key.lower()
        if not (ours or name in wanted) or (entry.get("input_cost_per_token") is None
                                            and entry.get("output_cost_per_token") is None):
            continue
        try:
            found[name] = _from_list(entry)
        except ValueError:
            odd.append(key)
    return found, odd


@dataclass(frozen=True)
class Change:
    model: str
    old: ModelPricing | None
    new: ModelPricing


def merge(current: PriceList | None, found: dict[str, ModelPricing], now: datetime) -> tuple[PriceList, list[Change]]:
    """Adds an entry only where the price changed. Nothing is ever taken away."""
    models = dict(current.models) if current else {}
    changes = []
    for name, pricing in sorted(found.items()):
        known = models.get(name, ())
        if known and known[-1].pricing == pricing:
            continue
        changes.append(Change(name, known[-1].pricing if known else None, pricing))
        models[name] = (*known, Known(now.date().isoformat(), pricing))
    return PriceList(URL, now.isoformat(timespec="seconds"), models), changes


def missing(found: dict[str, ModelPricing], used: Iterable[str], prices: Book, day: str) -> list[str]:
    """Models the human uses that have a price today and the new list doesn't have: a sign that the
    list is broken. One that never had a price (a local model) isn't."""
    return sorted(m for m in used if prices.find(m, day) is not None and not any(n in found for n in names(m)))
