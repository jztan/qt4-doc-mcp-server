import asyncio
from pathlib import Path

import pytest

from mcp.server.fastmcp.exceptions import ToolError

from qt4_doc_mcp_server.cache import LRUCache, md_store_meta_path, md_store_path, md_store_read
from qt4_doc_mcp_server.config import Settings, ensure_dirs, markdown_cache_dir
from qt4_doc_mcp_server import doc_service
from qt4_doc_mcp_server.doc_service import get_markdown_for_path
from qt4_doc_mcp_server.errors import FragmentNotFoundError
from qt4_doc_mcp_server.cli import warm_md_main
from qt4_doc_mcp_server.config import markdown_cache_complete_path
from qt4_doc_mcp_server.tools import configure_from_settings, read_documentation


@pytest.fixture()
def sample_settings(tmp_path: Path) -> Settings:
    html = """
    <html>
      <head><title>Sample Title</title></head>
      <body>
        <div class="mainContent">
          <h1>Sample Title</h1>
          <p>Intro paragraph.</p>
          <h2 id="section">Section Heading</h2>
          <p>Section content with a <a href="qtother.html#anchor">link</a>.</p>
        </div>
      </body>
    </html>
    """
    (tmp_path / "qsample.html").write_text(html, encoding="utf-8")
    settings = Settings(
        qt_doc_base=tmp_path,
        preindex_docs=False,
        preconvert_md=False,
        md_cache_size=4,
    )
    ensure_dirs(settings)
    return settings


def _document_path() -> str:
    return "qsample.md"


def test_metadata_persists_through_cache(sample_settings: Settings) -> None:
    lru = LRUCache(4)
    path = _document_path()

    doc = get_markdown_for_path(path, sample_settings, lru)
    assert doc.title == "Sample Title"
    assert doc.links
    assert doc.links[0]["path"] == "qtother.md#anchor"

    meta_path = md_store_meta_path(markdown_cache_dir(sample_settings), path)
    md_path = md_store_path(markdown_cache_dir(sample_settings), path)
    assert meta_path == markdown_cache_dir(sample_settings) / "qsample.meta.json"
    assert md_path == markdown_cache_dir(sample_settings) / "qsample.md"
    assert meta_path.exists()
    assert md_path.exists()

    cached = get_markdown_for_path(path, sample_settings, lru)
    assert cached.title == doc.title
    assert cached.links == doc.links


def test_section_only_not_cached(sample_settings: Settings) -> None:
    path = _document_path()
    meta_path = md_store_meta_path(markdown_cache_dir(sample_settings), path)

    section_doc = get_markdown_for_path(
        path,
        sample_settings,
        None,
        fragment="#section",
        section_only=True,
    )
    assert "Section Heading" in section_doc.markdown
    assert "Intro paragraph" not in section_doc.markdown
    assert not meta_path.exists()

    full_doc = get_markdown_for_path(path, sample_settings, None)
    assert "Intro paragraph" in full_doc.markdown
    assert meta_path.exists()


@pytest.fixture()
def qt4_anchor_settings(tmp_path: Path) -> Settings:
    """Fixture mimicking real Qt 4 HTML, which marks anchors with empty
    <a name> tags before or inside headings instead of id attributes."""
    html = """
    <html>
      <head><title>Anchor Title</title></head>
      <body>
        <div class="mainContent">
          <h1>Anchor Title</h1>
          <p>Intro paragraph.</p>
          <a name="plain-section"></a>
          <h2>Plain Section</h2>
          <p>Plain section body text.</p>
          <a name="other-section"></a>
          <h2>Other Section</h2>
          <p>Other section body.</p>
          <h3 class="fn"><a name="connect"></a>connect()</h3>
          <p>Connect function description.</p>
          <h3 class="fn"><a name="disconnect"></a>disconnect()</h3>
          <p>Disconnect function description.</p>
        </div>
      </body>
    </html>
    """
    (tmp_path / "qanchor.html").write_text(html, encoding="utf-8")
    settings = Settings(
        qt_doc_base=tmp_path,
        preindex_docs=False,
        preconvert_md=False,
        md_cache_size=4,
    )
    ensure_dirs(settings)
    return settings


def test_section_only_includes_section_body(sample_settings: Settings) -> None:
    doc = get_markdown_for_path(
        _document_path(),
        sample_settings,
        None,
        fragment="#section",
        section_only=True,
    )
    assert "Section Heading" in doc.markdown
    assert "Section content" in doc.markdown


