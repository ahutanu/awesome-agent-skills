#!/usr/bin/env python3
"""Inventory website assets from sitemap crawl, HTML/CSS parsing, and optional Playwright traces."""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import json
import re
import ssl
import sys
import xml.etree.ElementTree as ET
import zlib
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urljoin, urlparse, urlunparse
from urllib.request import Request, urlopen

IMAGE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".avif",
    ".bmp",
    ".ico",
    ".tif",
    ".tiff",
}
ICON_EXTENSIONS = {".ico", ".svg", ".png"}
FONT_EXTENSIONS = {".woff", ".woff2", ".ttf", ".otf", ".eot"}
SCRIPT_EXTENSIONS = {".js", ".mjs", ".cjs"}
MEDIA_EXTENSIONS = {
    ".mp4",
    ".webm",
    ".ogg",
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".mov",
}
CSS_URL_RE = re.compile(r"url\((.*?)\)", re.IGNORECASE | re.DOTALL)
CSS_IMPORT_RE = re.compile(
    r"@import\s+(?:url\((.*?)\)|([\"'])(.*?)\2)",
    re.IGNORECASE | re.DOTALL,
)
CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
META_ASSET_FIELDS = {
    "og:image",
    "og:image:url",
    "og:logo",
    "twitter:image",
    "twitter:image:src",
    "msapplication-tileimage",
}


def extract_stylesheet_urls_from_assets(assets: list[dict[str, Any]]) -> set[str]:
    urls: set[str] = set()
    for item in assets:
        asset_types = {str(entry).lower() for entry in item.get("types", [])}
        url = item.get("url")
        if url and "stylesheet" in asset_types:
            urls.add(canonicalize_url(url))
    return urls


@dataclass
class Candidate:
    raw_url: str
    tag: str
    attr: str
    attrs: dict[str, str]
    source: str


