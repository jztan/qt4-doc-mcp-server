"""Tests for search query handling, ranking, sections and indexing options."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from mcp.server.fastmcp.exceptions import ToolError

import qt4_doc_mcp_server.search as search_module
from qt4_doc_mcp_server.config import Settings, ensure_dirs
from qt4_doc_mcp_server.search import (
    INDEX_FORMAT_VERSION,
    KIND_COMPAT,
    KIND_MEMBERS,
    KIND_OBSOLETE,
    KIND_PAGE,
    KIND_SOURCE,
    ROOT_SECTION,
    _fts_query_attempts,
    _page_kind,
    _page_name,
    build_index,
    index_is_current,
    index_sections,
    search,
)
from qt4_doc_mcp_server.tools import (
    configure_from_settings,
    read_documentation,
    search_documentation,
)


def _qt_page(title: str, body: str) -> str:
    """Return a Qt style page (h1 title inside div.mainContent)."""
    return (
        f"<html><head><title>Qt 4.8: {title}</title></head><body>"
        f'<div class="mainContent"><h1>{title}</h1>{body}</div></body></html>'
    )


def _write(root: Path, rel: str, html: str) -> None:
    """Write one HTML page below root, creating directories as needed."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


@pytest.fixture()
def qt_docs(tmp_path: Path) -> Path:
    """A Qt doc tree: Qt 4 style pages at the root and a Qt 5 style qtnetwork/ module."""
    root = tmp_path / "docs"
    qobject_members = "".join(f"<li>QObject::fn{i}()</li>" for i in range(80))
    pages = {
        "index.html": _qt_page("Overview", "<p>Documentation overview.</p>"),
        "qobject.html": _qt_page(
            "QObject Class Reference",
            "<p>The QObject class is the base class of all Qt objects.</p>",
        ),
        # Member lists repeat the class name once per member, so they
        # out-score the class reference on raw BM25.
        "qobject-members.html": _qt_page(
            "List of All Members for QObject", f"<ul>{qobject_members}</ul>"
        ),
        "qsignalmapper-members.html": _qt_page(
            "List of All Members for QSignalMapper", f"<ul>{qobject_members}</ul>"
        ),
        "qobject-obsolete.html": _qt_page(
            "Obsolete Members for QObject", "<p>QObject QObject QObject QObject</p>"
        ),
        "qobject-qt3.html": _qt_page(
            "Qt 3 Support Members for QObject", "<p>QObject QObject QObject</p>"
        ),
        "qtcpsocket.html": _qt_page(
            "QTcpSocket Class Reference",
            "<p>The QTcpSocket class provides a TCP socket. Inherits QAbstractSocket.</p>",
        ),
        "qiodevice.html": _qt_page(
            "QIODevice Class Reference",
            "<p>QIODevice::readyRead() is emitted when data is available. "
            "QTcpSocket inherits readyRead. readyRead readyRead readyRead.</p>",
        ),
        "signalsandslots.html": _qt_page(
            "Signals and Slots",
            "<p>Signals and slots are used for communication between objects.</p>",
        ),
        "scripting.html": _qt_page(
            "Making Applications Scriptable",
            "<p>This guide shows how to run a script from C++ with "
            "QScriptEngine::evaluate().</p>",
        ),
        "network-programming.html": _qt_page(
            "Network Programming",
            "<p>Use QNetworkAccessManager to send network requests.</p>",
        ),
        "qtnetwork/qnetworkaccessmanager.html": _qt_page(
            "QNetworkAccessManager Class",
            "<p>The QNetworkAccessManager class allows the application to send "
            "network requests and receive replies.</p>",
        ),
        "qtnetwork/qnetworkaccessmanager-members.html": _qt_page(
            "List of All Members for QNetworkAccessManager",
            "<ul>"
            + "".join(f"<li>QNetworkAccessManager::fn{i}()</li>" for i in range(40))
            + "</ul>",
        ),
    }
    for rel, html in pages.items():
        _write(root, rel, html)
    return root


