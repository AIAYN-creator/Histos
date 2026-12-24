"""How long an open card will take, from the cards like it that were already closed (dec-estimador).

Pure functions: nothing here reads or writes the disk -- everything comes in through the
arguments, so it's tested with invented samples. Descriptive statistics only, deterministic and
explainable: the median is "the usual", the 80th percentile (nearest rank, no interpolation) is
"if it goes badly". The groups and MIN_SAMPLES live only here, so `--coverage` can reuse them.

Two estimates per card, each with its own groups:

- agent time depends on the card: (tier, type, dependencies 0/1/2+), then (tier, type), then (tier);
- review time depends on the human: (type), then every card.

The review figure is built from `Sample.review_active_hours` -- the hours the human really spent
(calendar time minus their `histos pause` periods) -- not from the calendar `review_hours`.
"""
from __future__ import annotations

import math
import re
import dataclasses
import statistics
from dataclasses import dataclass
from functools import cached_property

from .history import Sample

MIN_SAMPLES = 5
RECENT = 30
ANY = "*"  # a group position that matches everything

Group = tuple  # (tier, type, dependencies), each position a value or ANY

VENDOR_PREFIXES = ("anthropic/", "anthropic ", "openai/", "openai ", "google/", "claude/", "claude ")

_CANONICAL_WORDS = {
    "opus": "Opus",
    "sonnet": "Sonnet",
    "haiku": "Haiku",
    "gemini": "Gemini",
    "claude": "Claude",
}


def _canonical_word(w: str) -> str:
    low = w.lower()
    if low in _CANONICAL_WORDS:
        return _CANONICAL_WORDS[low]
    if low == "gpt" or low.startswith("gpt-"):
        return "GPT" + w[3:]
    if any(c.islower() for c in w) and not any(c.isupper() for c in w):
        for i, c in enumerate(w):
            if c.isalpha():
                return w[:i] + c.upper() + w[i + 1:]
    return w


def _canonical_display(text: str) -> str:
    tokens = text.split(" ")
    return " ".join(_canonical_word(t) for t in tokens)


def normalize_model(name: str | None, aliases: dict[str, str] | None = None) -> str | None:
    """Normalize equivalent model names (whitespace collapsing, case-insensitivity, vendor prefix
    stripping e.g. 'Claude Opus 5.5' -> 'Opus 5.5', and custom alias mapping)."""
    if name is None or not isinstance(name, str):
        return None
    collapsed = " ".join(name.strip().split())
    if not collapsed:
        return None

    if aliases:
        lookup = collapsed.lower()
        for k, v in aliases.items():
            if isinstance(k, str) and " ".join(k.strip().split()).lower() == lookup:
                if isinstance(v, str) and v.strip():
                    return normalize_model(v, aliases=None)

    stripped = collapsed
    while True:
        matched = False
        low = stripped.lower()
        for prefix in VENDOR_PREFIXES:
            if low.startswith(prefix):
                remainder = stripped[len(prefix):].strip()
                if remainder:
                    stripped = remainder
                    matched = True
                    break
        if not matched:
            break

    return _canonical_display(stripped)


def normalize_executor(name: str | None) -> str | None:
    """Normalize an executor identifier (trimmed, empty -> None)."""
    if name is None or not isinstance(name, str):
        return None
    stripped = name.strip()
    return stripped or None


@dataclass(frozen=True)
class Row:
    """A closed card's sample with its type, the traits groups are made of."""
    sample: Sample
    type: str | None

    @cached_property
    def key(self) -> tuple:  # compared once per group: worked out once
        return (self.sample.tier, self.type, dependency_bucket(self.sample.dependencies))


@dataclass(frozen=True)
class Estimate:
    median: float
    p80: float
    n: int
    basis: str  # the group used, e.g. "exec · cod · 7 cards"


@dataclass(frozen=True)
class Missing:
    needed: int  # samples the closest group still lacks


@dataclass(frozen=True)
class Unclassified:
    """The card has no tier yet, so there is no agent estimate."""


UNCLASSIFIED = Unclassified()


