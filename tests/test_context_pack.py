"""The prompt of a builder without tools (cod-context-pack)."""
import json

import pytest
from conftest import run
from test_http_adapter import PROPOSAL, answer, block, builds_and_reviews, server, session  # noqa: F401 -- fixture
from test_yolo_run import colors, env, git  # noqa: F401 -- env is a fixture

from histos import canvas, context_pack, contract, events, frontmatter


def put(repo, name, text, card=None):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    git(repo, "add", "-f", name)
    git(repo, "commit", "-q", "-m", f"add {name}" + (f"\n\nCoordinated-by: Histos ({card})" if card else ""))


def describe(vault, card, **fields):
    path = vault / "content" / f"{card}.md"
    meta, body = frontmatter.read(path)
    meta.update(fields)
    frontmatter.write(path, meta, body)


@pytest.fixture
def project(env, monkeypatch):  # noqa: F811
    """cod-b depends on cod-a, names src/app.py and helpers.py; cod-a touched src/core.py and src/big.py."""
    vault, repo, _ = env
    run(monkeypatch, vault, "link", "cod-b", "--depends-on", "cod-a", "--authorized")
    put(repo, "src/app.py", "app = 1\r\n")
    put(repo, "src/lib/helpers.py", "help = 1\n")
    put(repo, "src/core.py", "core = 1\n", "cod-a")
    put(repo, "src/big.py", "big = 1\n" * 300, "cod-a")
    put(repo, "src/other.py", "other = 1\n", "cod-ab")
    describe(vault, "cod-b", description="Change `src/app.py`, using helpers.py.", done_when="It works.")
    (vault / "PROJECT.md").write_text("The project.", encoding="utf-8")
    (vault / "ARCHITECTURE.md").write_text("The architecture.", encoding="utf-8")
    return vault, repo


def pack(project, card="cod-b", max_tokens=8000):
    return context_pack.build(*project, card, ["src/**"], max_tokens)


def test_everything_in_its_order(project):
    vault, _ = project
    contract.write_notice(vault, "cod-b", "the block didn't fit")
    describe(vault, "cod-b", status_note="use another name")
    got = pack(project)
    assert got.files == ["src/app.py", "src/lib/helpers.py", "src/big.py", "src/core.py"] and got.dropped == []
    marks = ["You build one card", "The project.", "The architecture.", "# The card: cod-b", "Description: Change",
             "Done when: It works.", "FILE: src/app.py\n```\napp = 1\n```", "FILE: src/lib/helpers.py", "FILE: src/big.py",
             "FILE: src/core.py", "# Your previous attempt was refused", "use another name", "the block didn't fit"]
    places = [got.text.index(m, got.text.index("The project.") if m.startswith("FILE") else 0) for m in marks]
    assert places == sorted(places)
    assert "other = 1" not in got.text and got.tokens == context_pack.tokens(got.text)


def test_what_comes_first_never_changes(project):
    vault, repo = project
    first = pack(project)
    contract.write_notice(vault, "cod-b", "it failed")
    second = pack(project)
    assert second.text.startswith(first.text.rstrip("\n"))  # another attempt only adds at the end
    other = pack(project, "cod-a")
    upto = first.text.index("# The card:")
    assert first.text[:upto] == other.text[:upto] and "The architecture." in first.text[:upto]
    assert "cod-b" not in first.text[:upto]


