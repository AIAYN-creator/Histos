"""SEARCH/REPLACE blocks (cod-diff-apply): parse, check, write and undo."""
import os

import pytest

from histos import edit_blocks, gitops
from histos.edit_blocks import Block, ChangedSince, EditError

WRITABLE = ["src/**", "docs/*.md"]


def block(path, search, replace):
    return f"FILE: {path}\n<<<<<<< SEARCH\n{search}=======\n{replace}>>>>>>> REPLACE\n"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_bytes(b"one\ntwo\nthree\ntwo\n")
    return root


def do(repo, *blocks, writable=WRITABLE):
    """Plans and applies; returns the journal."""
    planned = edit_blocks.plan(repo, edit_blocks.parse("".join(blocks))[1], writable)
    journal = repo.parent / "journal"
    edit_blocks.apply(planned, journal)
    return journal


def tree(repo):
    return {p.relative_to(repo).as_posix(): p.read_bytes() if p.is_file() else None for p in repo.rglob("*")}


# ---- reading ----

def test_the_summary_and_the_blocks_are_told_apart():
    text = "I did it.\n\n```python\n" + block("src/a.py", "x\n", "y\n") + "```\n\n" + block("`src/b.py`", "", "## Output\n") \
        + "\nAll done.\n\n```\nkept\n```\n"
    prose, blocks = edit_blocks.parse(text)
    assert prose == "I did it.\n\nAll done.\n\n```\nkept\n```"
    assert blocks == [Block("src/a.py", ("x",), ("y",)), Block("src/b.py", (), ("## Output",))]


@pytest.mark.parametrize("text, message", [
    ("FILE: a\n<<<<<<< SEARCH\nx\n=======\ny\n", "isn't closed"),
    ("FILE: a\n<<<<<<< SEARCH\nx\n>>>>>>> REPLACE\n", "exactly one"),
    ("<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n", "no 'FILE:"),
    ("FILE: a\nx = 1\n", "isn't followed by"),
    ("FILE: a\n", "isn't followed by"),
    (block("a", "x\n=======\ny\n", "z\n"), "exactly one"),                      # the code has a separator
    (block("a", "x\n", "y\n>>>>>>> REPLACE\nmore\n"), "without its"),           # ...or an end marker
    (block("a", "x\n", "<<<<<<< SEARCH\n"), "isn't closed"),
])
def test_a_malformed_block_is_an_error(text, message):
    with pytest.raises(EditError, match=message):
        edit_blocks.parse(text)


def test_indented_markers_are_code():
    _, [found] = edit_blocks.parse(block("a", "    =======\n", "    >>>>>>> REPLACE\n"))
    assert found == Block("a", ("    =======",), ("    >>>>>>> REPLACE",))


# ---- checking and writing ----

def test_one_block_several_and_a_new_file(repo):
    do(repo, block("src/app.py", "one\n", "ONE\n1.5\n"), block("src/app.py", "1.5\ntwo\n", "TWO\n"),
       block("src/new/deep.py", "", "x = 1\n"), block("src/app.py", "three\n", ""))
    assert tree(repo) == {"src": None, "src/app.py": b"ONE\nTWO\ntwo\n", "src/new": None, "src/new/deep.py": b"x = 1\n"}


def test_the_text_must_be_there_once_and_the_error_says_what_is(repo):
    before = tree(repo)
    with pytest.raises(EditError) as e:
        do(repo, block("src/app.py", "one\n", "1\n"), block("src/app.py", "two\n", "2\n"),
           block("src/app.py", "thre\n", "3\n"), block("src/app.py", "", "all\n"), block("src/none.py", "x\n", "y\n"))
    lines = str(e.value).splitlines()
    assert lines[0].startswith("block 2 (src/app.py): the SEARCH text is there 2 times")
    assert lines[1].startswith("block 3 (src/app.py): the SEARCH text isn't there (0 times)")
    assert "    line 3: three" in lines
    assert "already exists" in str(e.value) and "block 5 (src/none.py): the file doesn't exist" in str(e.value)
    assert tree(repo) == before and not (repo.parent / "journal").exists()  # the first one fitted, and isn't applied


def test_only_whole_lines_match(repo):
    with pytest.raises(EditError, match="0 times"):
        do(repo, block("src/app.py", "thr\n", "x\n"))


def test_line_endings_bom_and_a_missing_last_newline_stay(repo):
    (repo / "src" / "win.py").write_bytes(b"\xef\xbb\xbfuno\r\ndos\r\ntr\xc3\xa9s")
    do(repo, block("src/win.py", "uno\ndos\n", "a\nb\n"), block("src/win.py", "trés\n", "c\n"))
    assert (repo / "src" / "win.py").read_bytes() == b"\xef\xbb\xbfa\r\nb\r\nc"


