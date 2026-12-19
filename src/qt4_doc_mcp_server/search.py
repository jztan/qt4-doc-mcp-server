"""SQLite FTS5 index build and query implementation.

This module builds a deterministic FTS5 full-text search index from the active
local Qt HTML documentation set and provides fast ranked search with context snippets.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import posixpath
import os
import json
import re
import sqlite3
import logging
from typing import Callable, List, Tuple

from bs4 import BeautifulSoup

from .config import iter_html_files
from .errors import DocumentationError
from .fetcher import html_to_markdown_path

logger = logging.getLogger(__name__)


# FTS5 schema with unicode61 tokenizer for proper text handling.
#
# Only title, headings and body are full-text indexed.  The UNINDEXED columns
# carry ranking and filtering metadata derived at build time:
#   section - top-level directory of the page (ROOT_SECTION for root pages)
#   kind    - page type, see _page_kind()
#   name    - normalized entity name, used for exact-name boosting
FTS5_SCHEMA = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5("
    "title, headings, body, path UNINDEXED, "
    "section UNINDEXED, kind UNINDEXED, name UNINDEXED, "
    "tokenize='unicode61 remove_diacritics 2'"
    ");"
)

# Metadata table for index provenance
META_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta ("
    "key TEXT PRIMARY KEY, value TEXT"
    ");"
)

# Member anchors of each page, for the fragment of a 'Class::member' result.
# doc is the page's docs rowid.  Each element id or anchor name has a row
# with no target; each link to an anchor on the same page has a row (link
# text, anchor), in document order (id).  Links find members documented
# under another anchor: Qt 4 documents QWidget::setGeometry under
# '#geometry-prop'.  Member lists also have a row for each link to an
# anchor on another indexed page, whose docs rowid is home: they name the
# page documenting an inherited member.
ANCHORS_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS anchors ("
    "id INTEGER PRIMARY KEY, doc INTEGER NOT NULL, name TEXT NOT NULL, "
    "target TEXT, home INTEGER"
    ");"
)
ANCHORS_INDEX = "CREATE INDEX IF NOT EXISTS anchors_name_doc ON anchors (name, doc);"

# A one-word query naming an anchor on at most this many pages is taken as a
# symbol those pages document: Qt documents global functions and macros such
# as qobject_cast and Q_OBJECT on a class or header page, under an anchor
# named after them.  Member names are anchors on many pages ('size').
MAX_SYMBOL_PAGES = 3
_SYMBOL_QUERY_RE = re.compile(r"^(\w+)(?:\(\))?$")

# Bump when the FTS schema or stored document-path semantics change, or the
# indexed text or converted Markdown does: a rebuild also clears the Markdown
# cache (see cli.build_index_main).
# 2: section/kind/name columns and member anchors.
INDEX_FORMAT_VERSION = "2"

# Section label for pages stored directly under the documentation root.
ROOT_SECTION = "root"

# Page kinds.  "page" is any ordinary page (class reference, guide, example).
KIND_PAGE = "page"
KIND_MEMBERS = "members"          # per-class "all members" lists (incl. inherited)
KIND_OBSOLETE = "obsolete"        # Qt obsolete-member pages
KIND_COMPAT = "compat"            # Qt 3 support member pages (-qt3)
KIND_MEMBER_INDEX = "member-index"  # indexes of many classes' members
KIND_SOURCE = "source"            # file listings (Qt 4 "<file> Example File")

# BM25 column weights for (title, headings, body).
BM25_WEIGHTS = (5.0, 2.0, 1.0)

# Score multipliers per page kind.  BM25 scores are negative (lower is better),
# so a factor below 1 moves a page down the ranking.  Member lists repeat the
# class name once per member and so score highly on a bare class-name query;
# example file listings repeat the classes they use.
KIND_SCORE_FACTORS = {
    KIND_MEMBERS: 0.1,
    KIND_OBSOLETE: 0.1,
    KIND_COMPAT: 0.1,
    KIND_MEMBER_INDEX: 0.1,
    KIND_SOURCE: 0.3,
}

_MEMBER_LIST_TITLE_RE = re.compile(r"^List of All Members\b", re.IGNORECASE)
# Qt 4's index of every class's functions (functions.html).
_MEMBER_INDEX_TITLE_RE = re.compile(r"^All Functions$", re.IGNORECASE)
_EXAMPLE_FILE_TITLE_RE = re.compile(r"\bExample File$", re.IGNORECASE)
# A member name: a word, a QML grouped property ('anchors.fill'), a C++
# operator ('operator+=', 'operator()', 'operator[]') or destructor
# ('~QObject').
_MEMBER_NAME = r"(?:operator(?:\(\)|\[\]|[^\w\s()\[\]]+)|~\w+|\w+(?:\.\w+)*)"
# A two-word query ('QWidget setGeometry', 'update() QWidget', 'Item anchors.fill').
_TWO_WORD_QUERY_RE = re.compile(
    rf"\s*({_MEMBER_NAME})(?:\(\))?\s+({_MEMBER_NAME})(?:\(\))?\s*"
)

# Title suffixes stripped to obtain the documented entity's name.
_NAME_SUFFIX_RE = re.compile(
    r"\s+(?:(?:Class|Namespace)(?:\s+Reference)?|Module|QML\s+(?:Basic\s+|Value\s+)?Type)$",
    re.IGNORECASE,
)
# Qt 4 QML reference titles: "QML ListView Element", "QML Basic Type: int".
_QT4_QML_TITLE_RE = re.compile(
    r"^QML\s+(?:Basic\s+Type:\s*(?P<basic>\S.*)|(?P<element>\S+)\s+Element)$",
    re.IGNORECASE,
)

# A leading "QML" in a query names a QML type, as in "QML Item".
_QML_PREFIX_RE = re.compile(r"^QML\s+(?:Type\s+)?(?=\S)", re.IGNORECASE)

# A QML signal handler named in a query: 'onClicked' (Qt 5/6 anchor the
# signal, '#clicked-signal'; Qt 4 anchors the handler).
_HANDLER_RE = re.compile(r"(?<![\w.])on([A-Z])(?=\w)")
# A QML property change handler: 'onTextChanged' handles the text property's
# change, documented as the property ('#text-prop').
_CHANGE_HANDLER_RE = re.compile(r"(?<![\w.])on([A-Z])(\w*?)Changed(?!\w)")

# A QML member as QML code writes it: 'Component.onCompleted',
# 'Layout.fillWidth', 'Text.WordWrap'.
_QML_DOTTED_RE = re.compile(r"^([A-Z]\w*)\.(\w+(?:\.\w+)*)(?:\(\))?$")

# Queries containing any of these are treated as deliberate FTS5 syntax.
_ADVANCED_QUERY_RE = re.compile(
    r'"|\*|\^|[(){}]|\b(?:AND|OR|NOT|NEAR)\b|\b(?:title|headings|body)\s*:'
)
_TERM_RE = re.compile(r"\w+")
_WORD_RE = re.compile(r"^\w+$")
_MEMBER_NAME_RE = re.compile(rf"^{_MEMBER_NAME}$")
# A member spelled as lower-case words after or before its class
# ('QPainter draw text'), of at most this many words.
_MAX_SPELLED_WORDS = 4
# Words a query may add to a member's name: 'QObject destroyed signal'.
_MEMBER_KIND_WORDS = {"signal", "slot", "property", "function", "method", "enum", "member"}
# The class in what precedes a qualified member's '::': the last name, after
# a return type and without template arguments ('const QString &QString',
# 'QList<T>', 'QCborArray::Iterator').
_QUALIFIED_OWNER_RE = re.compile(r"(\w+(?:::\w+)*)\s*$")
_TEMPLATE_ARGS_RE = re.compile(r"(?<!operator)<[^<>]*>")
# Where a signature's parameter list opens: the first '(' that is not an
# operator's name ('operator()').
_PARAMETER_LIST_RE = re.compile(r"(?<!operator)\(")
_SPELLED_WORD_RE = re.compile(r"^[a-z][a-z0-9]*$")
# What separates words in a name (see _name_key).
_NAME_SEPARATOR_RE = re.compile(r"[/,]|(?<!:):(?!:)")
_NAME_DASHES = {"-", "\u2013", "\u2014"}


@dataclass
class SearchResult:
    """Single search result with ranking and context."""
    title: str
    path: str
    score: float
    context: str
    section: str = ROOT_SECTION
    page_type: str = KIND_PAGE
    fragment: str | None = None
    # For a class page that inherits a queried member: the path and fragment
    # of the page documenting it ('qtwidgets/qabstractbutton.md#clicked').
    inherited_from: str | None = None


class SearchUnavailable(DocumentationError):
    """Search index is not available or cannot be queried."""
    def __init__(self, message: str = "Search index unavailable"):
        super().__init__("SearchUnavailable", message)


class IndexError(DocumentationError):
    """Error building or accessing the search index."""
    def __init__(self, message: str = "Index error"):
        super().__init__("IndexError", message)


def _open_read_only(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite database without acquiring write capability."""
    return sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)


