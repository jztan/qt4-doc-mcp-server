# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]
### Added
- A member query may be a pasted signature with a return type (`void
  QWidget::resize(int w, int h)`) or add a kind word (`QObject destroyed
  signal`, `QWidget windowTitle property`); `QObject constructor` and
  `QObject destructor` name the constructor and destructor
- Destructors are members: `QObject::~QObject` gives `#dtor.QObject`
- A member may be spelled as words after or before its class: `QPainter
  draw text` gives `qpainter.md#drawText` first, and `QWidget set window
  title` the member setWindowTitle, when the index documents that member
  for the class
- A QML member written as QML code writes it is found on its type's page:
  `Component.onCompleted` gives `#completed-signal`, `Layout.fillWidth`
  `#fillWidth-attached-prop`, and an enum value listed in a property's
  description, `Text.WordWrap`, that property (`#wrapMode-prop`)
- C++ operators are members: `QString operator+=` and
  `QString::operator[]` give the operator's `fragment` (`#operator-2b-eq`)
- A title's slash, comma, single colon or lone dash need not be typed for an
  exact match: `model view programming` finds "Model/View Programming"
  first, and `animation basics example` "Animation: Basics Example"
- A search result for a class page that inherits the queried member names
  the page documenting it: `QPushButton clicked` gives `qpushbutton.md` with
  `inherited_from: "qtwidgets/qabstractbutton.md#clicked"`, for Qt and QML
  classes alike, even when `limit` or `scope` leaves that page out
- A QML property change handler names its property: `TextInput
  onTextChanged` gives `#text-prop` (a documented `textChanged` signal is
  still found first)
- A `Class::value` query naming a Qt enum value (`Qt::AlignLeft`,
  `QAbstractSocket::ConnectedState`) gives the page documenting the enum
  with its `fragment` (`#AlignmentFlag-enum`); the values have no anchors of
  their own. Among pages named after the class, the one documenting the
  member comes first: Qt 4's Qt namespace, not its QML Qt element
- A QML signal handler names its signal: `MouseArea onClicked` gives
  `#clicked-signal` in Qt 5/6, which anchor the signal (Qt 4 anchors
  `#onClicked-signal`)
- QML member queries may name the type with a leading "QML" (`QML ListView
  currentIndex`, `QML ListView::currentIndex`) and a grouped property
  (`Item anchors.fill`): the type's page gets the member's `fragment`
  (`#anchors.fill-prop`), or its group's when the page does not link the
  grouped property itself
- Two-word `Class member` queries (`QWidget setGeometry`, `setGeometry
  QWidget`: a capitalized class and a lower-case member) are treated like
  `Class::member` when the index documents that member for the class, as an
  anchor on its page or a link on its member list: the class reference ranks
  first, followed by the page documenting the member with its `fragment`.
  Other queries, such as `event loop` or `Qt event`, rank as plain words
- MCP server instructions that name the documentation set and tell the model
  to check its APIs with `search_documentation` before answering from memory
- For a `Class::member` query, `search_documentation` places the page
  documenting that member right after the class page, with the member's
  `fragment` (`QWidget::setGeometry` gives `#geometry-prop` in Qt 4). For an
  inherited member this is the base class page the class's member list links
  to (`QPushButton::clicked` is documented by QAbstractButton). The member can
  then be read directly with `read_documentation` and `section_only`. Such a
  read of `#name` also returns the member's overloads (`#name-2`, ... in Qt
  4, `#name-1`, ... in Qt 6) from the same section of the page; a numbered
  fragment returns just that overload
- A one-word `search_documentation` query naming a global function or macro
  (`qobject_cast`, `Q_OBJECT`, `QStringLiteral`) places the class or header
  page documenting it first, after any page named after the query in the
  query's own case, with its `fragment` (`qDebug` gives the qDebug() function
  before the QDebug class): such a name is an anchor on at most three pages
- `QT_DOC_NAME` and `QT_DOC_DESCRIPTION` settings name the documentation set
  in the MCP tool descriptions, so several server instances can be told apart
- `section` and `page_type` fields on `search_documentation` results. A
  section is the page's top-level documentation directory (`root` for pages at
  the documentation root), so results from Qt 5/6 trees, which keep each
  module in its own folder such as `qtcore/`, name their module
- `scope` accepts a section name (case-insensitive) to search only that
  section; invalid scopes list the available sections, and the search tool
  description names them (all of them when there are ten or fewer, otherwise
  their count and the largest few). A trailing `/` always names a directory,
  so a folder called `all` is `all/`
- `QT_DOC_SECTIONS` setting: semicolon-separated `section=description`
  entries saying what each section covers, shown after the section's name in
  the search tool description, so a model can tell which section to scope a
  question to (e.g. `qtwidgets=C++ widget classes;qtquickcontrols=QML
  controls` for Qt 6, whose widgets and QML controls cover the same
  ground). Sections the index does not have are ignored with a warning
