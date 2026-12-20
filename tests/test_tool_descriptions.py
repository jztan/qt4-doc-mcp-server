"""Tests for the docset name and sections in the MCP instructions and tool descriptions."""
from __future__ import annotations

from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from qt4_doc_mcp_server.config import Settings, ensure_dirs, load_settings
from qt4_doc_mcp_server.search import ROOT_SECTION, build_index
from qt4_doc_mcp_server.server import mcp
from qt4_doc_mcp_server.tools import (
    MAX_LISTED_SECTIONS,
    SECTION_EXAMPLES,
    _scope_note,
    describe_docset,
)


def _write_page(root: Path, rel: str, title: str) -> None:
    """Write a Qt 4.8 style page below root."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"<html><head><title>Qt 4.8: {title}</title></head><body>"
        f'<div class="mainContent"><h1>{title}</h1><p>{title}.</p></div>'
        "</body></html>",
        encoding="utf-8",
    )


@pytest.fixture()
def qt_settings(tmp_path: Path) -> Settings:
    """Settings for a small indexed doc tree with root pages and a qtnetwork/ folder."""
    root = tmp_path / "docs"
    _write_page(root, "index.html", "Overview")
    _write_page(root, "qobject.html", "QObject Class Reference")
    _write_page(root, "qtnetwork/qtcpsocket.html", "QTcpSocket Class")
    settings = Settings(qt_doc_base=root, preindex_docs=False, md_cache_size=4)
    ensure_dirs(settings)
    build_index(settings.index_db_path, root)
    return settings


def test_docset_name_and_description_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """QT_DOC_NAME and QT_DOC_DESCRIPTION are read into the settings."""
    monkeypatch.setenv("QT_DOC_NAME", "Qt4 ABC Custom")
    monkeypatch.setenv("QT_DOC_DESCRIPTION", "Qt 6.10 reference for the ABC project.")
    settings = load_settings()
    assert settings.docset_name == "Qt4 ABC Custom"
    assert settings.docset_description == "Qt 6.10 reference for the ABC project."


async def _listed_descriptions(settings: Settings) -> dict[str, str]:
    """Return the tool descriptions a client sees in tools/list."""
    describe_docset(settings)
    return {tool.name: tool.description for tool in await mcp.list_tools()}


@pytest.mark.asyncio
async def test_tool_descriptions_name_the_docset(qt_settings: Settings) -> None:
    """The configured docset name and description appear in both tool descriptions."""
    qt_settings.docset_name = "Qt4 ABC Custom"
    qt_settings.docset_description = "Qt 6.10 reference for the ABC project."
    descriptions = await _listed_descriptions(qt_settings)
    search_text = descriptions["search_documentation"]
    assert search_text.startswith("Search the local Qt4 ABC Custom documentation")
    assert "Qt 6.10 reference for the ABC project." in search_text
    assert "qtnetwork, root" in search_text
    assert "Args:" in search_text
    assert descriptions["read_documentation"].startswith(
        "Fetch a page from the local Qt4 ABC Custom documentation"
    )
    assert "section_only=True" in descriptions["read_documentation"]
    assert "'#name-prop'" in descriptions["read_documentation"]


@pytest.mark.asyncio
async def test_tool_descriptions_default_to_detected_docset(qt_settings: Settings) -> None:
    """Without QT_DOC_NAME the detected Qt release names the docset."""
    descriptions = await _listed_descriptions(qt_settings)
    assert descriptions["search_documentation"].startswith(
        "Search the local Qt 4.8 documentation"
    )


@pytest.mark.asyncio
async def test_server_instructions_name_the_docset(qt_settings: Settings) -> None:
    """A connecting client receives instructions naming the docset and saying
    when to search it.

    set_instructions writes FastMCP internals; this connects a client, so it
    fails if an mcp release stops sending what was set.
    """
    qt_settings.docset_name = "Qt4 ABC Custom"
    qt_settings.docset_description = "Qt 6.10 reference for the ABC project."
    describe_docset(qt_settings)
    async with create_connected_server_and_client_session(mcp) as client:
        result = await client.initialize()
    instructions = result.instructions or ""
    assert instructions.startswith("Local Qt4 ABC Custom documentation.")
    assert "Qt 6.10 reference for the ABC project." in instructions
    assert "use search_documentation" in instructions


def test_scope_note_lists_few_sections() -> None:
    """A few sections are all listed by name."""
    note = _scope_note({"qtcore": 5, "qtgui": 3, ROOT_SECTION: 1})
    assert "qtcore, qtgui, root" in note
    assert _scope_note({ROOT_SECTION: 9}) == ""


def test_scope_note_summarizes_many_sections() -> None:
    """Many sections are summarized by count and the largest few."""
    sections = {f"qtmodule{i:02d}": i for i in range(1, MAX_LISTED_SECTIONS + 11)}
    note = _scope_note(sections)
    assert f"{len(sections)} sections" in note
    largest = sorted(sections, key=sections.get, reverse=True)[:SECTION_EXAMPLES]
    assert ", ".join(largest) in note
    assert "qtmodule01" not in note


def test_section_descriptions_from_env(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """QT_DOC_SECTIONS is read as 'section=description' entries; malformed ones warn."""
    monkeypatch.setenv(
        "QT_DOC_SECTIONS",
        " root = Overviews (all modules) ; /qtquickcontrols/=QML controls, by type;bad;=x;",
    )
    settings = load_settings()
    assert settings.section_descriptions == (
        ("root", "Overviews (all modules)"),
        ("qtquickcontrols", "QML controls, by type"),
    )
    assert "'bad'" in caplog.text and "'=x'" in caplog.text


def test_scope_note_describes_sections() -> None:
    """A described section has its description after its name, matched regardless of case."""
    note = _scope_note(
        {"QtQuickControls": 5, ROOT_SECTION: 9},
        {"qtquickcontrols": "QML controls", "root": "Overviews", "gone": "x"},
    )
    assert "sections: QtQuickControls (QML controls), root (Overviews)." in note
    assert "gone" not in note


def test_scope_note_names_described_sections_of_a_large_set() -> None:
    """In a large set, described sections are named besides the largest few."""
    sections = {f"qtmodule{i:02d}": i for i in range(1, MAX_LISTED_SECTIONS + 11)}
    note = _scope_note(sections, {"qtmodule01": "The smallest module"})
    assert "qtmodule01 (The smallest module), " in note
    largest = sorted(sections, key=sections.get, reverse=True)[:SECTION_EXAMPLES]
    assert ", ".join(largest) in note


@pytest.mark.asyncio
async def test_tool_description_describes_sections(
    qt_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """QT_DOC_SECTIONS reaches the search tool description; unknown names warn."""
    qt_settings.section_descriptions = (
        ("root", "Core classes"),
        ("QtNetwork", "Networking classes"),
        ("qtsql", "Database classes"),
    )
    descriptions = await _listed_descriptions(qt_settings)
    assert (
        "sections: qtnetwork (Networking classes), root (Core classes)."
        in descriptions["search_documentation"]
    )
    assert "'qtsql'" in caplog.text and "Database" not in descriptions["search_documentation"]