def _extract_anchors(soup: BeautifulSoup, page_path: str) -> List[Tuple[str, str | None, str]]:
    """Return a page's (name, page, anchor) rows for the anchors table.

    page_path is the page's root-relative HTML path.  page is None for an
    anchor on the page itself, or the root-relative HTML path of the page a
    link leads to.  Only single-word anchors are kept, and links whose
    text is a member name (a word, a dotted 'anchors.fill', an operator or a
    destructor), and only links to HTML pages: a member list may also link a
    source file.
    """
    rows: dict[Tuple[str, str | None, str], None] = {}
    for el in soup.find_all(True):
        for attr in ("id", "name") if el.name == "a" else ("id",):
            value = el.get(attr)
            if isinstance(value, str) and _WORD_RE.match(value):
                rows[(value, None, value)] = None
        href = el.get("href") if el.name == "a" else None
        if not isinstance(href, str) or "#" not in href or ":" in href:
            continue
        page, _, target = href.partition("#")
        text = el.get_text(strip=True)
        if not (_MEMBER_NAME_RE.match(text) and re.match(r"^[\w.-]+$", target)):
            continue
        if page:
            if PurePosixPath(page).suffix.lower() != ".html":
                continue
            page = posixpath.normpath(posixpath.join(posixpath.dirname(page_path), page))
            if page.startswith("../"):
                continue
        rows[(text, None if page in ("", page_path) else page, target)] = None
    return list(rows)


def _member_anchors(soup: BeautifulSoup) -> set[tuple[str, str]]:
    """Return (name, anchor) pairs for members a page documents under
    another member's anchor, beyond its own anchors and links.

    An enum's values, rows of its value table ("Qt::AlignLeft"), are
    documented under the enum's anchor ('#AlignmentFlag-enum'), and a QML
    type's enum values ("Text.WordWrap") under the member whose description
    lists them ('#wrapMode-prop').  A 'Class::member' query naming one gets
    that anchor as its fragment (see _member_fragment).
    """
    found = _qml_enum_values(soup)
    for table in soup.select("table.valuelist"):
        heading = table.find_previous("h3")
        if heading is None:
            continue
        named = heading.find("a", attrs={"name": True})
        anchor = heading.get("id") or (named.get("name") if named else None)
        if not isinstance(anchor, str) or not anchor.endswith("-enum"):
            continue
        for row in table.find_all("tr"):
            cell = row.find("td")
            for token in cell.get_text(" ").split() if cell else ():
                _owner, sep, value = token.rpartition("::")
                if sep and re.fullmatch(r"\w+", value):
                    found.add((value, anchor))
    return found


