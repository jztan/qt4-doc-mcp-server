"""HTML extraction, link normalization, section slicing, and HTML→Markdown.

This module parses pages with BeautifulSoup and converts them to Markdown
with markdownify. See DESIGN.md for detailed rules.
"""
from __future__ import annotations

import re
from typing import List
from urllib.parse import urljoin, urlparse, urlunparse

import markdownify
from bs4 import BeautifulSoup, PageElement, Tag

from .errors import DocumentationError
from .fetcher import canonicalize_path, html_to_markdown_path


def extract_main(html: str):
    """Return (soup, main_element, title)."""
    soup = BeautifulSoup(html, "lxml")
    main, title = _parse_main(soup)
    return soup, main, title


def _parse_main(soup: BeautifulSoup) -> tuple[Tag, str]:
    """Remove a page's navigation and chrome; return (main element, title).

    The soup is changed in place.
    """
    # Strip common chrome.  Qt 5/6 place the actual page body inside
    # div.header#qtdocheader, so only remove header elements that do not
    # contain a main-content block.
    for sel in [
        "div.header",
        "div.nav",
        "div.sidebar",
        "div.breadcrumbs",
        "div.ft",
        "div.footer",
        "div.qt-footer",
    ]:
        for el in soup.select(sel):
            if sel == "div.header" and el.select_one("div.mainContent"):
                continue
            el.decompose()

    main = (
        soup.select_one("div.content.mainContent")
        or soup.select_one("div.mainContent")
        or soup.select_one("div.content")
        or soup.body
        or soup
    )
    # Title
    title_el = soup.find("h1") or soup.find("title")
    title = title_el.get_text(strip=True) if title_el else ""
    return main, title


def normalize_links(root, document_path: str) -> List[dict]:
    """Convert local HTML links to relative Markdown links and collect paths.

    The converted Markdown retains the source link's relative structure for
    filesystem browsing.  Link metadata contains a root-relative ``path`` for
    direct use with ``read_documentation``.
    """
    links: List[dict] = []
    base_url = "https://local.invalid/" + document_path
    for a in root.find_all("a"):
        href = a.get("href")
        if not href:
            continue
        parsed_href = urlparse(href)
        if parsed_href.scheme or parsed_href.netloc:
            links.append({"text": a.get_text(strip=True), "url": href})
            continue

        markdown_href = href
        if parsed_href.path:
            try:
                markdown_href = urlunparse(
                    parsed_href._replace(path=html_to_markdown_path(parsed_href.path))
                )
            except DocumentationError:
                links.append({"text": a.get_text(strip=True), "url": href})
                continue
        a["href"] = markdown_href

        links.append(
            _link_entry(a.get_text(strip=True), markdown_href, base_url, fallback_href=href)
        )
    return links


def _link_entry(text: str, href: str, base_url: str, fallback_href: str | None = None) -> dict:
    """Classify an already-normalized Markdown href into link metadata."""
    fallback = fallback_href if fallback_href is not None else href
    parsed = urlparse(href)
    if parsed.scheme or parsed.netloc:
        return {"text": text, "url": fallback}
    absolute = urljoin(base_url, href)
    resolved = urlparse(absolute)
    try:
        link_path = canonicalize_path(resolved.path)
    except DocumentationError:
        return {"text": text, "url": fallback}
    if resolved.fragment:
        link_path += "#" + resolved.fragment
    return {"text": text, "path": link_path}


def collect_links(root, document_path: str) -> List[dict]:
    """Collect link metadata from a subtree whose hrefs are already
    normalized by ``normalize_links`` (running that again would fail on the
    converted ``.md`` hrefs)."""
    links: List[dict] = []
    base_url = "https://local.invalid/" + document_path
    for a in root.find_all("a"):
        href = a.get("href")
        if not href:
            continue
        links.append(_link_entry(a.get_text(strip=True), href, base_url))
    return links


# The target of an inline Markdown link: "[text](target)" or "[text](<target>)".
_MARKDOWN_LINK_TARGET_RE = re.compile(r"\]\(\s*<?([^)\s>]+)")


def links_in_markdown(markdown: str, document_path: str, links: List[dict]) -> List[dict]:
    """Return the links whose targets appear in markdown, each once, in order.

    A paged read returns part of a page; listing every link of the page with
    each part would repeat them all (a large class page has thousands).
    """
    base_url = "https://local.invalid/" + document_path
    targets = set()
    for href in _MARKDOWN_LINK_TARGET_RE.findall(markdown):
        entry = _link_entry("", href, base_url)
        targets.add(entry.get("path") or entry.get("url"))
    kept: List[dict] = []
    seen = set()
    for link in links:
        target = link.get("path") or link.get("url")
        key = (link.get("text"), target)
        if target in targets and key not in seen:
            seen.add(key)
            kept.append(dict(link))
    return kept


