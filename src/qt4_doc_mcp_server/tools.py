"""MCP tools for the active local Qt documentation set."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import sqlite3
from pathlib import PurePosixPath
from typing import Callable, Optional, TypeVar

from mcp.server.fastmcp.exceptions import ToolError

from .server import mcp, set_instructions
from .cache import LRUCache, CachedDoc
from .config import Settings, docset_label, index_db_path, load_settings
from .convert import fragment_preview, links_in_markdown
from .doc_service import get_markdown_for_path
from .errors import (
    DocumentationError,
    FetchError,
    FragmentNotFoundError,
    NotFoundError,
    TimeoutDocumentationError,
)
from .fetcher import canonicalize_path, load_html, path_to_local_path
from .search import (
    index_is_current,
    index_sections,
    locate_member,
    paths_named,
    search,
    SearchUnavailable,
    IndexError as SearchIndexError,
)

# A named logger, not the root's: a warning at startup must not configure
# logging before main sets MCP_LOG_LEVEL.
logger = logging.getLogger(__name__)


# Sections are listed by name in the search tool description up to this count;
# beyond it, only the count and the largest SECTION_EXAMPLES are named.
MAX_LISTED_SECTIONS = 10
SECTION_EXAMPLES = 5

_T = TypeVar("_T")

_settings: Settings | None = None
_md_lru: Optional[LRUCache] = None


def configure_from_settings(settings: Settings) -> None:
    """Initialize cached settings and LRU cache sizing."""
    global _settings, _md_lru
    _settings = settings
    _md_lru = LRUCache(settings.md_cache_size)


def tool_descriptions(settings: Settings) -> dict[str, str]:
    """Return tool descriptions that name the active documentation set.

    MCP clients show tool descriptions to the model; without a docset name,
    several instances of this server (one per documentation set) look
    identical.  The name comes from QT_DOC_NAME (default: the detected Qt
    release) and QT_DOC_DESCRIPTION adds free text.  Sections recorded in an
    existing index are described so they can be passed as ``scope``.
    """
    name = docset_label(settings)
    extra = f"\n\n{settings.docset_description}" if settings.docset_description else ""
    try:
        sections = index_sections(index_db_path(settings))
    except ValueError:
        sections = {}
    scope_note = _scope_note(sections, dict(settings.section_descriptions))

    return {
        "read_documentation": (
            f"Fetch a page from the local {name} documentation and return Markdown."
            + extra
            + "\n\n"
            + _docstring_body(read_documentation)
        ),
        "search_documentation": (
            f"Search the local {name} documentation for relevant pages."
            + extra
            + scope_note
            + "\n\n"
            + _docstring_body(search_documentation)
        ),
    }


def server_instructions(settings: Settings) -> str:
    """Return the MCP server instructions for the active documentation set.

    Clients give these to the model with the tools.  They say when to use the
    server; how to use each tool is left to the tool descriptions.
    """
    name = docset_label(settings)
    extra = f" {settings.docset_description}" if settings.docset_description else ""
    return (
        f"Local {name} documentation.{extra} When a question involves a {name} API "
        "(a class, function, signal, property, default value or the version that "
        "added it), use search_documentation to check it before answering from "
        "memory, then read_documentation with a result's path."
    )


def describe_docset(settings: Settings) -> None:
    """Name the documentation set in the server instructions and tool descriptions."""
    set_instructions(server_instructions(settings))
    _warn_unknown_sections(settings)
    functions = {
        "read_documentation": read_documentation,
        "search_documentation": search_documentation,
    }
    for name, description in tool_descriptions(settings).items():
        mcp.remove_tool(name)
        mcp.add_tool(functions[name], description=description)


def _scope_note(sections: dict[str, int], descriptions: dict[str, str] | None = None) -> str:
    """Describe an index's sections for the search tool description.

    A few sections are listed by name.  A large set (such as one module folder
    per Qt module) is summarized by its count and largest sections, so the
    description stays short.  A section the user described (QT_DOC_SECTIONS,
    matched regardless of case) has its description after its name, and is
    named even in a large set.
    """
    if len(sections) <= 1:
        return ""
    described = _described_sections(sections, descriptions or {})

    def label(name: str) -> str:
        return f"{name} ({described[name]})" if name in described else name

    if len(sections) <= MAX_LISTED_SECTIONS:
        return (
            "\n\nThis documentation set has sections: "
            + ", ".join(label(name) for name in sorted(sections))
            + ". Pass one as scope to search only that section; each result's "
            "'section' field names its section."
        )
    largest = sorted(sections, key=lambda s: (-sections[s], s))[:SECTION_EXAMPLES]
    named = sorted(described) + [name for name in largest if name not in described]
    return (
        f"\n\nThis documentation set has {len(sections)} sections (top-level "
        "folders), for example: "
        + ", ".join(label(name) for name in named)
        + ". Pass a section name as scope to search only that section; each "
        "result's 'section' field names its section."
    )


def _described_sections(sections: dict[str, int], descriptions: dict[str, str]) -> dict[str, str]:
    """Return {section: description} for the described sections of an index,
    spelled as the index spells them."""
    by_folded = {name.casefold(): name for name in sections}
    return {
        by_folded[name.casefold()]: text
        for name, text in descriptions.items()
        if name.casefold() in by_folded
    }


def _warn_unknown_sections(settings: Settings) -> None:
    """Warn about QT_DOC_SECTIONS entries naming no section of a current index."""
    if not settings.section_descriptions:
        return
    try:
        sections = index_sections(index_db_path(settings))
    except ValueError:
        return
    if not sections:
        return
    folded = {name.casefold() for name in sections}
    for name, _ in settings.section_descriptions:
        if name.casefold() not in folded:
            logger.warning(
                "QT_DOC_SECTIONS names %r, which is not a section of the index "
                "(sections: %s); ignoring it",
                name,
                ", ".join(sorted(sections)),
            )


def _docstring_body(fn: object) -> str:
    """Return a tool function's docstring without its generic one-line summary."""
    doc = inspect.cleandoc(fn.__doc__ or "")
    _summary, _sep, body = doc.partition("\n\n")
    return body