def _qml_enum_values(soup: BeautifulSoup) -> set[tuple[str, str]]:
    """Return (value, anchor) for each "Type.Value" a QML type's member
    descriptions name, Type being the page's type.  A value is placed under
    the member whose list item or table row starts with it, else under the
    first member mentioning it."""
    items = soup.select("div.qmlitem")
    heading = soup.find("h1")
    if not items or heading is None:
        return set()
    qml_type = _entity_name(heading.get_text(" ", strip=True))
    if not re.fullmatch(r"[A-Z]\w*", qml_type):
        return set()
    value_re = re.compile(rf"(?<![\w.]){qml_type}\.([A-Z]\w*)(?![\w.(])")
    defined: dict[str, str] = {}
    mentioned: dict[str, str] = {}
    for item in items:
        proto, doc = item.select_one("div.qmlproto"), item.select_one("div.qmldoc")
        if proto is None or doc is None:
            continue
        named = proto.find(id=True) or proto.find("a", attrs={"name": True})
        anchor = named and (named.get("id") or named.get("name"))
        if not isinstance(anchor, str):
            continue
        for entry in doc.find_all(["li", "td", "dt"]):
            value = value_re.match(entry.get_text(" ", strip=True))
            if value:
                defined.setdefault(value.group(1), anchor)
        for value in value_re.finditer(doc.get_text(" ")):
            mentioned.setdefault(value.group(1), anchor)
    return set({**mentioned, **defined}.items())


def _extract_text_content(html: str | BeautifulSoup) -> Tuple[str, str, str]:
    """Extract title, headings, and body text from HTML or a parsed page.

    Returns (title, headings_text, body_text).
    Headings are concatenated h1-h6 tags; body is all other text.
    A parsed page loses its navigation and chrome.
    """
    soup = BeautifulSoup(html, "lxml") if isinstance(html, str) else html

    # Remove navigation and chrome (same as convert.py).  Qt 5/6 wrap the
    # page body in div.header#qtdocheader, which must be retained.
    for sel in [
        "div.header", "div.nav", "div.sidebar",
        "div.breadcrumbs", "div.ft", "div.footer", "div.qt-footer"
    ]:
        for el in soup.select(sel):
            if sel == "div.header" and el.select_one("div.mainContent"):
                continue
            el.decompose()

    # Extract title
    title_el = soup.find("h1") or soup.find("title")
    title = title_el.get_text(strip=True) if title_el else ""

    # Find main content area
    main = (
        soup.select_one("div.content.mainContent")
        or soup.select_one("div.mainContent")
        or soup.select_one("div.content")
        or soup.body
        or soup
    )

    # Extract headings (h1-h6)
    headings = []
    for tag in ["h1", "h2", "h3", "h4", "h5", "h6"]:
        for heading in main.find_all(tag):
            text = heading.get_text(strip=True)
            if text:
                headings.append(text)

    headings_text = " ".join(headings)

    # Extract body text (remove heading tags first to avoid duplication)
    body_copy = BeautifulSoup(str(main), "lxml")
    for tag in ["h1", "h2", "h3", "h4", "h5", "h6"]:
        for heading in body_copy.find_all(tag):
            heading.decompose()

    body_text = body_copy.get_text(separator=" ", strip=True)

    return title, headings_text, body_text


def _page_section(document_path: str) -> str:
    """Return the top-level directory of a document path, or ROOT_SECTION."""
    parts = PurePosixPath(document_path).parts
    return parts[0] if len(parts) > 1 else ROOT_SECTION


def _page_kind(document_path: str, title: str) -> str:
    """Classify a page by Qt file-naming and title conventions.

    The rules are generic (no project-specific page names): Qt emits
    ``<class>-members``, ``-obsolete`` and Qt 3 support (``-qt3``) pages;
    Qt 4 indexes every function on an "All Functions" page and lists each
    example source file on a "<file> Example File" page.
    """
    stem = PurePosixPath(document_path).stem
    if stem.endswith("-members") or _MEMBER_LIST_TITLE_RE.search(title):
        return KIND_MEMBERS
    if _MEMBER_INDEX_TITLE_RE.match(title):
        return KIND_MEMBER_INDEX
    if stem.endswith("-obsolete"):
        return KIND_OBSOLETE
    if stem.endswith("-qt3"):
        return KIND_COMPAT
    if _EXAMPLE_FILE_TITLE_RE.search(title):
        return KIND_SOURCE
    return KIND_PAGE


def _name_key(text: str) -> str:
    """Normalize a title or query for exact-name comparison.

    "&" is "and"; a slash, comma or single colon separates words, as does a
    dash on its own: "Model/View Programming" and "Animation: Basics
    Example" match "model view programming" and "animation basics example".
    '::', '.', '+' and a hyphen within a word are kept ('QFoo::Bar',
    'exvec.h', 'C++', 'plug-in').
    """
    text = _NAME_SEPARATOR_RE.sub(" ", text.replace("&", " and "))
    return " ".join(w for w in text.split() if w not in _NAME_DASHES).casefold()


def _entity_name(text: str) -> str:
    """Return a title or query without its page-type words.

    "QObject Class Reference", "Item QML Type" and the Qt 4 forms
    "QML Item Element" and "QML Basic Type: int" yield "QObject", "Item",
    "Item" and "int".
    """
    qt4_qml = _QT4_QML_TITLE_RE.match(text.strip())
    if qt4_qml:
        return qt4_qml.group("basic") or qt4_qml.group("element")
    return _NAME_SUFFIX_RE.sub("", text)


def _query_names(query: str) -> list[str]:
    """Return names a query may give for a page.

    Page-type words are dropped the same way they are from titles (see
    _entity_name), so "QObject Class", "Item QML Type" and "QML Item
    Element" name their pages; a leading "QML" is dropped too, so "QML
    Item" names the Item QML type.  A QML signal handler also names its
    signal: "MouseArea onClicked" names MouseArea's clicked signal.  A
    property change handler names the property after its change signal:
    "TextInput onTextChanged" names textChanged, then the text property.  A
    dotted name as QML code writes it ("Component.onCompleted") names the
    type's member.
    """
    names = [_entity_name(query)]
    qml = _QML_PREFIX_RE.sub("", query)
    if qml != query and not _QT4_QML_TITLE_RE.match(query):
        names.append(qml)
    for name in list(names):
        dotted = _QML_DOTTED_RE.match(name.strip())
        if dotted:
            names.append(f"{dotted.group(1)}::{dotted.group(2)}")
    for name in list(names):
        signal = _HANDLER_RE.sub(lambda m: m.group(1).lower(), name)
        prop = _CHANGE_HANDLER_RE.sub(lambda m: m.group(1).lower() + m.group(2), name)
        names.extend(n for n in (signal, prop) if n != name)
    return names


