from pathlib import Path

from app.db import KnowledgeDB
from ingestion.parser import parse_article_html
from ingestion.sitemap import SitemapEntry, diff_sitemap_against_manifest, parse_sitemap_xml


def test_parse_sitemap_dedupes_and_filters_urls():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://support.brilliantdirectories.com/support/solutions/articles/100-stripe</loc><lastmod>2026-09-01</lastmod></url>
      <url><loc>https://support.brilliantdirectories.com/support/solutions/articles/100-stripe</loc><lastmod>2026-09-01</lastmod></url>
      <url><loc>https://support.brilliantdirectories.com/support/home</loc><lastmod>2026-09-01</lastmod></url>
      <url><loc>https://support.brilliantdirectories.com/support/solutions/articles/200-refunds</loc><lastmod>2026-09-02</lastmod></url>
    </urlset>
    """
    entries, nested = parse_sitemap_xml(xml)
    assert nested == []
    assert len(entries) == 2
    assert entries[0].url.endswith("100-stripe")
    assert entries[1].lastmod == "2026-09-02"


def test_manifest_diff_detects_new_changed_unchanged_and_removed(tmp_path: Path):
    db = KnowledgeDB(tmp_path / "kb.db")
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO ingestion_manifest (url, lastmod, status) VALUES (?, ?, 'done')",
            ("https://example.com/a", "2026-01-01"),
        )
        conn.execute(
            "INSERT INTO ingestion_manifest (url, lastmod, status) VALUES (?, ?, 'done')",
            ("https://example.com/b", "2026-01-01"),
        )
        conn.execute(
            "INSERT INTO ingestion_manifest (url, lastmod, status) VALUES (?, ?, 'done')",
            ("https://example.com/old", "2026-01-01"),
        )

    live = [
        SitemapEntry(url="https://example.com/a", lastmod="2026-01-01"),
        SitemapEntry(url="https://example.com/b", lastmod="2026-02-01"),
        SitemapEntry(url="https://example.com/c", lastmod="2026-02-05"),
    ]
    diff = diff_sitemap_against_manifest(db, live)
    assert [e.url for e in diff.new_entries] == ["https://example.com/c"]
    assert [e.url for e in diff.changed_entries] == ["https://example.com/b"]
    assert diff.unchanged_urls == ["https://example.com/a"]
    assert diff.removed_urls == ["https://example.com/old"]


def test_html_parser_strips_chrome_and_extracts_images_and_tables():
    html = """
    <html>
      <body>
        <nav>Top navigation noise</nav>
        <div class="breadcrumb"><a href="/">Home</a><a href="/c">Finance</a><a href="/f">Stripe</a></div>
        <article class="article-body">
          <h1>Setup Stripe</h1>
          <h2>Steps</h2>
          <ol><li>Open Finance settings</li><li>Save keys</li></ol>
          <img src="/img/stripe.png" alt="Stripe screen" />
          <table>
            <tr><th>Field</th><th>Required</th></tr>
            <tr><td>Publishable Key</td><td>Yes</td></tr>
          </table>
        </article>
        <footer>Copyright noise</footer>
      </body>
    </html>
    """
    parsed = parse_article_html(html, "https://support.brilliantdirectories.com/support/solutions/articles/1-stripe")
    assert parsed.title == "Setup Stripe"
    assert parsed.category == "Finance"
    assert parsed.folder == "Stripe"
    assert "Top navigation noise" not in parsed.body_markdown
    assert "Copyright noise" not in parsed.body_markdown
    assert "| Field | Required |" in parsed.body_markdown
    assert len(parsed.images) == 1
    assert parsed.images[0].image_url == "https://support.brilliantdirectories.com/img/stripe.png"
    assert "Save keys" in parsed.images[0].surrounding_text