- `QT_DOC_EXCLUDE` setting: comma-separated root-relative directories that
  the search index build and Markdown warmup skip without walking them (e.g.
  `qtquick3d,qtwebengine` for Qt 6 modules a project does not use), matched
  without regard to case where the docs' file system ignores case.
  The index and the warmup marker record the list, so after a change
  `qt-doc-build-index`, `qt-doc-search` and startup with `PREINDEX_DOCS=true`
  rebuild the index, and warmup runs again

### Changed
- Qt member summaries ("Public Functions", ...), property summaries and the
  "Header: / Inherits:" table read as lists instead of Markdown tables with
  an empty header row. The property summary, a list Qt splits into table
  columns, was flattened into one table cell. Qt 4 signatures lose the
  spaces inside their parentheses (`f(int x)`, not `f ( int x )`), in the
  summaries and the member headings. A Qt 6 QWidget page is about 3,000
  characters shorter
- QML property, signal and method signatures read as one line instead of a
  one-cell Markdown table: `**text** : [string](qml-string.md)
  *(read-only)*`, keeping the type links, with Qt 4's `read-only` and
  `default` and Qt 5/6's `[read-only, since 6.2]` labels after it (Qt 4
  glued `read-only` to the name). A Qt 6 property group gives its heading
  and one line per property
- A search result with a fragment previews that member in `context`: the
  start of its section, as `section_only` reads it, instead of the page's
  best-matching passage, which was often another member. Only the HTML
  around the anchor is parsed, a few milliseconds per result, and the
  previews of a search are made in worker threads
- Qt 4's All Functions index (`functions.html`) ranks below class references,
  as member lists do: it names every class's functions
- The license notice is returned only in `read_documentation`'s
  `attribution` field, no longer also appended to the Markdown, where it
  took tokens on every read and counted toward `total_length`. Cached pages
  stored with it are converted again
- `search_documentation` fills its results with pages that have any of the
  query's words when too few have all of them, after those that do:
  `deprecated QRegExp replacement` found one unrelated page in Qt 6, and now
  also the QRegExp class and the Qt 6 porting guide
- `read_documentation` accepts a path ending in `#fragment`, as links in the
  Markdown are written, instead of rejecting it; an explicit `fragment` wins
- The `read_documentation` description explains that paths come from search
  results (flat in Qt 4, per module in Qt 5/6), how to continue a long page,
  and how to read one class member with a fragment and `section_only`; its
  path example no longer gives a Qt 5/6 path for every docset
- `read_documentation` returns the `links` list only when called with
  `include_links=True`, and then lists only the links in the returned part of
  a page, each once, instead of every link of the page with every part. The
  Markdown keeps its links either way. A part of a large class page (QWidget)
  shrinks from about 129,000 to about 20,000 characters, or about 40,000 with
  links
- `read_documentation` with `section_only` converts only the section to
  Markdown, not the whole page: reading one member of Qt 6's QWidget takes
  about 0.5 s instead of 1 s
- The search index stores each page's section, page type and entity name,
  and its member anchors. **The index format version is now 2**; existing
  indexes are reported as outdated, so rebuild them with `qt-doc-build-index`
- Search ranking weights title matches above headings and body, ranks pages
  whose title names exactly the queried class or topic first (`QML Item`
  matches both the Qt 5/6 `Item QML Type` and the Qt 4 `QML Item Element`),
  and demotes member lists (`-members`), obsolete and Qt 3 support pages,
  and Qt 4 example file listings (`main.cpp Example File`), which
  previously outranked class reference pages. `score` still decreases down
  the results, so sorting by it keeps this order

### Fixed
- `read_documentation` with `section_only` reads a QML property, signal or
  method (`qml-textinput.md#text-prop`) as its own item: QML members have no
  heading, and the read returned the next heading's section instead, or
  nothing (in Qt 4.8, 806 of 837 QML anchors; in Qt 6.10, 3,415 of 7,804)
- A `section_only` read of a heading followed by a block that opens with a
  heading of its level stops there: Qt's `#public-functions` summary ran on
  through the detailed description and every member's documentation
- `read_documentation` with `section_only` no longer returns the whole page
  when the fragment is not on it. A member documented there under another
  anchor is returned from that section (`#geometry` in Qt 6 and
  `#setGeometry` in Qt 4 read `#geometry-prop`), with the anchor in the
  result's `fragment`; otherwise a `FragmentNotFound` error says so and, for
  an inherited member, names the page documenting it
- `read_documentation` of a path with no page names the indexed pages with
  that file name (`qwidget.md` gives `qtwidgets/qwidget.md` in Qt 6) instead
  of the local file it looked for