def _page_name(title: str, kind: str) -> str:
    """Return the normalized entity name a page documents.

    Page-type words are stripped (see _entity_name), so "QObject Class
    Reference" and "QObject Class" both yield "qobject"; other pages use
    their full title.
    Demoted page kinds get no name so they never receive the exact-name boost.
    """
    if kind != KIND_PAGE or not title:
        return ""
    return _name_key(_entity_name(title))


def _remove_db_files(db_path: Path) -> None:
    """Remove an SQLite database with its rollback journal, WAL and shared-memory files."""
    for suffix in ("", "-journal", "-wal", "-shm"):
        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)


def build_index(
    db_path: Path,
    docs_base: Path | None,
    progress_callback: Callable[[int, int, Path], None] | None = None,
    exclude_dirs: tuple[str, ...] = (),
) -> dict:
    """Build the FTS5 index from local HTML docs.

    Args:
        db_path: Path to SQLite database file
        docs_base: Root directory containing HTML files
        progress_callback: Optional callable(current, total, path) for progress updates
        exclude_dirs: Root-relative directories whose pages are not indexed

    Returns:
        dict with stats: indexed, skipped, errors

    The index is built in a temporary file next to db_path and moved into
    place when complete, so the current index stays usable during the build
    and is kept if the build fails.
    """
    if docs_base is None or not docs_base.exists() or not docs_base.is_dir():
        raise IndexError(f"Documentation base directory not found: {docs_base}")

    # Collect all HTML files in deterministic order
    html_files = sorted(iter_html_files(docs_base, exclude_dirs))
    if not html_files:
        raise IndexError(f"No HTML files found under {docs_base}")

    logger.info(f"Building index from {len(html_files)} HTML files")

    stats = {"indexed": 0, "skipped": 0, "errors": 0}
    # Docs rowids by path, and the member-list links to other pages, which
    # are stored once every page has a rowid.
    doc_ids: dict[str, int] = {}
    member_links: list[Tuple[int, str, str, str]] = []
    build_path = db_path.with_name(db_path.name + ".tmp")
    sections: dict[str, int] = {}

    try:
        # Ensure parent directory exists
        db_path.parent.mkdir(parents=True, exist_ok=True)

        # Start from scratch, without files left by an interrupted build.
        _remove_db_files(build_path)

        # The default rollback journal, not WAL: the finished file is only
        # ever read, and a single file can be swapped in whole.
        con = sqlite3.connect(str(build_path))
        try:
            cur = con.cursor()
            cur.execute(FTS5_SCHEMA)
            cur.execute(META_SCHEMA)
            cur.execute(ANCHORS_SCHEMA)

            # Store the schema and document-path format version.
            cur.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("index_format_version", INDEX_FORMAT_VERSION)
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("total_files", str(len(html_files)))
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("exclude_dirs", json.dumps(sorted(exclude_dirs)))
            )

            # Index each file
            for idx, html_path in enumerate(html_files):
                if progress_callback:
                    progress_callback(idx + 1, len(html_files), html_path)

                try:
                    # Read HTML
                    html_content = html_path.read_text(encoding="utf-8", errors="replace")

                    # Extract content
                    path_rel = html_path.relative_to(docs_base).as_posix()
                    soup = BeautifulSoup(html_content, "lxml")
                    anchors = _extract_anchors(soup, path_rel)
                    # Members documented under another's anchor (an enum's
                    # values) follow the page's own anchors and links.
                    own = set(anchors)
                    anchors += [
                        (name, None, target)
                        for name, target in sorted(_member_anchors(soup))
                        if (name, None, target) not in own
                    ]
                    title, headings, body = _extract_text_content(soup)

                    # Skip if no meaningful content
                    if not title and not body:
                        stats["skipped"] += 1
                        continue

                    # Index the public Markdown path corresponding to the
                    # root-relative source HTML path.
                    document_path = html_to_markdown_path(path_rel)
                    section = _page_section(document_path)
                    kind = _page_kind(document_path, title)
                    cur.execute(
                        "INSERT INTO docs "
                        "(title, headings, body, path, section, kind, name) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            title, headings, body, document_path,
                            section, kind, _page_name(title, kind),
                        )
                    )
                    doc = cur.lastrowid
                    doc_ids[document_path] = doc
                    cur.executemany(
                        "INSERT INTO anchors (doc, name, target) VALUES (?, ?, ?)",
                        [
                            (doc, name, None if target == name else target)
                            for name, page, target in anchors
                            if page is None
                        ],
                    )
                    if kind == KIND_MEMBERS:
                        member_links.extend(
                            (doc, name, html_to_markdown_path(page), target)
                            for name, page, target in anchors
                            if page is not None
                        )
                    sections[section] = sections.get(section, 0) + 1

                    stats["indexed"] += 1

                except Exception as e:
                    logger.warning(f"Failed to index {html_path}: {e}")
                    stats["errors"] += 1

            # Record the sections (top-level directories) for scope filtering.
            cur.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("sections", json.dumps(dict(sorted(sections.items()))))
            )

            cur.executemany(
                "INSERT INTO anchors (doc, name, target, home) VALUES (?, ?, ?, ?)",
                [
                    (doc, name, None if target == name else target, doc_ids[page])
                    for doc, name, page, target in member_links
                    if page in doc_ids
                ],
            )
            cur.execute(ANCHORS_INDEX)

            # Optimize index for better query performance
            logger.info("Optimizing index...")
            cur.execute("INSERT INTO docs(docs) VALUES('optimize')")

            con.commit()

            # VACUUM to compact database
            logger.info("Compacting database...")
            con.execute("VACUUM")

        finally:
            con.close()

        # Files a WAL-mode index of earlier versions left beside db_path
        # would otherwise be applied to the new index.  One still in use by
        # a reader of the old index cannot be removed on Windows; it holds no
        # changes, as readers never write.
        for suffix in ("-wal", "-shm"):
            try:
                db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
            except OSError:
                pass
        try:
            os.replace(build_path, db_path)
        except PermissionError as e:
            # Windows cannot replace a file another process has open.
            raise IndexError(
                f"Built a new index but could not replace {db_path}: another "
                "process has it open, such as a running server answering a "
                "search. The existing index is unchanged; run the build again "
                f"({e})"
            ) from e

        logger.info(
            f"Index build complete: {stats['indexed']} indexed, "
            f"{stats['skipped']} skipped, {stats['errors']} errors"
        )

        return stats

    except Exception as e:
        try:
            _remove_db_files(build_path)
        except OSError:
            pass
        if isinstance(e, IndexError):
            raise
        raise IndexError(f"Failed to build index: {e}") from e