def _get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def _get_lru() -> LRUCache:
    global _md_lru
    if _md_lru is None:
        settings = _get_settings()
        _md_lru = LRUCache(settings.md_cache_size)
    return _md_lru


def _format_result(
    doc: CachedDoc,
    *,
    start_index: int | None,
    max_length: int | None,
    include_links: bool,
) -> dict:
    markdown = doc.markdown
    total_length = len(markdown)
    truncated = False
    
    if start_index is not None or max_length is not None:
        start = max(0, start_index or 0)
        if max_length is not None and max_length >= 0:
            markdown = markdown[start : start + max_length]
            truncated = (start + max_length) < total_length
        else:
            markdown = markdown[start:]
            truncated = start > 0
    
    result = {
        "title": doc.title,
        "path": doc.path,
        "markdown": markdown,
    }
    if doc.attribution:
        result["attribution"] = doc.attribution
    if include_links:
        result["links"] = links_in_markdown(markdown, doc.path, doc.links)
    
    # Add pagination metadata when content is truncated
    if truncated or start_index is not None or max_length is not None:
        result["content_info"] = {
            "total_length": total_length,
            "returned_length": len(markdown),
            "start_index": start_index or 0,
            "truncated": truncated,
        }
    
    return result


@mcp.tool()
async def read_documentation(
    path: str,
    fragment: str | None = None,
    section_only: bool = False,
    start_index: int | None = None,
    max_length: int | None = None,
    include_links: bool = False,
) -> dict:
    """Fetch a page from the active local Qt documentation set and return Markdown.

    Use a path from search_documentation results. Long pages are returned in
    parts: when content_info.truncated is true, pass start_index to continue.
    To read one member of a large class page, pass its fragment with
    section_only=True instead of reading the whole page; '#name' also returns
    the member's overloads ('#name-1', '#name-2', ...), while a numbered
    fragment returns just that overload.  A member fragment that is not on
    the page is looked up: if the page documents the member under another
    anchor, that section is returned with its 'fragment'; otherwise the
    error says where the member is documented, if it is known.

    Args:
        path: Root-relative Markdown path as returned by search_documentation,
            for example 'qobject.md' (Qt 4) or 'qtcore/qobject.md' (Qt 5/6);
            it may end in '#fragment' when fragment is not given
        fragment: Optional anchor within the page. Qt pages use '#name' for a
            function or signal (overloads add a number, as in '#name-2'),
            '#name-prop' for a property and '#details' for the detailed
            description
        section_only: If True with fragment, return only that section
        start_index: Character offset to start from (for pagination)
        max_length: Maximum characters to return (defaults to configured limit)
        include_links: If True, also list the links in the returned Markdown
            with root-relative paths; links in the Markdown itself are
            relative to the page

    Returns:
        Dictionary with title, path, markdown, pagination info, the fragment
        read when it differs from the one given and, with include_links, links
    """
    settings = _get_settings()
    lru = _get_lru()

    # Links copied from the Markdown carry their fragment in the path.
    path, _, path_fragment = path.partition("#")
    if fragment is None and path_fragment:
        fragment = "#" + path_fragment

    located = None
    try:
        try:
            doc = get_markdown_for_path(
                path,
                settings,
                lru,
                fragment=fragment,
                section_only=section_only,
            )
        except FragmentNotFoundError as exc:
            located = _locate_fragment(settings, path, fragment or "", exc)
            doc = get_markdown_for_path(
                path, settings, lru, fragment=located, section_only=True
            )
    except NotFoundError as exc:
        raise ToolError(_not_found_message(settings, path, exc)) from exc
    except DocumentationError as exc:
        raise ToolError(exc.tool_message()) from exc
    except (asyncio.TimeoutError, TimeoutError) as exc:  # pragma: no cover - defensive
        err = TimeoutDocumentationError("Timed out fetching documentation")
        raise ToolError(err.tool_message()) from exc
    except Exception as exc:  # pragma: no cover - unexpected failure
        err = FetchError(f"Unexpected error: {exc}")
        raise ToolError(err.tool_message()) from exc

    # Apply default max_length if not explicitly provided
    effective_max_length = max_length
    if effective_max_length is None:
        effective_max_length = settings.default_max_markdown_length

    result = _format_result(
        doc,
        start_index=start_index,
        max_length=effective_max_length,
        include_links=include_links,
    )
    if located:
        result["fragment"] = located
    return result


