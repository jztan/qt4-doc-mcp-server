"""Tests for search query handling, ranking, sections and indexing options."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from mcp.server.fastmcp.exceptions import ToolError

import qt4_doc_mcp_server.config as config_module
import qt4_doc_mcp_server.search as search_module
from qt4_doc_mcp_server.cli import build_index_main, warm_md_main
from qt4_doc_mcp_server.config import (
    Settings,
    ensure_dirs,
    is_excluded,
    iter_html_files,
    load_settings,
    markdown_cache_complete_path,
    markdown_cache_dir,
    markdown_cache_is_complete,
    names_ignore_case,
    parse_exclude_dirs,
)
from qt4_doc_mcp_server.search import (
    INDEX_FORMAT_VERSION,
    KIND_COMPAT,
    KIND_MEMBER_INDEX,
    KIND_MEMBERS,
    KIND_OBSOLETE,
    KIND_PAGE,
    KIND_SOURCE,
    ROOT_SECTION,
    _exact_name_candidates,
    _fts_query_attempts,
    _page_kind,
    _page_name,
    build_index,
    class_and_member,
    index_is_current,
    index_matches_settings,
    index_sections,
    search,
)
from qt4_doc_mcp_server.search_cli import search_cli_main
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
    named = ("QTcpSocket", "readyRead")
    assert _fts_query_attempts("QTcpSocket::readyRead", named) == [
        '("QTcpSocket" AND "readyRead") OR (title : ("QTcpSocket"))',
        '"QTcpSocket" OR "readyRead"',
    ]
    assert _fts_query_attempts("readyRead QTcpSocket", named) == [
        '("readyRead" AND "QTcpSocket") OR (title : ("QTcpSocket"))',
        '"readyRead" OR "QTcpSocket"',
    ]
    # Without a confirmed member the class gets no special treatment.
    assert _fts_query_attempts("readyRead QTcpSocket") == [
        '"readyRead" AND "QTcpSocket"',
        '"readyRead" OR "QTcpSocket"',
    ]
    assert _fts_query_attempts("a b") == ['"a" AND "b"', '"a" OR "b"']
    assert _fts_query_attempts("+++") == []


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("QWidget::setGeometry()", ("QWidget", "setGeometry")),
        (" QWidget :: update", ("QWidget", "update")),
        ("QWidget setGeometry", ("QWidget", "setGeometry")),
        ("update() QWidget", ("QWidget", "update")),
        ("Item anchors.fill", ("Item", "anchors.fill")),
        ("Item::anchors.fill", ("Item", "anchors.fill")),
        ("QString operator+=", ("QString", "operator+=")),
        ("QString::operator==()", ("QString", "operator==")),
        ("QString::operator[]", ("QString", "operator[]")),
        ("QFoo::operator()()", ("QFoo", "operator()")),
        ("operator<< QDebug", ("QDebug", "operator<<")),
        ("void QWidget::resize(int w, int h)", ("QWidget", "resize")),
        ("const QString &QString::arg(const QString &a)", ("QString", "arg")),
        ("QList<T>::append", ("QList", "append")),
        ("QCborArray::Iterator::operator->", ("QCborArray::Iterator", "operator->")),
        ("QObject::~QObject", ("QObject", "~QObject")),
        ("void QWidget::setFocus(Qt::FocusReason reason)", ("QWidget", "setFocus")),
        ("QWidget::setWindowFlags(Qt::WindowFlags f = Qt::Widget)", ("QWidget", "setWindowFlags")),
        ("QList<QPair<int, int> >::append", ("QList", "append")),
        ("QMap<QString, Qt::Key>::insert", ("QMap", "insert")),
        ("QFoo::operator()(int)", ("QFoo", "operator()")),
        ("QDebug::operator<<(const QString &s)", ("QDebug", "operator<<")),
        ("QObject::", None),
        ("event loop", None),
        ("Drag Drop", None),
        ("socket readyRead", None),
        ("QObject QWidget", None),
        ("QWidget setGeometry rect", None),
    ],
)
def test_class_and_member(query: str, expected: tuple[str, str] | None) -> None:
    """Qualified and two-word 'Class member' queries name a class member."""
    assert class_and_member(query) == expected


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
    assert result["results"][0]["path"] == "qtcpsocket.md"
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
        ("functions.md", "All Functions", KIND_MEMBER_INDEX),
        ("classes.md", "All Classes", KIND_PAGE),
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
        ("Model/View Programming", "model view programming"),
        ("Animation: Basics Example", "animation basics example"),
        ("Saving, Previewing and Printing Forms", "saving previewing and printing forms"),
        ("Qt for Linux/X11 - Deployment", "qt for linux x11 deployment"),
        ("QBluetoothServiceInfo::Alternative Class", "qbluetoothserviceinfo::alternative"),
        ("How to Create Qt Plug-ins", "how to create qt plug-ins"),
        ("C++ Classes", "c++ classes"),
    ],
)
def test_page_name(title: str, name: str) -> None:
    """Entity names strip reference suffixes and treat '&' as 'and'; a slash,
    comma, single colon or lone dash separates words."""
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


# --- Ranking -------------------------------------------------------------


def test_qt_class_outranks_members_obsolete_and_qt3(qt_settings: Settings) -> None:
    """A Qt class page outranks member, obsolete and Qt 3 pages."""
    paths = _paths(qt_settings.index_db_path, "QObject", limit=10)
    assert paths[0] == "qobject.md"
    for demoted in ("qobject-members.md", "qsignalmapper-members.md",
                    "qobject-obsolete.md", "qobject-qt3.md"):
        assert paths.index(demoted) > 0


@pytest.mark.parametrize("query", ["QObject", "QTcpSocket::readyRead", "QNetworkAccessManager"])
def test_scores_follow_result_order(qt_settings: Settings, query: str) -> None:
    """Sorting results by score keeps the ranked order."""
    scores = [r.score for r in search(qt_settings.index_db_path, query, limit=20)]
    assert len(scores) > 1
    assert scores == sorted(scores, reverse=True)


def test_member_lists_still_findable(qt_settings: Settings) -> None:
    """Demotion lowers member lists but does not remove them."""
    paths = _paths(qt_settings.index_db_path, "QObject", limit=20)
    assert "qobject-members.md" in paths


def test_guide_title_match_ranks_first(qt_settings: Settings) -> None:
    """A guide whose title equals the query ranks first."""
    assert _paths(qt_settings.index_db_path, "signals and slots")[0] == "signalsandslots.md"


def test_qualified_member_query_finds_class_page(qt_settings: Settings) -> None:
    """'Class::member' finds the class reference page first."""
    paths = _paths(qt_settings.index_db_path, "QTcpSocket::readyRead")
    assert paths[0] == "qtcpsocket.md"


@pytest.mark.parametrize(
    ("query", "names"),
    [
        ("QObject", ["qobject"]),
        ("QObject Class", ["qobject class", "qobject"]),
        ("QTcpSocket::readyRead()", ["qtcpsocket::readyread", "qtcpsocket"]),
        ("QWidget setGeometry", ["qwidget setgeometry", "qwidget"]),
        ("update() QWidget", ["update() qwidget", "qwidget"]),
        ("QML Item", ["qml item", "item"]),
        ("Item QML Type", ["item qml type", "item"]),
        ("QML ListView Element", ["qml listview element", "listview"]),
    ],
)
def test_exact_name_candidates(query: str, names: list[str]) -> None:
    """Queries match page names with page-type words and a leading QML dropped."""
    assert _exact_name_candidates(query, class_and_member(query)) == names


def test_qml_type_query_finds_qml_type_page(tmp_path: Path) -> None:
    """'QML Item' finds the Item QML type before pages that mention it more."""
    root = tmp_path / "docs"
    mentions = " ".join(["QML Item"] * 20)
    _write(root, "qtquick/qml-qtquick-item.html", _qt_page(
        "Item QML Type", "<p>A basic visual QML type.</p>"))
    _write(root, "qtquick/qtquick-visualcanvas-scenegraph.html", _qt_page(
        "Qt Quick Scene Graph", f"<p>{mentions}</p>"))
    _write(root, "qtquick/qml-qtquick-listview.html", _qt_page(
        "ListView QML Type", f"<p>Each delegate is a QML Item. {mentions}</p>"))
    db = tmp_path / "index.db"
    build_index(db, root)
    assert _paths(db, "QML Item")[0] == "qtquick/qml-qtquick-item.md"


def test_qt4_qml_element_query_finds_element_page(tmp_path: Path) -> None:
    """Qt 4 'QML ListView Element' pages match 'QML ListView' and 'ListView'."""
    root = tmp_path / "docs"
    mentions = " ".join(["ListView"] * 20)
    _write(root, "qml-listview.html", _qt_page(
        "QML ListView Element", "<p>The ListView item provides a list view.</p>"))
    _write(root, "qml-listview-members.html", _qt_page(
        "List of All Members for ListView", f"<p>{mentions}</p>"))
    _write(root, "declarative-modelviews-listview.html", _qt_page(
        "Models and Views: ListView Example", f"<p>{mentions}</p>"))
    db = tmp_path / "index.db"
    build_index(db, root)
    assert _paths(db, "QML ListView")[0] == "qml-listview.md"
    assert _paths(db, "ListView")[0] == "qml-listview.md"


def test_example_files_rank_below_guides(tmp_path: Path) -> None:
    """Qt 4 example file listings rank below pages that explain the class."""
    root = tmp_path / "docs"
    uses = " ".join(["QSettings settings; settings.value();"] * 15)
    _write(root, "qsettings.html", _qt_page(
        "QSettings Class Reference", "<p>The QSettings class provides settings.</p>"))
    _write(root, "mainwindows-application.html", _qt_page(
        "Application Example", "<p>The example stores its window state with QSettings.</p>"))
    for name in ("mainwindow", "settingstree", "locationdialog"):
        _write(root, f"tools-settingseditor-{name}-cpp.html", _qt_page(
            f"{name}.cpp Example File", f"<pre>{uses}</pre>"))
    db = tmp_path / "index.db"
    build_index(db, root)
    results = search(db, "QSettings", limit=10)
    assert [r.path for r in results[:2]] == ["qsettings.md", "mainwindows-application.md"]
    assert {r.page_type for r in results[2:]} == {KIND_SOURCE}


# --- Member fragments ----------------------------------------------------


@pytest.fixture()
def member_settings(tmp_path: Path) -> Settings:
    """Indexed Qt 4 style class pages with member anchors."""
    root = tmp_path / "docs"
    _write(root, "qwidget.html", _qt_page(
        "QWidget Class Reference",
        '<p>Use <a href="qwidget.html#geometry-prop">setGeometry</a>() to move it.</p>'
        '<h3 class="fn"><a name="geometry-prop"></a>geometry : QRect</h3><p>Geometry.</p>'
        '<h3 class="fn"><a name="update"></a>void QWidget::update ()</h3><p>Repaints.</p>'
        '<p><a href="qwidget.html#dtor.QWidget">~QWidget</a>() destroys it.</p>'
        '<h3 class="fn"><a name="dtor.QWidget"></a>QWidget::~QWidget ()</h3><p>Destroys.</p>',
    ))
    _write(root, "qiodevice.html", _qt_page(
        "QIODevice Class Reference",
        '<h3 class="fn"><a name="readyRead"></a>void QIODevice::readyRead ()</h3>'
        "<p>Emitted when data is available. QTcpSocket emits readyRead.</p>",
    ))
    _write(root, "qtcpsocket.html", _qt_page(
        "QTcpSocket Class Reference", "<p>The QTcpSocket class provides a TCP socket.</p>",
    ))
    _write(root, "qtcpsocket-members.html", _qt_page(
        "List of All Members for QTcpSocket",
        '<ul><li><a href="qiodevice.html#readyRead">readyRead</a>()</li></ul>',
    ))
    # QPushButton::clicked is documented on a page that never names QPushButton;
    # QDialogButtonBox has a clicked signal of its own.
    _write(root, "qpushbutton.html", _qt_page(
        "QPushButton Class Reference", "<p>The QPushButton widget provides a command button.</p>",
    ))
    _write(root, "qpushbutton-members.html", _qt_page(
        "List of All Members for QPushButton",
        '<ul><li><a href="qabstractbutton.html#clicked">clicked</a>()</li></ul>',
    ))
    _write(root, "qabstractbutton.html", _qt_page(
        "QAbstractButton Class Reference",
        '<h3 class="fn"><a name="clicked"></a>void QAbstractButton::clicked ()</h3>'
        "<p>This signal is emitted when the button is clicked.</p>",
    ))
    _write(root, "qdialogbuttonbox.html", _qt_page(
        "QDialogButtonBox Class Reference",
        '<h3 class="fn"><a name="clicked"></a>void QDialogButtonBox::clicked ()</h3>'
        "<p>Emitted when a QPushButton in the box is clicked.</p>",
    ))
    # QML: Qt 4 links each grouped property; Qt 6 anchors only the group.
    _write(root, "qml-listview.html", _qt_page(
        "QML ListView Element",
        '<ul><li><a href="qml-listview.html#currentIndex-prop">currentIndex</a> : int</li>'
        '<li><a href="qml-listview.html#section.property-prop">section.property</a> : string</li></ul>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname"><tr><td><p>'
        '<a name="currentIndex-prop"></a><span class="name">currentIndex</span> : int</p></td></tr>'
        '</table></div><div class="qmldoc"><p>The current item.</p></div></div>',
    ))
    _write(root, "qml-item.html", _qt_page(
        "Item QML Type",
        '<ul><li><a href="qml-item.html#anchors-prop">anchors</a></li>'
        '<li><a href="qml-item.html#width-prop">width</a> : real</li></ul>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname">'
        '<tr id="anchors-prop"><th><p><b>anchors group</b></p></th></tr>'
        '<tr id="anchors.fill-prop"><td><p><span class="name">anchors.fill</span> : Item</p></td></tr>'
        '</table></div><div class="qmldoc"><p>Anchors.</p></div></div>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname">'
        '<tr id="width-prop"><td><p><span class="name">width</span> : real</p></td></tr>'
        '</table></div><div class="qmldoc"><p>The width.</p></div></div>',
    ))
    # A property change handler ('onTextChanged') handles the property's
    # change; Rectangle inherits Item's width.
    _write(root, "qml-textinput.html", _qt_page(
        "TextInput QML Type",
        '<ul><li><a href="qml-textinput.html#text-prop">text</a> : string</li></ul>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname">'
        '<tr id="text-prop"><td><p><span class="name">text</span> : string</p></td></tr>'
        '</table></div><div class="qmldoc"><p>The text. Its handler is onTextChanged.</p></div></div>',
    ))
    _write(root, "qml-rectangle.html", _qt_page(
        "Rectangle QML Type", "<p>A filled rectangle, with onWidthChanged.</p>",
    ))
    _write(root, "qml-rectangle-members.html", _qt_page(
        "List of All Members for Rectangle",
        '<ul><li><a href="qml-item.html#width-prop">width</a> : real</li></ul>',
    ))
    # Qt 6 anchors a QML signal, not its handler.
    _write(root, "qml-mousearea.html", _qt_page(
        "MouseArea QML Type",
        '<ul><li><a href="qml-mousearea.html#clicked-signal">clicked</a>(MouseEvent mouse)</li></ul>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname">'
        '<tr id="clicked-signal"><td><p><span class="name">clicked</span>(MouseEvent mouse)</p></td></tr>'
        '</table></div><div class="qmldoc"><p>The handler is onClicked.</p></div></div>',
    ))
    # QML code names a member 'Type.member': an attached signal, an attached
    # property, an enum value listed in a property's description (here after
    # a mention under another property).
    _write(root, "qml-component.html", _qt_page(
        "Component QML Type",
        '<ul><li><a href="qml-component.html#completed-signal">completed</a>()</li></ul>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname">'
        '<tr id="completed-signal"><td><p><span class="name">completed</span>()</p></td></tr>'
        '</table></div><div class="qmldoc"><p>Handled by Component.onCompleted.</p></div></div>',
    ))
    _write(root, "qml-layout.html", _qt_page(
        "Layout QML Type",
        '<ul><li><a href="qml-layout.html#fillWidth-attached-prop">Layout.fillWidth</a> : bool</li>'
        '<li><a href="qml-layout.html#fillWidth-attached-prop">fillWidth</a> : bool</li></ul>',
    ))
    _write(root, "qml-text.html", _qt_page(
        "QML Text Element",
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname"><tr><td><p>'
        '<a name="elide-prop"></a><span class="name">elide</span> : enumeration</p></td></tr>'
        '</table></div><div class="qmldoc"><p>Not with <tt>Text.WordWrap</tt>.</p></div></div>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname">'
        '<tr id="wrapMode-prop"><td><p><span class="name">wrapMode</span> : enumeration</p></td></tr>'
        '</table></div><div class="qmldoc"><ul><li>Text.NoWrap - no wrapping</li>'
        "<li>Text.WordWrap - on word boundaries</li></ul>"
        "<p>Like Font.Bold, Text.wrap() is no value.</p></div></div>",
    ))
    # Operators are linked by name ('operator+=') to an encoded anchor.
    _write(root, "qstring.html", _qt_page(
        "QString Class Reference",
        '<ul><li><a href="qstring.html#operator-2b-eq">operator+=</a>(const QString &amp;)</li>'
        '<li><a href="qstring.html#operator-5b-5d">operator[]</a>(int)</li></ul>'
        '<h3 class="fn" id="operator-2b-eq">QString &amp;QString::operator+= (const QString &amp;)</h3>'
        "<p>Appends.</p>"
        '<h3 class="fn" id="operator-5b-5d">QCharRef QString::operator[] (int)</h3><p>Indexes.</p>',
    ))
    # Enum values are rows of the enum's value table.  Qt 4 also has a QML
    # Qt element named Qt, which documents no AlignLeft.
    _write(root, "qml-qt.html", _qt_page(
        "QML Qt Element", "<p>The QML global Qt object provides AlignLeft and other enums.</p>",
    ))
    _write(root, "qt.html", _qt_page(
        "Qt Namespace",
        '<ul><li>enum <a href="qt.html#AlignmentFlag-enum">AlignmentFlag</a></li></ul>'
        '<h3 class="flags"><a name="AlignmentFlag-enum"></a>enum Qt::AlignmentFlag</h3>'
        '<table class="valuelist"><tr><th>Constant</th><th>Value</th></tr>'
        "<tr><td><tt>Qt::AlignLeft</tt></td><td><tt>0x0001</tt></td></tr>"
        "<tr><td><tt>Qt::AlignRight</tt></td><td><tt>0x0002</tt></td></tr></table>"
        '<h3 class="fn"><a name="convertFromPlainText"></a>QString Qt::convertFromPlainText ()</h3>'
        '<table class="valuelist"><tr><td><tt>Qt::WhiteSpaceNormal</tt></td></tr></table>',
    ))
    settings = Settings(qt_doc_base=root, preindex_docs=False, md_cache_size=4)
    ensure_dirs(settings)
    build_index(settings.index_db_path, root)
    configure_from_settings(settings)
    return settings


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "path", "fragment"),
    [
        ("Qt::AlignLeft", "qt.md", "#AlignmentFlag-enum"),
        ("Qt::AlignRight", "qt.md", "#AlignmentFlag-enum"),
        ("MouseArea onClicked", "qml-mousearea.md", "#clicked-signal"),
        ("MouseArea::onClicked", "qml-mousearea.md", "#clicked-signal"),
        ("TextInput onTextChanged", "qml-textinput.md", "#text-prop"),
        ("Component.onCompleted", "qml-component.md", "#completed-signal"),
        ("Layout.fillWidth", "qml-layout.md", "#fillWidth-attached-prop"),
        ("Text.WordWrap", "qml-text.md", "#wrapMode-prop"),
        ("Text.NoWrap", "qml-text.md", "#wrapMode-prop"),
        ("QString operator+=", "qstring.md", "#operator-2b-eq"),
        ("QString::operator[]()", "qstring.md", "#operator-5b-5d"),
        ("QWidget set geometry", "qwidget.md", "#geometry-prop"),
        ("set geometry QWidget", "qwidget.md", "#geometry-prop"),
        ("void QWidget::update()", "qwidget.md", "#update"),
        ("QWidget update slot", "qwidget.md", "#update"),
        ("QWidget::~QWidget", "qwidget.md", "#dtor.QWidget"),
        ("QWidget destructor", "qwidget.md", "#dtor.QWidget"),
        ("Qt AlignmentFlag enum", "qt.md", "#AlignmentFlag-enum"),
        ("QML ListView currentIndex", "qml-listview.md", "#currentIndex-prop"),
        ("QML ListView::currentIndex", "qml-listview.md", "#currentIndex-prop"),
        ("ListView section.property", "qml-listview.md", "#section.property-prop"),
        ("Item anchors.fill", "qml-item.md", "#anchors-prop"),
    ],
)
async def test_qml_member_queries_carry_the_member_fragment(
    member_settings: Settings, query: str, path: str, fragment: str
) -> None:
    """A "QML" prefix and a grouped property ('anchors.fill') still name a
    QML type's member; a grouped property with no link of its own is found
    by its group; a Qt 5/6 signal handler ('onClicked') names its signal,
    and a property change handler ('onTextChanged') its property; QML code's
    'Component.onCompleted' names a member, as 'Text.WordWrap' names the
    property its description lists that value under; an operator is a member
    ('QString operator+='), as is one spelled as words ('QWidget set
    geometry'), with a return type ('void QWidget::update()') or a kind
    word ('QWidget update slot'), and a destructor ('QWidget::~QWidget',
    'QWidget destructor'); an enum value ('Qt::AlignLeft') is found under
    its enum, and its page leads another page of the same name that does
    not document it (Qt 4's QML Qt element)."""
    result = await search_documentation(query=query)
    first = result["results"][0]
    assert (first["path"], first.get("fragment")) == (path, fragment)


async def _fragments(query: str) -> dict[str, str | None]:
    """Return {path: fragment or None} for a search_documentation call."""
    result = await search_documentation(query=query)
    return {r["path"]: r.get("fragment") for r in result["results"]}


@pytest.mark.asyncio
async def test_member_query_results_carry_the_member_fragment(member_settings: Settings) -> None:
    """'Class::member' results point at the member's anchor on their page."""
    assert (await _fragments("QWidget::update()"))["qwidget.md"] == "#update"
    # A property access function is documented under the property.
    assert (await _fragments("QWidget::setGeometry"))["qwidget.md"] == "#geometry-prop"
    # Only a page that documents the member gets a fragment.
    inherited = await _fragments("QTcpSocket::readyRead")
    assert inherited["qtcpsocket.md"] is None
    assert inherited["qiodevice.md"] == "#readyRead"


@pytest.mark.asyncio
async def test_inherited_member_page_follows_the_class_page(member_settings: Settings) -> None:
    """The page documenting an inherited member is added below the class page,
    which names it as inherited_from."""
    result = await search_documentation(query="QPushButton::clicked")
    found = [
        (r["path"], r.get("fragment"), r.get("inherited_from")) for r in result["results"]
    ]
    assert found[:2] == [
        ("qpushbutton.md", None, "qabstractbutton.md#clicked"),
        ("qabstractbutton.md", "#clicked", None),
    ]
    # Another class's member of the same name gets no fragment.
    assert ("qdialogbuttonbox.md", None, None) in found
    scores = [r["score"] for r in result["results"]]
    assert scores == sorted(scores, reverse=True)
    # A limit still holds, and the class page still names where to read.
    limited = (await search_documentation(query="QPushButton::clicked", limit=1))["results"]
    assert [(r["path"], r.get("inherited_from")) for r in limited] == [
        ("qpushbutton.md", "qabstractbutton.md#clicked"),
    ]
    # An inherited member with a kind word.
    first = (await search_documentation(query="QTcpSocket readyRead signal"))["results"][0]
    assert (first["path"], first.get("inherited_from")) == (
        "qtcpsocket.md", "qiodevice.md#readyRead",
    )
    # An inherited member spelled as words.
    first = (await search_documentation(query="QTcpSocket ready read"))["results"][0]
    assert (first["path"], first.get("inherited_from")) == (
        "qtcpsocket.md", "qiodevice.md#readyRead",
    )
    # A property change handler of an inherited QML property.
    first = (await search_documentation(query="Rectangle onWidthChanged"))["results"][0]
    assert (first["path"], first.get("inherited_from")) == (
        "qml-rectangle.md", "qml-item.md#width-prop",
    )
    # A scope leaves out pages from other sections.
    assert search(member_settings.index_db_path, "QPushButton::clicked", scope="other/") == []


@pytest.mark.asyncio
async def test_failed_preview_keeps_the_result(
    member_settings: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A preview that fails loses only that preview, not the search."""
    import qt4_doc_mcp_server.tools as tools_module

    def broken(*_args: object) -> str:
        raise AttributeError("'NoneType' object has no attribute 'find'")

    monkeypatch.setattr(tools_module, "fragment_preview", broken)
    result = await search_documentation(query="QWidget::update")
    first = result["results"][0]
    assert (first["path"], first.get("fragment")) == ("qwidget.md", "#update")
    assert first["context"]


@pytest.mark.asyncio
async def test_previews_run_off_the_event_loop(
    member_settings: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Previews read and parse pages in worker threads, not the loop's."""
    import threading

    import qt4_doc_mcp_server.tools as tools_module

    preview = tools_module.fragment_preview
    threads: list[int] = []

    def recording(*args: object) -> str | None:
        threads.append(threading.get_ident())
        return preview(*args)

    monkeypatch.setattr(tools_module, "fragment_preview", recording)
    result = await search_documentation(query="QPushButton::clicked")
    assert threads and threading.get_ident() not in threads
    # Each result keeps its own preview.
    by_path = {r["path"]: r for r in result["results"]}
    assert by_path["qabstractbutton.md"]["context"].startswith(
        "void QAbstractButton::<b>clicked</b>"
    )


@pytest.mark.asyncio
async def test_member_fragments_come_from_the_index(member_settings: Settings) -> None:
    """Fragments are looked up in the index, without reading the pages."""
    (member_settings.qt_doc_base / "qwidget.html").unlink()
    assert (await _fragments("QWidget::setGeometry"))["qwidget.md"] == "#geometry-prop"


def test_member_list_links_to_other_files_are_ignored(tmp_path: Path) -> None:
    """A member list linking a non-HTML file is still indexed in full."""
    root = tmp_path / "docs"
    _write(root, "qfoo.html", _qt_page(
        "QFoo Class Reference", '<h3 class="fn"><a name="bar"></a>void QFoo::bar ()</h3>',
    ))
    _write(root, "qsubfoo.html", _qt_page("QSubFoo Class Reference", "<p>A QFoo.</p>"))
    _write(root, "qsubfoo-members.html", _qt_page(
        "List of All Members for QSubFoo",
        '<ul><li><a href="qfoo.html#bar">bar</a>()</li>'
        '<li><a href="qsubfoo.cpp#line">source</a></li>'
        '<li><a href="qfoo.html?view=1#bar">query</a></li></ul>',
    ))
    db = tmp_path / "fts.sqlite"
    assert build_index(db, root)["errors"] == 0
    assert [(r.path, r.fragment) for r in search(db, "QSubFoo::bar")][:2] == [
        ("qsubfoo.md", None), ("qfoo.md", "#bar"),
    ]


@pytest.mark.asyncio
async def test_symbol_query_finds_the_page_documenting_it(tmp_path: Path) -> None:
    """A global function or macro is found on the page with its anchor."""
    root = tmp_path / "docs"
    _write(root, "qobject.html", _qt_page(
        "QObject Class Reference",
        '<h3 class="fn"><a name="qobject_cast"></a>T qobject_cast ( QObject * object )</h3>'
        '<p>Casts an object.</p><h3 class="fn"><a name="Q_OBJECT"></a>Q_OBJECT</h3>'
        "<p>Declares a QObject.</p>",
    ))
    _write(root, "metaobjects.html", _qt_page(
        "The Meta-Object System",
        "<p>Q_OBJECT enables qobject_cast. Use qobject_cast, not dynamic casts; "
        "every Q_OBJECT class supports qobject_cast and Q_OBJECT signals.</p>",
    ))
    _write(root, "qdebug.html", _qt_page("QDebug Class Reference", "<p>Debug stream.</p>"))
    _write(root, "qtlogging.html", _qt_page(
        "Qt Logging Types",
        '<h3 class="fn"><a name="qDebug"></a>qDebug ( const char * message )</h3>'
        "<p>Calls the message handler with qDebug output.</p>",
    ))
    # A member name that is an anchor on many pages is not a symbol.
    for name in ("QBuffer", "QFile", "QImage", "QSize"):
        _write(root, f"{name.lower()}.html", _qt_page(
            f"{name} Class Reference",
            f'<h3 class="fn"><a name="size"></a>int {name}::size ()</h3><p>The size.</p>',
        ))
    settings = Settings(qt_doc_base=root, preindex_docs=False, md_cache_size=4)
    ensure_dirs(settings)
    build_index(settings.index_db_path, root)
    configure_from_settings(settings)

    async def found(query: str) -> list[tuple[str, str | None]]:
        result = await search_documentation(query=query)
        return [(r["path"], r.get("fragment")) for r in result["results"]]

    assert (await found("qobject_cast"))[0] == ("qobject.md", "#qobject_cast")
    assert (await found("qobject_cast()"))[0] == ("qobject.md", "#qobject_cast")
    assert (await found("Q_OBJECT"))[0] == ("qobject.md", "#Q_OBJECT")
    # The symbol, matched in its own case, goes above a class named after
    # the query only when case is ignored (QDebug).
    assert (await found("qDebug"))[:2] == [("qtlogging.md", "#qDebug"), ("qdebug.md", None)]
    assert {fragment for _path, fragment in await found("size")} == {None}


@pytest.mark.asyncio
async def test_page_named_in_the_symbols_case_stays_first(tmp_path: Path) -> None:
    """A page named after the query in the query's own case stays above the symbol."""
    root = tmp_path / "docs"
    _write(root, "qdebug-guide.html", _qt_page("qDebug", "<p>Using qDebug output.</p>"))
    _write(root, "qtlogging.html", _qt_page(
        "Qt Logging Types",
        '<h3 class="fn"><a name="qDebug"></a>qDebug ( const char * message )</h3>'
        "<p>Calls the message handler.</p>",
    ))
    settings = Settings(qt_doc_base=root, preindex_docs=False, md_cache_size=4)
    ensure_dirs(settings)
    build_index(settings.index_db_path, root)
    configure_from_settings(settings)
    # Also when a page named after it in another case scores higher.
    _write(root, "qdebug.html", _qt_page(
        "QDebug Class Reference", "<p>" + "qDebug QDebug qdebug stream. " * 30 + "</p>",
    ))
    build_index(settings.index_db_path, root)
    # The same with '()', which names the symbol too.
    for query in ("qDebug", "qDebug()"):
        result = await search_documentation(query=query)
        assert [(r["path"], r.get("fragment")) for r in result["results"]][:3] == [
            ("qdebug-guide.md", None), ("qtlogging.md", "#qDebug"), ("qdebug.md", None),
        ], query


@pytest.mark.asyncio
async def test_class_and_member_words_carry_the_member_fragment(
    member_settings: Settings,
) -> None:
    """'Class member' and 'member Class' queries are treated like 'Class::member'."""
    assert (await _fragments("QWidget setGeometry"))["qwidget.md"] == "#geometry-prop"
    assert (await _fragments("update() QWidget"))["qwidget.md"] == "#update"
    inherited = await _fragments("QTcpSocket readyRead")
    assert inherited["qtcpsocket.md"] is None
    assert inherited["qiodevice.md"] == "#readyRead"


def test_qml_enum_values_name_only_the_page_type(member_settings: Settings) -> None:
    """Only the page's own type's capitalized names are its values."""
    with closing(search_module._open_read_only(member_settings.index_db_path)) as con:
        doc = con.execute("SELECT rowid FROM docs WHERE path = 'qml-text.md'").fetchone()[0]
        rows = con.execute(
            "SELECT name, target FROM anchors WHERE doc = ? AND name IN "
            "('NoWrap', 'WordWrap', 'Bold', 'wrap') ORDER BY name",
            (doc,),
        ).fetchall()
    assert rows == [("NoWrap", "wrapMode-prop"), ("WordWrap", "wrapMode-prop")]


def test_punctuated_title_is_an_exact_name(tmp_path: Path) -> None:
    """A title's slash or colon need not be typed: 'model view programming'
    finds "Model/View Programming" before pages repeating the words."""
    root = tmp_path / "docs"
    _write(root, "model-view-programming.html", _qt_page(
        "Model/View Programming", "<p>" + "An introduction to the architecture. " * 200 + "</p>",
    ))
    _write(root, "sql-model-view.html", _qt_page(
        "Model View Programming with SQL", "<p>Model view programming with SQL.</p>",
    ))
    _write(root, "animation.html", _qt_page("Animation: Basics Example", "<p>Moves.</p>"))
    db = tmp_path / "fts.sqlite"
    build_index(db, root)
    assert _paths(db, "model view programming")[0] == "model-view-programming.md"
    assert _paths(db, "Model/View Programming")[0] == "model-view-programming.md"
    assert _paths(db, "animation basics example")[0] == "animation.md"


def test_enum_values_follow_only_an_enum_heading(member_settings: Settings) -> None:
    """A value table under a function's heading is no enum's."""
    with closing(search_module._open_read_only(member_settings.index_db_path)) as con:
        rows = con.execute(
            "SELECT name, target FROM anchors WHERE name IN ('AlignLeft', 'WhiteSpaceNormal')"
        ).fetchall()
    assert rows == [("AlignLeft", "AlignmentFlag-enum")]


def test_without_kind_words() -> None:
    """A kind word before or after a member's name is dropped; a class's
    constructor and destructor are its members."""
    without = search_module._without_kind_words
    assert without("QObject destroyed signal") == ["QObject::destroyed"]
    assert without("signal QObject destroyed") == ["QObject::destroyed"]
    assert without("QWidget windowTitle property") == ["QWidget::windowTitle"]
    # The kind word makes a capitalized word a member: a Qt enum.
    assert without("QAbstractSocket SocketState enum") == ["QAbstractSocket::SocketState"]
    assert without("destroyed QObject signal") == ["destroyed QObject"]
    assert without("QPainter draw text function") == ["QPainter draw text"]
    assert without("QObject constructor") == ["QObject::QObject"]
    assert without("QObject destructor") == ["QObject::~QObject"]
    # A nested class's constructor and destructor are named after its last part.
    assert without("QCborArray::Iterator destructor") == ["QCborArray::Iterator::~Iterator"]
    assert without("QFoo::Bar constructor") == ["QFoo::Bar::Bar"]
    assert without("QAbstractButton signals") == []
    assert without("QObject signal") == []


def test_spelled_members() -> None:
    """A class with lower-case words before or after it spells a member."""
    spelled = search_module._spelled_members
    assert spelled("QPainter draw text") == [("QPainter", "drawText")]
    assert spelled("draw text QPainter") == [("QPainter", "drawText")]
    assert spelled("QWidget set window title") == [("QWidget", "setWindowTitle")]
    assert spelled("QWidget setGeometry") == []
    assert spelled("QWidget set the window title now") == []
    assert spelled("Signals and Slots") == []
    assert spelled("read a file") == []


def test_class_and_member_query_finds_class_page(member_settings: Settings) -> None:
    """'Class member' and 'member Class' find the class reference page first."""
    db = member_settings.index_db_path
    assert _paths(db, "QTcpSocket readyRead")[0] == "qtcpsocket.md"
    assert _paths(db, "readyRead QTcpSocket")[0] == "qtcpsocket.md"


def _member_query(db: Path, query: str) -> tuple[str, str] | None:
    """Return the (class, member) search reads from a query."""
    with closing(search_module._open_read_only(db)) as con:
        return search_module._member_query(con, query)[0]


def test_member_query_needs_the_member_documented(member_settings: Settings) -> None:
    """A two-word query names a member only if the index documents it for the class."""
    db = member_settings.index_db_path
    # A heading on the class page, or an entry on its member list.
    assert _member_query(db, "update QWidget") == ("QWidget", "update")
    assert _member_query(db, "QWidget setGeometry") == ("QWidget", "setGeometry")
    assert _member_query(db, "QTcpSocket readyRead") == ("QTcpSocket", "readyRead")
    # Not an anchor or member-list link, or no page named after the class word.
    assert _member_query(db, "QWidget move") is None
    assert _member_query(db, "QTcpSocket socket") is None
    assert _member_query(db, "QSocket readyRead") is None
    # A qualified query is taken as written.
    assert _member_query(db, "QWidget::move") == ("QWidget", "move")


@pytest.mark.asyncio
async def test_plain_query_results_have_no_fragment(member_settings: Settings) -> None:
    """Unqualified queries return no fragments."""
    assert set((await _fragments("QWidget")).values()) == {None}
    assert set((await _fragments("socket readyRead")).values()) == {None}
    # The class and member shape alone is not enough.
    assert set((await _fragments("QWidget move")).values()) == {None}


@pytest.mark.asyncio
async def test_missing_member_fragment_reads_the_members_section(
    member_settings: Settings,
) -> None:
    """A member fragment documented under another anchor reads that section."""
    result = await read_documentation(
        path="qwidget.md", fragment="#setGeometry", section_only=True
    )
    assert result["fragment"] == "#geometry-prop"
    assert "geometry : QRect" in result["markdown"]
    assert "Repaints" not in result["markdown"]
    # A fragment that is on the page is read as given.
    assert "fragment" not in await read_documentation(
        path="qwidget.md", fragment="#update", section_only=True
    )


@pytest.mark.asyncio
async def test_missing_fragment_names_the_page_documenting_it(member_settings: Settings) -> None:
    """An inherited member's fragment points to the page documenting it."""
    with pytest.raises(ToolError, match=r"qabstractbutton\.md#clicked"):
        await read_documentation(path="qpushbutton.md", fragment="#clicked", section_only=True)
    with pytest.raises(ToolError, match="FragmentNotFound.*Class::member"):
        await read_documentation(path="qwidget.md", fragment="#nosuch", section_only=True)
    # Without section_only the fragment does not matter.
    whole = await read_documentation(path="qwidget.md", fragment="#nosuch")
    assert "geometry : QRect" in whole["markdown"]


# --- Filling with any-term results ----------------------------------------


def test_any_term_results_fill_a_short_all_terms_list(tmp_path: Path) -> None:
    """Pages with some of the words follow the few pages with all of them."""
    root = tmp_path / "docs"
    _write(root, "functions.html", _qt_page(
        "All Functions", "<p>deprecated QRegExp::exactMatch, replacement() and more.</p>",
    ))
    _write(root, "qregexp.html", _qt_page(
        "QRegExp Class Reference", "<p>QRegExp is deprecated in Qt 6. QRegExp matches.</p>",
    ))
    _write(root, "porting.html", _qt_page(
        "Changes to Qt Core", "<p>QRegularExpression is the replacement for QRegExp.</p>",
    ))
    _write(root, "unrelated.html", _qt_page("Unrelated", "<p>Nothing to see.</p>"))
    db = tmp_path / "fts.sqlite"
    build_index(db, root)

    results = search(db, "deprecated QRegExp replacement", limit=10)
    assert results[0].path == "functions.md"
    assert {r.path for r in results[1:]} == {"qregexp.md", "porting.md"}
    scores = [r.score for r in results]
    assert scores == sorted(scores, reverse=True)
    # The pages with all the words fill the limit alone when they can.
    assert [r.path for r in search(db, "deprecated QRegExp replacement", limit=1)] == [
        "functions.md"
    ]
    # An explicit FTS5 query is not widened.
    assert [r.path for r in search(db, "deprecated AND QRegExp AND replacement")] == [
        "functions.md"
    ]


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


# --- Excluded directories ------------------------------------------------


def test_parse_exclude_dirs() -> None:
    """QT_DOC_EXCLUDE entries are trimmed, normalized, de-duplicated and sorted."""
    assert parse_exclude_dirs("") == ()
    assert parse_exclude_dirs(" qt/ , \\sub\\dir ,qt, ., ") == ("qt", "sub/dir")
    assert parse_exclude_dirs("Qt,QT/Extra") == ("QT/Extra", "Qt")
    assert parse_exclude_dirs("./qt, sub/./dir/, docs/../qt, /abs") == ("abs", "qt", "sub/dir")


def test_parse_exclude_dirs_ignores_entries_outside_the_root(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Entries that leave QT_DOC_BASE are dropped with a warning."""
    assert parse_exclude_dirs("../other, qt/../../x, qt") == ("qt",)
    assert "'../other'" in caplog.text and "'qt/../../x'" in caplog.text


def test_settings_warnings_leave_logging_unconfigured() -> None:
    """A warning while settings load leaves the root logger without a
    handler, so main's basicConfig still sets MCP_LOG_LEVEL."""
    import subprocess
    import sys

    code = (
        "import logging\n"
        "from qt4_doc_mcp_server.config import parse_exclude_dirs, parse_section_descriptions\n"
        "parse_exclude_dirs('../other')\n"
        "parse_section_descriptions('no description')\n"
        "assert not logging.getLogger().handlers, logging.getLogger().handlers\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "outside QT_DOC_BASE" in done.stderr


def test_build_index_skips_excluded_dirs(qt_docs: Path, tmp_path: Path) -> None:
    """Pages under an excluded directory are not indexed."""
    db = tmp_path / "state" / "fts.sqlite"
    stats = build_index(db, qt_docs, exclude_dirs=("qtnetwork",))
    assert stats["indexed"] == 11
    assert index_matches_settings(db, ("qtnetwork",))
    paths = _paths(db, "QNetworkAccessManager", limit=50)
    assert paths and not any(p.startswith("qtnetwork/") for p in paths)


def test_iter_html_files_does_not_enter_excluded_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An excluded directory is pruned from the walk, not walked and filtered."""
    files = ("index.html", "keep/a.html", "keep/notes.txt", "skip/b.html", "skip/deep/c.html")
    for rel in files:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("<html></html>", encoding="utf-8")
    checked: list[str] = []

    def recording(rel: str, exclude_dirs: tuple[str, ...], ignore_case: bool = False) -> bool:
        checked.append(rel)
        return is_excluded(rel, exclude_dirs, ignore_case)

    monkeypatch.setattr(config_module, "is_excluded", recording)
    found = sorted(p.relative_to(tmp_path).as_posix() for p in iter_html_files(tmp_path, ("skip",)))
    assert found == ["index.html", "keep/a.html"]
    assert "skip" in checked
    assert not any(rel.startswith("skip/") for rel in checked)


def test_exclude_does_not_match_name_prefixes() -> None:
    """Excluding 'qt' does not exclude 'qtcore/' or 'qt.html'."""
    assert is_excluded("qt/qobject.html", ("qt",))
    assert not is_excluded("qtcore/qobject.html", ("qt",))
    assert not is_excluded("qt.html", ("qt",))


def test_exclude_case_follows_flag() -> None:
    """Case matters unless the file system ignores it."""
    assert not is_excluded("qtnetwork/page.html", ("QtNetwork",))
    assert is_excluded("qtnetwork/page.html", ("QtNetwork",), ignore_case=True)
    assert is_excluded("QtNetwork/Page.html", ("qtnetwork",), ignore_case=True)
    assert not is_excluded("qtnetworkx/page.html", ("QtNetwork",), ignore_case=True)


def test_names_ignore_case_probes_the_file_system(tmp_path: Path) -> None:
    """The probe agrees with how the file system resolves a case-swapped name."""
    (tmp_path / "Docs").mkdir()
    assert names_ignore_case(tmp_path) == (tmp_path / "dOCS").exists()


@pytest.mark.parametrize("ignore_case", [True, False])
def test_build_index_exclude_case_follows_file_system(
    qt_docs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignore_case: bool
) -> None:
    """QT_DOC_EXCLUDE=QtNetwork excludes qtnetwork/ only where case is ignored."""
    monkeypatch.setattr(config_module, "names_ignore_case", lambda root: ignore_case)
    db = tmp_path / "state" / "fts.sqlite"
    stats = build_index(db, qt_docs, exclude_dirs=parse_exclude_dirs("QtNetwork"))
    assert stats["indexed"] == (11 if ignore_case else 13)


def test_build_cli_rebuilds_when_excludes_change(
    qt_docs: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """qt-doc-build-index rebuilds a current index when QT_DOC_EXCLUDE changes."""
    monkeypatch.setenv("QT_DOC_BASE", str(qt_docs))
    monkeypatch.setenv("PREINDEX_DOCS", "false")
    monkeypatch.delenv("QT_DOC_EXCLUDE", raising=False)
    assert build_index_main([]) == 0
    db = qt_docs / ".index" / "fts.sqlite"
    page = "qtnetwork/qnetworkaccessmanager.md"
    assert page in _paths(db, "QNetworkAccessManager", limit=50)

    assert build_index_main([]) == 0
    assert "Index already exists" in capsys.readouterr().err

    monkeypatch.setenv("QT_DOC_EXCLUDE", "qtnetwork")
    assert build_index_main([]) == 0
    assert "QT_DOC_EXCLUDE changed" in capsys.readouterr().err
    assert page not in _paths(db, "QNetworkAccessManager", limit=50)


def test_index_matches_settings(qt_docs: Path, tmp_path: Path) -> None:
    """An index matches only the excluded directories it was built with."""
    db = tmp_path / "state" / "fts.sqlite"
    assert not index_matches_settings(db, ())
    build_index(db, qt_docs, exclude_dirs=("qtnetwork",))
    assert index_matches_settings(db, ("qtnetwork",))
    assert not index_matches_settings(db, ())


def test_search_cli_rebuilds_when_excludes_change(
    qt_docs: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """qt-doc-search rebuilds the index and rewarms when QT_DOC_EXCLUDE changes."""
    monkeypatch.setenv("QT_DOC_BASE", str(qt_docs))
    monkeypatch.setenv("PREINDEX_DOCS", "false")
    monkeypatch.delenv("QT_DOC_EXCLUDE", raising=False)
    assert search_cli_main(["QNetworkAccessManager"]) == 0
    assert "QNetworkAccessManager Class" in capsys.readouterr().out

    monkeypatch.setenv("QT_DOC_EXCLUDE", "qtnetwork")
    assert search_cli_main(["QNetworkAccessManager"]) == 0
    captured = capsys.readouterr()
    assert "QT_DOC_EXCLUDE changed" in captured.err
    assert "Network Programming" in captured.out
    assert "QNetworkAccessManager Class" not in captured.out


def test_warmup_reruns_when_excludes_change(
    qt_docs: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The complete-warmup marker records QT_DOC_EXCLUDE; a change warms again."""
    monkeypatch.setenv("QT_DOC_BASE", str(qt_docs))
    monkeypatch.setenv("QT_DOC_EXCLUDE", "qtnetwork")
    settings = load_settings()
    ensure_dirs(settings)
    assert warm_md_main([]) == 0
    assert markdown_cache_is_complete(settings)
    assert not list(markdown_cache_dir(settings).rglob("qnetworkaccessmanager*.md"))

    monkeypatch.delenv("QT_DOC_EXCLUDE")
    settings = load_settings()
    assert not markdown_cache_is_complete(settings)
    capsys.readouterr()
    assert warm_md_main([]) == 0
    assert "QT_DOC_EXCLUDE changed" in capsys.readouterr().err
    assert list(markdown_cache_dir(settings).rglob("qnetworkaccessmanager*.md"))
    assert markdown_cache_is_complete(settings)
    # An empty marker, as earlier versions wrote it, means nothing excluded.
    assert markdown_cache_complete_path(settings).read_text(encoding="utf-8") == ""