def _current_meta(db_path: Path) -> dict[str, str]:
    """Return a current index's meta table, or {} for a missing or outdated index."""
    if not db_path.exists():
        return {}
    try:
        # sqlite3.Connection's context manager does not close the connection.
        with closing(_open_read_only(db_path)) as con:
            meta = dict(con.execute("SELECT key, value FROM meta"))
    except (sqlite3.Error, OSError):
        return {}
    return meta if meta.get("index_format_version") == INDEX_FORMAT_VERSION else {}


def index_is_current(db_path: Path) -> bool:
    """Return whether a local index has the current schema and path format."""
    return bool(_current_meta(db_path))


def index_matches_settings(db_path: Path, exclude_dirs: tuple[str, ...]) -> bool:
    """Return whether an index is current and was built with these excluded directories.

    Everything that builds the index on demand (server startup,
    ``qt-doc-build-index``, ``qt-doc-search``) rebuilds when this is false, so
    a changed QT_DOC_EXCLUDE takes effect without ``--force``.
    """
    recorded = _current_meta(db_path).get("exclude_dirs")
    try:
        return recorded is not None and tuple(json.loads(recorded)) == exclude_dirs
    except (ValueError, TypeError):
        return False


def index_sections(db_path: Path) -> dict[str, int]:
    """Return {section: page count} recorded in a current index, or {}."""
    try:
        return dict(json.loads(_current_meta(db_path).get("sections", "{}")))
    except (ValueError, TypeError):
        return {}


def paths_named(db_path: Path, file_name: str, limit: int = 5) -> List[str]:
    """Return indexed page paths with a file name, case ignored.

    Pages are looked up by path, which is not full-text indexed, so this is
    meant for the rare read of a path that does not exist.
    """
    escaped = re.sub(r"([\\%_])", r"\\\1", file_name)
    with closing(_open_read_only(db_path)) as con:
        return [
            path for (path,) in con.execute(
                "SELECT path FROM docs WHERE path LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\' "
                "ORDER BY path LIMIT ?",
                (escaped, f"%/{escaped}", limit),
            )
        ]


def _is_advanced_query(query: str) -> bool:
    """Return whether a query appears to use deliberate FTS5 syntax."""
    return bool(_ADVANCED_QUERY_RE.search(query))


def _quoted_terms_query(terms: List[str], operator: str) -> str:
    """Join word terms as quoted FTS5 strings, immune to operator parsing."""
    return f" {operator} ".join(f'"{term}"' for term in terms)


def class_and_member(query: str) -> tuple[str, str] | None:
    """Return (class, member) for a query naming a class member, or None.

    'QWidget::setGeometry()' names one.  So may 'QWidget setGeometry' and
    'setGeometry QWidget': two words, the class starting with a capital
    letter and the member in lower case, as Qt names do.  Topic queries such
    as 'event loop' or 'Drag Drop' do not fit that shape.  The shape alone
    is not proof (see _member_query).
    """
    # A pasted signature's parameters and template arguments may hold '::'
    # of their own ('setFocus(Qt::FocusReason)', 'QMap<QString, Qt::Key>').
    head = _PARAMETER_LIST_RE.split(query, maxsplit=1)[0]
    while True:
        stripped = _TEMPLATE_ARGS_RE.sub("", head)
        if stripped == head:
            break
        head = stripped
    owner, sep, rest = head.rpartition("::")
    if sep:
        member = re.match(rf"\s*({_MEMBER_NAME})", rest)
        cls = _QUALIFIED_OWNER_RE.search(owner)
        return (cls.group(1), member.group(1)) if member and cls else None
    words = _TWO_WORD_QUERY_RE.fullmatch(query)
    if not words:
        return None
    first, second = words.groups()
    pairs = [
        (cls, member)
        for cls, member in ((first, second), (second, first))
        if cls[:1].isupper() and member[:1].islower()
    ]
    return pairs[0] if len(pairs) == 1 else None


def _member_query(
    con: sqlite3.Connection, query: str
) -> tuple[tuple[str, str] | None, dict[int, str], dict[int, tuple[int, str]]]:
    """Return ((class, member), pages, inherited) for a query naming a class
    member.

    pages is {docs rowid: fragment} for the pages documenting the member, and
    inherited is {class page rowid: (docs rowid, fragment)} for the class
    pages that inherit it (see _member_pages).  A qualified 'Class::member'
    query is taken as written.  A two-word query of that shape ('QWidget
    setGeometry') counts only when the index documents the member for the
    class: an anchor on the class page or a link on its member list, not a
    mention in body text, as in 'Qt event'.  So does a member spelled as
    words ('QPainter draw text' names drawText).  Otherwise the result is
    (None, {}, {}).
    """
    plain = query.replace('"', " ").strip()
    # The names the query may give, also without a kind word: "QML ListView
    # currentIndex" names ListView's member (see _query_names), as does
    # "QObject destroyed signal" QObject's.
    variants = []
    for base in [plain, *_without_kind_words(plain)]:
        variants.extend([base, *_query_names(base)])
    named_pairs = [named for named in map(class_and_member, variants) if named]
    first = named_pairs[0] if named_pairs else None
    for named in dict.fromkeys(named_pairs + _spelled_members(plain)):
        pages, inherited = _member_pages(con, *named)
        if pages:
            return named, pages, inherited
    if first and "::" in query:
        return first, {}, {}
    return None, {}, {}