- `search_documentation` no longer fails with FTS5 syntax errors on ordinary
  queries such as `QTcpSocket::readyRead` or `run a script from C++`: plain
  queries are matched as quoted terms (all terms, then any term), while
  queries using FTS5 syntax still run as written and fall back to plain terms
  if they do not parse
- Rebuilding the search index no longer deletes the current index first: the
  new index is built in a temporary file and swapped in when complete, so
  searches keep working during a rebuild, a failed rebuild keeps the old
  index, and stale WAL files cannot be applied to the new one; a rebuild
  that cannot replace an index another process holds open (Windows) says so
- `read_documentation` with `section_only` returns the shared description of
  Qt 6 members whose overloads are grouped under one heading
  (`div.fngroup`), and the section before such a group no longer runs into it

## [0.7.0] - 2026-07-20
### Added
- Docker support: multi-stage Dockerfile (non-root, healthcheck), docker-compose
  setup with read-only docs mount and persistent state volume, and
  `.env.docker.example`
- Multi-arch (amd64/arm64) container images published to
  `ghcr.io/jztan/qt4-doc-mcp-server` by the release workflow, promoted to
  version tags only after PyPI publish succeeds
- `deploy.sh` convenience script: preflight checks, `.env.docker` bootstrap,
  compose build/start, and health wait
- `HOST_PORT` variable to publish the compose service on a different host port
  when 8000 is taken (container port stays fixed)

### Fixed
- `read_documentation` with `section_only=true` returned empty content for all
  Qt 4 fragments: the docs mark anchors with empty `<a name>` tags (before or
  inside headings) which the slicer returned verbatim instead of resolving to
  the owning heading's section; heading-based slicing also dropped the section
  body by detaching the heading before collecting its siblings
- Section responses now return only the links inside the sliced section
  instead of misclassified full-page links

## [0.6.1] - 2026-07-19
### Fixed
- Added the `mcp-name: io.github.jztan/qt4-doc-mcp-server` marker to the README
  so the MCP Registry can validate PyPI package ownership; the 0.6.0 registry
  publish failed because the marker was missing from the README on PyPI

## [0.6.0] - 2026-07-19
### Added
- Python 3.14 support: trove classifier and CI test matrix entry (full test suite passes on 3.14.2)
- Release automation script (`scripts/release.py`): gitflow release with preflight checks, version bumping, LLM-drafted release notes with approval loop, PyPI/workflow watching, GitHub release creation, and MCP Registry publish
- Dependency audit script (`scripts/audit.sh`) using pip-audit, run in CI and release preflight
- `server.json` manifest for MCP Registry publication
- Tests for release script helpers (version bumping, changelog stamping, notes persistence)
- Qt 5 and Qt 6 documentation support with automatic docset detection, so the
  server now works against any Qt 4/5/6 `doc/html` tree pointed at by
  `QT_DOC_BASE` ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))
- Stdio transport for MCP clients that spawn the server as a subprocess, and an
  agent-friendly `qt-doc-cli` full-text search command that works without
  installing an MCP client ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))
- `QT_DOC_STATE_DIR` override for storing all derived state (search index and
  Markdown cache) outside read-only documentation roots ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))

### Changed
- Dependency audit (`scripts/audit.sh`) now audits the exported `uv.lock` for a
  deterministic gate, and the release script regenerates and stages `uv.lock`
  during the version bump
- `server.json` and `docs/MCP_RESPONSE_EXAMPLES.md` updated for Qt 4/5/6
  support and the path-based tool API
- Updated `mcp[cli]` dependency: 1.19.0 → 1.28.1 (capped below 2.0 pre-releases)
- Updated `uvicorn` dependency: 0.38.0 → 0.51.0
- Updated `python-dotenv` dependency: 1.1.1 → 1.2.2
- Updated `beautifulsoup4` dependency: 4.14.0 → 4.15.0
- Updated `markdownify` dependency: 1.2.0 → 1.2.3
- Updated `lxml` dependency: 6.0.0 → 6.1.1
- Updated dev dependencies: pytest 9.x, pytest-asyncio 1.4, ruff 0.15
- New CLI commands use the `qt-doc-*` prefix; `qt4-doc-mcp-server` remains as a
  compatibility alias ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))

### Breaking
- Document identifiers and MCP tool parameters now use root-relative Markdown
  `path` values instead of online `url` values. Update MCP callers to pass and
  consume `path` values, and the generated Markdown store is now browsable
  directly on disk ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))
- Search indexes and Markdown caches now default to `$QT_DOC_BASE/.index`. Old
  working-directory `.index` and `.cache` directories are not migrated and can
  be removed after rebuilding derived state in the new location (or in
  `QT_DOC_STATE_DIR`) ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))
- `INDEX_DB_PATH` and `MD_CACHE_DIR` in existing `.env` files are now ignored
  with a startup warning; replace both with `QT_DOC_STATE_DIR` when a writable
  override is needed ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))