@dataclass(frozen=True)
class Human:
    """A card assigned to the human: an agent's history says nothing about it."""
    usual_hours: float | None  # the median of the human's closed tasks, if they gave any hours


@dataclass(frozen=True)
class CardEstimate:
    agent: Estimate | Missing | Unclassified | Human
    review: Estimate | Missing | Human


def dependency_bucket(count: int) -> int:
    return min(count, 2)  # 0, 1 or 2+


# --- Types ---------------------------------------------------------------------------------

_USES_PREFIXES = (2, 3)  # at least two thirds of a vault's cards must share a prefix


def _prefix(card_id: str) -> str | None:
    """What goes before the first '-' (dec-tiempos -> dec) or the letters before the numbers
    (cap3 -> cap)."""
    if "-" in card_id:
        return card_id.split("-", 1)[0] or None
    m = re.match(r"[^\W\d_]+", card_id)
    return m.group(0) if m else None


def card_types(card_ids: list[str]) -> dict[str, str | None]:
    """The type of each card of ONE vault. It only counts if the vault really uses prefixes: at
    least two thirds of its cards share a prefix with another one. Otherwise every type is None."""
    prefixes = {card_id: _prefix(card_id) for card_id in card_ids}
    counts: dict[str, int] = {}
    for p in prefixes.values():
        if p:
            counts[p] = counts.get(p, 0) + 1
    sharing = sum(1 for p in prefixes.values() if p and counts[p] > 1)
    num, den = _USES_PREFIXES
    if not card_ids or sharing * den < num * len(card_ids):
        return {card_id: None for card_id in card_ids}
    return prefixes


class Rows(list):
    """The rows `typed()` returns, remembering which of them each group holds. Estimating an open
    card looks at the same few groups again and again, and walking every closed card for each
    one is what made commands slow with thousands of them: each group is worked out once."""

    def __init__(self, rows=()) -> None:
        super().__init__(rows)
        self._groups: dict[tuple, list[Row]] = {}
        self._by_model: dict[str, Rows] = {}
        self._by_executor: dict[str, Rows] = {}
        self._by_executor_model: dict[tuple, Rows] = {}

    def members(self, group: tuple) -> list[Row]:
        """The rows in `group`, oldest approval first."""
        found = self._groups.get(group)
        if found is None:
            found = self._groups[group] = _sorted_members(group, self)
        return found

    def of_model(self, model: str, aliases: dict[str, str] | None = None) -> list[Row]:
        """Caches and returns rows matching normalize_model(model, aliases)."""
        target = normalize_model(model, aliases)
        if target is None:
            return Rows()
        cache_key = target if not aliases else (target, tuple(sorted(aliases.items())))
        found = self._by_model.get(cache_key)
        if found is None:
            found = self._by_model[cache_key] = Rows(
                r for r in self if normalize_model(r.sample.model, aliases) == target
            )
        return found

    def of_executor(self, executor: str) -> "Rows":
        """Caches and returns rows matching normalize_executor(executor)."""
        target = normalize_executor(executor)
        if target is None:
            return Rows()
        found = self._by_executor.get(target)
        if found is None:
            found = self._by_executor[target] = Rows(
                r for r in self if normalize_executor(r.sample.executor) == target
            )
        return found

    def of_executor_model(self, executor: str, model: str, aliases: dict[str, str] | None = None) -> "Rows":
        """Caches and returns rows matching both executor and normalized model."""
        target_exec = normalize_executor(executor)
        target_model = normalize_model(model, aliases)
        if target_exec is None or target_model is None:
            return Rows()
        cache_key = (target_exec, target_model, tuple(sorted(aliases.items())) if aliases else ())
        found = self._by_executor_model.get(cache_key)
        if found is None:
            found = self._by_executor_model[cache_key] = Rows(
                r for r in self.of_executor(target_exec)
                if normalize_model(r.sample.model, aliases) == target_model
            )
        return found


def _sorted_members(group: tuple, rows: list[Row]) -> list[Row]:
    return sorted((r for r in rows if _matches(group, r.key)), key=lambda r: r.sample.approved_at)