def _without_kind_words(query: str) -> List[str]:
    """Return a query naming a member without the kind word it adds:
    'QObject destroyed signal' and 'signal QObject destroyed' give 'QObject
    destroyed'; 'QObject constructor' gives 'QObject::QObject' and 'QObject
    destructor' 'QObject::~QObject'."""
    words = query.split()
    if len(words) == 2 and words[0][:1].isupper() and words[1].lower() in (
        "constructor", "destructor",
    ):
        cls = words[0].removesuffix("()")
        tilde = "~" if words[1].lower() == "destructor" else ""
        return [f"{cls}::{tilde}{cls.rpartition('::')[2]}"]
    if len(words) < 3:
        return []
    found = []
    for rest in (
        words[:-1] if words[-1].lower() in _MEMBER_KIND_WORDS else None,
        words[1:] if words[0].lower() in _MEMBER_KIND_WORDS else None,
    ):
        if rest is None:
            continue
        # The kind word says the other word is a member, whatever its case
        # ('QAbstractSocket SocketState enum').
        if len(rest) == 2 and rest[0][:1].isupper() and "::" not in rest[1]:
            found.append(f"{rest[0]}::{rest[1]}")
        else:
            found.append(" ".join(rest))
    return found


def _spelled_members(query: str) -> List[tuple[str, str]]:
    """Return (class, member) for a class named with its member spelled as
    words: 'QPainter draw text' and 'draw text QPainter' give (QPainter,
    drawText), 'QWidget set window title' (QWidget, setWindowTitle)."""
    words = query.split()
    if not 3 <= len(words) <= _MAX_SPELLED_WORDS + 1:
        return []
    found = []
    for cls, rest in ((words[0], words[1:]), (words[-1], words[:-1])):
        if cls[:1].isupper() and all(_SPELLED_WORD_RE.match(w) for w in rest):
            found.append((cls, rest[0] + "".join(w[:1].upper() + w[1:] for w in rest[1:])))
    return found


def _fts_query_attempts(query: str, named: tuple[str, str] | None = None) -> List[str]:
    """Return the FTS5 MATCH expressions to try, in order.

    Queries that look like FTS5 syntax are tried verbatim first.  Every query
    then falls back to its word terms, each quoted so that characters such as
    ``+``, ``:`` or ``-`` can never be parsed as operators: first all terms
    (AND), then any term (OR) when there is more than one, which search uses
    to fill the results the all-terms step leaves short.

    For a query naming a class member, named is (class, member) (see
    _member_query) and the all-terms step also matches pages with the class
    name in their title, because a class page need not mention inherited
    members (QTcpSocket's page has no ``readyRead``).
    """
    attempts: List[str] = []
    if _is_advanced_query(query):
        attempts.append(query)
    terms = _TERM_RE.findall(query)
    if terms:
        all_terms = _quoted_terms_query(terms, "AND")
        owner_terms = _TERM_RE.findall(named[0]) if named else []
        if owner_terms and len(owner_terms) < len(terms):
            owner = _quoted_terms_query(owner_terms, "AND")
            all_terms = f"({all_terms}) OR (title : ({owner}))"
        attempts.append(all_terms)
        if len(terms) > 1:
            attempts.append(_quoted_terms_query(terms, "OR"))
    return attempts


def _exact_name_candidates(query: str, named: tuple[str, str] | None = None) -> List[str]:
    """Return normalized names that count as an exact match for a query.

    For a query naming a class member, named is (class, member) (see
    _member_query) and the class name also counts, so the class reference
    page is preferred.  The names a query may give count too (see
    _query_names): "QObject Class", "Item QML Type", "QML Item Element" and
    "QML Item" match their pages by name.
    """
    plain = query.replace('"', " ").strip().removesuffix("()")
    candidates = [_name_key(plain)]
    candidates.extend(_name_key(name) for name in _query_names(plain))
    if named:
        candidates.append(_name_key(named[0]))
    return list(dict.fromkeys(c for c in candidates if c))


def _member_fragment(con: sqlite3.Connection, doc: int, member: str) -> str | None:
    """Return the fragment documenting member on an indexed page, or None.

    doc is the page's docs rowid.  An anchor named after the member is used
    first ('#connect'), then the first of the page's own links whose text is
    the member name.
    """
    row = con.execute(
        "SELECT coalesce(target, name) FROM anchors "
        "WHERE doc = ? AND name = ? AND home IS NULL "
        "ORDER BY target IS NULL DESC, id LIMIT 1",
        (doc, member),
    ).fetchone()
    return f"#{row[0]}" if row else None


def _member_list_path(path: str) -> str:
    """Return the path of a page's member list (``<page>-members``, as Qt names it)."""
    page = PurePosixPath(path)
    return str(page.with_name(f"{page.stem}-members.md"))


def _member_pages(
    con: sqlite3.Connection, cls: str, member: str
) -> tuple[dict[int, str], dict[int, tuple[int, str]]]:
    """Return (pages, inherited) for a class member.

    pages is {docs rowid: fragment} for the pages documenting it.  For each
    page named cls, that is the page itself if it documents the member, or
    else the page its member list (see _member_list_path) links the member
    to: QPushButton::clicked is documented on QAbstractButton's page.  That
    class page is then in inherited, {class page rowid: (docs rowid,
    fragment)}.  A member of a QML property group ('anchors.fill') that has
    no anchor of its own is found by its group's ('anchors').
    """
    terms = _TERM_RE.findall(cls)
    if not terms:
        return {}, {}
    # The class name in the title condition narrows the match to its pages.
    in_title = f"title : ({_quoted_terms_query(terms, 'AND')})"
    pages: dict[int, str] = {}
    inherited: dict[int, tuple[int, str]] = {}
    classes = con.execute(
        "SELECT rowid, path FROM docs WHERE docs MATCH ? AND name = ?",
        (in_title, _name_key(cls)),
    ).fetchall()
    group = member.partition(".")[0]
    for doc, path in classes:
        fragment = _member_fragment(con, doc, member) or (
            group != member and _member_fragment(con, doc, group)
        )
        if fragment:
            pages.setdefault(doc, fragment)
            continue
        member_list = con.execute(
            "SELECT rowid FROM docs WHERE docs MATCH ? AND path = ?",
            (in_title, _member_list_path(path)),
        ).fetchone()
        home = member_list and _member_home(con, member_list[0], member)
        if home:
            pages.setdefault(*home)
            if home[0] != doc:
                inherited[doc] = home
    return pages, inherited