def _heading_level(tag) -> int | None:
    name = getattr(tag, "name", None)
    if name and len(name) == 2 and name[0].lower() == "h" and name[1].isdigit():
        return int(name[1])
    return None


# An overload anchor's numeric suffix: Qt numbers a member's later overloads
# '#connect-2' (Qt 4) or '#connect-1' (Qt 6).
_OVERLOAD_SUFFIX_RE = re.compile(r"-\d+$")


def _unit_level(tag: PageElement | None) -> int | None:
    """Return the heading level a tag starts a section at, or None.

    A heading starts one, and so does an element holding only headings, such
    as Qt 6's ``div.fngroup`` of overloads that share one description.
    """
    level = _heading_level(tag)
    if level is not None:
        return level
    children = tag.find_all(True, recursive=False) if hasattr(tag, "find_all") else []
    levels = [_heading_level(child) for child in children]
    if levels and None not in levels:
        return min(levels)
    return None


def _first_content(tag: PageElement) -> Tag | None:
    """Return an element's first child element that is not an empty anchor
    (``<div class="descr"><a name="details"></a><h2>`` gives the h2)."""
    children = tag.find_all(True, recursive=False) if hasattr(tag, "find_all") else []
    for child in children:
        if child.name == "a" and not child.get_text(strip=True):
            continue
        return child
    return None


def _section_nodes(start: Tag, level: int) -> list[PageElement]:
    """Return a section's start and the siblings before the next section of its level or above.

    An element that begins with such a heading starts one too (Qt 4's
    ``<div class="func"><h2>Member Function Documentation</h2>``).  In a
    whole page the section ends with its own enclosing element first; in
    part of one (a search result's preview), that element's start may be
    cut off and the next one become a sibling.
    """
    nodes = [start]
    for sib in start.find_next_siblings():
        sib_level = _unit_level(sib)
        if sib_level is None:
            sib_level = _heading_level(_first_content(sib))
        if sib_level is not None and sib_level <= level:
            break
        nodes.append(sib)
    return nodes


def _anchors(tag: Tag) -> set[str]:
    """Return the ids and anchor names on a tag and its descendants."""
    names = {tag.get("id"), tag.get("name")}
    names.update(el["id"] for el in tag.find_all(id=True))
    names.update(el["name"] for el in tag.find_all(attrs={"name": True}))
    return {name for name in names if name}


def slice_fragment(soup, root, fragment: str | None, section_only: bool):
    """Return root, or with section_only the section the fragment names.

    With section_only, a fragment that is not on the page gives None.

    A Qt 4 QML property, signal or method is documented in a div.qmlitem
    holding its anchor ('#text-prop', '#accepted-signal', '#selectAll-method'),
    with no heading of its own; other sections are delimited by headings
    (see _heading_section).
    """
    if not fragment:
        return root
    frag = fragment.lstrip("#")
    target = root.find(id=frag)
    if target is None:
        # legacy name anchors
        target = root.find(attrs={"name": frag})
    if not section_only:
        return root
    if target is None:
        return None
    item = target.find_parent("div", class_="qmlitem")
    nodes = [item] if item is not None else _heading_section(target, frag)
    # The nodes are all collected before any is moved: appending to the
    # wrapper detaches a node, which would break sibling traversal.
    wrapper = soup.new_tag("div")
    for node in nodes:
        wrapper.append(node)
    return wrapper


def _heading_section(target: Tag, frag: str) -> list[PageElement]:
    """Return the section of the heading an anchor belongs to.

    A member's section comes with its overloads: '#connect' also returns the
    '#connect-2', ... (Qt 4) or '#connect-1', ... (Qt 6) sections within the
    same enclosing section, wherever they are (Qt 6 does not always keep them
    together), so one read covers every overload.  A numbered fragment
    returns just that overload.
    """
    # Qt docs mark anchors with empty <a name> tags placed inside the
    # heading (function docs) or just before it (guide sections); resolve
    # the anchor to the heading that owns the section.
    heading = target if _heading_level(target) is not None else None
    if heading is None:
        heading = target.find_parent(lambda t: _heading_level(t) is not None)
    if heading is None:
        heading = target.find_next(lambda t: _heading_level(t) is not None)
    if heading is None:
        return [target]
    level = _heading_level(heading)
    # A heading in a group of headings shares the description after the group.
    start = heading.parent if _unit_level(heading.parent) == level else heading
    nodes = _section_nodes(start, level)
    if not _OVERLOAD_SUFFIX_RE.search(frag):
        overload = re.compile(rf"{re.escape(frag)}-\d+")
        sib = nodes[-1].find_next_sibling()
        while sib is not None:
            sib_level = _unit_level(sib)
            if sib_level is not None and sib_level < level:
                break  # the end of the enclosing section
            if sib_level == level and any(overload.fullmatch(a) for a in _anchors(sib)):
                section = _section_nodes(sib, level)
                nodes.extend(section)
                sib = section[-1].find_next_sibling()
            else:
                sib = sib.find_next_sibling()
    return nodes