def _ask_index(settings: Settings, lookup: Callable[..., _T], *args: object) -> _T | None:
    """Return lookup(index path, *args), or None without a current index.

    Used to explain a failed read, which must not fail for want of an index.
    """
    db_path = index_db_path(settings)
    if not index_is_current(db_path):
        return None
    try:
        return lookup(db_path, *args)
    except sqlite3.Error:
        return None


def _not_found_message(settings: Settings, path: str, missing: NotFoundError) -> str:
    """Return the error for a missing page, naming pages with its file name.

    A guessed path often has the right file name in the wrong directory:
    'qwidget.md' is 'qtwidgets/qwidget.md' in Qt 5/6.  path is valid, since
    the page was looked for.
    """
    name = PurePosixPath(canonicalize_path(path)).name
    similar = _ask_index(settings, paths_named, name)
    hint = f"; pages with that file name: {', '.join(similar)}" if similar else ""
    return f"{missing.tool_message()}{hint}. Use a path from search_documentation results."


def _locate_fragment(
    settings: Settings, path: str, fragment: str, missing: FragmentNotFoundError
) -> str:
    """Return the fragment on path for a member fragment missing from it.

    The search index knows where a page documents a member under another
    anchor ('#geometry' is '#geometry-prop') and where its member list says
    an inherited member is documented.  Raises FragmentNotFoundError, naming
    the other page for an inherited member, when the fragment is not on path.
    """
    name = re.match(r"#?(\w+)", fragment)
    document_path = canonicalize_path(path)
    located = name and _ask_index(settings, locate_member, document_path, name.group(1))
    if not located:
        raise FragmentNotFoundError(
            f"{missing.message}. Search for 'Class::member' to find a member's page "
            "and fragment, or read the page without section_only."
        )
    found_path, found_fragment = located
    if found_path != document_path:
        raise FragmentNotFoundError(
            f"{missing.message}; {name.group(1)} is documented at "
            f"{found_path}{found_fragment}: read that path with section_only=True."
        )
    return found_fragment


def _fragment_preview(settings: Settings, path: str, fragment: str, query: str) -> str | None:
    """Preview the member a result's fragment names (see fragment_preview).

    None, keeping the page's search snippet, if the page or its anchor
    cannot be read, or the preview fails: one result's preview never fails
    the search.
    """
    try:
        html = load_html(path_to_local_path(path, settings.qt_doc_base))
        return fragment_preview(html, fragment, re.findall(r"\w+", query))
    except DocumentationError:
        return None
    except Exception:
        logger.warning(
            "No preview of %s%s", path, fragment, exc_info=True
        )
        return None