def _symbol_pages(
    con: sqlite3.Connection, query: str, named_pages: set[int]
) -> tuple[str | None, dict[int, str]]:
    """Return (symbol, {docs rowid: fragment}) for a one-word symbol query.

    The pages are those with an anchor named after the query, when there are
    at most MAX_SYMBOL_PAGES of them; otherwise (None, {}).  named_pages,
    the docs rowids of pages named after the query, are about it rather than
    a symbol on it (QWidget's constructor is '#QWidget') and get no fragment.
    """
    word = _SYMBOL_QUERY_RE.match(query)
    if not word:
        return None, {}
    symbol = word.group(1)
    docs = [
        doc for (doc,) in con.execute(
            "SELECT doc FROM anchors "
            "WHERE name = ? AND target IS NULL AND home IS NULL ORDER BY id LIMIT ?",
            (symbol, MAX_SYMBOL_PAGES + 1),
        )
    ]
    if not docs or len(docs) > MAX_SYMBOL_PAGES:
        return None, {}
    return symbol, {doc: f"#{symbol}" for doc in docs if doc not in named_pages}


def _member_home(con: sqlite3.Connection, member_list: int, member: str) -> tuple[int, str] | None:
    """Return (docs rowid, fragment) a member list links member to, or None."""
    row = con.execute(
        "SELECT home, coalesce(target, name) FROM anchors "
        "WHERE doc = ? AND name = ? AND home IS NOT NULL ORDER BY id LIMIT 1",
        (member_list, member),
    ).fetchone()
    return (row[0], f"#{row[1]}") if row else None


def locate_member(db_path: Path, path: str, member: str) -> tuple[str, str] | None:
    """Return (path, fragment) of the section documenting a page's member.

    The page's own anchors and links come first (Qt 4 documents setGeometry
    under '#geometry-prop'), then its member list's link, which leads to the
    page documenting an inherited member.  None if the index has neither.
    Pages are looked up by path, which is not full-text indexed, so this is
    meant for the rare read of a fragment missing from its page.
    """
    member_list = _member_list_path(path)
    with closing(_open_read_only(db_path)) as con:
        docs = dict(con.execute(
            "SELECT path, rowid FROM docs WHERE path IN (?, ?)", (path, member_list)
        ))
        fragment = path in docs and _member_fragment(con, docs[path], member)
        if fragment:
            return path, fragment
        home = member_list in docs and _member_home(con, docs[member_list], member)
        if not home:
            return None
        row = con.execute("SELECT path FROM docs WHERE rowid = ?", (home[0],)).fetchone()
        return (row[0], home[1]) if row else None


def _place_member_pages(
    con: sqlite3.Connection,
    results: List[SearchResult],
    docs: List[int],
    pages: dict[int, str],
    member: str,
    position: int,
    section: str | None,
) -> None:
    """Put the pages documenting a queried member at position in results.

    position follows the exact-name matches (for a symbol, those whose
    title has the query in its case).  docs holds the results' docs
    rowids.  A page not among the results is added (QAbstractButton's page
    need not mention QPushButton); with section, only from that section.  A
    page placed above others takes the score of the result below it, so
    scores still never increase down the list.
    """
    for doc, fragment in pages.items():
        if doc in docs:
            index = docs.index(doc)
            if index <= position:
                position = max(position, index + 1)
                continue
            result = results.pop(index)
            docs.pop(index)
        else:
            row = con.execute(
                "SELECT title, path, section, kind, "
                "snippet(docs, 2, '<b>', '</b>', '…', 10) "
                "FROM docs WHERE docs MATCH ? AND rowid = ?",
                (f'"{member}"', doc),
            ).fetchone()
            if row is None or (section is not None and row[2] != section):
                continue
            title, path, page_section, kind, context = row
            result = SearchResult(
                title=title or "Untitled",
                path=path,
                score=0.0,
                context=context or title or "No preview available",
                section=page_section or ROOT_SECTION,
                page_type=kind or KIND_PAGE,
                fragment=fragment,
            )
        if position < len(results):
            result.score = results[position].score
        elif results:
            result.score = results[-1].score
        results.insert(position, result)
        docs.insert(position, doc)
        position += 1


def _ranking_sql(exact_count: int, scoped: bool) -> str:
    """Build the ranked MATCH query.

    Ordering: pages whose entity name equals the query first, then by BM25
    (title/headings/body weighted) scaled by the page-kind factor.
    """
    w_title, w_headings, w_body = BM25_WEIGHTS
    factor_cases = " ".join(
        f"WHEN '{kind}' THEN {float(factor)!r}" for kind, factor in KIND_SCORE_FACTORS.items()
    )
    kind_factor = f"(CASE kind {factor_cases} ELSE 1.0 END)"
    exact_placeholders = ", ".join("?" for _ in range(exact_count)) or "NULL"
    scope_clause = "AND section = ?" if scoped else ""
    return f"""
        SELECT
            rowid,
            title,
            path,
            section,
            kind,
            bm25(docs, {w_title!r}, {w_headings!r}, {w_body!r})
                * {kind_factor} AS score,
            snippet(docs, 2, '<b>', '</b>', '…', 10) AS context,
            (name IN ({exact_placeholders})) AS exact
        FROM docs
        WHERE docs MATCH ? {scope_clause}
        ORDER BY exact DESC, score ASC
        LIMIT ?
    """