def _members_of(group: tuple, rows: list[Row]) -> list[Row]:
    return rows.members(group) if isinstance(rows, Rows) else _sorted_members(group, rows)


def typed(samples: list[Sample], card_ids_by_vault: dict[str, list[str]]) -> Rows:
    """Each sample with its type, read with the card ids of ITS vault (a `cod` in one vault and
    a `cod` in another are the same type; a vault without prefixes gives None)."""
    types = {vault: card_types(ids) for vault, ids in card_ids_by_vault.items()}
    return Rows(Row(s, types.get(s.vault, {}).get(s.card)) for s in samples)


# --- Groups --------------------------------------------------------------------------------

def agent_groups(tier: str | None, type_: str | None, dependencies: int) -> list[Group]:
    """From the most specific to the most general. Without a type only the tier group applies.
    A card without a tier (created before tiers existed) falls back to every tier at once."""
    tier = tier or ANY
    groups: list[Group] = []
    if type_:
        groups += [(tier, type_, dependency_bucket(dependencies)), (tier, type_, ANY)]
    groups.append((tier, ANY, ANY))
    return groups


def review_groups(type_: str | None) -> list[Group]:
    return ([(ANY, type_, ANY)] if type_ else []) + [(ANY, ANY, ANY)]


def _matches(group: Group, key: tuple) -> bool:
    return all(g == ANY or g == k for g, k in zip(group, key))


def basis_text(group: Group, n: int, *, model: str | None = None, executor: str | None = None) -> str:
    tier, type_, deps = group
    parts = [tier] if tier != ANY else []
    if type_ != ANY:
        parts.append(type_)
    if deps != ANY:
        parts.append(f"{deps}{'+' if deps == 2 else ''} deps")
    if not parts:
        parts.append("all")
    if model:
        parts.insert(0, model)
    if executor:
        parts.insert(0, executor)
    return " · ".join(parts + [f"{n} cards"])


# --- Numbers -------------------------------------------------------------------------------

def percentile80(values: list[float]) -> float:
    """Nearest rank: the smallest value with at least 80% of the data at or below it."""
    ordered = sorted(values)
    return ordered[math.ceil(0.8 * len(ordered)) - 1]


def estimate(rows: list[Row], groups: list[Group], value, *, model: str | None = None, executor: str | None = None) -> Estimate | Missing:
    """The first group with MIN_SAMPLES rows, from its RECENT most recent ones. `value` picks the
    number out of a sample. If no group qualifies: how many the closest one lacks."""
    best = 0
    for group in groups:
        members = _members_of(group, rows)
        if len(members) >= MIN_SAMPLES:
            recent = members[-RECENT:]
            numbers = [value(r.sample) for r in recent]
            return Estimate(median=statistics.median(numbers), p80=percentile80(numbers),
                            n=len(recent), basis=basis_text(group, len(members), model=model, executor=executor))
        best = max(best, len(members))
    return Missing(needed=MIN_SAMPLES - best)


def agent_value(sample: Sample) -> float:
    return sample.agent_hours


def review_value(sample: Sample) -> float:
    # The human's real effort: calendar review time minus the hours they were away.
    return sample.review_active_hours


def for_card(rows: list[Row], tier: str | None, type_: str | None, dependencies: int,
             model: str | None = None, *, executor: str | None = None,
             aliases: dict[str, str] | None = None) -> CardEstimate:
    """With an approved executor/model, the agent estimate tries `(executor, model)` first, then
    `executor`, then `model`, and finally all cards across tiers/groups."""
    groups = agent_groups(tier, type_, dependencies)
    norm_exec = normalize_executor(executor)
    norm_model = normalize_model(model, aliases)
    agent: Estimate | Missing = Missing(needed=MIN_SAMPLES)

    if norm_exec:
        if norm_model:
            em_rows = rows.of_executor_model(norm_exec, norm_model, aliases=aliases) if isinstance(rows, Rows) else [
                r for r in rows
                if normalize_executor(r.sample.executor) == norm_exec
                and normalize_model(r.sample.model, aliases) == norm_model
            ]
            agent = estimate(em_rows, groups, agent_value, model=norm_model, executor=norm_exec)
        if isinstance(agent, Missing):
            exec_rows = rows.of_executor(norm_exec) if isinstance(rows, Rows) else [
                r for r in rows if normalize_executor(r.sample.executor) == norm_exec
            ]
            agent = estimate(exec_rows, groups, agent_value, executor=norm_exec)

    if isinstance(agent, Missing) and norm_model:
        model_rows = rows.of_model(norm_model, aliases=aliases) if isinstance(rows, Rows) else [
            r for r in rows if normalize_model(r.sample.model, aliases) == norm_model
        ]
        agent = estimate(model_rows, groups, agent_value, model=norm_model)

    if isinstance(agent, Missing):
        agent = estimate(rows, groups, agent_value)

    return CardEstimate(agent=agent, review=estimate(rows, review_groups(type_), review_value))