@pytest.fixture()
def qt_settings(qt_docs: Path) -> Settings:
    """Settings for qt_docs with a freshly built index."""
    settings = Settings(qt_doc_base=qt_docs, preindex_docs=False, md_cache_size=4)
    ensure_dirs(settings)
    build_index(settings.index_db_path, qt_docs)
    return settings


def _paths(db: Path, query: str, **kwargs: object) -> list[str]:
    """Return the result paths of a search, in rank order."""
    return [r.path for r in search(db, query, **kwargs)]


# --- Query sanitizing ----------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "how to run a script from C++",
        "C++",
        "QTcpSocket::readyRead",
        "QTcpSocket::readyRead()",
        "foo:bar",
        "a-b",
        "QString +",
        '"unterminated phrase',
        "(unbalanced",
        "NOT",
        "title:",
        "#include <QObject>",
        "::",
        "()",
        "*",
        '"',
        "^",
        "(",
    ],
)
def test_punctuated_queries_never_raise(qt_settings: Settings, query: str) -> None:
    """Ordinary text with FTS5 operator characters must not raise syntax errors."""
    search(qt_settings.index_db_path, query)


def test_cpp_query_returns_results(qt_settings: Settings) -> None:
    """A natural-language query containing C++ finds the relevant page."""
    paths = _paths(qt_settings.index_db_path, "how to run a script from C++")
    assert paths[0] == "scripting.md"


def test_and_falls_back_to_or_for_multi_term_queries(qt_settings: Settings) -> None:
    """When no page has every term, any-term matches are returned."""
    paths = _paths(qt_settings.index_db_path, "QTcpSocket nonexistentword")
    assert "qtcpsocket.md" in paths


def test_single_unknown_term_returns_nothing(qt_settings: Settings) -> None:
    """An unknown single term returns no results rather than widening."""
    assert search(qt_settings.index_db_path, "QWebSocketServer") == []