def search(
    db_path: Path,
    query: str,
    limit: int = 10,
    scope: str = "all"
) -> List[SearchResult]:
    """Run a MATCH query and return ranked results with snippets.

    Plain queries are safe for any input: punctuation such as ``C++`` or
    ``QTcpSocket::readyRead`` is never parsed as FTS5 syntax.  Queries using
    FTS5 syntax (quoted phrases, AND/OR/NOT, NEAR(), ``prefix*``, column
    filters such as ``title:``) are run as written, falling back to plain
    terms if they fail to parse; with no terms (``"`` alone, say) there are
    no results.  For plain terms, pages with all of them rank first, and
    pages with any of them fill the remaining places up to limit.

    Args:
        db_path: Path to SQLite database
        query: Search query string
        limit: Maximum number of results to return
        scope: 'all', or a section name (a top-level documentation directory,
            or ROOT_SECTION for pages at the documentation root); a trailing
            '/' always means a section, so 'all/' is a folder named all

    Returns:
        List of SearchResult objects ranked by relevance; for a query naming
        a class member (see _member_query), or a one-word query naming a
        global function or macro, the page documenting it has its fragment
    """
    if not db_path.exists():
        raise SearchUnavailable(f"Search index not found at {db_path}")

    if not query or not query.strip():
        return []

    query = query.strip()
    advanced = _is_advanced_query(query)
    scoped = scope != "all"

    try:
        con = _open_read_only(db_path)
        try:
            named, pages, inherited = _member_query(con, query)
            attempts = _fts_query_attempts(query, named)
            if not attempts:
                return []
            exact = _exact_name_candidates(query, named)
            sql = _ranking_sql(len(exact), scoped)
            rows: list = []
            seen: set[int] = set()
            for number, fts_query in enumerate(attempts, 1):
                params: list = [*exact, fts_query]
                if scoped:
                    params.append(scope.removesuffix("/"))
                params.append(limit)
                try:
                    found = con.execute(sql, params).fetchall()
                except sqlite3.OperationalError as e:
                    # Only a query run as written can be malformed; quoted
                    # terms always parse, so any other failure (a locked
                    # database, say) is real.  A malformed query with no
                    # terms to fall back on, such as a stray '"', finds
                    # nothing.
                    if not (advanced and number == 1):
                        raise
                    logger.debug("FTS query %r failed (%s); falling back", fts_query, e)
                    continue
                rows.extend(row for row in found if row[0] not in seen)
                seen.update(row[0] for row in found)
                # An explicit FTS5 query that parsed is authoritative, even if
                # it found nothing.  Pages with all the terms come first; pages
                # with any of them fill the rest ('deprecated QRegExp
                # replacement' has all three words on one unrelated page).
                if (number == 1 and advanced) or len(rows) >= limit:
                    break
            # Exact-name matches lead, whichever step found them; for a
            # member query, those documenting the member first (Qt 4's Qt
            # namespace, not its QML Qt element, for 'Qt::AlignLeft').
            rows.sort(key=lambda row: (not row[-1], bool(row[-1]) and row[0] not in pages))
            del rows[limit:]

            # BM25 scores are negative; report magnitudes.  Exact-name matches
            # sort first whatever their score, so lift them above the best other
            # result and score never increases down the list.
            lift = max(
                (abs(score) for *_, score, _context, is_exact in rows if not is_exact),
                default=0.0,
            )
            exact_docs = {row[0] for row in rows if row[-1]}
            if named:
                member = named[1]
            else:
                member, pages = _symbol_pages(con, query, exact_docs)
            results: List[SearchResult] = []
            docs: List[int] = []
            for doc, title, path, section, kind, score, context, is_exact in rows:
                score = abs(score) + (lift if is_exact else 0.0)
                if results:
                    # Pages from the any-term step follow the all-terms ones.
                    score = min(score, results[-1].score)
                # Clean up context snippet
                if not context or context.strip() == "":
                    # Fall back to title if no body snippet
                    context = title[:200] if title else "No preview available"

                results.append(SearchResult(
                    title=title or "Untitled",
                    path=path,
                    score=score,
                    context=context,
                    section=section or ROOT_SECTION,
                    page_type=kind or KIND_PAGE,
                    fragment=pages.get(doc),
                ))
                docs.append(doc)

            if pages:
                position = len(exact_docs)
                if not named:
                    # A symbol is matched in its own case ('qDebug'); a page
                    # named after the query regardless of case ('QDebug Class
                    # Reference') stays above it only in that case too.
                    # Those in its case lead the exact-name matches, whatever
                    # their scores, so the symbol goes right after them.
                    same_case = re.compile(rf"(?<!\w){re.escape(member)}(?!\w)")
                    exact = sorted(
                        zip(results[:position], docs[:position]),
                        key=lambda pair: not same_case.search(pair[0].title),
                    )
                    results[:position] = [r for r, _ in exact]
                    docs[:position] = [d for _, d in exact]
                    position = sum(1 for r, _ in exact if same_case.search(r.title))
                _place_member_pages(
                    con, results, docs, pages, member,
                    position=position,
                    section=scope.removesuffix("/") if scoped else None,
                )
            # A class page inheriting the member names the page documenting
            # it, which may not make the results (limit 1, or another scope).
            for result, doc in zip(results[:limit], docs):
                home = inherited.get(doc)
                if home and not result.fragment:
                    row = con.execute(
                        "SELECT path FROM docs WHERE rowid = ?", (home[0],)
                    ).fetchone()
                    if row:
                        result.inherited_from = f"{row[0]}{home[1]}"
            return results[:limit]

        finally:
            con.close()

    except sqlite3.OperationalError as e:
        if "no such table" in str(e).lower():
            raise SearchUnavailable("Search index not initialized")
        raise IndexError(f"Search query failed: {e}")
    except Exception as e:
        raise IndexError(f"Search error: {e}")