# --- Outliers ------------------------------------------------------------------------------

MAX_MADS = 3.5           # dec-tiempo-activo
MIN_TO_JUDGE = 20        # with fewer closed cards nothing is left out
FLOOR_HOURS = 1 / 60     # less than a minute counts as one, or its logarithm would run away


@dataclass(frozen=True)
class Excluded:
    """A closed card too far from its estimate to say what is usual: a night left In progress, say."""
    sample: Sample
    real_hours: float
    estimated_hours: float
    mads: float  # how far from the usual, in median absolute deviations

    @property
    def reason(self) -> str:
        times = max(self.real_hours, FLOOR_HOURS) / max(self.estimated_hours, FLOOR_HOURS)
        how = f"{times:.0f} times its estimate" if times >= 1 else f"1/{1 / times:.0f} of its estimate"
        return f"{how}, {self.mads:.1f} MAD from the usual (the limit is {MAX_MADS})"


def typical(samples: list[Sample]) -> tuple[list[Sample], list[Excluded]]:
    """(the samples that say what is usual, the ones left out, furthest first). It compares the
    agent's time with its estimate, as a ratio in logarithms: the median and the median absolute deviation,
    which a few wild values can't move. A card without an estimate can't be judged and stays."""
    judged = [(math.log(max(s.agent_hours, FLOOR_HOURS) / max(s.estimated_hours, FLOOR_HOURS)), s)
              for s in samples if s.estimated_hours]
    if len(judged) < MIN_TO_JUDGE:
        return list(samples), []
    middle = statistics.median(ratio for ratio, _ in judged)
    mad = statistics.median(abs(ratio - middle) for ratio, _ in judged)
    if mad == 0:  # over half are the same: there is no scale to measure the others with
        return list(samples), []
    out = [Excluded(s, s.agent_hours, s.estimated_hours, abs(ratio - middle) / mad) for ratio, s in judged
           if abs(ratio - middle) / mad > MAX_MADS]
    gone = {(e.sample.vault, e.sample.card) for e in out}
    return [s for s in samples if (s.vault, s.card) not in gone], sorted(out, key=lambda e: -e.mads)


# --- Coverage ------------------------------------------------------------------------------

TIER_ORDER = ("fast", "exec", "reasoning")  # cheapest first, for listings
OUTLIER_AGENT_HOURS = 7 * 24  # an agent stretch longer than this looks forgotten In progress (dec-tiempos)


def _members(group: Group, rows: list[Row]) -> int:
    return len(_members_of(group, rows))


def _sort_key(group: Group) -> tuple:
    tier, type_, deps = group
    return (TIER_ORDER.index(tier) if tier in TIER_ORDER else len(TIER_ORDER), tier or "",
            type_ == ANY, type_ if type_ != ANY else "", deps == ANY, deps if deps != ANY else 0)


def _coverage(rows: list[Row], ladders: list[list[Group]]) -> list[tuple[Group, int]]:
    """Every group of the given ladders (one per row), with how many rows it holds. Only groups
    some row belongs to appear, ordered by tier, then type, then deps (the most specific first)."""
    found = {group for ladder in ladders for group in ladder}
    return sorted(((g, _members(g, rows)) for g in found), key=lambda item: _sort_key(item[0]))


