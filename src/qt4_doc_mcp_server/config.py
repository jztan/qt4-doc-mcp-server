"""Configuration loader with dotenv support (to be implemented).

Precedence: defaults -> .env (if present) -> environment variables.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
import logging
import os
import posixpath
import shutil
import sqlite3
from typing import Tuple

from dotenv import load_dotenv

from .docsets import DocSet, detect_docset

# A named logger, not the root's: a warning while settings load must not
# configure logging before main sets MCP_LOG_LEVEL.
logger = logging.getLogger(__name__)


@dataclass
class Settings:
    server_host: str = "127.0.0.1"
    server_port: int = 8000
    qt_doc_base: Path | None = None
    qt_doc_state_dir: Path | None = None
    preindex_docs: bool = True
    preconvert_md: bool = False
    md_cache_size: int = 512
    mcp_log_level: str = "WARNING"
    default_max_markdown_length: int = 20000
    docset: DocSet | None = None
    # Optional labels that let several server instances be told apart in
    # the MCP tool descriptions (QT_DOC_NAME / QT_DOC_DESCRIPTION).
    docset_name: str | None = None
    docset_description: str | None = None
    # Root-relative directories left out of the search index and Markdown
    # warmup (QT_DOC_EXCLUDE, comma-separated).
    exclude_dirs: tuple[str, ...] = ()
    # What each section covers, as (section, description) pairs, shown beside
    # the section names in the search tool description (QT_DOC_SECTIONS).
    section_descriptions: tuple[tuple[str, str], ...] = ()

    @property
    def index_db_path(self) -> Path:
        """Return the FTS path within the shared derived-state directory."""
        return index_db_path(self)


def load_settings() -> Settings:
    """Load settings with precedence: defaults -> .env -> environment."""
    # Attempt to load .env from repository root
    try:
        here = Path(__file__).resolve()
        # Look up to four levels for a .env
        for parent in [here.parent, *here.parents]:
            candidate = parent / ".env"
            if candidate.exists():
                load_dotenv(candidate)
                break
    except Exception:
        # Non-fatal
        pass

    s = Settings()
    s.server_host = os.getenv("SERVER_HOST", s.server_host)
    s.server_port = int(os.getenv("SERVER_PORT", s.server_port))
    qdb = os.getenv("QT_DOC_BASE")
    s.qt_doc_base = Path(qdb) if qdb else None
    state_dir = os.getenv("QT_DOC_STATE_DIR")
    s.qt_doc_state_dir = Path(state_dir) if state_dir else None
    s.docset = detect_docset(s.qt_doc_base)
    s.preindex_docs = os.getenv("PREINDEX_DOCS", str(s.preindex_docs)).lower() == "true"
    s.preconvert_md = os.getenv("PRECONVERT_MD", str(s.preconvert_md)).lower() == "true"
    s.md_cache_size = int(os.getenv("MD_CACHE_SIZE", str(s.md_cache_size)))
    s.mcp_log_level = os.getenv("MCP_LOG_LEVEL", s.mcp_log_level)
    s.default_max_markdown_length = int(os.getenv("DEFAULT_MAX_MARKDOWN_LENGTH", str(s.default_max_markdown_length)))
    s.docset_name = (os.getenv("QT_DOC_NAME") or "").strip() or None
    s.docset_description = (os.getenv("QT_DOC_DESCRIPTION") or "").strip() or None
    s.exclude_dirs = parse_exclude_dirs(os.getenv("QT_DOC_EXCLUDE", ""))
    s.section_descriptions = parse_section_descriptions(os.getenv("QT_DOC_SECTIONS", ""))
    return s


def parse_section_descriptions(value: str) -> tuple[tuple[str, str], ...]:
    """Parse 'section=description' entries separated by semicolons.

    A section is a top-level folder of the documentation or 'root' for pages
    at its root, as search results name it: 'qtwidgets=C++ widget
    classes;qtquickcontrols=QML controls'.  Names are trimmed, without
    surrounding slashes; entries without a name or description are dropped
    with a warning, and a section described again keeps its last description.
    """
    entries: dict[str, str] = {}
    for part in value.split(";"):
        if not part.strip():
            continue
        name, sep, description = part.partition("=")
        name = name.strip().replace("\\", "/").strip("/")
        description = description.strip()
        if not sep or not name or not description:
            logger.warning(
                "QT_DOC_SECTIONS entry %r is not 'section=description'; ignoring it",
                part.strip(),
            )
            continue
        entries[name] = description
    return tuple(entries.items())


def parse_exclude_dirs(value: str) -> tuple[str, ...]:
    """Parse a comma-separated list of root-relative directories.

    Entries are normalized to forward slashes without '.' or '..' segments
    or leading and trailing slashes ('./qt/' is 'qt'), de-duplicated and
    sorted so the result is stable.  Entries naming the root itself are
    dropped, and so, with a warning, are entries outside it.  Case is kept;
    whether it matters depends on the file system (see is_excluded).
    """
    dirs = set()
    for part in value.split(","):
        part = part.strip().replace("\\", "/")
        if not part:
            continue
        entry = posixpath.normpath(part).strip("/")
        if entry == ".." or entry.startswith("../"):
            logger.warning("QT_DOC_EXCLUDE entry %r is outside QT_DOC_BASE; ignoring it", part)
        elif entry and entry != ".":
            dirs.add(entry)
    return tuple(sorted(dirs))


def is_excluded(
    rel_path: str, exclude_dirs: tuple[str, ...], ignore_case: bool = False
) -> bool:
    """Return whether a root-relative POSIX path lies in an excluded directory.

    With ignore_case (see names_ignore_case), QT_DOC_EXCLUDE=QtQuick3D
    excludes a folder named qtquick3d/, as the file system would open it
    under either name.
    """
    if ignore_case:
        rel_path = rel_path.casefold()
        exclude_dirs = tuple(d.casefold() for d in exclude_dirs)
    return any(rel_path == d or rel_path.startswith(d + "/") for d in exclude_dirs)


def names_ignore_case(root: Path) -> bool:
    """Return whether the file system holding root matches names regardless of case.

    Looks up an entry of root with its name's case swapped, so the answer
    follows the actual volume (a case-sensitive macOS volume or Windows
    folder, a case-insensitive share on Linux).  Without an entry whose name
    has letters, falls back to the platform convention.
    """
    try:
        for entry in root.iterdir():
            swapped = root / entry.name.swapcase()
            if swapped.name != entry.name:
                return swapped.exists() and swapped.samefile(entry)
    except OSError:
        pass
    return os.path.normcase("A") == "a"


def iter_html_files(root: Path, exclude_dirs: tuple[str, ...] = ()) -> Iterator[Path]:
    """Yield HTML files under root, skipping excluded root-relative directories.

    Excluded directories are not entered, so leaving out a large module costs
    nothing.  File names match '*.html' as the platform compares names (case
    ignored on Windows), as Path.rglob does.
    """
    ignore_case = names_ignore_case(root)
    for dirpath, dirnames, filenames in os.walk(root):
        directory = Path(dirpath)
        rel_dir = directory.relative_to(root).as_posix()
        prefix = "" if rel_dir == "." else f"{rel_dir}/"
        dirnames[:] = [
            d for d in dirnames if not is_excluded(prefix + d, exclude_dirs, ignore_case)
        ]
        for name in filenames:
            if fnmatch(name, "*.html") and not is_excluded(
                prefix + name, exclude_dirs, ignore_case
            ):
                yield directory / name


def docset_label(settings: Settings) -> str:
    """Return the human-readable name of the active documentation set."""
    return settings.docset_name or active_docset(settings).display_name


def active_docset(settings: Settings) -> DocSet:
    """Return the selected docset, detecting it lazily for programmatic users."""
    if settings.docset is None:
        settings.docset = detect_docset(settings.qt_doc_base)
    return settings.docset


def mcp_state_dir(settings: Settings) -> Path:
    """Return the configured or co-located derived-state directory."""
    if settings.qt_doc_state_dir is not None:
        return settings.qt_doc_state_dir
    if settings.qt_doc_base is None:
        raise ValueError("QT_DOC_BASE must be configured before using derived state")
    return settings.qt_doc_base / ".index"


def index_db_path(settings: Settings) -> Path:
    """Return the FTS database path for the active local documentation set."""
    return mcp_state_dir(settings) / "fts.sqlite"


def markdown_cache_dir(settings: Settings) -> Path:
    """Return the Markdown cache directory for the active local documentation set."""
    return mcp_state_dir(settings) / "md"


def markdown_cache_complete_path(settings: Settings) -> Path:
    """Return the marker written after a complete Markdown-cache warmup."""
    return markdown_cache_dir(settings) / ".complete"


def markdown_cache_is_complete(settings: Settings) -> bool:
    """Return whether a complete warmup ran with the current excluded directories.

    The marker lists QT_DOC_EXCLUDE one directory per line (empty when nothing
    is excluded, as earlier versions wrote it), so changing the setting makes
    the next warmup run again.
    """
    try:
        text = markdown_cache_complete_path(settings).read_text(encoding="utf-8")
    except OSError:
        return False
    return tuple(line for line in text.splitlines() if line) == settings.exclude_dirs


def mark_markdown_cache_complete(settings: Settings) -> None:
    """Write the complete-warmup marker for the current excluded directories."""
    markdown_cache_complete_path(settings).write_text(
        "".join(f"{d}\n" for d in settings.exclude_dirs), encoding="utf-8"
    )


def clear_markdown_cache(settings: Settings) -> None:
    """Remove cached Markdown after rebuilding the co-located FTS index."""
    cache_dir = markdown_cache_dir(settings)
    try:
        shutil.rmtree(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
    except FileNotFoundError:
        cache_dir.mkdir(parents=True, exist_ok=True)


def ensure_dirs(settings: Settings) -> None:
    """Ensure the configured derived-state directories exist."""
    active_docset(settings)
    try:
        mcp_state_dir(settings).mkdir(parents=True, exist_ok=True)
        markdown_cache_dir(settings).mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError):
        # Derived state is optional until an index or cache entry is written.
        pass


def validate_settings(settings: Settings) -> Tuple[bool, list]:
    """Validate critical settings. Returns (ok, warnings)."""
    warnings: list = []
    ok = True
    for legacy_name in ("INDEX_DB_PATH", "MD_CACHE_DIR"):
        if os.getenv(legacy_name) is not None:
            warnings.append(
                f"{legacy_name} is no longer supported and is ignored; "
                "use QT_DOC_STATE_DIR to relocate all derived state"
            )
    if settings.qt_doc_base is None:
        logger.error("QT_DOC_BASE is not set. Please configure it in .env or env vars.")
        return False, warnings
    if not settings.qt_doc_base.exists() or not settings.qt_doc_base.is_dir():
        logger.error("QT_DOC_BASE does not exist or is not a directory: %s", settings.qt_doc_base)
        ok = False
    else:
        docset = active_docset(settings)
        index_html = settings.qt_doc_base / "index.html"
        qtdoc_index = settings.qt_doc_base / "qtdoc" / "index.html"
        if not index_html.exists() and not qtdoc_index.exists():
            warnings.append("No index.html or qtdoc/index.html found under QT_DOC_BASE; docs path may be incorrect")
        license_fdl = settings.qt_doc_base / "LICENSE.FDL"
        if docset.key == "qt4.8" and not license_fdl.exists():
            warnings.append("LICENSE.FDL not found under QT_DOC_BASE; ensure license is available alongside docs")
    return ok, warnings


def probe_fts5() -> bool:
    """Return True if SQLite FTS5 is available."""
    try:
        con = sqlite3.connect(":memory:")
        try:
            con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
            return True
        finally:
            con.close()
    except Exception:
        return False
