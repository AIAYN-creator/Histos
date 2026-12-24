import pytest

from histos import operations
from histos.cli import build_parser


@pytest.fixture(autouse=True)
def _isolated_histos_home(tmp_path_factory, monkeypatch):
    """Every test records its vaults in a throwaway HISTOS_HOME, never in the real ~/.histos.
    It's an env var, so the subprocesses the slow tests start inherit it too."""
    monkeypatch.setenv("HISTOS_HOME", str(tmp_path_factory.mktemp("histos-home")))
    # Nor the developer's real Claude Code transcripts: `status` would read every one of them (618 MB
    # on the maintainer's machine made the 2-second scale test take 4.7 s). Tests that need
    # transcripts point HISTOS_CLAUDE_DIR at their own.
    monkeypatch.setenv("HISTOS_CLAUDE_DIR", str(tmp_path_factory.mktemp("no-claude-transcripts")))


    # Set when the tests run inside Claude Code: yolo would note it as one of the session's own.
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.fixture
def initialized_vault(tmp_path):
    """A freshly init'd vault, for tests that don't care about init_vault itself."""
    operations.init_vault(tmp_path)
    return tmp_path


def run(monkeypatch, vault, *argv):
    """Runs a histos command in `vault` exactly as the CLI would, without a subprocess."""
    monkeypatch.chdir(vault)
    args = build_parser().parse_args(list(argv))
    return args.func(args)