def agent_coverage(rows: list[Row]) -> list[tuple[Group, int]]:
    """The groups agent estimates use (agent_groups), with their sample counts. A sample without
    a tier belongs to no group, as in `for_card`."""
    return _coverage(rows, [agent_groups(r.sample.tier, r.type, r.sample.dependencies)
                            for r in rows if r.sample.tier])


def agent_model_coverage(rows: list[Row], aliases: dict[str, str] | None = None) -> list[tuple[str, int]]:
    """Each distinct approved sample.model normalized with closed card count, sorted cleanly."""
    counts: dict[str, int] = {}
    for r in rows:
        norm = normalize_model(r.sample.model, aliases)
        if norm:
            counts[norm] = counts.get(norm, 0) + 1
    return sorted(counts.items(), key=lambda item: item[0])


def agent_executor_coverage(rows: list[Row]) -> list[tuple[str, int]]:
    """Each distinct approved sample.executor with closed card count, sorted cleanly."""
    counts: dict[str, int] = {}
    for r in rows:
        norm = normalize_executor(r.sample.executor)
        if norm:
            counts[norm] = counts.get(norm, 0) + 1
    return sorted(counts.items(), key=lambda item: item[0])


def model_coverage(samples: list[Sample], aliases: dict[str, str] | None = None) -> list[tuple[str, int]]:
    """Closed cards per approved model, most cards first; cards without a model are left out."""
    counts: dict[str, int] = {}
    for s in samples:
        norm = normalize_model(s.model, aliases) if aliases is not None else s.model
        if norm:
            counts[norm] = counts.get(norm, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def review_coverage(rows: list[Row]) -> list[tuple[Group, int]]:
    """The groups review estimates use (review_groups), with their sample counts."""
    return _coverage(rows, [review_groups(r.type) for r in rows])


def group_label(group: Group) -> str:
    tier, type_, deps = group
    parts = [tier] if tier != ANY else []
    if type_ != ANY:
        parts.append(type_)
    if deps != ANY:
        parts.append(f"{deps}{'+' if deps == 2 else ''} dep{'' if deps == 1 else 's'}")
    return " · ".join(parts) or "all cards"


def still_needed(count: int) -> int:
    return max(0, MIN_SAMPLES - count)


def outliers(samples: list[Sample]) -> list[Sample]:
    """Samples whose agent time looks wrong (OUTLIER_AGENT_HOURS), longest first."""
    return sorted((s for s in samples if s.agent_hours > OUTLIER_AGENT_HOURS),
                  key=lambda s: -s.agent_hours)


# --- Showing durations ---------------------------------------------------------------------

def format_hours(hours: float) -> str:
    """Rounded on purpose ("~3 h", not "2.87 h"): a false precision misleads. Under 1 h, minutes
    to the nearest 5 (at least "~5 min"); up to 24 h, hours (one decimal only below 10); from
    24 h, days with one decimal."""
    minutes = max(5, round(hours * 12) * 5)  # round(hours * 60 / 5) * 5
    if hours < 1 and minutes < 60:
        return f"~{minutes} min"
    if hours < 10:
        rounded = round(hours, 1)
    else:
        rounded = round(hours)
    if rounded < 24:
        return f"~{_plain(rounded)} h"
    return f"~{_plain(round(hours / 24, 1))} d"


def _plain(number: float) -> str:
    return str(int(number)) if number == int(number) else str(number)


def format_estimate(name: str, e: Estimate | Missing | Unclassified) -> str | None:
    if isinstance(e, Unclassified):
        return None
    if isinstance(e, Missing):
        return f"{name} no data ({e.needed} more needed)"
    return f"{name} {format_hours(e.median)} (≤{format_hours(e.p80)[1:]})"


def status_parts(e: CardEstimate) -> list[str]:
    """['agent ~25 min (≤50 min)', 'review ~3 h (≤1 d)'] -- the agent part is left out for an
    unclassified card (status says 'unclassified' itself)."""
    if isinstance(e.agent, Human):
        return ["human " + ("no data" if e.agent.usual_hours is None else format_hours(e.agent.usual_hours))]
    return [p for p in (format_estimate("agent", e.agent), format_estimate("review", e.review)) if p]