def test_section_only_converts_only_the_section(
    sample_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A section read does not convert the whole page to Markdown."""
    from bs4 import Tag

    converted: list[str] = []
    convert = doc_service.to_markdown

    def recording(root: Tag) -> str:
        converted.append(convert(root))
        return converted[-1]

    monkeypatch.setattr(doc_service, "to_markdown", recording)
    get_markdown_for_path(
        _document_path(), sample_settings, None, fragment="#section", section_only=True
    )
    assert len(converted) == 1 and "Section content" in converted[0]


def test_section_only_resolves_name_anchor_before_heading(
    qt4_anchor_settings: Settings,
) -> None:
    doc = get_markdown_for_path(
        "qanchor.md",
        qt4_anchor_settings,
        None,
        fragment="#plain-section",
        section_only=True,
    )
    assert "Plain Section" in doc.markdown
    assert "Plain section body text" in doc.markdown
    assert "Intro paragraph" not in doc.markdown
    assert "Other section body" not in doc.markdown


def test_section_only_resolves_name_anchor_inside_heading(
    qt4_anchor_settings: Settings,
) -> None:
    doc = get_markdown_for_path(
        "qanchor.md",
        qt4_anchor_settings,
        None,
        fragment="#connect",
        section_only=True,
    )
    assert "Connect function description" in doc.markdown
    assert "Disconnect function description" not in doc.markdown


def test_read_documentation_invalid_path_raises(sample_settings: Settings) -> None:
    configure_from_settings(sample_settings)
    with pytest.raises(ToolError) as exc_info:
        asyncio.run(read_documentation("../other.md"))
    assert str(exc_info.value).startswith("NotAllowed")

    with pytest.raises(ToolError) as exc_info:
        asyncio.run(read_documentation("https://doc.qt.io/qt-6/qobject.md"))
    assert str(exc_info.value).startswith("InvalidPath")


def test_read_documentation_missing_file(sample_settings: Settings) -> None:
    configure_from_settings(sample_settings)
    with pytest.raises(ToolError) as exc_info:
        asyncio.run(
            read_documentation("missing.md")
        )
    assert str(exc_info.value).startswith("NotFound")


def test_read_documentation_returns_section_only(sample_settings: Settings) -> None:
    configure_from_settings(sample_settings)
    result_full = asyncio.run(read_documentation(_document_path()))
    result_section = asyncio.run(
        read_documentation(
            _document_path(), fragment="#section", section_only=True, include_links=True
        )
    )

    assert len(result_section["markdown"]) < len(result_full["markdown"])  # smaller slice
    assert result_section["links"]
    assert any("#anchor" in link["path"] for link in result_section["links"])


def test_read_documentation_lists_links_of_the_returned_part(tmp_path: Path) -> None:
    """A paged read lists only the links in the returned part, each once."""
    first = "".join('<p>See <a href="qfirst.html">QFirst</a>.</p>' for _ in range(30))
    second = "".join('<p>See <a href="sub/qsecond.html#x">QSecond</a>.</p>' for _ in range(30))
    (tmp_path / "qpaged.html").write_text(
        f'<html><body><div class="mainContent"><h1>Paged</h1>{first}{second}</div></body></html>',
        encoding="utf-8",
    )
    settings = Settings(qt_doc_base=tmp_path, preindex_docs=False, md_cache_size=4)
    ensure_dirs(settings)
    configure_from_settings(settings)

    head = asyncio.run(read_documentation("qpaged.md", max_length=200, include_links=True))
    assert head["links"] == [{"text": "QFirst", "path": "qfirst.md"}]
    total = head["content_info"]["total_length"]
    tail = asyncio.run(read_documentation("qpaged.md", start_index=total - 200, include_links=True))
    assert tail["links"] == [{"text": "QSecond", "path": "sub/qsecond.md#x"}]
    whole = asyncio.run(read_documentation("qpaged.md", max_length=total, include_links=True))
    assert [link["text"] for link in whole["links"]] == ["QFirst", "QSecond"]


def test_read_documentation_omits_links_by_default(sample_settings: Settings) -> None:
    """Without include_links the result has no links list; the Markdown keeps its links."""
    configure_from_settings(sample_settings)
    result = asyncio.run(read_documentation(_document_path()))

    assert "links" not in result
    assert "](" in result["markdown"]  # the Markdown keeps its own links


def test_read_documentation_applies_default_max_length(tmp_path: Path) -> None:
    """Test that default_max_markdown_length is applied when max_length is not provided."""
    # Create a longer HTML document
    long_content = "\n".join([f"<p>Paragraph {i} with some content.</p>" for i in range(100)])
    html = f"""
    <html>
      <head><title>Long Document</title></head>
      <body>
        <div class="mainContent">
          <h1>Long Document</h1>
          {long_content}
        </div>
      </body>
    </html>
    """
    (tmp_path / "qlong.html").write_text(html, encoding="utf-8")
    
    settings = Settings(
        qt_doc_base=tmp_path,
        preindex_docs=False,
        preconvert_md=False,
        md_cache_size=4,
        default_max_markdown_length=500,  # Short limit for testing
    )
    ensure_dirs(settings)
    configure_from_settings(settings)
    
    result = asyncio.run(read_documentation("qlong.md"))
    
    # Should be truncated to 500 characters
    assert len(result["markdown"]) == 500
    assert "content_info" in result
    assert result["content_info"]["truncated"] is True
    assert result["content_info"]["returned_length"] == 500
    assert result["content_info"]["total_length"] > 500


def test_read_documentation_explicit_max_length_overrides_default(tmp_path: Path) -> None:
    """Test that explicit max_length parameter overrides default setting."""
    long_content = "\n".join([f"<p>Paragraph {i}.</p>" for i in range(100)])
    html = f"""
    <html>
      <head><title>Long Document</title></head>
      <body>
        <div class="mainContent">
          <h1>Long Document</h1>
          {long_content}
        </div>
      </body>
    </html>
    """
    (tmp_path / "qlong2.html").write_text(html, encoding="utf-8")
    
    settings = Settings(
        qt_doc_base=tmp_path,
        preindex_docs=False,
        preconvert_md=False,
        md_cache_size=4,
        default_max_markdown_length=500,
    )
    ensure_dirs(settings)
    configure_from_settings(settings)
    
    # Explicitly request 300 characters
    result = asyncio.run(read_documentation("qlong2.md", max_length=300))
    
    # Should use explicit value, not default
    assert len(result["markdown"]) == 300
    assert "content_info" in result
    assert result["content_info"]["returned_length"] == 300


def test_read_documentation_pagination_with_start_index(tmp_path: Path) -> None:
    """Test pagination using start_index and max_length."""
    html = """
    <html>
      <head><title>Paginated Doc</title></head>
      <body>
        <div class="mainContent">
          <h1>Paginated Doc</h1>
          <p>First paragraph.</p>
          <p>Second paragraph.</p>
          <p>Third paragraph.</p>
          <p>Fourth paragraph, long enough for two full pages of fifty characters.</p>
        </div>
      </body>
    </html>
    """
    (tmp_path / "qpage.html").write_text(html, encoding="utf-8")
    
    settings = Settings(
        qt_doc_base=tmp_path,
        preindex_docs=False,
        preconvert_md=False,
        md_cache_size=4,
        default_max_markdown_length=20000,
    )
    ensure_dirs(settings)
    configure_from_settings(settings)
    
    # Get first page
    page1 = asyncio.run(read_documentation("qpage.md", start_index=0, max_length=50))
    assert len(page1["markdown"]) == 50
    assert page1["content_info"]["start_index"] == 0
    
    # Get second page
    page2 = asyncio.run(read_documentation("qpage.md", start_index=50, max_length=50))
    assert len(page2["markdown"]) == 50
    assert page2["content_info"]["start_index"] == 50
    
    # Pages should have different content
    assert page1["markdown"] != page2["markdown"]


def test_warm_md_skips_a_completed_cache(tmp_path: Path, monkeypatch, capsys) -> None:
    (tmp_path / "qsample.html").write_text(
        "<html><body><div class='mainContent'><h1>Sample</h1></div></body></html>",
        encoding="utf-8",
    )
    monkeypatch.setenv("QT_DOC_BASE", str(tmp_path))
    monkeypatch.setenv("PREINDEX_DOCS", "false")
    monkeypatch.setenv("PRECONVERT_MD", "false")

    assert warm_md_main([]) == 0
    settings = Settings(qt_doc_base=tmp_path)
    assert markdown_cache_complete_path(settings).exists()

    assert warm_md_main([]) == 0
    assert "already complete" in capsys.readouterr().err


def test_forced_limited_warmup_clears_complete_marker(
    tmp_path: Path, monkeypatch
) -> None:
    for name in ("qfirst.html", "qsecond.html"):
        (tmp_path / name).write_text(
            f"<html><body><div class='mainContent'><h1>{name}</h1></div></body></html>",
            encoding="utf-8",
        )
    monkeypatch.setenv("QT_DOC_BASE", str(tmp_path))
    monkeypatch.setenv("PREINDEX_DOCS", "false")
    monkeypatch.setenv("PRECONVERT_MD", "false")

    settings = Settings(qt_doc_base=tmp_path)
    ensure_dirs(settings)
    markdown_cache_complete_path(settings).touch()

    assert warm_md_main(["--force", "--limit", "1"]) == 0
    assert not markdown_cache_complete_path(settings).exists()



@pytest.fixture()
def overload_settings(tmp_path: Path) -> Settings:
    """Qt 4 style (name anchors, from -2) and Qt 6 style (ids, from -1) overloads."""
    html = """
    <html><head><title>Overloads</title></head><body><div class="mainContent">
      <h1>Overloads</h1>
      <h2>Member Function Documentation</h2>
      <h3 class="fn"><a name="connect"></a>connect(sender, signal)</h3>
      <p>Qt 4 first connect.</p>
      <h3 class="fn"><a name="connect-2"></a>connect(signal, method)</h3>
      <p>Qt 4 second connect.</p>
      <h3 class="fn"><a name="connectNotify"></a>connectNotify()</h3>
      <p>Notify body.</p>
      <h3 class="fn" id="disconnect">disconnect(sender)</h3>
      <p>Qt 6 first disconnect.</p>
      <!-- an HTML comment between sections -->
      <div class="fngroup">
        <h3 class="fn fngroupitem" id="tokenize">tokenize(text)</h3>
        <h3 class="fn fngroupitem" id="tokenize-1">tokenize(view)</h3>
      </div>
      <p>Shared tokenize description.</p>
      <h3 class="fn" id="disconnect-1">disconnect(connection)</h3>
      <p>Qt 6 second disconnect.</p>
      <h3 class="fn" id="disconnect-2">disconnect(receiver)</h3>
      <p>Qt 6 third disconnect.</p>
      <h2>Related Non-Members</h2>
      <h3 class="fn" id="disconnect-3">unrelated()</h3>
      <p>Not an overload section.</p>
    </div></body></html>
    """
    (tmp_path / "qoverloads.html").write_text(html, encoding="utf-8")
    settings = Settings(qt_doc_base=tmp_path, preindex_docs=False, md_cache_size=4)
    ensure_dirs(settings)
    return settings


def _section(settings: Settings, fragment: str) -> str:
    """Return the Markdown of one section_only read of qoverloads.md."""
    return get_markdown_for_path(
        "qoverloads.md", settings, None, fragment=fragment, section_only=True
    ).markdown


def test_section_only_includes_following_overloads(overload_settings: Settings) -> None:
    """'#name' returns the member's overload sections that follow it."""
    qt4 = _section(overload_settings, "#connect")
    assert "Qt 4 first connect" in qt4 and "Qt 4 second connect" in qt4
    assert "Notify body" not in qt4
    # Qt 6 does not always keep overloads together.
    qt6 = _section(overload_settings, "#disconnect")
    assert "Qt 6 first disconnect" in qt6 and "Qt 6 third disconnect" in qt6
    assert "Shared tokenize description" not in qt6
    # Overloads end with the enclosing section.
    assert "Not an overload section" not in qt6


def test_section_only_reads_a_heading_group(overload_settings: Settings) -> None:
    """Qt 6 overloads grouped under one description are returned with it."""
    group = _section(overload_settings, "#tokenize-1")
    assert "tokenize(text)" in group and "tokenize(view)" in group
    assert "Shared tokenize description" in group
    assert "Qt 6 second disconnect" not in group


def test_section_only_stops_at_a_heading_group(overload_settings: Settings) -> None:
    """The section before a group of headings ends where the group starts."""
    disconnect = _section(overload_settings, "#disconnect")
    assert "Qt 6 first disconnect" in disconnect
    assert "Shared tokenize description" not in disconnect


def test_section_only_numbered_fragment_returns_one_overload(
    overload_settings: Settings,
) -> None:
    """'#name-N' returns just that overload."""
    second = _section(overload_settings, "#disconnect-1")
    assert "Qt 6 second disconnect" in second
    assert "Qt 6 first disconnect" not in second
    assert "Qt 6 third disconnect" not in second


def test_read_documentation_accepts_a_fragment_in_the_path(sample_settings: Settings) -> None:
    """A path copied from a Markdown link ('page.md#anchor') reads that fragment."""
    configure_from_settings(sample_settings)
    expected = asyncio.run(
        read_documentation(_document_path(), fragment="#section", section_only=True)
    )
    result = asyncio.run(read_documentation(_document_path() + "#section", section_only=True))

    assert result["markdown"] == expected["markdown"]
    assert result["path"] == expected["path"]


def test_section_only_missing_fragment_raises(overload_settings: Settings) -> None:
    """A section_only read of a fragment not on the page is an error, not the whole page."""
    with pytest.raises(FragmentNotFoundError):
        _section(overload_settings, "#nosuch")


def test_read_documentation_reports_a_missing_fragment(overload_settings: Settings) -> None:
    """The tool names the missing fragment; without section_only it does not matter."""
    configure_from_settings(overload_settings)
    with pytest.raises(ToolError, match="FragmentNotFound.*#nosuch.*without section_only"):
        asyncio.run(
            read_documentation("qoverloads.md", fragment="#nosuch", section_only=True)
        )
    whole = asyncio.run(read_documentation("qoverloads.md", fragment="#nosuch"))
    assert "Qt 4 first connect" in whole["markdown"]


def test_fragment_preview_is_the_member_section() -> None:
    """A fragment's preview is its member's section, with whole-word query
    terms marked; it stops before the next member and is cut with '…'."""
    from qt4_doc_mcp_server.convert import PREVIEW_CHARS, fragment_preview

    qt = (
        "<html><body><div class=\"mainContent\"><h3 class=\"fn\"><a name=\"size-prop\"></a>"
        "size : QSize</h3><p>This property holds the size; resize() changes it.</p>"
        "<h3 class=\"fn\"><a name=\"pos-prop\"></a>pos : QPoint</h3>"
        "<p>" + "This property holds the position. " * 10 + "</p></div></body></html>"
    )
    assert fragment_preview(qt, "size-prop", ["size", "ize"]) == (
        "<b>size</b> : QSize This property holds the <b>size</b>; resize() changes it."
    )
    long = fragment_preview(qt, "#pos-prop", [])
    assert long.startswith("pos : QPoint This property holds the position.")
    assert long.endswith("…") and len(long) <= PREVIEW_CHARS + 1
    assert fragment_preview(qt, "#missing", []) is None


def test_fragment_preview_after_a_long_comment() -> None:
    """An anchor with nothing opening in the part of the page read before it
    (a Qt 6 enum after a long "<!-- $$$... -->" comment) still previews."""
    from qt4_doc_mcp_server.convert import PREVIEW_LEAD_CHARS, fragment_preview

    page = (
        '<html><body><div class="content mainContent"><!-- $$$Kind'
        + "$$$Value" * PREVIEW_LEAD_CHARS
        + ' -->\n<h3 class="fn" id="Kind-enum">enum QFoo::Kind</h3><p>Kinds of foo.</p>'
        "</div></body></html>"
    )
    assert fragment_preview(page, "Kind-enum", []) == "enum QFoo::Kind Kinds of foo."


def test_fragment_preview_skips_head_meta_names() -> None:
    """An anchor named like a head meta tag ('#description') previews the
    member, not the head; a data-name attribute is no anchor either."""
    from qt4_doc_mcp_server.convert import PREVIEW_HTML_CHARS, fragment_preview

    # More than a preview's worth of page between the head and the member.
    page = (
        '<html><head><meta name="description" content="The QFoo class.">'
        '</head><body><div class="content mainContent">'
        '<p data-name="description">Elsewhere.</p>'
        + "<p>Details of QFoo.</p>" * (PREVIEW_HTML_CHARS // 10)
        + '<h3 class="fn" id="description">QString QFoo::description() const</h3>'
        "<p>Returns the description.</p></div></body></html>"
    )
    assert fragment_preview(page, "description", []) == (
        "QString QFoo::description() const Returns the description."
    )


def test_fragment_preview_of_a_cut_page() -> None:
    """The preview reads only part of a page: the last member's preview has no
    footer, and a part that would start at an end tag still parses."""
    from qt4_doc_mcp_server.convert import PREVIEW_LEAD_CHARS, fragment_preview

    heading = '<h3 class="fn"><a name="size-prop"></a>size : QSize</h3><p>The size.</p>'
    footer = '<div class="ft"><span>Copyright 2015 The Qt Company Ltd.</span></div>'
    last = fragment_preview(
        '<html><body><div class="mainContent">' + heading + "</div>" + footer + "</body></html>",
        "size-prop", [],
    )
    assert last == "size : QSize The size."

    before = "<html><body><div class=\"mainContent\"><p>Intro.</p><h3>Earlier</h3>"
    filler = "<p>" + "y" * 900 + "</p>"
    page = before + filler + heading + "</div></body></html>"
    # The part would start exactly at "</p>": lxml reads such input as empty.
    lead = page.index('<a name="size-prop"') - PREVIEW_LEAD_CHARS
    page = page[:lead] + "</p>" + page[lead + 4:]
    assert page[lead:].startswith("</p>")
    assert fragment_preview(page, "size-prop", []) == "size : QSize The size."


QT4_QML_PAGE = """<html><head><title>Qt 4.8: QML TextInput Element</title></head><body>
<div class="content mainContent"><h1 class="title">QML TextInput Element</h1>
<p>Displays an editable line of text.</p>
<h2>Property Documentation</h2>
<!-- $$$acceptableInput -->
<div class="qmlitem"><div class="qmlproto"><table class="qmlname"><tr valign="top" class="odd">
<td class="tblQmlPropNode"><p><a name="acceptableInput-prop"></a><span class="name">acceptableInput</span> : <span class="type">bool</span></p></td></tr></table></div>
<div class="qmldoc"><p>True unless a validator rejects the text.</p></div></div>
<br/>
<div class="qmlitem"><div class="qmlproto"><table class="qmlname"><tr valign="top" class="odd">
<td class="tblQmlPropNode"><p><a name="text-prop"></a><span class="name">text</span> : <span class="type">string</span></p></td></tr></table></div>
<div class="qmldoc"><p>The text in the input.</p></div></div>
<h2>Signal Handler Documentation</h2>
<div class="qmlitem"><div class="qmlproto"><table class="qmlname"><tr valign="top" class="odd">
<td class="tblQmlFuncNode"><p><a name="onAccepted-signal"></a>TextInput::<span class="name">onAccepted</span> ()</p></td></tr></table></div>
<div class="qmldoc"><p>Called when Return is pressed.</p></div></div>
</div></body></html>
"""


def _qt_section(html: str, fragment: str) -> str:
    from qt4_doc_mcp_server.convert import extract_main, slice_fragment, to_markdown

    soup, main, _title = extract_main(html)
    return to_markdown(slice_fragment(soup, main, fragment, True))


@pytest.mark.parametrize(
    ("fragment", "own", "others"),
    [
        ("acceptableInput-prop", "True unless a validator", ("The text in the input.", "Return")),
        ("text-prop", "The text in the input.", ("validator", "Return")),
        ("onAccepted-signal", "Called when Return is pressed.", ("validator", "The text in")),
    ],
)
def test_qml_member_reads_its_own_item(fragment: str, own: str, others: tuple) -> None:
    """A Qt QML property, signal or method, which has no heading, reads its own item."""
    section = _qt_section(QT4_QML_PAGE, fragment)
    assert own in section
    assert not any(other in section for other in others)
    assert "Signal Handler Documentation" not in section


def _qt_markdown(html: str) -> str:
    from qt4_doc_mcp_server.convert import extract_main, to_markdown

    _soup, main, _title = extract_main(html)
    return to_markdown(main)


def test_qt_summary_tables_are_lists() -> None:
    """Qt's member summaries, property summaries (a list split into table
    columns) and header table read as lists; Qt 4's spaced signatures
    "f ( int x )" read "f(int x)", but "operator[] (" keeps a space so it
    never reads as a Markdown link."""
    page = (
        "<html><head><title>QFoo Class | Qt Core 6.10.3</title></head><body>"
        '<div class="content mainContent"><h1 class="title">QFoo Class</h1>'
        '<div class="table"><table class="alignedsummary requisites" translate="no">'
        '<tr><td class="memItemLeft rightAlign topAlign"> Header:</td>'
        '<td class="memItemRight bottomAlign"> <span class="preprocessor">#include &lt;QFoo&gt;</span></td></tr>'
        '<tr><td class="memItemLeft rightAlign topAlign"> Inherits:</td>'
        '<td class="memItemRight bottomAlign"> <a href="qobject.html">QObject</a></td></tr>'
        "</table></div>"
        '<h2 id="properties">Properties</h2>'
        '<div class="table"><table class="propsummary"><tr>'
        '<td class="topAlign"><ul><li class="fn"><b><a href="qfoo.html#size-prop">size</a></b> : int</li></ul></td>'
        '<td class="topAlign"><ul><li class="fn"><b><a href="qfoo.html#text-prop">text</a></b> : QString</li></ul></td>'
        "</tr></table></div>"
        '<h2 id="public-functions">Public Functions</h2>'
        '<table class="alignedsummary">'
        '<tr><td class="memItemLeft rightAlign topAlign"> </td><td class="memItemRight bottomAlign">'
        '<b><a href="qfoo.html#QFoo">QFoo</a></b> ( QObject * <i>parent</i> = 0 )</td></tr>'
        '<tr><td class="memItemLeft rightAlign topAlign"> bool </td><td class="memItemRight bottomAlign">'
        '<b><a href="qfoo.html#operator-5b-5d">operator[]</a></b> ( <a href="qtglobal.html#uint-typedef">uint</a> '
        "<i>i</i> ) const</td></tr></table>"
        '<h3 class="fn"><a name="QFoo"></a>QFoo::QFoo ( QObject * <i>parent</i> = 0 )</h3><p>Makes one.</p>'
        "</div></body></html>"
    )
    markdown = _qt_markdown(page)
    assert "| --- |" not in markdown
    assert "* **Header:** #include <QFoo>\n* **Inherits:** [QObject](qobject.html)" in markdown
    assert (
        "* **[size](qfoo.html#size-prop)** : int\n* **[text](qfoo.html#text-prop)** : QString"
        in markdown
    )
    assert "* **[QFoo](qfoo.html#QFoo)**(QObject \\* *parent* = 0)" in markdown
    assert (
        "* bool **[operator[]](qfoo.html#operator-5b-5d)** ([uint](qtglobal.html#uint-typedef) *i*) const"
        in markdown
    )
    assert "### QFoo::QFoo(QObject \\* *parent* = 0)" in markdown


def test_qt4_qml_signatures_are_one_line() -> None:
    """A Qt 4 QML signature table reads as one line: the name in bold, the
    types keeping their links, the read-only and default labels after it."""
    page = (
        "<html><head><title>Qt 4.8: QML Component Element</title></head><body>"
        '<div class="content mainContent"><h1 class="title">QML Component Element</h1>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname"><tr valign="top" class="odd">'
        '<td class="tblQmlPropNode"><p><a name="targets-prop"></a><span class="qmlreadonly">read-only</span>'
        '<span class="name">targets</span> : <span class="type"><a href="qml-list.html">list</a></span>'
        '&lt;<span class="type"><a href="qml-item.html">Item</a></span>&gt;</p></td></tr></table></div>'
        '<div class="qmldoc"><p>The items.</p></div></div>'
        '<div class="qmlitem"><div class="qmlproto"><table class="qmlname"><tr valign="top" class="odd">'
        '<td class="tblQmlFuncNode"><p><a name="createObject-method"></a><span class="type">object</span> '
        'Component::<span class="name">createObject</span> ( <span class="type">'
        '<a href="qml-item.html">Item</a></span> <i>parent</i>, <span class="type">object</span> '
        "<i>properties</i> )</p></td></tr></table></div>"
        '<div class="qmldoc"><p>Creates an object.</p></div></div>'
        "</div></body></html>"
    )
    markdown = _qt_markdown(page)
    assert "| --- |" not in markdown
    assert "**targets** : [list](qml-list.html)<[Item](qml-item.html)> *(read-only)*" in markdown
    assert (
        "object Component::**createObject**([Item](qml-item.html) *parent*, object *properties*)"
        in markdown
    )


def test_qt6_qml_property_group_is_a_heading_and_one_line_each() -> None:
    """A Qt 6 property group keeps its heading row; its "[...]" labels follow each property."""
    page = (
        "<html><head><title>Menu QML Type | Qt Labs Platform 6.10.3</title></head><body>"
        '<div class="content mainContent"><h1 class="title">Menu QML Type</h1>'
        '<div class="qmlitem"><div class="qmlproto" translate="no"><div class="table"><table class="qmlname">'
        '<tr valign="top" class="even" id="icon-prop"><th class="centerAlign"><p><b>icon group</b></p></th></tr>'
        '<tr valign="top" class="odd" id="icon.mask-prop"><td class="tblQmlPropNode"><p> '
        '<span class="name">icon.mask</span> : <span class="type"><a href="../qtqml/qml-bool.html">bool</a></span> '
        '<code class="details extra">[read-only, since 6.2]</code></p></td></tr>'
        '<tr valign="top" class="odd" id="icon.name-prop"><td class="tblQmlPropNode"><p> '
        '<span class="name">icon.name</span> : <span class="type">string</span></p></td></tr>'
        "</table></div></div>"
        '<div class="qmldoc"><p>The menu icon.</p></div></div>'
        "</div></body></html>"
    )
    markdown = _qt_markdown(page)
    assert "| --- |" not in markdown and "[read-only" not in markdown
    assert (
        "**icon group**\n\n**icon.mask** : [bool](../qtqml/qml-bool.html) *(read-only, since 6.2)*"
        "\n\n**icon.name** : string\n\nThe menu icon." in markdown
    )


def test_qt_section_stops_at_a_block_opening_with_a_heading() -> None:
    """A section ends where a block that opens with a heading of its level starts
    (Qt's <div class="descr"><h2>Detailed Description</h2>)."""
    page = (
        "<html><head><title>Qt 4.8: QFoo Class Reference</title></head><body>"
        '<div class="content mainContent"><h1 class="title">QFoo Class Reference</h1>'
        '<a name="public-functions"></a><h2>Public Functions</h2>'
        '<table class="alignedsummary"><tr><td>void</td><td><b>bar</b> ()</td></tr></table>'
        '<div class="descr"><a name="details"></a><h2>Detailed Description</h2><p>A foo.</p></div>'
        '<div class="func"><h2>Member Function Documentation</h2>'
        '<h3 class="fn"><a name="bar"></a>void QFoo::bar ()</h3><p>Bars.</p></div>'
        "</div></body></html>"
    )
    section = _qt_section(page, "public-functions")
    assert "bar" in section
    assert "Detailed Description" not in section and "Bars." not in section


def test_qt_preview_stops_at_the_next_block() -> None:
    """The last member of a block, previewed from part of the page that has
    lost the block's start, stops before the next block's heading."""
    from qt4_doc_mcp_server.convert import fragment_preview

    page = (
        "<html><body><div class=\"content mainContent\"><div class=\"types\">"
        "<h2>Member Type Documentation</h2>" + "<p>" + "z" * 900 + "</p>"
        '<h3 class="fn"><a name="Edge-enum"></a>enum QTextLine::Edge</h3>'
        "<table class=\"valuelist\"><tr><td>QTextLine::Leading</td><td>0</td></tr></table>"
        '</div><div class="func"><h2>Member Function Documentation</h2>'
        '<h3 class="fn"><a name="ascent"></a>qreal QTextLine::ascent () const</h3>'
        "<p>Returns the ascent.</p></div></div></body></html>"
    )
    preview = fragment_preview(page, "Edge-enum", [])
    assert preview == "enum QTextLine::Edge QTextLine::Leading 0"


QT_ATTRIBUTION = "Content © The Qt Company Ltd. and contributors — GNU Free Documentation License 1.3"


def test_pages_carry_the_attribution_beside_the_markdown(sample_settings: Settings) -> None:
    """A page has the Qt license notice, returned beside its Markdown, not in it."""
    doc = get_markdown_for_path(_document_path(), sample_settings, None)
    assert doc.attribution == QT_ATTRIBUTION
    assert "Qt Company" not in doc.markdown
    section = get_markdown_for_path(
        _document_path(), sample_settings, None, fragment="#section", section_only=True
    )
    assert section.attribution == QT_ATTRIBUTION
    assert "Qt Company" not in section.markdown
    configure_from_settings(sample_settings)
    result = asyncio.run(read_documentation(_document_path()))
    assert result["attribution"] == QT_ATTRIBUTION
    assert "Qt Company" not in result["markdown"]


def test_cached_pages_keep_their_attribution(sample_settings: Settings) -> None:
    """The Markdown store keeps each page's notice."""
    get_markdown_for_path(_document_path(), sample_settings, None)
    stored = md_store_read(markdown_cache_dir(sample_settings), _document_path())
    assert stored is not None and stored.attribution == QT_ATTRIBUTION


def test_cache_entries_without_attribution_are_converted_again(
    sample_settings: Settings,
) -> None:
    """Entries stored with the notice in their Markdown are converted again."""
    path = _document_path()
    cache_dir = markdown_cache_dir(sample_settings)
    get_markdown_for_path(path, sample_settings, None)
    md_store_path(cache_dir, path).write_text(
        "Old\n\n---\n" + QT_ATTRIBUTION, encoding="utf-8"
    )
    md_store_meta_path(cache_dir, path).write_text(
        '{"title": "Sample Title", "links": []}', encoding="utf-8"
    )
    assert md_store_read(cache_dir, path) is None
    doc = get_markdown_for_path(path, sample_settings, None)
    assert "Qt Company" not in doc.markdown