@pytest.mark.parametrize("query", ["QObject", "QObject signals", "title:QObject"])
def test_database_errors_are_not_hidden(
    qt_settings: Settings, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    """A failing database raises for every query, not only multi-term ones."""

    class LockedConnection:
        def execute(self, *args: object) -> None:
            raise sqlite3.OperationalError("database is locked")

        def close(self) -> None:
            pass

    monkeypatch.setattr(search_module, "_open_read_only", lambda db: LockedConnection())
    with pytest.raises(search_module.IndexError, match="database is locked"):
        search_module.search(qt_settings.index_db_path, query)


def test_query_attempts_quote_plain_terms() -> None:
    """Plain queries become quoted AND, then OR, term queries."""
    assert _fts_query_attempts("C++") == ['"C"']
    assert _fts_query_attempts("QTcpSocket::readyRead") == [
        '"QTcpSocket" AND "readyRead"',
        '"QTcpSocket" OR "readyRead"',
    ]
    assert _fts_query_attempts("a b") == ['"a" AND "b"', '"a" OR "b"']
    assert _fts_query_attempts("+++") == []


def test_query_attempts_keep_advanced_syntax_first() -> None:
    """Queries using FTS5 syntax are tried verbatim first."""
    assert _fts_query_attempts('"signals and slots"')[0] == '"signals and slots"'
    assert _fts_query_attempts("QStr*")[0] == "QStr*"
    assert _fts_query_attempts("title:QObject")[0] == "title:QObject"
    assert _fts_query_attempts("QObject OR QWidget")[0] == "QObject OR QWidget"


def test_advanced_fts_syntax_still_works(qt_settings: Settings) -> None:
    """Phrases, prefixes, column filters, OR and NOT keep working."""
    db = qt_settings.index_db_path
    assert _paths(db, '"signals and slots"')[0] == "signalsandslots.md"
    assert "qtcpsocket.md" in _paths(db, "QTcpSock*")
    assert set(_paths(db, "title:QTcpSocket")) == {"qtcpsocket.md"}
    or_paths = _paths(db, "QTcpSocket OR scriptable", limit=50)
    assert "qtcpsocket.md" in or_paths and "scripting.md" in or_paths
    not_paths = _paths(db, "QTcpSocket NOT QIODevice", limit=50)
    assert "qtcpsocket.md" in not_paths and "qiodevice.md" not in not_paths


def test_advanced_query_with_no_hits_is_not_widened(qt_settings: Settings) -> None:
    """A valid explicit phrase that matches nothing returns nothing."""
    assert search(qt_settings.index_db_path, '"slots and signals"') == []


@pytest.mark.asyncio
async def test_tool_punctuated_query_succeeds(qt_settings: Settings) -> None:
    """The MCP tool accepts punctuated queries without a ToolError."""
    configure_from_settings(qt_settings)
    result = await search_documentation(query="QTcpSocket::readyRead")
    assert "qiodevice.md" in [r["path"] for r in result["results"]]
    result = await search_documentation(query="how to run a script from C++")
    assert result["count"] > 0


# --- Page metadata -------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "title", "kind"),
    [
        ("qobject.md", "QObject Class Reference", KIND_PAGE),
        ("qobject-members.md", "List of All Members for QObject", KIND_MEMBERS),
        ("qtcore/qobject-members.md", "List of All Members for QObject", KIND_MEMBERS),
        ("qsettings-obsolete.md", "Obsolete Members for QSettings", KIND_OBSOLETE),
        ("qtcore/qobject-obsolete.md", "Obsolete Members for QObject", KIND_OBSOLETE),
        ("qsettings-qt3.md", "Qt 3 Support Members for QSettings", KIND_COMPAT),
        ("network-fortuneclient-client-cpp.md", "client.cpp Example File", KIND_SOURCE),
        ("declarative-x-main-qml.md", "main.qml Example File", KIND_SOURCE),
        ("network-fortuneclient.md", "Fortune Client Example", KIND_PAGE),
        ("signalsandslots.md", "Signals & Slots", KIND_PAGE),
    ],
)
def test_page_kind(path: str, title: str, kind: str) -> None:
    """Pages are classified by Qt naming conventions."""
    assert _page_kind(path, title) == kind


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("QObject Class Reference", "qobject"),
        ("QObject Class", "qobject"),
        ("Item QML Type", "item"),
        ("QML ListView Element", "listview"),
        ("QML Basic Type: int", "int"),
        ("QML Visual Elements", "qml visual elements"),
        ("QtCore Module", "qtcore"),
        ("Qt Namespace Reference", "qt"),
        ("Signals and Slots", "signals and slots"),
        ("Signals & Slots", "signals and slots"),
    ],
)
def test_page_name(title: str, name: str) -> None:
    """Entity names strip reference suffixes and treat '&' as 'and'."""
    assert _page_name(title, KIND_PAGE) == name


def test_demoted_pages_have_no_name() -> None:
    """Demoted page kinds get no name, so no exact-name boost."""
    assert _page_name("List of All Members for QObject", KIND_MEMBERS) == ""


# --- Index versioning ----------------------------------------------------


def test_previous_index_format_is_outdated(qt_settings: Settings) -> None:
    """Indexes built before the schema change must be detected as stale."""
    db = qt_settings.index_db_path
    assert index_is_current(db)
    con = sqlite3.connect(db)
    try:
        con.execute(
            "UPDATE meta SET value = ? WHERE key = 'index_format_version'",
            (str(int(INDEX_FORMAT_VERSION) - 1),),
        )
        con.commit()
    finally:
        con.close()
    assert not index_is_current(db)
    assert index_sections(db) == {}


# --- Sections and scope --------------------------------------------------