def _resolve_scope(scope: str, sections: dict[str, int]) -> str:
    """Validate a scope argument and return its canonical section spelling.

    A trailing slash always names a section, so a top-level folder called
    ``all`` is reachable as ``all/``.  Callers handle scope 'all' themselves.
    """
    # The spelling that names each section as a scope, by folded name.
    spellings = {
        name.casefold(): f"{name}/" if name == "all" else name for name in sections
    }
    folded = scope.removesuffix("/").casefold()
    if folded in spellings:
        return spellings[folded]
    choices = ", ".join(["all", *sorted(spellings.values())])
    if scope in ("api", "guides"):
        raise ToolError(
            f"scope='{scope}' is not implemented yet; only these scopes are "
            f"currently supported: {choices}"
        )
    raise ToolError(f"Invalid scope '{scope}'. Must be one of: {choices}")


@mcp.tool()
async def search_documentation(
    query: str,
    limit: int = 10,
    scope: str = "all",
) -> dict:
    """Search the active local Qt documentation set for relevant pages.

    Plain words, class names and qualified names (e.g. 'QTcpSocket::readyRead',
    'run a script from C++') are matched as terms; punctuation is ignored.
    Pages documenting exactly the named class or topic rank first, then pages
    with all the words, then pages with only some; member lists rank below
    class references.  Optional FTS5 syntax: "quoted phrase",
    AND / OR / NOT, NEAR(a b), prefix*, and column filters title: / headings:.
    Read a result with read_documentation, passing its path.  For a
    'Class::member' or 'Class member' query (also 'QPainter draw text'), the
    page documenting that member
    follows the class page, a base class's page for an inherited member, and
    has a 'fragment': pass it too, with section_only=True, to read just the
    member.  So does the page documenting a global function or macro named
    by a one-word query ('qobject_cast', 'Q_OBJECT').  A class page that
    inherits the member names that page and fragment as 'inherited_from'
    ('qtwidgets/qabstractbutton.md#clicked'), which read_documentation takes
    as its path.

    Args:
        query: Search terms
        limit: Maximum number of results to return (default: 10, max: 50)
        scope: 'all', or a section name (a top-level documentation directory,
            or 'root' for pages at the documentation root) to search only that
            section; a trailing '/' always means a directory ('all/').
            'api' and 'guides' are reserved and not yet supported.

    Returns:
        Dictionary with results array containing title, path, section,
        page_type, score, context snippet and, for a 'Class::member' or
        'Class member' or symbol query, the fragment on the page documenting
        it; such a result's context is the start of that member's section.
        A class page inheriting the member has inherited_from instead
    """
    settings = _get_settings()

    # Validate and clamp limit
    if limit < 1:
        limit = 10
    elif limit > 50:
        limit = 50

    try:
        if not index_is_current(index_db_path(settings)):
            raise SearchUnavailable("Search index is missing or belongs to a different documentation set")

        if scope != "all":
            scope = _resolve_scope(scope, index_sections(index_db_path(settings)))

        results = search(
            db_path=index_db_path(settings),
            query=query,
            limit=limit,
            scope=scope,
        )

        # Each preview reads and parses its page: in worker threads, all at
        # once, so the event loop is never blocked (a failed preview is None).
        previewed = [r for r in results if r.fragment]
        previews = dict(zip(
            (id(r) for r in previewed),
            await asyncio.gather(*(
                asyncio.to_thread(_fragment_preview, settings, r.path, r.fragment, query)
                for r in previewed
            )),
        ))

        items = []
        for r in results:
            item = {
                "title": r.title,
                "path": r.path,
                "section": r.section,
                "page_type": r.page_type,
                "score": r.score,
                "context": r.context,
            }
            if r.fragment:
                item["fragment"] = r.fragment
                preview = previews.get(id(r))
                if preview:
                    item["context"] = preview
            if r.inherited_from:
                item["inherited_from"] = r.inherited_from
            items.append(item)

        return {
            "results": items,
            "query": query,
            "count": len(results),
        }

    except ToolError:
        raise
    except SearchUnavailable as exc:
        raise ToolError(
            f"Search index not available: {exc}. "
            "Run 'qt-doc-build-index' to build the index for the active docset."
        ) from exc
    except SearchIndexError as exc:
        raise ToolError(f"Search error: {exc}") from exc
    except DocumentationError as exc:
        raise ToolError(exc.tool_message()) from exc
    except Exception as exc:  # pragma: no cover - unexpected failure
        raise ToolError(f"Unexpected search error: {exc}") from exc