# How much HTML after (and before) a fragment's anchor fragment_preview
# reads, and the length of the preview it returns.
PREVIEW_HTML_CHARS = 8192
PREVIEW_LEAD_CHARS = 512
_OPENING_TAG_RE = re.compile(r"<[A-Za-z]")
PREVIEW_CHARS = 200


def fragment_preview(html: str, fragment: str, terms: List[str]) -> str | None:
    """Return the start of the section a fragment names, or None.

    This is a search result's preview of the member it names: a page's own
    search snippet is the part of the page with the most query words, often
    another member.  Only the HTML around the anchor is parsed, so a
    preview of a large class page takes milliseconds; it is parsed as the
    page would be (no footer).  Whole words matching terms are marked
    <b>...</b>, as in search snippets, and a cut preview ends in '…'.
    """
    name = re.escape(fragment.lstrip("#"))
    # In the body only, and only a whole id or name attribute: the head's
    # '<meta name="description">' is no anchor '#description', nor is a
    # 'data-name' attribute.
    body = re.search(r"<body\b", html, re.IGNORECASE)
    found = re.compile(rf"""<[^<>]*\s(?:id|name)\s*=\s*["']{name}["']""").search(
        html, body.start() if body else 0
    )
    if found is None:
        return None
    # The piece starts a little before the anchor, so the heading an anchor
    # sits in (Qt's <h3><a name=...>) is whole, and at an opening tag, as
    # lxml reads input that begins with an end tag ("</h3>...") as an empty
    # document.  Slicing the member's section, as section_only reads it,
    # drops what comes before it and stops the preview before the next
    # member.
    lead = max(0, found.start() - PREVIEW_LEAD_CHARS)
    # The anchor's own tag opens at found.start() ('<h3 id=...'), when
    # nothing opens in the lead (a long comment before a Qt 6 heading).
    opening = _OPENING_TAG_RE.search(html, lead, found.start() + 2)
    start = opening.start() if opening else found.start()
    piece = BeautifulSoup(html[start:found.start() + PREVIEW_HTML_CHARS], "lxml")
    # Chrome goes as from a whole page (a footer after the last member); the
    # piece has no title to read.
    root, _title = _parse_main(piece)
    root = slice_fragment(piece, root, fragment, True)
    if root is None:
        return None
    tidy(root)
    text = " ".join(root.get_text(" ", strip=True).split())
    if not text:
        return None
    if len(text) > PREVIEW_CHARS:
        text = text[:PREVIEW_CHARS].rsplit(" ", 1)[0] + "…"
    words = sorted({t for t in terms if t}, key=len, reverse=True)
    if words:
        pattern = re.compile(
            r"(?<!\w)(" + "|".join(re.escape(w) for w in words) + r")(?!\w)", re.IGNORECASE
        )
        text = pattern.sub(r"<b>\1</b>", text)
    return text


def tidy(root: Tag) -> None:
    """Rewrite markup that Markdown conversion renders badly, in place.

    Called on what is about to be converted (a page or a section), after its
    links are normalized; indexed text is taken without it.  Member and
    property summary tables become lists, the header and inheritance table a
    list of "**Header:** ..." items, QML member signature tables one-line
    signatures; signatures lose the spaces Qt 4 puts inside their
    parentheses.
    """
    factory = BeautifulSoup("", "lxml")
    for table in root.select("table.alignedsummary, table.propsummary"):
        classes = table.get("class") or ()
        if "requisites" in classes:
            _tidy_requisites(table, factory)
        elif "propsummary" in classes:
            _tidy_property_summary(table, factory)
        else:
            _tidy_member_summary(table, factory)
    for heading in root.select("h3.fn"):
        _tidy_signature_spacing(heading)
    for table in root.select("div.qmlproto table.qmlname"):
        _tidy_qml_signature(table, factory)


def to_markdown(root: Tag) -> str:
    """Convert a page or section to Markdown, after tidying it."""
    tidy(root)
    return markdownify.markdownify(str(root), heading_style="ATX")