def test_a_form_feed_is_not_a_line_break(repo):
    do(repo, block("src/app.py", "one\n", "a\x0cb\n"))
    assert (repo / "src" / "app.py").read_bytes().startswith(b"a\x0cb\ntwo")


def test_what_is_not_text_and_what_changes_nothing(repo):
    (repo / "src" / "x.bin").write_bytes(b"\xff\xfe\n")
    with pytest.raises(EditError, match="UTF-8"):
        do(repo, block("src/x.bin", "a\n", "b\n"))
    with pytest.raises(EditError, match="change nothing"):
        do(repo, block("src/app.py", "one\n", "one\n"))


@pytest.mark.parametrize("path", [
    "", "/etc/passwd", "C:/x.py", "C:x.py", "../x.py", "src/../../x.py", "src/./app.py", "src//app.py", "src/app.py:stream",
    "src/NUL", "src/con.py", "src/a. ", "src/a.", ".git/config", "src/.git/config", "src/.GIT/x", "src/conftest.py",
    "src/deep/Conftest.py", "setup.py", "pytest.py", ".github/workflows/x.yml", "docs/deep/a.md", "src/a\tb"])
def test_paths_it_never_writes_to(repo, path):
    before = tree(repo)
    with pytest.raises(EditError):
        edit_blocks.plan(repo, [Block(path, (), ("x",))], WRITABLE)
    assert tree(repo) == before


def test_a_link_is_refused_wherever_it_leads(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    if os.name == "nt":  # links need a privilege there, but anyone can make a junction
        import _winapi
        _winapi.CreateJunction(str(outside), str(repo / "src" / "link"))
        paths = ["src/link/x.py"]
    else:
        os.symlink(outside, repo / "src" / "link", target_is_directory=True)
        os.symlink(repo / "src" / "app.py", repo / "src" / "alias.py")
        paths = ["src/link/x.py", "src/alias.py"]
    for path in paths:
        with pytest.raises(EditError, match="link"):
            edit_blocks.plan(repo, [Block(path, (), ("x",))], WRITABLE)


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_on_windows_case_makes_no_difference(repo):
    do(repo, block("SRC/App.py", "one\n", "1\n"), block("src/app.py", "1\n", "2\n"))
    assert (repo / "src" / "app.py").read_bytes() == b"2\ntwo\nthree\ntwo\n"


# ---- undoing ----

BOTH = (block("src/app.py", "one\n", "1\n"), block("src/new/deep.py", "", "x = 1\n"), block("src/z.py", "", "z\n"))


def test_restore_leaves_everything_as_it_was(repo):
    before = tree(repo)
    journal = do(repo, *BOTH)
    assert edit_blocks.is_applied(journal)
    assert edit_blocks.restore(journal) == ["src/app.py", "src/new/deep.py", "src/z.py"]
    assert tree(repo) == before and not journal.exists()


@pytest.mark.parametrize("partial", [b"", b"x ="])
def test_a_cut_between_two_writes(repo, partial):
    before = tree(repo)
    journal = do(repo, *BOTH)
    (repo / "src" / "z.py").unlink()                             # the third never got written
    (repo / "src" / "new" / "deep.py").write_bytes(partial)      # the second, only half
    (repo / "src" / ".app.py.ab_12xyz.tmp").write_bytes(b"1")    # and what an atomic write leaves
    assert not edit_blocks.is_applied(journal)
    edit_blocks.restore(journal)
    assert tree(repo) == before


def test_a_cut_before_the_journal_was_complete(repo):
    before = tree(repo)
    journal = repo.parent / "journal"
    journal.mkdir()
    (journal / "0.orig").write_bytes(b"one")
    assert edit_blocks.restore(journal) == [] and tree(repo) == before and not journal.exists()


def test_a_file_changed_by_someone_else_is_left_alone(repo):
    journal = do(repo, *BOTH)
    (repo / "src" / "z.py").write_bytes(b"mine")
    after = tree(repo)
    with pytest.raises(ChangedSince, match="src/z.py"):
        edit_blocks.restore(journal)
    assert tree(repo) == after and journal.exists()


def test_a_folder_with_something_else_in_it_stays(repo):
    journal = do(repo, *BOTH)
    (repo / "src" / "new" / "mine.txt").write_bytes(b"mine")
    edit_blocks.restore(journal)
    assert (repo / "src" / "new" / "mine.txt").exists() and not (repo / "src" / "new" / "deep.py").exists()


def test_changed_paths_sees_new_files_with_odd_names(repo):
    import subprocess
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "src" / "with space ñ.py").write_bytes(b"x")
    assert sorted(gitops.changed_paths(repo)) == ["src/app.py", "src/with space ñ.py"]
