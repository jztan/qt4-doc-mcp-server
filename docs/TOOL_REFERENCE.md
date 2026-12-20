# Tool Reference

Complete reference for all MCP tools provided by the Qt Documentation MCP Server. The server serves one active local Qt 4.8, Qt 5, or Qt 6 documentation set at a time.

## Available Tools

The server provides **2 MCP tools**:

1. [`read_documentation`](#read_documentation) - Read and convert Qt documentation pages
2. [`search_documentation`](#search_documentation) - Search across the active documentation set

---

## `read_documentation`

Read and convert specific Qt documentation pages to Markdown format.

### Features

- **Fragment extraction** - Extract specific sections using `#fragment` syntax (`#details`, `#public-functions`, etc.)
- **Pagination** - Control output size with `start_index` and `max_length` parameters
- **Normalized links** - Internal links converted to local Markdown paths; with `include_links`, also listed with root-relative paths
- **GFDL attribution** - The Qt documentation's GFDL 1.3 notice, in `attribution`, not in the Markdown
- **Section-only mode** - Return just the requested fragment without full page context

### Parameters

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `path` | string | Yes | - | Root-relative Markdown path, as returned by `search_documentation` (e.g. `qobject.md` in Qt 4, `qtcore/qobject.md` in Qt 5/6). It may end in `#fragment` when `fragment` is not given |
| `fragment` | string | No | `null` | HTML fragment ID to extract: `#name` for a function or signal (overloads add a number, e.g. `#connect-2`), `#name-prop` for a property, `#details` for the detailed description |
| `section_only` | boolean | No | `false` | If true, return only the fragment section. A member's `#name` also returns its overloads (`#name-1`, `#name-2`, ...) from the same section of the page; a numbered fragment returns just that overload. A fragment that is not on the page is looked up in the search index: a member documented under another anchor (`#geometry` → `#geometry-prop`) is returned from that section; otherwise the call fails with `FragmentNotFound`, naming the page documenting an inherited member when it is known |
| `start_index` | integer | No | `0` | Starting character index for pagination |
| `max_length` | integer | No | `20000` | Maximum characters to return |
| `include_links` | boolean | No | `false` | If true, add `links`: the links in the returned `markdown` with root-relative paths |

### Return Value

| Field | Type | Description |
|-------|------|-------------|
| `title` | string | Page title extracted from HTML |
| `path` | string | Normalized root-relative local document path |
| `markdown` | string | Converted Markdown content |
| `links` | array | Only with `include_links`: links in the returned `markdown`, each listed once. Local links use `text` and `path`; external links use `text` and `url` |
| `attribution` | string | GFDL 1.3 license notice, returned beside the Markdown |
| `fragment` | string | Only when `section_only` read a different fragment from the one given: the anchor of the section returned |
| `content_info` | object | Pagination metadata (only when truncated) |

**`content_info` object** (appears when content is paginated):

| Field | Type | Description |
|-------|------|-------------|
| `total_length` | integer | Total length of full content |
| `returned_length` | integer | Length of content actually returned |
| `start_index` | integer | Starting position in full content |
| `truncated` | boolean | Whether content was truncated |

### Example Request

```json
{
  "method": "tools/call",
  "params": {
    "name": "read_documentation",
    "arguments": {
      "path": "qstring.md",
      "fragment": "#details",
      "section_only": true,
      "max_length": 2000,
      "include_links": true
    }
  }
}
```

### Example Response

```json
{
  "result": {
    "title": "QString Class",
    "path": "qstring.md",
    "markdown": "# QString Class\n\n## Detailed Description\n\nThe QString class provides...",
    "links": [
      {
        "text": "QStringList",
        "path": "qstringlist.md"
      },
      {
        "text": "QByteArray",
        "path": "qbytearray.md"
      }
    ],
    "attribution": "Content © The Qt Company Ltd./Digia — GNU Free Documentation License 1.3",
    "content_info": {
      "total_length": 15234,
      "returned_length": 2000,
      "start_index": 0,
      "truncated": true
    }
  }
}
```

### Usage Notes

**Pagination:**
- Default max length is 20,000 characters to prevent LLM token limit issues
- Use `start_index` to retrieve additional pages
- Check `content_info.truncated` to know if more content is available
- Next page: set `start_index` to `start_index + returned_length` from
  `content_info`

**Fragment Extraction:**
- Fragment IDs correspond to HTML anchor tags (e.g., `#public-functions`)
- Common fragments: `#details`, `#public-functions`, `#public-slots`, `#signals`, `#properties`
- Set `section_only=true` to get just the fragment without page header/footer
- Fragment extraction bypasses cache for fresh content

**Path formats:**
- Qt 4 example: `qstring.md`
- Qt 5/6 Core example: `qtcore/qstring.md`
- Qt 5/6 global page example: `qtdoc/accessible.md`
- A fragment may instead end the path (`qstring.md#details`) when
  `fragment` is not given

---

## `search_documentation`

Full-text search across the active local Qt documentation set using SQLite FTS5.

### Features

- **BM25 ranking** - Title matches weigh more than headings and body text
- **Exact-name boost** - The page documenting exactly the queried class or topic ranks first
- **Page-type demotion** - Member lists, obsolete/Qt 3 member pages, Qt 4's All Functions index and Qt 4 example file listings rank below class references
- **Safe plain queries** - Punctuation such as `C++` or `QTcpSocket::readyRead` never causes syntax errors
- **Sections** - Each result names its top-level documentation directory; `scope` can restrict the search to one
- **Context snippets** - Highlighted excerpts showing match context
- **Multi-field search** - Searches title, headings, and body text
- **Configurable limits** - Control result count (default: 10, max: 50)
- **Fast indexing** - Deterministic index build for reproducible results

### Parameters

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `query` | string | Yes | - | Search terms; optional FTS5 syntax (see below) |
| `limit` | integer | No | `10` | Maximum results to return (1-50) |
| `scope` | string | No | `"all"` | `"all"`, or a section name to search only that section (case-insensitive; a trailing `/` always means a directory, so a folder named `all` is `"all/"`). `"api"` and `"guides"` are reserved and not yet supported |

### Return Value

| Field | Type | Description |
|-------|------|-------------|
| `query` | string | Original query string |
| `count` | integer | Number of results returned |
| `results` | array | List of search results |

**`results` array items:**

| Field | Type | Description |
|-------|------|-------------|
| `title` | string | Page title |
| `path` | string | Root-relative local documentation path |
| `section` | string | Top-level directory of the page (`root` for pages at the documentation root), e.g. `qtcore` or `qtnetwork` |
| `page_type` | string | `page`, `members`, `obsolete`, `compat`, `member-index` (Qt 4's All Functions) or `source` |
| `fragment` | string | Only for a member or symbol query (see **Member Queries** below): the member's anchor on the page documenting it, the class page or, for an inherited member, the base class page (e.g. `#setGeometry`, or `#geometry-prop` for a property access function). Pass it to `read_documentation` with `section_only=true` |
| `inherited_from` | string | Only on a class page for a member query whose member the class inherits (`QPushButton clicked`): the path and fragment of the page documenting it, e.g. `qtwidgets/qabstractbutton.md#clicked`, as its member list links it. Pass it to `read_documentation` as `path` with `section_only=true`; that page is usually the next result, but may be cut by `limit` or `scope` |
| `score` | float | Kind-weighted BM25 relevance score (higher = more relevant) |
| `context` | string | Snippet with `<b>` tags highlighting matches |

### Example Request

```json
{
  "method": "tools/call",
  "params": {
    "name": "search_documentation",
    "arguments": {
      "query": "signals slots",
      "limit": 5
    }
  }
}
```

### Example Response

```json
{
  "result": {
    "query": "signals slots",
    "count": 5,
    "results": [
      {
        "title": "Signals and Slots",
        "path": "signalsandslots.md",
        "section": "root",
        "page_type": "page",
        "score": 12.34,
        "context": "…used for communication between objects. <b>Signals</b> and <b>slots</b> mechanism is a central…"
      },
      {
        "title": "QObject Class Reference",
        "path": "qobject.md",
        "section": "root",
        "page_type": "page",
        "score": 8.76,
        "context": "…The QObject class supports <b>signals</b> and <b>slots</b> for inter-object communication…"
      },
      {
        "title": "Signals & Slots",
        "path": "signalsandslots-syntaxes.md",
        "section": "root",
        "page_type": "page",
        "score": 7.23,
        "context": "…Connecting <b>signals</b> and <b>slots</b> with different syntaxes…"
      }
    ]
  }
}
```

### Usage Notes

**Search Query Syntax:**
- Simple terms: `QString` or `signals slots`. Punctuation is ignored, so
  `QTcpSocket::readyRead` and `run a script from C++` are safe. Pages with all
  terms come first; when there are fewer than `limit`, pages with any term
  fill the rest
- Phrase search: `"signal slot"` (with quotes)
- Boolean operators: `signals AND slots`, `QString OR QByteArray`, `NOT`, `NEAR(a b)`
- Prefix matching: `QStr*` matches QString, QStringList, etc.
- Column filters: `title:QObject`, `headings:readyRead`
- Queries using this syntax run as written; if one does not parse, it is
  retried as plain terms

**Member Queries:**

These queries give the page documenting the member a `fragment`:
- `Class::member` or `Class member`, in either order: `QWidget::setGeometry`,
  `QWidget setGeometry`
- A pasted signature: `void QWidget::resize(int w, int h)`, `QList<T>::append`
- A kind word added: `QObject destroyed signal`, `QAbstractSocket SocketState enum`
- A member spelled as words: `QPainter draw text` (`drawText`)
- An operator or destructor: `QString operator+=`, `QString::operator[]`,
  `QObject::~QObject`, `QObject destructor`
- A Qt enum value, given the enum's anchor: `Qt::AlignLeft` (`#AlignmentFlag-enum`)
- A QML member: `QML ListView currentIndex`; a grouped property,
  `Item anchors.fill`; a signal handler, `MouseArea onClicked`; a property
  change handler, `TextInput onTextChanged`; a dotted name as QML code writes
  it, `Component.onCompleted`, `Layout.fillWidth`; an enum value,
  `Text.WordWrap`, under the property listing it
- A one-word query naming a global function or macro: `qobject_cast`,
  `Q_OBJECT`

A class page that inherits the member gets `inherited_from` instead.

**Result Ordering:**
- Pages whose title names exactly the query (`QObject` → *QObject Class
  Reference*; for `Class::member`, or `Class member` when the class's page or
  member list documents that member, the class) come first, followed for
  such a query by the page documenting the member, which for an inherited
  member is a base class page, added even if it does not match the query.
  A one-word query that is an anchor on at most three pages (a global
  function or macro such as `qobject_cast`) is followed by those pages the
  same way, but goes above a page named after the query only when case is
  ignored (`qDebug` puts the qDebug() function before the QDebug class)
- Then by BM25 score with title > headings > body weighting, multiplied by a
  page-type factor that demotes member lists, obsolete/Qt 3 member pages,
  Qt 4's All Functions index and Qt 4 example file listings
- `score` is that weighted value; exact-name matches have the best other
  result's score added, so `score` never increases down the list

**Context Snippets:**
- Maximum ~10 words around each match
- Multiple matches may appear in single snippet
- `<b>` tags mark highlighted terms (not HTML escaped)
- Use `…` (ellipsis) to indicate truncation

**Index Building:**
- Build index with: `qt-doc-build-index`
- Or set `PREINDEX_DOCS=true` in `.env` for automatic build
- Index typically 20-50MB, contains ~2000-3000 pages
- Rebuild with `--force` flag if docs are updated
- Indexes built with an older index format are reported as outdated and must
  be rebuilt

**Scope Parameter:**
- `"all"` (the default) searches every section
- A section name searches only that top-level directory; the tool
  description names the sections, and an unknown scope fails with an
  error listing them
- `"api"` and `"guides"` are reserved for planned page-category filters

---

## Error Handling

All tools return errors in standard MCP format:

```json
{
  "error": {
    "code": "ErrorCode",
    "message": "Human-readable error message"
  }
}
```

### Common Error Codes

| Code | Cause | Solution |
|------|-------|----------|
| `InvalidPath` | A URL or malformed document path was supplied | Pass a root-relative Markdown path such as `qtcore/qobject.md` |
| `NotAllowed` | Path escapes `QT_DOC_BASE` | Use a root-relative document path without `..` |
| `NotFound` | No page at the path; the message names indexed pages with the same file name (`qwidget.md` → `qtwidgets/qwidget.md`) | Use a path from `search_documentation` results, or one the message names |
| `FragmentNotFound` | A `section_only` read named a fragment that is not on the page, and the search index does not place the member under another anchor | Read the page the message names for an inherited member, search for `Class::member` to get its fragment, or read the page without `section_only` |
| `SearchUnavailable` | Search index not built/current | Run `qt-doc-build-index` or set `PREINDEX_DOCS=true` |
| `ParseError` | HTML parsing failed | Check if HTML file is corrupted |
| `Timeout` | Operation took too long | Retry or contact support |

### Example Error Response

```json
{
  "error": {
    "code": "SearchUnavailable",
    "message": "Search index not found under $QT_DOC_BASE/.index/. Run 'qt-doc-build-index' to build the index."
  }
}
```

---

## Performance Characteristics

### `read_documentation`

- **First request:** 50-200ms (HTML parsing + Markdown conversion)
- **Cached request:** 5-20ms (served from disk or memory cache)
- **Fragment request:** Not cached (always fresh, 50-200ms)
- **Large pages:** May require pagination for pages >20KB Markdown

**Optimization tips:**
- Set `PRECONVERT_MD=true` to warm cache at startup
- Use `fragment` + `section_only` for faster, focused responses
- Increase `MD_CACHE_SIZE` for better hit rate

### `search_documentation`

- **Typical query:** 10-50ms (FTS5 index lookup + BM25 ranking)
- **Complex queries:** 50-200ms (multiple terms, Boolean operators)
- **Index size:** 20-50MB on disk
- **Index build time:** 2-5 minutes (depending on CPU)

**Optimization tips:**
- Keep `limit` reasonable (10-20 results)
- Use specific terms rather than broad queries
- Index is automatically optimized during build

---

## Related Documentation

- [Configuration Guide](CONFIGURATION.md) - Server configuration options
- [Troubleshooting Guide](TROUBLESHOOTING.md) - Common issues and solutions
- [Contributing Guide](CONTRIBUTING.md) - Development and testing
- [README](../README.md) - Quick start and overview