def test_what_does_not_fit_is_left_out_whole_and_said(project):
    full = pack(project)
    got = pack(project, max_tokens=(full.tokens - 100) * 4 // 3)
    assert got.dropped == ["src/big.py"] and "big = 1" not in got.text
    assert "Left out because they don't fit: `src/big.py`." in got.text and "core = 1" in got.text
    assert got.tokens <= (full.tokens - 100)


def test_the_card_and_what_it_names_are_never_cut(project):
    _, repo = project
    put(repo, "src/app.py", "app = 1\n" * 3000)
    with pytest.raises(context_pack.TooBig, match="there is room for 6000"):
        pack(project)


def test_an_ambiguous_name_is_not_guessed(project):
    _, repo = project
    put(repo, "docs/helpers.py", "x\n")
    got = pack(project)
    assert "src/lib/helpers.py" not in got.files
    assert "`helpers.py` could be any of these, so none is included: `docs/helpers.py`, `src/lib/helpers.py`." in got.text


def test_what_never_goes_in(project, monkeypatch):
    vault, repo = project
    put(repo, ".env", "PASSWORD=1234\n")
    put(repo, "src/logo.png", b"\x89PNG\x00\xff")
    put(repo, "src/huge.txt", "x" * (context_pack.MAX_FILE_BYTES + 1))
    (repo / "src" / "untracked.py").write_text("untracked = 1\n", encoding="utf-8")
    describe(vault, "cod-b", description="See .env, src/logo.png, src/huge.txt, src/untracked.py and src/gone.py")
    got = pack(project)
    assert got.files == ["src/big.py", "src/core.py"]
    assert "1234" not in got.text and "untracked = 1" not in got.text
    for why in ("`.env` isn't included: it may hold secrets", "`src/logo.png` isn't included: it isn't text",
                "`src/huge.txt` isn't included: it's over 200 KB"):
        assert why in got.text


def test_a_private_dependency_lends_nothing(project):
    vault, _ = project
    cfg = vault / "histos.config.yaml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + '\nprivate: ["cod-a"]\n', encoding="utf-8")
    assert pack(project).files == ["src/app.py", "src/lib/helpers.py"]


def test_dependencies_without_commits_and_a_card_that_names_nothing(project):
    vault, _ = project
    describe(vault, "cod-a", description="Think.")
    got = pack(project, "cod-a")
    assert got.files == [] and "# Files" not in got.text


def test_a_file_with_fences_keeps_its_own(project):
    _, repo = project
    put(repo, "src/app.py", "top\n```py\nx\n```\nend\n")
    assert "FILE: src/app.py\n````\ntop\n```py\nx\n```\nend\n````" in pack(project).text


def test_a_local_model_changes_a_file_it_was_given(env, server, monkeypatch):  # noqa: F811
    vault, repo, _ = env
    put(repo, "src/app.py", "one = 1\ntwo = 2\n")
    describe(vault, "cod-a", description="Change two in src/app.py")
    prompts = []

    def reply(body):
        prompt = body["messages"][0]["content"]
        if not prompt.startswith("You build") or "# The card: cod-a\n" not in prompt:
            return builds_and_reviews(body)
        prompts.append(prompt)
        return 200, answer(PROPOSAL + block("src/app.py", "two = 2\n", "two = 3\n"))
    server.script = [reply]
    assert session(monkeypatch, env, server, ["cod"]) == 0
    review = next(p for _, b in server.asked if (p := b["messages"][0]["content"]).startswith("You are the reviewer of card cod-a"))
    assert "You have no tools" in review and "Description: Change two in src/app.py" in review and "+two = 3" in review
    assert "one = 1\ntwo = 2" in prompts[0] and git(repo, "show", "yolo:src/app.py") == "one = 1\ntwo = 3"


def test_a_card_that_does_not_fit_is_set_aside_without_spending_attempts(env, server, monkeypatch):  # noqa: F811
    vault, repo, _ = env
    put(repo, "src/app.py", "app = 1\n" * 3000)
    describe(vault, "cod-a", description="Change src/app.py")
    server.script = [builds_and_reviews]
    session(monkeypatch, env, server, ["cod"])
    log = events.read(vault)
    parked = {e["card"]: e["data"]["reason"] for e in log if e["event"] == "yolo_parked"}
    assert parked["cod-a"] == "context_too_big" and contract.attempts_used(log, "cod-a") == 0
    assert colors(vault)["cod-b"] == canvas.APPROVED and "3000" not in json.dumps(log)