class AssetParser(HTMLParser):
    """Collect URL candidates from HTML attributes, srcset, and inline CSS."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.candidates: list[Candidate] = []
        self.page_links: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_tag(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_tag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if not self._in_style:
            return
        for css_ref in extract_css_urls(data):
            self.candidates.append(
                Candidate(
                    raw_url=css_ref,
                    tag="style",
                    attr="css-url",
                    attrs={},
                    source="inline_css_block",
                )
            )

    def _handle_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attrs_map: dict[str, str] = {}
        for key, value in attrs:
            if key is None:
                continue
            attrs_map[key.lower()] = value or ""

        if tag_lower in {"img", "script", "iframe", "video", "audio", "source", "embed"}:
            self._append_attr_candidate(tag_lower, attrs_map, "src")
        if tag_lower == "object":
            self._append_attr_candidate(tag_lower, attrs_map, "data")
        if tag_lower in {"video"}:
            self._append_attr_candidate(tag_lower, attrs_map, "poster")
        if tag_lower in {"img", "source", "video", "div", "section"}:
            for attr_name in ("data-src", "data-background"):
                self._append_attr_candidate(tag_lower, attrs_map, attr_name)

        if tag_lower == "link":
            rel_tokens = {token.strip().lower() for token in attrs_map.get("rel", "").split() if token.strip()}
            as_hint = attrs_map.get("as", "").strip().lower()
            href = attrs_map.get("href")
            if href and (
                rel_tokens.intersection(
                    {
                        "stylesheet",
                        "icon",
                        "apple-touch-icon",
                        "mask-icon",
                        "preload",
                        "prefetch",
                        "manifest",
                    }
                )
                or as_hint in {"style", "font", "image", "script", "fetch"}
            ):
                self.candidates.append(
                    Candidate(href, tag_lower, "href", attrs_map, source="html_attribute")
                )

        if tag_lower == "a":
            href = attrs_map.get("href")
            if href:
                self.page_links.append(href)

        srcset = attrs_map.get("srcset")
        if srcset and tag_lower in {"img", "source"}:
            for src in parse_srcset(srcset):
                self.candidates.append(
                    Candidate(src, tag_lower, "srcset", attrs_map, source="html_srcset")
                )

        if tag_lower == "meta":
            property_name = attrs_map.get("property", "").strip().lower()
            meta_name = attrs_map.get("name", "").strip().lower()
            content = attrs_map.get("content")
            meta_field = property_name or meta_name
            if content and meta_field in META_ASSET_FIELDS:
                self.candidates.append(
                    Candidate(content, tag_lower, "content", attrs_map, source="meta_content")
                )

        style_value = attrs_map.get("style")
        if style_value:
            for css_ref in extract_css_urls(style_value):
                self.candidates.append(
                    Candidate(
                        css_ref,
                        tag_lower,
                        "style",
                        attrs_map,
                        source="inline_style_attribute",
                    )
                )

        if tag_lower == "style":
            self._in_style = True

    def _append_attr_candidate(self, tag: str, attrs_map: dict[str, str], attr_name: str) -> None:
        value = attrs_map.get(attr_name)
        if not value:
            return
        self.candidates.append(
            Candidate(value, tag, attr_name, attrs_map, source="html_attribute")
        )


def parse_srcset(raw: str) -> list[str]:
    values: list[str] = []
    for part in raw.split(","):
        token = part.strip().split(" ", 1)[0]
        if token:
            values.append(token)
    return values


def extract_css_urls(css_text: str) -> list[str]:
    results: list[str] = []
    css_text = CSS_COMMENT_RE.sub("", css_text)
    for match in CSS_URL_RE.finditer(css_text):
        value = match.group(1).strip().strip("\"'")
        if value:
            results.append(value)
    for match in CSS_IMPORT_RE.finditer(css_text):
        value = (match.group(1) or match.group(3) or "").strip().strip("\"'")
        if value:
            results.append(value)
    return results


def canonicalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    canonical = parsed._replace(
        scheme=(parsed.scheme or "https").lower(),
        netloc=parsed.netloc.lower(),
        path=quote(unquote(parsed.path), safe="/:@-._~!$&'*,;=+") if parsed.path else parsed.path,
        query=quote(unquote(parsed.query), safe="=&/:?@-._~!$'*,;+%") if parsed.query else parsed.query,
        fragment="",
    )
    return urlunparse(canonical)


def normalize_asset_url(base_url: str, raw_url: str) -> str | None:
    value = raw_url.strip()
    if not value:
        return None
    lower = value.lower()
    if lower.startswith(("data:", "javascript:", "mailto:", "tel:", "#")):
        return None
    resolved = canonicalize_url(urljoin(base_url, value))
    parsed = urlparse(resolved)
    if parsed.scheme not in {"http", "https"}:
        return None
    return resolved


def normalize_page_url(base_url: str, raw_url: str) -> str | None:
    normalized = normalize_asset_url(base_url, raw_url)
    if not normalized:
        return None
    parsed = urlparse(normalized)
    path = parsed.path.lower()
    if Path(path).suffix.lower() in (
        IMAGE_EXTENSIONS
        | FONT_EXTENSIONS
        | SCRIPT_EXTENSIONS
        | MEDIA_EXTENSIONS
        | {".css", ".xml", ".json", ".pdf", ".zip"}
    ):
        return None
    return normalized


def fetch_url(
    url: str,
    timeout: float,
    user_agent: str,
    ignore_ssl_errors: bool = False,
) -> tuple[int, str, bytes]:
    request = Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        },
    )
    context = ssl._create_unverified_context() if ignore_ssl_errors else None
    with urlopen(request, timeout=timeout, context=context) as response:
        status = int(getattr(response, "status", 200))
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        body = response.read()
        content_encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if content_encoding in {"gzip", "x-gzip"}:
        body = gzip.decompress(body)
    elif content_encoding == "deflate":
        body = zlib.decompress(body)
    return status, content_type, body


def discover_sitemaps(
    source_url: str,
    timeout: float,
    user_agent: str,
    ignore_ssl_errors: bool = False,
) -> list[str]:
    parsed = urlparse(source_url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    candidates = {
        canonicalize_url(f"{root}/sitemap.xml"),
        canonicalize_url(f"{root}/sitemap_index.xml"),
    }

    robots_url = canonicalize_url(f"{root}/robots.txt")
    try:
        status, _, body = fetch_url(
            robots_url,
            timeout=timeout,
            user_agent=user_agent,
            ignore_ssl_errors=ignore_ssl_errors,
        )
        if status < 400:
            for line in body.decode("utf-8", errors="ignore").splitlines():
                if not line.lower().startswith("sitemap:"):
                    continue
                sitemap = line.split(":", 1)[1].strip()
                if sitemap:
                    candidates.add(canonicalize_url(urljoin(f"{root}/", sitemap)))
    except (HTTPError, URLError, TimeoutError, ValueError):
        pass
    return sorted(candidates)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_sitemap_document(sitemap_url: str, body: bytes) -> tuple[list[str], list[str]]:
    try:
        xml_bytes = gzip.decompress(body) if sitemap_url.endswith(".gz") else body
    except OSError:
        xml_bytes = body
    root = ET.fromstring(xml_bytes)
    root_name = _local_name(root.tag)
    locs = [
        (element.text or "").strip()
        for element in root.iter()
        if _local_name(element.tag) == "loc" and (element.text or "").strip()
    ]
    if root_name == "sitemapindex":
        return locs, []
    return [], locs


def expand_sitemaps(
    seed_sitemaps: list[str],
    timeout: float,
    user_agent: str,
    max_sitemaps: int,
    max_pages: int,
    source_url: str,
    ignore_ssl_errors: bool = False,
) -> tuple[list[str], list[str]]:
    queue: deque[str] = deque(seed_sitemaps)
    visited_sitemaps: set[str] = set()
    pages: set[str] = set()

    while queue and len(visited_sitemaps) < max_sitemaps and len(pages) < max_pages:
        sitemap_url = canonicalize_url(queue.popleft())
        if sitemap_url in visited_sitemaps:
            continue
        visited_sitemaps.add(sitemap_url)

        try:
            status, _, body = fetch_url(
                sitemap_url,
                timeout=timeout,
                user_agent=user_agent,
                ignore_ssl_errors=ignore_ssl_errors,
            )
        except (HTTPError, URLError, TimeoutError, ValueError):
            continue
        if status >= 400:
            continue

        try:
            nested_sitemaps, page_urls = parse_sitemap_document(sitemap_url, body)
        except ET.ParseError:
            continue

        for nested in nested_sitemaps:
            normalized = canonicalize_url(nested)
            if normalized not in visited_sitemaps:
                queue.append(normalized)

        for page_url in page_urls:
            normalized = canonicalize_url(page_url)
            if not is_allowed_page_url(normalized, source_url):
                continue
            pages.add(normalized)
            if len(pages) >= max_pages:
                break

    return sorted(visited_sitemaps), sorted(pages)


def classify_asset(candidate: Candidate, normalized_url: str) -> str:
    parsed = urlparse(normalized_url)
    ext = Path(parsed.path.lower()).suffix
    filename = Path(parsed.path.lower()).name
    tag = candidate.tag
    attr = candidate.attr
    rel = candidate.attrs.get("rel", "").lower()
    as_hint = candidate.attrs.get("as", "").lower()

    if "icon" in rel or any(token in filename for token in ("favicon", "apple-touch-icon", "mask-icon")):
        return "icon"
    if as_hint == "style":
        return "stylesheet"
    if tag == "link" and ("stylesheet" in rel or ext == ".css"):
        return "stylesheet"
    if ext == ".css":
        return "stylesheet"
    if as_hint == "image":
        return "image"
    if as_hint == "font" or ext in FONT_EXTENSIONS:
        return "font"
    if as_hint == "script":
        return "script"
    if tag == "script" or ext in SCRIPT_EXTENSIONS:
        return "script"
    if tag in {"img", "source", "picture"} and ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in IMAGE_EXTENSIONS or tag in {"img", "picture"}:
        return "image"
    if ext in MEDIA_EXTENSIONS or tag in {"video", "audio"}:
        return "media"
    if attr in {"css-url", "css-import"} and ext in FONT_EXTENSIONS:
        return "font"
    if attr in {"css-url", "css-import"} and ext in IMAGE_EXTENSIONS:
        return "image"
    return "other"


def is_allowed_page_url(page_url: str, source_url: str) -> bool:
    source = urlparse(source_url)
    target = urlparse(page_url)
    if target.scheme not in {"http", "https"}:
        return False

    source_host = source.netloc.lower()
    target_host = target.netloc.lower()
    if source_host == target_host:
        return True

    source_apex = source_host[4:] if source_host.startswith("www.") else source_host
    target_apex = target_host[4:] if target_host.startswith("www.") else target_host
    if ":" in source_apex or ":" in target_apex:
        return False
    return target_apex == source_apex or target_apex.endswith(f".{source_apex}")


def crawl_page(
    page_url: str,
    timeout: float,
    user_agent: str,
    ignore_ssl_errors: bool = False,
) -> dict[str, Any]:
    try:
        status, content_type, body = fetch_url(
            page_url,
            timeout=timeout,
            user_agent=user_agent,
            ignore_ssl_errors=ignore_ssl_errors,
        )
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        return {
            "url": page_url,
            "status": None,
            "content_type": "",
            "error": str(exc),
            "candidates": [],
            "page_links": [],
        }

    result: dict[str, Any] = {
        "url": page_url,
        "status": status,
        "content_type": content_type,
        "error": None,
        "candidates": [],
        "page_links": [],
    }

    if status >= 400:
        result["error"] = f"HTTP {status}"
        return result
    if "html" not in content_type and not page_url.endswith((".html", "/")):
        return result

    parser = AssetParser()
    html_text = body.decode("utf-8", errors="ignore")
    try:
        parser.feed(html_text)
        parser.close()
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"HTML parser error: {exc}"
        return result

    records: list[dict[str, Any]] = []
    for candidate in parser.candidates:
        normalized = normalize_asset_url(page_url, candidate.raw_url)
        if not normalized:
            continue
        records.append(
            {
                "url": normalized,
                "type": classify_asset(candidate, normalized),
                "source": candidate.source,
                "tag": candidate.tag,
                "attr": candidate.attr,
            }
        )
    result["candidates"] = records
    page_links = []
    seen_links: set[str] = set()
    for raw_link in parser.page_links:
        normalized = normalize_page_url(page_url, raw_link)
        if not normalized or normalized in seen_links:
            continue
        seen_links.add(normalized)
        page_links.append(normalized)
    result["page_links"] = page_links
    return result


def crawl_stylesheet(
    css_url: str,
    timeout: float,
    user_agent: str,
    ignore_ssl_errors: bool = False,
) -> list[dict[str, str]]:
    try:
        status, content_type, body = fetch_url(
            css_url,
            timeout=timeout,
            user_agent=user_agent,
            ignore_ssl_errors=ignore_ssl_errors,
        )
    except (HTTPError, URLError, TimeoutError, ValueError):
        return []
    if status >= 400:
        return []
    if "css" not in content_type and not css_url.endswith(".css"):
        return []

    css_text = body.decode("utf-8", errors="ignore")
    results: list[dict[str, str]] = []
    for ref in extract_css_urls(css_text):
        normalized = normalize_asset_url(css_url, ref)
        if not normalized:
            continue
        ext = Path(urlparse(normalized).path.lower()).suffix
        asset_type = "font" if ext in FONT_EXTENSIONS else "image" if ext in IMAGE_EXTENSIONS else "other"
        results.append(
            {
                "url": normalized,
                "type": asset_type,
                "source": "css_file",
                "source_url": css_url,
            }
        )
    return results


def slugify_page_identifier(page_url: str) -> str:
    parsed = urlparse(page_url)
    raw = f"{parsed.netloc}{parsed.path or '/'}"
    if parsed.query:
        raw += f"?{parsed.query}"
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", raw).strip("-") or "page"


def scroll_page_for_capture(page: Any) -> None:
    previous_height = -1
    stable_rounds = 0
    for _ in range(12):
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(400)
        current_height = int(
            page.evaluate(
                "() => Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)"
            )
        )
        if current_height == previous_height:
            stable_rounds += 1
        else:
            stable_rounds = 0
        previous_height = current_height
        if stable_rounds >= 2:
            break
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(250)


PLAYWRIGHT_VIEWPORTS = (
    {
        "name": "desktop",
        "viewport": {"width": 1440, "height": 1024},
        "is_mobile": False,
        "has_touch": False,
        "device_scale_factor": 1,
    },
    {
        "name": "mobile",
        "viewport": {"width": 390, "height": 844},
        "is_mobile": True,
        "has_touch": True,
        "device_scale_factor": 2,
    },
)


def capture_playwright_data(
    page_urls: list[str],
    max_pages: int,
    timeout_ms: int,
    output_dir: Path | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]], str | None]:
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], [], (
            "Playwright not installed. Install with: "
            "python -m pip install playwright && python -m playwright install chromium"
        )

    captured: list[dict[str, str]] = []
    rendered_pages: list[dict[str, str]] = []
    rendered_dir = output_dir / "rendered-pages" if output_dir is not None else None
    if rendered_dir is not None:
        rendered_dir.mkdir(parents=True, exist_ok=True)
    mapping = {
        "image": "image",
        "stylesheet": "stylesheet",
        "font": "font",
        "script": "script",
        "media": "media",
    }

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        contexts = {
            config["name"]: browser.new_context(
                ignore_https_errors=True,
                viewport=config["viewport"],
                is_mobile=config["is_mobile"],
                has_touch=config["has_touch"],
                device_scale_factor=config["device_scale_factor"],
            )
            for config in PLAYWRIGHT_VIEWPORTS
        }
        try:
            for index, page_url in enumerate(page_urls[:max_pages], start=1):
                for config in PLAYWRIGHT_VIEWPORTS:
                    viewport_name = config["name"]
                    context = contexts[viewport_name]
                    page = context.new_page()
                    seen: set[tuple[str, str]] = set()

                    def on_response(response: Any) -> None:
                        resource_type = response.request.resource_type
                        mapped = mapping.get(resource_type)
                        if not mapped:
                            return
                        normalized = canonicalize_url(response.url)
                        key = (normalized, mapped)
                        if key in seen:
                            return
                        seen.add(key)
                        captured.append(
                            {
                                "url": normalized,
                                "type": mapped,
                                "source": "playwright_network",
                                "source_url": page_url,
                            }
                        )

                    page.on("response", on_response)
                    try:
                        page.goto(page_url, wait_until="load", timeout=timeout_ms)
                        scroll_page_for_capture(page)
                        rendered_html = page.content()
                        if rendered_dir is not None:
                            html_path = rendered_dir / (
                                f"{index:03d}-{viewport_name}-{slugify_page_identifier(page_url)}.html"
                            )
                            html_path.write_text(rendered_html, encoding="utf-8")
                            rendered_pages.append(
                                {
                                    "url": canonicalize_url(page_url),
                                    "viewport": viewport_name,
                                    "html_path": str(html_path.resolve()),
                                    "html_rel_path": html_path.relative_to(output_dir).as_posix()
                                    if output_dir is not None
                                    else html_path.name,
                                }
                            )
                    except PlaywrightTimeoutError:
                        pass
                    finally:
                        page.close()
        finally:
            for context in contexts.values():
                context.close()
            browser.close()

    return captured, rendered_pages, None


def render_markdown_summary(inventory: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# Asset Inventory Summary")
    lines.append("")
    lines.append(f"- Source URL: `{inventory['source_url']}`")
    lines.append(f"- Generated at: `{inventory['generated_at']}`")
    lines.append(f"- Pages scanned: `{inventory['stats']['pages_scanned']}`")
    lines.append(f"- Assets discovered: `{inventory['stats']['total_assets']}`")
    lines.append("")
    lines.append("## Asset counts by type")
    lines.append("")
    lines.append("| Type | Count |")
    lines.append("|---|---:|")
    for asset_type, count in sorted(inventory["stats"]["by_type"].items()):
        lines.append(f"| `{asset_type}` | {count} |")
    lines.append("")
    lines.append("## Crawl errors")
    lines.append("")
    errors = [page for page in inventory["pages"] if page.get("error")]
    if not errors:
        lines.append("No page crawl errors.")
    else:
        for item in errors[:50]:
            lines.append(f"- `{item['url']}` -> {item['error']}")
        if len(errors) > 50:
            lines.append(f"- ... {len(errors) - 50} more errors")
    lines.append("")
    lines.append("## Top assets by occurrences")
    lines.append("")
    lines.append("| Asset URL | Type(s) | Occurrences |")
    lines.append("|---|---|---:|")
    top_assets = sorted(
        inventory["assets"], key=lambda item: item.get("occurrences", 0), reverse=True
    )[:30]
    for asset in top_assets:
        lines.append(
            f"| `{asset['url']}` | {', '.join(asset['types'])} | {asset['occurrences']} |"
        )
    lines.append("")
    return "\n".join(lines)


def default_output_dir(source_url: str) -> Path:
    skill_root = Path(__file__).resolve().parents[1]
    domain = re.sub(r"[^a-zA-Z0-9.-]+", "-", urlparse(source_url).netloc).strip("-") or "site"
    return skill_root / "assets" / "inventory" / domain


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inventory branding assets using sitemap crawl and page extraction."
    )
    parser.add_argument("url", help="Source website URL, for example https://example.com")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Output directory for inventory files (default: assets/inventory/<domain>)",
    )
    parser.add_argument("--max-pages", type=int, default=300, help="Maximum pages to crawl")
    parser.add_argument("--max-sitemaps", type=int, default=80, help="Maximum sitemap files to scan")
    parser.add_argument("--max-workers", type=int, default=16, help="Concurrent crawl workers")
    parser.add_argument("--timeout", type=float, default=15.0, help="HTTP timeout in seconds")
    parser.add_argument(
        "--user-agent",
        default="website-branding-extractor/1.0 (+https://local-agent)",
        help="HTTP User-Agent header",
    )
    parser.add_argument(
        "--use-playwright",
        action="store_true",
        help="Enable runtime asset capture with Playwright",
    )
    parser.add_argument(
        "--playwright-pages",
        type=int,
        default=12,
        help="Maximum pages to visit with Playwright when enabled",
    )
    parser.add_argument(
        "--playwright-timeout-ms",
        type=int,
        default=30000,
        help="Page timeout in milliseconds for Playwright",
    )
    parser.add_argument(
        "--ignore-ssl-errors",
        action="store_true",
        help="Ignore TLS certificate validation errors for broken staging/live certs",
    )
    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()

    source_url = canonicalize_url(args.url)
    root_netloc = urlparse(source_url).netloc
    output_dir = args.output_dir or default_output_dir(source_url)
    output_dir.mkdir(parents=True, exist_ok=True)

    seed_sitemaps = discover_sitemaps(
        source_url,
        timeout=args.timeout,
        user_agent=args.user_agent,
        ignore_ssl_errors=args.ignore_ssl_errors,
    )
    visited_sitemaps, page_urls = expand_sitemaps(
        seed_sitemaps,
        timeout=args.timeout,
        user_agent=args.user_agent,
        max_sitemaps=args.max_sitemaps,
        max_pages=args.max_pages,
        source_url=source_url,
        ignore_ssl_errors=args.ignore_ssl_errors,
    )

    page_results: list[dict[str, Any]] = []
    assets_index: dict[str, dict[str, Any]] = {}
    stylesheets: set[str] = set()
    scheduled_pages: set[str] = set()
    pending_pages: deque[str] = deque()
    crawled_pages: set[str] = set()

    def schedule_page(page_url: str) -> None:
        normalized = canonicalize_url(page_url)
        if normalized in scheduled_pages or normalized in crawled_pages:
            return
        if not is_allowed_page_url(normalized, source_url):
            return
        if len(scheduled_pages) >= args.max_pages:
            return
        scheduled_pages.add(normalized)
        pending_pages.append(normalized)

    schedule_page(source_url)
    for page_url in page_urls:
        schedule_page(page_url)

    while pending_pages and len(crawled_pages) < args.max_pages:
        batch: list[str] = []
        while pending_pages and len(batch) < args.max_workers and len(crawled_pages) + len(batch) < args.max_pages:
            batch.append(pending_pages.popleft())

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as executor:
            futures = [
                executor.submit(
                    crawl_page,
                    page_url,
                    args.timeout,
                    args.user_agent,
                    args.ignore_ssl_errors,
                )
                for page_url in batch
            ]
            for future in concurrent.futures.as_completed(futures):
                result = future.result()
                crawled_pages.add(result["url"])
                page_results.append(
                    {
                        "url": result["url"],
                        "status": result["status"],
                        "content_type": result["content_type"],
                        "error": result["error"],
                        "asset_candidates": len(result["candidates"]),
                        "discovered_links": len(result.get("page_links", [])),
                    }
                )
                for item in result["candidates"]:
                    key = item["url"]
                    entry = assets_index.setdefault(
                        key,
                        {
                            "url": key,
                            "types": set(),
                            "found_on": set(),
                            "sources": set(),
                            "occurrences": 0,
                        },
                    )
                    entry["types"].add(item["type"])
                    entry["found_on"].add(result["url"])
                    entry["sources"].add(item["source"])
                    entry["occurrences"] += 1
                    if item["type"] == "stylesheet":
                        stylesheets.add(item["url"])
                for page_link in result.get("page_links", []):
                    schedule_page(page_link)

    stylesheet_refs: list[dict[str, str]] = []
    crawled_stylesheets: set[str] = set()
    stylesheets.update(
        extract_stylesheet_urls_from_assets(
            [
                {"url": item["url"], "types": item["types"]}
                for item in assets_index.values()
            ]
        )
    )
    if stylesheets:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as executor:
            futures = [
                executor.submit(
                    crawl_stylesheet,
                    url,
                    args.timeout,
                    args.user_agent,
                    args.ignore_ssl_errors,
                )
                for url in sorted(stylesheets)
            ]
            for future in concurrent.futures.as_completed(futures):
                stylesheet_refs.extend(future.result())
        crawled_stylesheets.update(stylesheets)

    for item in stylesheet_refs:
        key = item["url"]
        entry = assets_index.setdefault(
            key,
            {
                "url": key,
                "types": set(),
                "found_on": set(),
                "sources": set(),
                "occurrences": 0,
            },
        )
        entry["types"].add(item["type"])
        entry["found_on"].add(item["source_url"])
        entry["sources"].add(item["source"])
        entry["occurrences"] += 1

    playwright_warning = None
    rendered_pages: list[dict[str, str]] = []
    if args.use_playwright and crawled_pages:
        playwright_assets, rendered_pages, playwright_warning = capture_playwright_data(
            page_urls=sorted(crawled_pages),
            max_pages=args.playwright_pages,
            timeout_ms=args.playwright_timeout_ms,
            output_dir=output_dir,
        )
        for item in playwright_assets:
            key = item["url"]
            entry = assets_index.setdefault(
                key,
                {
                    "url": key,
                    "types": set(),
                    "found_on": set(),
                    "sources": set(),
                    "occurrences": 0,
                },
            )
            entry["types"].add(item["type"])
            entry["found_on"].add(item["source_url"])
            entry["sources"].add(item["source"])
            entry["occurrences"] += 1

        additional_stylesheets = extract_stylesheet_urls_from_assets(
            [
                {"url": item["url"], "types": item["types"]}
                for item in assets_index.values()
            ]
        ) - crawled_stylesheets
        if additional_stylesheets:
            additional_stylesheet_refs: list[dict[str, str]] = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as executor:
                futures = [
                    executor.submit(
                        crawl_stylesheet,
                        url,
                        args.timeout,
                        args.user_agent,
                        args.ignore_ssl_errors,
                    )
                    for url in sorted(additional_stylesheets)
                ]
                for future in concurrent.futures.as_completed(futures):
                    additional_stylesheet_refs.extend(future.result())
            crawled_stylesheets.update(additional_stylesheets)

            for item in additional_stylesheet_refs:
                key = item["url"]
                entry = assets_index.setdefault(
                    key,
                    {
                        "url": key,
                        "types": set(),
                        "found_on": set(),
                        "sources": set(),
                        "occurrences": 0,
                    },
                )
                entry["types"].add(item["type"])
                entry["found_on"].add(item["source_url"])
                entry["sources"].add(item["source"])
                entry["occurrences"] += 1

    assets = sorted(
        (
            {
                "url": item["url"],
                "types": sorted(item["types"]),
                "found_on": sorted(item["found_on"]),
                "sources": sorted(item["sources"]),
                "occurrences": item["occurrences"],
            }
            for item in assets_index.values()
        ),
        key=lambda entry: (entry["types"][0] if entry["types"] else "other", entry["url"]),
    )

    by_type_counter: Counter[str] = Counter()
    for asset in assets:
        for asset_type in asset["types"]:
            by_type_counter[asset_type] += 1

    inventory: dict[str, Any] = {
        "source_url": source_url,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sitemaps": visited_sitemaps,
        "pages": sorted(page_results, key=lambda item: item["url"]),
        "assets": assets,
        "stats": {
            "pages_scanned": len(crawled_pages),
            "total_assets": len(assets),
            "by_type": dict(sorted(by_type_counter.items())),
        },
        "rendered_pages": rendered_pages,
        "warnings": [msg for msg in [playwright_warning] if msg],
    }

    inventory_json = output_dir / "asset_inventory.json"
    inventory_md = output_dir / "asset_inventory.md"
    pages_txt = output_dir / "page_urls.txt"

    inventory_json.write_text(json.dumps(inventory, indent=2, ensure_ascii=True), encoding="utf-8")
    inventory_md.write_text(render_markdown_summary(inventory), encoding="utf-8")
    pages_txt.write_text("\n".join(sorted(crawled_pages)) + "\n", encoding="utf-8")

    print(f"[ok] Inventory written to: {inventory_json}")
    print(f"[ok] Summary written to:   {inventory_md}")
    print(f"[ok] Pages list written to:{pages_txt}")
    print(f"[info] Total assets: {inventory['stats']['total_assets']}")
    if inventory["warnings"]:
        for warning in inventory["warnings"]:
            print(f"[warn] {warning}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
