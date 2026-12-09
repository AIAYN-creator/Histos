import io
import json
import shutil
import sys
from pathlib import Path

import pytest
from conftest import run

from histos import canvas, frontmatter
from histos.cli import main


def test_full_loop(tmp_path, monkeypatch):
    assert run(monkeypatch, tmp_path, "init") == 0

    assert run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro") == 0
    assert run(
        monkeypatch, tmp_path, "add-card", "cap2", "--title", "Cap 2",
        "--depends-on", "cap1", "--authorized",
    ) == 0

    data = canvas.load(tmp_path)
    assert canvas.find_card(data, "cap1")["color"] == canvas.BACKLOG
    assert canvas.find_card(data, "cap2")["color"] == canvas.BLOCKED

    assert run(monkeypatch, tmp_path, "assign", "cap1") == 0
    assert canvas.find_card(canvas.load(tmp_path), "cap1")["color"] == canvas.IN_PROGRESS

    draft = tmp_path / "borrador.md"
    draft.write_text("# Intro\n\nContenido propuesto.\n", encoding="utf-8")
    assert run(monkeypatch, tmp_path, "propose", "cap1", "--file", str(draft)) == 0
    assert canvas.find_card(canvas.load(tmp_path), "cap1")["color"] == canvas.PENDING_REVIEW

    assert run(monkeypatch, tmp_path, "diff", "cap1") == 0

    assert run(monkeypatch, tmp_path, "approve", "cap1") == 0
    data = canvas.load(tmp_path)
    assert canvas.find_card(data, "cap1")["color"] == canvas.APPROVED
    assert canvas.find_card(data, "cap2")["color"] == canvas.BACKLOG  # se desbloqueo sola

    body = (tmp_path / "content" / "cap1.md").read_text(encoding="utf-8")
    assert "Contenido propuesto." in body


