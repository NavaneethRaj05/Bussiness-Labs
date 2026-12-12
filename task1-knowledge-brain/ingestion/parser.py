"""HTML article parser extracting clean markdown, structure, tables, and image context."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag


@dataclass
class ExtractedImage:
    id: str
    image_url: str
    alt_text: str
    surrounding_text: str


@dataclass
class ParsedArticle:
    article_id: str
    url: str
    title: str
    category: str
    folder: str
    content_hash: str
    body_markdown: str
    images: list[ExtractedImage] = field(default_factory=list)


NOISE_SELECTORS = (
    "nav",
    "header",
    "footer",
    "script",
    "style",
    "noscript",
    "aside",
    ".sidebar",
    ".related-articles",
    ".article-voting",
    ".helpful-feedback",
    ".hc-nav",
)


def _clean_text(text: str) -> str:
    return " ".join(text.split()).strip()


def _table_to_markdown(table: Tag) -> str:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [_clean_text(cell.get_text(" ", strip=True)) for cell in tr.find_all(["th", "td"])]
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""
    col_count = max(len(r) for r in rows)
    norm_rows = [r + [""] * (col_count - len(r)) for r in rows]
    header = "| " + " | ".join(norm_rows[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm_rows[1:]]
    return "\n".join([header, sep, *body])


def parse_article_html(html: str, url: str) -> ParsedArticle:
    """Strip chrome and convert a help-center HTML page into structured markdown."""
    soup = BeautifulSoup(html, "lxml")

    # Extract breadcrumbs before stripping navs (Freshdesk / Brilliant Directories layout)
    crumbs = [
        _clean_text(a.get_text(" ", strip=True))
        for a in soup.select(".breadcrumb a, .breadcrumbs a, ol.breadcrumb li")
    ]
    crumbs = [c for c in crumbs if c and c.lower() not in ("home", "solution home", "solutions")]
    category = crumbs[0] if len(crumbs) >= 1 else ""
    folder = crumbs[1] if len(crumbs) >= 2 else ""

    title_el = (
        soup.select_one("h1.heading, h1.article-title, article h1, h1")
        or soup.title
    )
    title = _clean_text(title_el.get_text(" ", strip=True)) if title_el else url

    for selector in NOISE_SELECTORS:
        for tag in soup.select(selector):
            tag.decompose()

    main = (
        soup.select_one(".article-body, .article-content, article, main, #article-body")
        or soup.body
        or soup
    )

    lines: list[str] = []
    images: list[ExtractedImage] = []
    seen_img_urls: set[str] = set()

    for node in main.descendants:
        if not isinstance(node, Tag):
            continue
        name = node.name.lower()

        # Skip nested tags whose parents we already serialize cleanly
        if name in ("h1", "h2", "h3", "h4"):
            txt = _clean_text(node.get_text(" ", strip=True))
            if txt and txt != title:
                level = min(int(name[1]) + 1, 4)
                lines.append(f"\n{'#' * level} {txt}\n")
        elif name == "p":
            if node.find_parent("table") or node.find_parent("li"):
                continue
            txt = _clean_text(node.get_text(" ", strip=True))
            if txt:
                lines.append(txt)
        elif name in ("ul", "ol"):
            if node.find_parent(["ul", "ol", "table"]):
                continue
            for idx, li in enumerate(node.find_all("li", recursive=False), start=1):
                txt = _clean_text(li.get_text(" ", strip=True))
                if txt:
                    prefix = f"{idx}." if name == "ol" else "-"
                    lines.append(f"{prefix} {txt}")
        elif name == "table":
            md_table = _table_to_markdown(node)
            if md_table:
                lines.append(f"\n{md_table}\n")
        elif name == "img":
            src = (node.get("src") or node.get("data-src") or "").strip()
            if not src or src.startswith("data:image/svg"):
                continue
            full_img_url = urljoin(url, src)
            if full_img_url in seen_img_urls:
                continue
            seen_img_urls.add(full_img_url)
            alt = _clean_text(str(node.get("alt") or ""))
            # Capture nearby preceding lines for image context
            context_tail = " ".join(lines[-3:])[-250:] if lines else title
            img_id = hashlib.sha1(f"{url}:{full_img_url}".encode("utf-8")).hexdigest()[:16]
            images.append(
                ExtractedImage(
                    id=img_id,
                    image_url=full_img_url,
                    alt_text=alt,
                    surrounding_text=context_tail,
                )
            )
            lines.append(f"[Image: {full_img_url} | alt={alt or 'screenshot'}]")

    body_markdown = "\n\n".join(line for line in lines if line.strip()).strip()
    if not body_markdown:
        body_markdown = _clean_text(main.get_text(" ", strip=True))

    content_hash = hashlib.sha256(f"{title}\n{body_markdown}".encode("utf-8")).hexdigest()
    article_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]

    return ParsedArticle(
        article_id=article_id,
        url=url,
        title=title,
        category=category,
        folder=folder,
        content_hash=content_hash,
        body_markdown=body_markdown,
        images=images,
    )