def test_results_report_section_and_page_type(qt_settings: Settings) -> None:
    """Results carry their section and page type."""
    db = qt_settings.index_db_path
    results = {r.path: r for r in search(db, "QNetworkAccessManager", limit=20)}
    page = results["qtnetwork/qnetworkaccessmanager.md"]
    assert (page.section, page.page_type) == ("qtnetwork", KIND_PAGE)
    members = results["qtnetwork/qnetworkaccessmanager-members.md"]
    assert (members.section, members.page_type) == ("qtnetwork", KIND_MEMBERS)
    assert results["network-programming.md"].section == ROOT_SECTION


def test_index_records_sections(qt_settings: Settings) -> None:
    """The index records page counts per section."""
    sections = index_sections(qt_settings.index_db_path)
    assert sections == {"qtnetwork": 2, ROOT_SECTION: 11}


def test_search_scope_filters_section(qt_settings: Settings) -> None:
    """A section scope returns only pages from that section."""
    db = qt_settings.index_db_path
    scoped = search(db, "QNetworkAccessManager", limit=20, scope="qtnetwork")
    assert scoped and all(r.section == "qtnetwork" for r in scoped)
    rooted = search(db, "QNetworkAccessManager", limit=20, scope=ROOT_SECTION)
    assert rooted and all(r.section == ROOT_SECTION for r in rooted)


@pytest.mark.asyncio
async def test_tool_scope_accepts_sections(qt_settings: Settings) -> None:
    """The tool accepts a section scope case-insensitively."""
    configure_from_settings(qt_settings)
    result = await search_documentation(query="QNetworkAccessManager", scope="QtNetwork")
    assert result["count"] > 0
    assert {r["section"] for r in result["results"]} == {"qtnetwork"}
    assert {"section", "page_type"} <= set(result["results"][0])


@pytest.mark.asyncio
async def test_tool_invalid_scope_lists_sections(qt_settings: Settings) -> None:
    """An invalid scope error lists 'all' and the index sections."""
    configure_from_settings(qt_settings)
    with pytest.raises(ToolError) as exc_info:
        await search_documentation(query="QObject", scope="nope")
    message = str(exc_info.value)
    assert "Invalid scope" in message and "qtnetwork" in message and "all" in message


@pytest.mark.asyncio
async def test_tool_scope_reaches_a_folder_named_all(tmp_path: Path) -> None:
    """'all' searches everything; 'all/' searches a top-level folder named all."""
    root = tmp_path / "docs"
    _write(root, "all/widget.html", _qt_page("Widget Class", "<p>Widget in all.</p>"))
    _write(root, "other/widget.html", _qt_page("Widget Overview", "<p>Widget elsewhere.</p>"))
    settings = Settings(qt_doc_base=root, preindex_docs=False, md_cache_size=4)
    ensure_dirs(settings)
    build_index(settings.index_db_path, root)
    configure_from_settings(settings)
    everything = await search_documentation(query="Widget", scope="all")
    assert {r["section"] for r in everything["results"]} == {"all", "other"}
    folder = await search_documentation(query="Widget", scope="all/")
    assert {r["section"] for r in folder["results"]} == {"all"}
    with pytest.raises(ToolError, match="all/"):
        await search_documentation(query="Widget", scope="nope")


def test_index_sections_of_missing_index(tmp_path: Path) -> None:
    """index_sections is empty for a missing index."""
    assert index_sections(tmp_path / "missing.sqlite") == {}


# --- Missing pages -------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_page_names_pages_with_its_file_name(qt_settings: Settings) -> None:
    """A guessed path in the wrong directory points to the indexed page."""
    configure_from_settings(qt_settings)
    with pytest.raises(ToolError) as missing:
        await read_documentation(path="QNetworkAccessManager.md")
    message = str(missing.value)
    assert (
        "No page at QNetworkAccessManager.md; pages with that file name: "
        "qtnetwork/qnetworkaccessmanager.md." in message
    )
    assert str(qt_settings.qt_doc_base) not in message
    with pytest.raises(ToolError) as unknown:
        await read_documentation(path="widgets/nosuch_page.md")
    assert "file name" not in str(unknown.value)
    assert "search_documentation" in str(unknown.value)