- `PRECONVERT_MD` now defaults to `false`; set `PRECONVERT_MD=true` explicitly
  to retain the previous eager Markdown warmup behavior ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))

### Fixed
- Removed unused imports and a membership-test style issue flagged by ruff 0.15
- Search and index-format SQLite connections are now opened read-only, allowing
  concurrent server instances without write access to the index
  ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))
- SQLite connections are closed after index-format checks
  ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))
- The Markdown cache completion marker is cleared before a forced, limited
  warmup, so a later full warmup is not skipped
  ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))
- `qt-doc-cli` now distinguishes an outdated search index from a missing one in
  its error output ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))

### Contributors
- @mrexodia, added Qt 5 and Qt 6 documentation support, stdio transport and the
  `qt-doc-cli` command, moved derived state under `$QT_DOC_BASE/.index` with a
  `QT_DOC_STATE_DIR` override, switched document identifiers to root-relative
  `path` values, and hardened concurrent index access
  ([#5](https://github.com/jztan/qt4-doc-mcp-server/pull/5))

## [0.5.0] - 2025-10-26
### Added
- SQLite FTS5 full-text search functionality with BM25 ranking and context snippets
- `search_documentation` MCP tool for searching across all Qt 4.8.4 documentation
- `qt4-doc-build-index` CLI command for building the search index
- `PREINDEX_DOCS` configuration option to automatically build search index at startup
- Comprehensive MCP client configuration guide in README (VS Code, Claude Code, Codex CLI, Kiro)
- Search index metadata persistence and deterministic build process
- Progress tracking with ETA for index building
- 14 new test cases for search functionality (total: 22 tests)

### Changed
- Updated `mcp[cli]` dependency: 1.14.1 → 1.19.0
- Updated `uvicorn` dependency: 0.30 → 0.38.0
- Updated `python-dotenv` dependency: 1.0 → 1.1.1
- Updated `beautifulsoup4` dependency: 4.12.0 → 4.14.0
- Updated `markdownify` dependency: 0.11.0 → 1.2.0 (major version)
- Updated `lxml` dependency: 4.9.0 → 6.0.0 (major version)
- Added `pytest-asyncio` to dev dependencies

### Fixed
- (none)

## [0.4.0] - 2025-10-08
### Added
- `DEFAULT_MAX_MARKDOWN_LENGTH` configuration setting (default: 20000 characters) to prevent response token limit issues
- `content_info` field in `read_documentation` responses showing pagination metadata when content is truncated
- Automatic application of default max length when `max_length` parameter is not explicitly provided

### Changed
- `read_documentation` now defaults to returning max 20,000 characters to avoid exceeding LLM token limits (e.g., Claude's 25,000 token limit)
- Enhanced docstring for `read_documentation` tool with detailed parameter and return value documentation

## [0.3.0] - 2025-10-06
### Fixed
- Windows compatibility: Use `posixpath.normpath()` for URL path normalization instead of `os.path.normpath()`
- Windows compatibility: Use `PurePosixPath` for platform-independent path handling in `url_to_path()`
- Explicit string conversion when passing `PurePosixPath` to `Path()` constructor for cross-platform compatibility

### Changed
- Moved `beautifulsoup4`, `markdownify`, and `lxml` from optional `[convert]` extras to required dependencies
- Simplified installation: `pip install qt4-doc-mcp-server` now includes all necessary dependencies
- Updated GitHub CI workflows to remove `[convert]` extras references
- Updated README.md to reflect simplified installation

### Added
- `.pytest_cache/` to `.gitignore`

## [0.2.1] - 2025-09-29
### Changed
- README synced with current structure and helpers

## [0.2.0] - 2025-09-29
### Added
- Structured `DocumentationError` taxonomy and pytest coverage for the read tool.

### Changed
- Shared FastMCP bootstrap that registers tools across every entry point.
- Markdown cache now stores titles and normalized link metadata for warm reads.
- `read_documentation` section-only responses preserve outbound links and chunking behaviour.
- README documents the local test workflow (`uv run python -m pytest -q`).

### Fixed
- MCP clients can reliably discover the `read_documentation` tool after server startup.

## [0.1.0] - 2025-09-28
### Added
- LICENSE (MIT) and THIRD_PARTY_NOTICES.md
- Python helper: `scripts/prepare_qt48_docs.py` (progress bars, ETA, segmented download)
- FastMCP server skeleton with `/health` and .env startup checks
- Converter pipeline (BeautifulSoup/markdownify fallback), Markdown store + LRU
- Warm‑MD CLI: `qt4-doc-warm-md` to preconvert all HTML→Markdown

### Changed
- Project/CLI/module names standardized to `qt4-doc-mcp-server` / `qt4_doc_mcp_server`
- README synced with current structure and helpers

### Removed
- (none)
