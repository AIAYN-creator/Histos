"""The output contract (cod-output-contract): an output counts only with exactly one `## Output`."""
import pytest
from conftest import run

from histos import canvas, contract, events
from histos.contract import ContractError, parse_builder, parse_review

NOISE = "Thinking...\nwarning: something\n"


def test_a_valid_builder_output_drops_the_noise(initialized_vault):
    d = parse_builder(NOISE + "## Output\n# Title\n\nThe proposal.\n")
    assert d.text == "# Title\n\nThe proposal.\n"
    path = contract.write_draft(initialized_vault, "cod-a", d)
    assert path.read_text(encoding="utf-8") == d.text and ".histos" in path.parts


@pytest.mark.parametrize("output, reason", [
    ("just talking", "no_output_section"),
    ("## Output: here it is\nx", "no_output_section"),
    ("## Output\nx\n## Output\ny", "several_output_sections"),
    ("## Output\n   \n", "empty"),
    ("## Output\n" + "x" * (contract.MAX_DRAFT_BYTES + 1), "too_large"),
], ids=["no-heading", "heading-with-text", "two-headings", "empty", "too-large"])
def test_broken_builder_outputs_are_refused(output, reason):
    with pytest.raises(ContractError) as e:
        parse_builder(output)
    assert e.value.reason == reason


def test_review_verdicts():
    assert parse_review(NOISE + "## Output\nverdict: approve\n").approve is True
    v = parse_review("## Output\nverdict: reject\nfeedback:\nAdd the missing test.\nAnd a doc line.")
    assert v.approve is False and v.feedback == "Add the missing test.\nAnd a doc line."


@pytest.mark.parametrize("output", [
    "## Output\nVerdict: Approve",
    "## Output\n`verdict: approve`",
    "## Output\n**Verdict:** approve",
    "## Output\n- verdict: approved.",
    "## Output\n### Review\n> verdict: approve\nLooks great: the tests cover accents and empty input.",
])
def test_real_reviewers_decorate_the_verdict(output):
    """pru-v400-clis-reales: Haiku's reviews were refused 7 times in a row over markdown alone."""
    assert parse_review(NOISE + output).approve is True


@pytest.mark.parametrize("output", [
    "## Output\nverdict: reject\nfeedback: add the empty-input test.",
    "## Output\n**Verdict: REJECT**\n\n**Feedback:**\nadd the empty-input test.",
    "## Output\n`verdict: reject`\nadd the empty-input test.",
])
def test_a_rejection_keeps_its_feedback_however_it_is_written(output):
    v = parse_review(output)
    assert v.approve is False and v.feedback == "add the empty-input test."


@pytest.mark.parametrize("output, reason", [
    ("## Output\nverdict: reject\n", "missing_feedback"),
    ("## Output\nverdict: reject\nfeedback:\n  \n", "missing_feedback"),
    ("## Output\n**Verdict: reject**\n**Feedback:**\n", "missing_feedback"),
    ("## Output\nverdict: maybe", "bad_verdict"),
    ("## Output\nI'd say verdict: approve here", "bad_verdict"),
    ("## Output\nverdict: approve\nverdict: reject\nfeedback: no", "bad_verdict"),
    ("verdict: approve", "no_output_section"),
])
def test_broken_verdicts_are_refused(output, reason):
    with pytest.raises(ContractError) as e:
        parse_review(output)
    assert e.value.reason == reason


def ev(name, card="cod-a", **data):
    return {"event": name, "card": card, "ts": "2026-12-09T10:00:00+01:00", "data": data}


def test_attempts_count_failures_invalid_outputs_and_refused_evals():
    log = [
        ev("worker_finished", role="builder", outcome="failed"),
        ev("worker_finished", role="builder", outcome="success"),     # a good run isn't an attempt spent
        ev("output_rejected", role="builder", reason="empty"),
        ev("proposal_refused", attempt=1),
        ev("worker_finished", card="cod-b", role="builder", outcome="timeout"),  # another card
    ]
    assert contract.attempts_used(log, "cod-a") == 3
    assert contract.attempts_used(log + [ev("rejected")], "cod-a") == 0
    assert contract.attempts_used(log + [ev("retry")], "cod-a") == 0


def test_review_attempts_start_again_with_each_proposal():
    log = [ev("output_rejected", role="reviewer", reason="bad_verdict"),
           ev("worker_finished", role="reviewer", outcome="timeout")]
    assert contract.attempts_used(log, "cod-a", role="reviewer") == 2
    assert contract.attempts_used(log, "cod-a") == 0                     # not the builder's
    assert contract.attempts_used(log + [ev("proposed")], "cod-a", role="reviewer") == 0


@pytest.fixture
def working(initialized_vault, monkeypatch):
    run(monkeypatch, initialized_vault, "add-card", "cod-a", "--title", "A")
    run(monkeypatch, initialized_vault, "assign", "cod-a", "--worker", "parent")
    return initialized_vault


def color(vault):
    return canvas.find_card(canvas.load(vault), "cod-a")["color"]


def test_an_invalid_output_never_reaches_propose_and_uses_an_attempt(working):
    before = color(working)
    with pytest.raises(ContractError) as e:
        parse_builder("I did it! Trust me.")
    contract.reject_output(working, "cod-a", "builder", "cli:build:1", e.value)
    assert color(working) == before
    rejected = [x for x in events.read(working) if x["event"] == "output_rejected"]
    assert rejected[-1]["data"] == {"role": "builder", "identity": "cli:build:1", "reason": "no_output_section"}
    assert "Trust me" not in (working / ".histos" / "events.jsonl").read_text(encoding="utf-8")
    assert contract.attempts_used(events.read(working), "cod-a") == 1


def test_a_valid_output_goes_to_propose(working, monkeypatch):
    draft = parse_builder(NOISE + "## Output\n# A\n\nA real draft with enough words to pass.\n")
    path = contract.write_draft(working, "cod-a", draft)
    assert run(monkeypatch, working, "propose", "cod-a", "--file", str(path)) == 0
    assert color(working) == canvas.PENDING_REVIEW