def test_add_card_without_authorized_fails(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")
    result = run(monkeypatch, tmp_path, "add-card", "cap2", "--title", "Cap 2", "--depends-on", "cap1")
    assert result != 0
    assert canvas.find_card(canvas.load(tmp_path), "cap2") is None


def test_add_card_rejects_path_traversal_id(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    result = run(monkeypatch, tmp_path, "add-card", "../../evil", "--title", "x")
    assert result != 0
    assert canvas.find_card(canvas.load(tmp_path), "../../evil") is None
    assert not (tmp_path.parent / "evil.md").exists()


def test_add_card_rejects_backslash_id(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    result = run(monkeypatch, tmp_path, "add-card", "..\\..\\evil", "--title", "x")
    assert result != 0


def test_propose_uses_visible_proposals_folder(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    assert (tmp_path / "proposals").is_dir()

    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    run(monkeypatch, tmp_path, "assign", "cap1")
    draft = tmp_path / "borrador.md"
    draft.write_text("contenido\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "propose", "cap1", "--file", str(draft))
    assert (tmp_path / "proposals" / "cap1.md").exists()

    run(monkeypatch, tmp_path, "approve", "cap1")
    assert not (tmp_path / "proposals" / "cap1.md").exists()


def test_propose_uses_legacy_folder_names_when_vault_predates_rename(tmp_path, monkeypatch):
    """A vault created before the English rename has propuestas/aprobados on disk instead
    of proposals/approved -- histos must keep using those, not fragment into new ones.
    """
    run(monkeypatch, tmp_path, "init")
    (tmp_path / "proposals").rmdir()
    (tmp_path / "approved").rmdir()
    (tmp_path / "propuestas").mkdir()
    (tmp_path / "aprobados").mkdir()

    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    run(monkeypatch, tmp_path, "assign", "cap1")
    draft = tmp_path / "borrador.md"
    draft.write_text("contenido\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "propose", "cap1", "--file", str(draft))
    assert (tmp_path / "propuestas" / "cap1.md").exists()
    assert not (tmp_path / "proposals").exists()

    run(monkeypatch, tmp_path, "approve", "cap1")
    assert (tmp_path / "aprobados" / "cap1.md").exists()
    assert not (tmp_path / "proposals").exists()
    assert not (tmp_path / "approved").exists()


def test_approve_archives_proposal_instead_of_deleting(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    run(monkeypatch, tmp_path, "assign", "cap1")
    draft = tmp_path / "borrador.md"
    draft.write_text("contenido aprobado\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "propose", "cap1", "--file", str(draft))

    run(monkeypatch, tmp_path, "approve", "cap1")

    assert not (tmp_path / "proposals" / "cap1.md").exists()
    archived = tmp_path / "approved" / "cap1.md"
    assert archived.exists()
    assert "contenido aprobado" in archived.read_text(encoding="utf-8")


def test_reject_does_not_archive(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    run(monkeypatch, tmp_path, "assign", "cap1")
    draft = tmp_path / "borrador.md"
    draft.write_text("contenido rechazado\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "propose", "cap1", "--file", str(draft))

    run(monkeypatch, tmp_path, "reject", "cap1")

    assert not (tmp_path / "proposals" / "cap1.md").exists()
    assert not (tmp_path / "approved" / "cap1.md").exists()


def test_reject_records_feedback_and_returns_to_backlog(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")
    run(monkeypatch, tmp_path, "assign", "cap1")
    draft = tmp_path / "borrador.md"
    draft.write_text("contenido\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "propose", "cap1", "--file", str(draft))

    assert run(monkeypatch, tmp_path, "reject", "cap1", "--feedback", "falta contexto") == 0

    assert canvas.find_card(canvas.load(tmp_path), "cap1")["color"] == canvas.BACKLOG
    meta, _ = frontmatter.read(tmp_path / "content" / "cap1.md")
    assert meta["status_note"] == "falta contexto"
    assert not (tmp_path / "proposals" / "cap1.md").exists()


def test_the_example_vault_is_valid(tmp_path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[1]
    vault = tmp_path / "sample-paper"
    shutil.copytree(repo_root / "examples" / "sample-paper", vault)
    assert run(monkeypatch, vault, "validate") == 0
    assert run(monkeypatch, vault, "status") == 0


def test_init_installs_agent_templates(tmp_path, monkeypatch):
    assert run(monkeypatch, tmp_path, "init") == 0

    claude_md = tmp_path / "CLAUDE.md"
    agents_md = tmp_path / "AGENTS.md"
    assert claude_md.read_text(encoding="utf-8").strip() == "@AGENTS.md"
    assert "--authorized" in agents_md.read_text(encoding="utf-8")

    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert "Write(content/**)" in settings["permissions"]["deny"]
    assert "Edit(content/**)" in settings["permissions"]["deny"]


def test_init_does_not_overwrite_existing_agent_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("contenido del usuario, no tocar\n", encoding="utf-8")

    assert run(monkeypatch, tmp_path, "init") == 0

    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "contenido del usuario, no tocar\n"
    assert (tmp_path / "CLAUDE.md").exists()


def test_init_adds_legend_text_node(tmp_path, monkeypatch):
    assert run(monkeypatch, tmp_path, "init") == 0

    data = canvas.load(tmp_path)
    legend = [n for n in data["nodes"] if n["id"] == canvas.LEGEND_ID]
    assert len(legend) == 1
    assert legend[0]["type"] == "text"
    assert "Backlog" in legend[0]["text"]
    # the legend never counts as a card in any status logic
    assert canvas.cards(data) == []


def test_add_card_description_goes_to_frontmatter_and_body(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    assert run(
        monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro",
        "--description", "contexto y estado del arte",
    ) == 0

    meta, body = frontmatter.read(tmp_path / "content" / "cap1.md")
    assert meta["description"] == "contexto y estado del arte"
    assert "contexto y estado del arte" in body


def test_link_adds_dependency_to_existing_card(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")
    run(monkeypatch, tmp_path, "add-card", "cap2", "--title", "Cap 2")
    assert canvas.find_card(canvas.load(tmp_path), "cap2")["color"] == canvas.BACKLOG

    assert run(monkeypatch, tmp_path, "link", "cap2", "--depends-on", "cap1", "--authorized") == 0

    data = canvas.load(tmp_path)
    assert canvas.find_card(data, "cap2")["color"] == canvas.BLOCKED
    assert any(e["fromNode"] == "cap1" and e["toNode"] == "cap2" for e in data["edges"])


def test_link_without_authorized_fails(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")
    run(monkeypatch, tmp_path, "add-card", "cap2", "--title", "Cap 2")

    result = run(monkeypatch, tmp_path, "link", "cap2", "--depends-on", "cap1")
    assert result != 0
    assert canvas.load(tmp_path)["edges"] == []


def test_link_rejects_cycle(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    run(monkeypatch, tmp_path, "add-card", "cap2", "--title", "Dos", "--depends-on", "cap1", "--authorized")

    result = run(monkeypatch, tmp_path, "link", "cap1", "--depends-on", "cap2", "--authorized")
    assert result != 0
    edges = canvas.load(tmp_path)["edges"]
    assert not any(e["fromNode"] == "cap2" and e["toNode"] == "cap1" for e in edges)


def test_link_blocks_already_assigned_card(tmp_path, monkeypatch, capsys):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "fuentes-apis", "--title", "Fuentes APIs")
    run(monkeypatch, tmp_path, "add-card", "diseno-expansion", "--title", "Diseno expansion")

    run(monkeypatch, tmp_path, "assign", "diseno-expansion")
    assert canvas.find_card(canvas.load(tmp_path), "diseno-expansion")["color"] == canvas.IN_PROGRESS

    assert run(
        monkeypatch, tmp_path, "link", "diseno-expansion",
        "--depends-on", "fuentes-apis", "--authorized",
    ) == 0

    # the state change is already saved by 'link' itself...
    data = canvas.load(tmp_path)
    assert canvas.find_card(data, "diseno-expansion")["color"] == canvas.BLOCKED

    # ...and 'status' confirms it (the original bug's symptom: it was still listed
    # under "In progress" in the next 'histos status').
    capsys.readouterr()
    run(monkeypatch, tmp_path, "status")
    output = capsys.readouterr().out
    assert "Blocked (1)" in output
    assert "In progress (0)" in output


def test_link_blocked_card_returns_to_backlog_once_dependency_approved(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "fuentes-apis", "--title", "Fuentes APIs")
    run(monkeypatch, tmp_path, "add-card", "diseno-expansion", "--title", "Diseno expansion")
    run(monkeypatch, tmp_path, "assign", "diseno-expansion")
    run(
        monkeypatch, tmp_path, "link", "diseno-expansion",
        "--depends-on", "fuentes-apis", "--authorized",
    )
    assert canvas.find_card(canvas.load(tmp_path), "diseno-expansion")["color"] == canvas.BLOCKED

    run(monkeypatch, tmp_path, "assign", "fuentes-apis")
    draft = tmp_path / "borrador.md"
    draft.write_text("contenido\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "propose", "fuentes-apis", "--file", str(draft))
    assert run(monkeypatch, tmp_path, "approve", "fuentes-apis") == 0

    data = canvas.load(tmp_path)
    assert canvas.find_card(data, "fuentes-apis")["color"] == canvas.APPROVED
    # back to a workable state (Backlog) on its own, without anyone recoloring it by hand
    assert canvas.find_card(data, "diseno-expansion")["color"] == canvas.BACKLOG


def test_add_card_size_reflects_description_length(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "corto", "--title", "Corto", "--description", "poco texto")
    run(monkeypatch, tmp_path, "add-card", "largo", "--title", "Largo", "--description", "x" * 200)

    data = canvas.load(tmp_path)
    assert canvas.find_card(data, "largo")["height"] > canvas.find_card(data, "corto")["height"]


def test_link_does_not_move_existing_cards(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    run(monkeypatch, tmp_path, "add-card", "cap2", "--title", "Dos")
    before = canvas.find_card(canvas.load(tmp_path), "cap2")
    before_pos = (before["x"], before["y"])

    # cap2's rank changes (0 -> 1) once it depends on cap1, but that must not move it:
    # position is only ever set once, when a card is first created.
    run(monkeypatch, tmp_path, "link", "cap2", "--depends-on", "cap1", "--authorized")

    after = canvas.find_card(canvas.load(tmp_path), "cap2")
    assert (after["x"], after["y"]) == before_pos


def test_add_card_does_not_move_existing_cards(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    before = canvas.find_card(canvas.load(tmp_path), "cap1")
    before_pos = (before["x"], before["y"])

    run(monkeypatch, tmp_path, "add-card", "cap2", "--title", "Dos")

    after = canvas.find_card(canvas.load(tmp_path), "cap1")
    assert (after["x"], after["y"]) == before_pos


def test_add_card_does_not_reset_a_manually_moved_card(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")

    data = canvas.load(tmp_path)
    canvas.find_card(data, "cap1")["x"] = 12345
    canvas.find_card(data, "cap1")["y"] = 6789
    canvas.save(tmp_path, data)

    run(monkeypatch, tmp_path, "add-card", "cap2", "--title", "Dos")

    after = canvas.find_card(canvas.load(tmp_path), "cap1")
    assert (after["x"], after["y"]) == (12345, 6789)


def test_describe_resizes_card_without_moving_it_or_others(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    run(monkeypatch, tmp_path, "add-card", "cap2", "--title", "Dos")

    data = canvas.load(tmp_path)
    cap1_before = canvas.find_card(data, "cap1")
    pos_before = (cap1_before["x"], cap1_before["y"])
    height_before = cap1_before["height"]
    cap2_before = dict(canvas.find_card(data, "cap2"))

    assert run(monkeypatch, tmp_path, "describe", "cap1", "--text", "x" * 200) == 0

    data = canvas.load(tmp_path)
    cap1_after = canvas.find_card(data, "cap1")
    assert (cap1_after["x"], cap1_after["y"]) == pos_before
    assert cap1_after["height"] > height_before
    assert canvas.find_card(data, "cap2") == cap2_before


def test_describe_updates_frontmatter_only(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")
    _, before_body = frontmatter.read(tmp_path / "content" / "cap1.md")

    assert run(monkeypatch, tmp_path, "describe", "cap1", "--text", "nueva descripcion") == 0

    meta, body = frontmatter.read(tmp_path / "content" / "cap1.md")
    assert meta["description"] == "nueva descripcion"
    assert body == before_body


def test_describe_requires_text_or_sources(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")

    assert run(monkeypatch, tmp_path, "describe", "cap1") != 0


def test_describe_sources_rejects_missing_file(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")

    result = run(monkeypatch, tmp_path, "describe", "cap1", "--sources", str(tmp_path / "no-existe.txt"))
    assert result != 0


def test_describe_sources_updates_frontmatter(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")
    source_file = tmp_path / "notas.txt"
    source_file.write_text("apuntes externos\n", encoding="utf-8")

    assert run(monkeypatch, tmp_path, "describe", "cap1", "--sources", str(source_file)) == 0

    meta, _ = frontmatter.read(tmp_path / "content" / "cap1.md")
    assert meta["sources"] == [str(source_file)]


def test_context_includes_dependency_content_and_sources(tmp_path, monkeypatch, capsys):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "biblio", "--title", "Biblioteca")
    run(monkeypatch, tmp_path, "add-card", "intro", "--title", "Intro", "--depends-on", "biblio", "--authorized")

    source_file = tmp_path / "referencias.txt"
    source_file.write_text("Autor (2024) -- paper relevante\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "describe", "biblio", "--sources", str(source_file))

    run(monkeypatch, tmp_path, "assign", "biblio")
    draft = tmp_path / "borrador.md"
    draft.write_text("Lista final de referencias.\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "propose", "biblio", "--file", str(draft))
    run(monkeypatch, tmp_path, "approve", "biblio")

    capsys.readouterr()  # descarta el output de los comandos anteriores
    assert run(monkeypatch, tmp_path, "context", "intro") == 0
    output = capsys.readouterr().out

    assert "Lista final de referencias." in output
    assert "Autor (2024) -- paper relevante" in output


def test_permission_path_is_absolute_posix_no_backslashes(tmp_path):
    from histos.cli import _permission_path

    rule = _permission_path(tmp_path / "biblio.docx")
    assert rule.startswith("//")
    assert "\\" not in rule
    assert rule.endswith("/biblio.docx")


def test_permission_path_escapes_glob_metacharacters(tmp_path):
    from histos.cli import _permission_path

    rule = _permission_path(tmp_path / "notes [draft].docx")
    assert "\\[draft\\]" in rule


def test_describe_sources_hardens_claude_settings_deny_list(tmp_path, monkeypatch):
    from histos.cli import _permission_path

    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")
    source_file = tmp_path / "biblio.txt"
    source_file.write_text("refs\n", encoding="utf-8")

    assert run(monkeypatch, tmp_path, "describe", "cap1", "--sources", str(source_file)) == 0

    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    deny = settings["permissions"]["deny"]
    assert "Write(content/**)" in deny
    assert "Write(project.canvas)" in deny
    assert "Edit(project.canvas)" in deny
    rule = _permission_path(source_file)
    assert f"Write({rule})" in deny
    assert f"Edit({rule})" in deny


def test_describe_sources_does_not_remove_custom_deny_rules(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")

    settings_path = tmp_path / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["permissions"]["deny"].append("Write(secrets/**)")
    settings_path.write_text(json.dumps(settings), encoding="utf-8")

    source_file = tmp_path / "notas.txt"
    source_file.write_text("x\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "describe", "cap1", "--sources", str(source_file))

    deny = json.loads(settings_path.read_text(encoding="utf-8"))["permissions"]["deny"]
    assert "Write(secrets/**)" in deny


def test_describe_sources_survives_unwritable_settings_json(tmp_path, monkeypatch):
    import stat

    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")

    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.chmod(stat.S_IREAD)
    try:
        source_file = tmp_path / "notas.txt"
        source_file.write_text("x\n", encoding="utf-8")
        assert run(monkeypatch, tmp_path, "describe", "cap1", "--sources", str(source_file)) == 0
    finally:
        settings_path.chmod(stat.S_IWRITE | stat.S_IREAD)


def test_describe_sources_without_claude_settings_does_not_crash(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    (tmp_path / ".claude" / "settings.json").unlink()
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")

    source_file = tmp_path / "notas.txt"
    source_file.write_text("x\n", encoding="utf-8")
    assert run(monkeypatch, tmp_path, "describe", "cap1", "--sources", str(source_file)) == 0
    assert not (tmp_path / ".claude" / "settings.json").exists()


def test_context_includes_project_md(tmp_path, monkeypatch, capsys):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    (tmp_path / "PROJECT.md").write_text("Brief: un TFG sobre pruebas.\n", encoding="utf-8")

    capsys.readouterr()
    assert run(monkeypatch, tmp_path, "context", "cap1") == 0
    output = capsys.readouterr().out

    assert "Brief: un TFG sobre pruebas." in output


def test_context_includes_architecture_md_after_project_md(tmp_path, monkeypatch, capsys):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    (tmp_path / "PROJECT.md").write_text("Brief del proyecto.\n", encoding="utf-8")
    (tmp_path / "ARCHITECTURE.md").write_text("Citas en formato APA.\n", encoding="utf-8")

    capsys.readouterr()
    assert run(monkeypatch, tmp_path, "context", "cap1") == 0
    output = capsys.readouterr().out

    assert "## Architecture (ARCHITECTURE.md)\n\nCitas en formato APA." in output
    assert output.index("Brief del proyecto.") < output.index("Citas en formato APA.")


def test_context_includes_architecture_md_without_project_md(tmp_path, monkeypatch, capsys):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    (tmp_path / "ARCHITECTURE.md").write_text("Stack: Python 3.12.\n", encoding="utf-8")

    capsys.readouterr()
    assert run(monkeypatch, tmp_path, "context", "cap1") == 0
    output = capsys.readouterr().out

    assert "Stack: Python 3.12." in output
    assert "PROJECT.md" not in output


def test_guidance_files_are_denied_to_the_agent(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    deny = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
    for name in ("PROJECT.md", "ARCHITECTURE.md"):
        assert f"Write({name})" in deny
        assert f"Edit({name})" in deny


def test_describe_adds_guidance_deny_rules_to_an_older_vault(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    settings_path = tmp_path / ".claude" / "settings.json"
    old = {"permissions": {"deny": ["Write(content/**)", "Edit(content/**)", "Write(mine/**)"]}}
    settings_path.write_text(json.dumps(old), encoding="utf-8")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")

    assert run(monkeypatch, tmp_path, "describe", "cap1", "--text", "x") == 0
    deny = json.loads(settings_path.read_text(encoding="utf-8"))["permissions"]["deny"]
    assert "Write(ARCHITECTURE.md)" in deny
    assert "Edit(PROJECT.md)" in deny
    assert "Write(mine/**)" in deny


def _reject_with_feedback(monkeypatch, tmp_path, card_id, feedback):
    run(monkeypatch, tmp_path, "assign", card_id)
    draft = tmp_path / f"{card_id}-draft.md"
    draft.write_text("Primer intento.\n", encoding="utf-8")
    run(monkeypatch, tmp_path, "propose", card_id, "--file", str(draft))
    run(monkeypatch, tmp_path, "reject", card_id, "--feedback", feedback)


def test_context_shows_the_feedback_from_a_rejected_proposal(tmp_path, monkeypatch, capsys):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Uno")
    _reject_with_feedback(monkeypatch, tmp_path, "cap1", "Faltan referencias")
    capsys.readouterr()

    assert run(monkeypatch, tmp_path, "context", "cap1") == 0

    assert "Feedback on a rejected proposal: Faltan referencias" in capsys.readouterr().out


def test_context_does_not_show_a_dependencys_feedback(tmp_path, monkeypatch, capsys):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "biblio", "--title", "Biblio")
    run(monkeypatch, tmp_path, "add-card", "intro", "--title", "Intro", "--depends-on", "biblio", "--authorized")
    _reject_with_feedback(monkeypatch, tmp_path, "biblio", "Solo va con biblio")
    capsys.readouterr()

    assert run(monkeypatch, tmp_path, "context", "intro") == 0

    assert "Solo va con biblio" not in capsys.readouterr().out


def _arrow_pairs(data):
    return {(e["fromNode"], e["toNode"]) for e in data["edges"]}


def _chapter_project(monkeypatch, tmp_path):
    """chapter depends on biblio twice over: directly, and through intro -- so biblio -> chapter is redundant."""
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "biblio", "--title", "Biblio")
    run(monkeypatch, tmp_path, "add-card", "intro", "--title", "Intro", "--depends-on", "biblio", "--authorized")
    run(
        monkeypatch, tmp_path, "add-card", "chapter", "--title", "Chapter",
        "--depends-on", "biblio", "intro", "--authorized",
    )


def test_arrange_sets_aside_done_and_prunes_by_default(tmp_path, monkeypatch, capsys):
    _chapter_project(monkeypatch, tmp_path)
    capsys.readouterr()

    assert run(monkeypatch, tmp_path, "arrange") == 0

    output = capsys.readouterr().out
    assert "1 redundant arrow removed" in output
    assert "set aside as done" in output
    assert ("biblio", "chapter") not in _arrow_pairs(canvas.load(tmp_path))
    assert (tmp_path / "project.canvas.bak").exists()


def test_arrange_options_can_be_switched_off(tmp_path, monkeypatch):
    _chapter_project(monkeypatch, tmp_path)

    assert run(monkeypatch, tmp_path, "arrange", "--no-prune-redundant", "--no-set-aside-done") == 0

    data = canvas.load(tmp_path)
    assert ("biblio", "chapter") in _arrow_pairs(data)
    assert all(n["id"] != canvas.DONE_GROUP_ID for n in data["nodes"])


def test_context_still_includes_a_dependency_whose_arrow_was_pruned(tmp_path, monkeypatch, capsys):
    _chapter_project(monkeypatch, tmp_path)
    run(monkeypatch, tmp_path, "arrange")
    capsys.readouterr()

    assert run(monkeypatch, tmp_path, "context", "chapter") == 0

    output = capsys.readouterr().out
    assert "## Dependency: intro" in output
    assert "## Dependency (implied -- arrow not drawn): biblio" in output
    assert output.count(": biblio (") == 1


def test_main_prints_utf8_even_when_stdout_is_cp1252(tmp_path, monkeypatch):
    # cp1252 is what Windows uses for piped output -- i.e. how an agent reads 'histos context'
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "a", "--title", "A", "--description", "x ← y")
    buffer = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(buffer, encoding="cp1252"))

    assert main(["context", "a"]) == 0

    sys.stdout.flush()
    assert "x ← y" in buffer.getvalue().decode("utf-8")


def test_version_matches_the_package(capsys):
    import histos
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.strip() == f"histos {histos.__version__}"
    assert histos.__version__ == "4.0.0"


def test_describe_done_when_updates_only_that_field_and_logs_it(tmp_path, monkeypatch):
    from histos import context, events
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro", "--done-when", "old")
    _, before_body = frontmatter.read(tmp_path / "content" / "cap1.md")

    assert run(monkeypatch, tmp_path, "describe", "cap1", "--done-when", "  new condition  ") == 0

    meta, body = frontmatter.read(tmp_path / "content" / "cap1.md")
    assert meta["done_when"] == "new condition" and body == before_body
    last = events.read(tmp_path)[-1]
    assert last["event"] == "described" and last["data"]["fields"] == ["done_when"]


def test_describe_done_when_refuses_approved_and_empty(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, "init")
    run(monkeypatch, tmp_path, "add-card", "cap1", "--title", "Intro")
    assert run(monkeypatch, tmp_path, "describe", "cap1", "--done-when", "   ") == 1
    draft = tmp_path.parent / f"{tmp_path.name}-draft.md"
    draft.write_text("# Intro" + chr(10) * 2 + "A real draft with enough words." + chr(10), encoding="utf-8")
    run(monkeypatch, tmp_path, "assign", "cap1", "--worker", "parent")
    run(monkeypatch, tmp_path, "propose", "cap1", "--file", str(draft))
    run(monkeypatch, tmp_path, "approve", "cap1")
    assert run(monkeypatch, tmp_path, "describe", "cap1", "--done-when", "late") == 1
    assert "done_when" not in frontmatter.read(tmp_path / "content" / "cap1.md")[0] or \
        frontmatter.read(tmp_path / "content" / "cap1.md")[0]["done_when"] != "late"