def _qml_labels(cell: Tag) -> list[str]:
    """Remove and return a QML signature's labels: Qt 4's span.qmlreadonly
    and span.qmldefault, Qt 5/6's "[read-only, since 6.2]" <code>."""
    labels = []
    for span in cell.select("span.qmlreadonly, span.qmldefault"):
        labels.append(span.get_text(strip=True))
        span.decompose()
    for code in cell.select("code"):
        text = code.get_text(strip=True)
        if text.startswith("[") and text.endswith("]"):
            labels.extend(part.strip() for part in text[1:-1].split(",") if part.strip())
            code.decompose()
    return labels


def _replace_table(table: Tag, elements: list[Tag]) -> None:
    """Put elements, those with content, where a table is, with the
    div.table Qt 5/6 wrap it in."""
    wrapper = table.parent
    if wrapper is not None and wrapper.name == "div" and "table" in (wrapper.get("class") or ()):
        table = wrapper
    for element in elements:
        if element.contents:
            table.insert_before(element)
    table.decompose()


def _move_children(source: Tag, target: Tag) -> None:
    """Move source's children to the end of target."""
    for child in list(source.contents):
        target.append(child.extract())


def _rows(table: Tag) -> list[Tag]:
    return table.select(":scope > tr, :scope > tbody > tr")


def _tidy_member_summary(table: Tag, factory: BeautifulSoup) -> None:
    """Replace a member summary table with a list: each member's type, then
    its linked name and parameters."""
    items = factory.new_tag("ul")
    for row in _rows(table):
        cells = row.find_all("td", recursive=False)
        if not cells:
            continue
        item = factory.new_tag("li")
        for cell in cells:
            if cell.get_text(strip=True) or cell.find(True):
                if item.contents:
                    item.append(" ")
                _move_children(cell, item)
        _tidy_signature_spacing(item)
        if item.get_text(strip=True):
            items.append(item)
    _replace_table(table, [items])


def _tidy_property_summary(table: Tag, factory: BeautifulSoup) -> None:
    """Replace a property summary, a table whose cells each hold a list of
    properties (columns of one list), with one list."""
    items = factory.new_tag("ul")
    for item in table.select("li"):
        items.append(item.extract())
    _replace_table(table, [items])


def _tidy_requisites(table: Tag, factory: BeautifulSoup) -> None:
    """Replace the header and inheritance table ("Header:", "Inherits:",
    ...) with a list of the labels in bold, each followed by its value."""
    items = factory.new_tag("ul")
    for row in _rows(table):
        cells = row.find_all("td", recursive=False)
        if not cells:
            continue
        item = factory.new_tag("li")
        if len(cells) > 1:
            label = factory.new_tag("strong")
            label.string = cells[0].get_text(" ", strip=True)
            item.append(label)
            item.append(" ")
            cells = cells[1:]
        for cell in cells:
            _move_children(cell, item)
        items.append(item)
    _replace_table(table, [items])


def _tidy_qml_signature(table: Tag, factory: BeautifulSoup) -> None:
    """Replace a QML member's signature table with one paragraph per row
    (a Qt 6 property group has several, after its "font group" heading
    row): the name in bold, the types keeping their links, the labels
    after it."""
    paragraphs = []
    for cell in table.select("th, td"):
        labels = _qml_labels(cell)
        content = cell.find("p") or cell
        for name in content.select("span.name"):
            name.name = "strong"
            name.attrs = {}
        for anchor in content.select("a[name]"):
            if not anchor.get("href"):
                anchor.decompose()
        paragraph = factory.new_tag("p")
        _move_children(content, paragraph)
        _tidy_signature_spacing(paragraph)
        if labels:
            label = factory.new_tag("em")
            label.string = "(" + ", ".join(labels) + ")"
            paragraph.append(" ")
            paragraph.append(label)
        paragraphs.append(paragraph)
    if paragraphs:
        _replace_table(table, paragraphs)


def _tidy_signature_spacing(paragraph: Tag) -> None:
    """Collapse a signature's whitespace: "f ( real x, real y )" -> "f(real x, real y)".

    "operator[] (" keeps its space: "[](uint)" would read as a Markdown link.
    """
    strings = list(paragraph.find_all(string=True))
    previous = ""
    for i, string in enumerate(strings):
        text = re.sub(r"\s+", " ", string.replace("\xa0", " "))
        text = re.sub(r"\s*\(\s*", "(", text)
        text = re.sub(r"\s*\)", ")", text)
        text = re.sub(r"\s+,", ",", text)
        text = text.replace("](", "] (")
        if text.startswith("(") and previous.endswith("]"):
            text = " " + text
        if i == 0:
            text = text.lstrip()
        if i == len(strings) - 1:
            text = text.rstrip()
        if text:
            previous = text
        if text != string:
            string.replace_with(text)
