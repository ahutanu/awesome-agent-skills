#!/usr/bin/env python3
"""Generate deployable, editable static templates from downloaded branding assets."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shutil
import ssl
import sys
import zlib
from collections import Counter
from datetime import datetime, timezone
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urljoin, urlparse, urlunparse
from urllib.request import Request, urlopen

CSS_URL_RE = re.compile(r"url\((.*?)\)", re.IGNORECASE | re.DOTALL)
CSS_IMPORT_RE = re.compile(
    r"@import\s+(?:url\((.*?)\)|([\"'])(.*?)\2)",
    re.IGNORECASE | re.DOTALL,
)
CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
MAIN_BLOCK_RE = re.compile(r"(<main\b[^>]*>)(.*?)(</main>)", re.IGNORECASE | re.DOTALL)
COLOR_RE = re.compile(
    r"(#[0-9a-fA-F]{3,8}\b|rgba?\([^)]+\)|hsla?\([^)]+\))",
    re.IGNORECASE,
)
FONT_FAMILY_RE = re.compile(r"font-family\s*:\s*([^;}{]+);", re.IGNORECASE)
SCRIPT_EXTENSIONS = {".js", ".mjs", ".cjs"}
RESPONSIVE_BREAKPOINT = 767
REMOTE_URL_PATTERN = r"((?:(?:https?:)?//)[^\"']+)"
SCRIPT_REMOTE_PATTERNS = [
    re.compile(r'import\s*\(\s*["\']' + REMOTE_URL_PATTERN + r'["\']\s*\)', re.IGNORECASE),
    re.compile(r'import\s+.*?\s+from\s+["\']' + REMOTE_URL_PATTERN + r'["\']', re.IGNORECASE | re.DOTALL),
    re.compile(r'importScripts\(\s*["\']' + REMOTE_URL_PATTERN + r'["\']', re.IGNORECASE),
    re.compile(r'fetch\s*\(\s*["\']' + REMOTE_URL_PATTERN + r'["\']', re.IGNORECASE),
    re.compile(r'\burl\s*:\s*["\']' + REMOTE_URL_PATTERN + r'["\']', re.IGNORECASE),
    re.compile(r'\.open\(\s*["\'][A-Z]+["\']\s*,\s*["\']' + REMOTE_URL_PATTERN + r'["\']', re.IGNORECASE),
    re.compile(r'\$\.(?:get|post|getJSON)\s*\(\s*["\']' + REMOTE_URL_PATTERN + r'["\']', re.IGNORECASE),
    re.compile(r'\$\.(?:ajax)\s*\(\s*\{.*?\burl\s*:\s*["\']' + REMOTE_URL_PATTERN + r'["\']', re.IGNORECASE | re.DOTALL),
]
SCRIPT_LOCAL_PATTERNS = [
    re.compile(r'import\s*\(\s*["\']([^"\']+)["\']\s*\)', re.IGNORECASE),
    re.compile(r'import\s+.*?\s+from\s+["\']([^"\']+)["\']', re.IGNORECASE | re.DOTALL),
    re.compile(r'importScripts\(\s*["\']([^"\']+)["\']', re.IGNORECASE),
]
IGNORED_REFERENCE_PREFIXES = ("data:", "javascript:", "mailto:", "tel:", "#", "about:")
NON_ESSENTIAL_LOCAL_SCRIPT_PATTERNS = [
    re.compile(r"(^|/)assets/widget\.intercom\.io/", re.IGNORECASE),
    re.compile(r"(^|/)assets/snap\.licdn\.com/", re.IGNORECASE),
    re.compile(r"(^|/)assets/connect\.facebook\.net/", re.IGNORECASE),
    re.compile(r"(^|/)assets/www\.redditstatic\.com/", re.IGNORECASE),
    re.compile(r"(^|/)assets/static\.ads-twitter\.com/", re.IGNORECASE),
    re.compile(r"(^|/)assets/s3-us-west-2\.amazonaws\.com/b2bjsstore/", re.IGNORECASE),
    re.compile(r"(^|/)assets/[^/]*posthog[^/]*/", re.IGNORECASE),
    re.compile(r"(^|/)assets/www\.google-analytics\.com/", re.IGNORECASE),
    re.compile(r"(^|/)assets/www\.googletagmanager\.com/", re.IGNORECASE),
    re.compile(r"(^|/)assets/cdn\.tolt\.io/", re.IGNORECASE),
    re.compile(r"(^|/)assets/[^/]*optimonk[^/]*/", re.IGNORECASE),
    re.compile(r"(^|/)assets/events\.framer\.com/", re.IGNORECASE),
    re.compile(r"/\.netlify/scripts/rum(?:[./]|$)", re.IGNORECASE),
]
STATIC_SCRIPT_STUBS = {
    "__stubs__/framer-edit-init.mjs": (
        "export function createEditorBar() {\n"
        "  return function FramerEditorBarStub() {\n"
        "    return null;\n"
        "  };\n"
        "}\n"
        "export default createEditorBar;\n"
    )
}
SCRIPT_REMOTE_REWRITE_RULES = [
    (
        re.compile(r"https?://framer\.com/edit/init\.mjs", re.IGNORECASE),
        "__stubs__/framer-edit-init.mjs",
    ),
]
STATIC_SAFE_LINK_RELS = {
    "stylesheet",
    "icon",
    "apple-touch-icon",
    "mask-icon",
    "manifest",
    "canonical",
    "alternate",
}
SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
NOSCRIPT_BLOCK_RE = re.compile(r"<noscript\b[^>]*>.*?</noscript\s*>", re.IGNORECASE | re.DOTALL)
LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
IFRAME_TAG_RE = re.compile(r"<iframe\b[^>]*>.*?</iframe\s*>|<iframe\b[^>]*>", re.IGNORECASE | re.DOTALL)
TAG_ATTR_RE = re.compile(
    r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(".*?"|\'.*?\'|[^\s>]+)',
    re.DOTALL,
)


def is_remote_reference(value: str) -> bool:
    lowered = value.strip().lower()
    return lowered.startswith(("http://", "https://", "//"))


def is_non_essential_local_script(script_src: str) -> bool:
    normalized = script_src.strip().lower()
    return any(pattern.search(normalized) for pattern in NON_ESSENTIAL_LOCAL_SCRIPT_PATTERNS)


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


def slug_domain(url: str) -> str:
    return re.sub(r"[^a-zA-Z0-9.-]+", "-", urlparse(url).netloc).strip("-") or "site"


def fetch_html(
    url: str,
    timeout: float,
    user_agent: str,
    ignore_ssl_errors: bool = False,
) -> str:
    request = Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,*/*",
            "Accept-Encoding": "identity",
        },
    )
    context = ssl._create_unverified_context() if ignore_ssl_errors else None
    with urlopen(request, timeout=timeout, context=context) as response:
        body = response.read()
        content_encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if content_encoding in {"gzip", "x-gzip"}:
        body = gzip.decompress(body)
    elif content_encoding == "deflate":
        body = zlib.decompress(body)
    return body.decode("utf-8", errors="ignore")


def resolve_reference(
    value: str,
    page_url: str,
    absolute_map: dict[str, str],
    path_map: dict[str, str],
) -> str | None:
    stripped = value.strip()
    if not stripped:
        return None
    if stripped.lower().startswith(("data:", "javascript:", "mailto:", "tel:", "#")):
        return None

    absolute = canonicalize_url(urljoin(page_url, stripped))
    if absolute in absolute_map:
        return absolute_map[absolute]

    parsed = urlparse(absolute)
    path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    if path_with_query in path_map:
        return path_map[path_with_query]
    if parsed.path in path_map:
        return path_map[parsed.path]
    return None


def rewrite_css_urls(
    css_text: str,
    page_url: str,
    absolute_map: dict[str, str],
    path_map: dict[str, str],
) -> str:
    def replace(match: re.Match[str]) -> str:
        raw = match.group(1).strip().strip("\"'")
        replacement = resolve_reference(raw, page_url, absolute_map, path_map)
        if not replacement:
            return match.group(0)
        return f'url("{replacement}")'

    css_text = CSS_URL_RE.sub(replace, css_text)

    def replace_import(match: re.Match[str]) -> str:
        raw = (match.group(1) or match.group(3) or "").strip().strip("\"'")
        replacement = resolve_reference(raw, page_url, absolute_map, path_map)
        if not replacement:
            return match.group(0)
        return f'@import url("{replacement}")'

    return CSS_IMPORT_RE.sub(replace_import, css_text)


class URLRewriter(HTMLParser):
    """Rewrites URL-bearing attributes using local bundle mappings."""

    URL_ATTRS = {"src", "href", "poster", "data-src", "data-href", "data-background"}

    def __init__(
        self,
        page_url: str,
        absolute_map: dict[str, str],
        path_map: dict[str, str],
    ) -> None:
        super().__init__(convert_charrefs=False)
        self.page_url = page_url
        self.absolute_map = absolute_map
        self.path_map = path_map
        self.parts: list[str] = []
        self._inside_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(self._render_tag(tag, attrs, self_closing=False))
        if tag.lower() == "style":
            self._inside_style = True

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(self._render_tag(tag, attrs, self_closing=True))

    def handle_endtag(self, tag: str) -> None:
        self.parts.append(f"</{tag}>")
        if tag.lower() == "style":
            self._inside_style = False

    def handle_data(self, data: str) -> None:
        if self._inside_style:
            data = rewrite_css_urls(
                data,
                page_url=self.page_url,
                absolute_map=self.absolute_map,
                path_map=self.path_map,
            )
        self.parts.append(data)

    def handle_comment(self, data: str) -> None:
        self.parts.append(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        self.parts.append(f"<!{decl}>")

    def handle_entityref(self, name: str) -> None:
        self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.parts.append(f"&#{name};")

    def _render_tag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        self_closing: bool,
    ) -> str:
        rewritten: list[tuple[str, str | None]] = []
        for key, value in attrs:
            if value is None:
                rewritten.append((key, value))
                continue

            key_lower = key.lower()
            new_value = value

            if key_lower in self.URL_ATTRS:
                resolved = resolve_reference(value, self.page_url, self.absolute_map, self.path_map)
                if resolved:
                    new_value = resolved
            elif key_lower == "srcset":
                new_value = self._rewrite_srcset(value)
            elif key_lower == "style":
                new_value = rewrite_css_urls(
                    value,
                    page_url=self.page_url,
                    absolute_map=self.absolute_map,
                    path_map=self.path_map,
                )

            rewritten.append((key, new_value))

        chunks = [f"<{tag}"]
        for key, value in rewritten:
            if value is None:
                chunks.append(f" {key}")
            else:
                chunks.append(f' {key}="{escape(value, quote=True)}"')
        chunks.append("/>" if self_closing else ">")
        return "".join(chunks)

    def _rewrite_srcset(self, srcset: str) -> str:
        segments = []
        for candidate in srcset.split(","):
            chunk = candidate.strip()
            if not chunk:
                continue
            url_part, descriptor = (chunk.split(" ", 1) + [""])[:2]
            resolved = resolve_reference(
                url_part,
                self.page_url,
                self.absolute_map,
                self.path_map,
            )
            final_url = resolved or url_part
            if descriptor:
                segments.append(f"{final_url} {descriptor.strip()}")
            else:
                segments.append(final_url)
        return ", ".join(segments)

    def result(self) -> str:
        return "".join(self.parts)


class StaticHTMLSanitizer(HTMLParser):
    """Remove executable/runtime-only tags so the bundle is deployable as a static snapshot."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.parts: list[str] = []
        self._skip_tag_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if self._should_drop_tag(tag_lower, attrs):
            self._skip_tag_stack.append(tag_lower)
            return
        if self._skip_tag_stack:
            return
        self.parts.append(self._render_tag(tag, attrs, self_closing=False))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if self._should_drop_tag(tag_lower, attrs) or self._skip_tag_stack:
            return
        self.parts.append(self._render_tag(tag, attrs, self_closing=True))

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if self._skip_tag_stack:
            if self._skip_tag_stack[-1] == tag_lower:
                self._skip_tag_stack.pop()
            return
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self._skip_tag_stack:
            self.parts.append(data)

    def handle_comment(self, data: str) -> None:
        if not self._skip_tag_stack:
            self.parts.append(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        if not self._skip_tag_stack:
            self.parts.append(f"<!{decl}>")

    def handle_entityref(self, name: str) -> None:
        if not self._skip_tag_stack:
            self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if not self._skip_tag_stack:
            self.parts.append(f"&#{name};")

    def result(self) -> str:
        return "".join(self.parts)

    def _should_drop_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if tag in {"script", "noscript"}:
            return True
        if tag != "link":
            return False

        attrs_map = {key.lower(): value or "" for key, value in attrs if key}
        rel_tokens = {token.strip().lower() for token in attrs_map.get("rel", "").split() if token.strip()}
        as_hint = attrs_map.get("as", "").strip().lower()
        if "modulepreload" in rel_tokens or "preconnect" in rel_tokens or "dns-prefetch" in rel_tokens or "prefetch" in rel_tokens:
            return True
        if "preload" in rel_tokens and as_hint in {"script", "fetch", "document"}:
            return True
        if rel_tokens and rel_tokens.isdisjoint(STATIC_SAFE_LINK_RELS | {"preload"}):
            return True
        return False

    def _render_tag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        self_closing: bool,
    ) -> str:
        chunks = [f"<{tag}"]
        for key, value in attrs:
            if value is None:
                chunks.append(f" {key}")
            else:
                chunks.append(f' {key}="{escape(value, quote=True)}"')
        chunks.append("/>" if self_closing else ">")
        return "".join(chunks)


class RemoteReferenceParser(HTMLParser):
    """Collect remaining remote and unresolved-local asset references from generated HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.remote_refs: list[dict[str, str]] = []
        self.local_refs: list[dict[str, str]] = []
        self._in_style = False
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_tag(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_tag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style":
            self._in_style = False
        if tag.lower() == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            for ref in extract_remote_css_references(data):
                self.remote_refs.append({"context": "inline-style", "url": ref})
            for ref in extract_local_css_references(data):
                self.local_refs.append({"context": "inline-style", "url": ref})
        if self._in_script:
            for ref in extract_remote_script_references(data):
                self.remote_refs.append({"context": "inline-script", "url": ref})

    def _handle_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attrs_map = {key.lower(): value or "" for key, value in attrs if key}
        if tag_lower == "style":
            self._in_style = True
        if tag_lower == "script":
            self._in_script = True

        def record(attr_name: str) -> None:
            value = attrs_map.get(attr_name, "")
            if is_remote_reference(value):
                self.remote_refs.append(
                    {
                        "context": f"{tag_lower}[{attr_name}]",
                        "url": value,
                    }
                )
            elif value and not value.lower().startswith(IGNORED_REFERENCE_PREFIXES):
                self.local_refs.append(
                    {
                        "context": f"{tag_lower}[{attr_name}]",
                        "url": value,
                    }
                )

        if tag_lower in {"img", "script", "iframe", "audio", "video", "source", "embed"}:
            record("src")
        if tag_lower == "video":
            record("poster")
        if tag_lower == "object":
            record("data")
        if tag_lower == "link":
            rel = attrs_map.get("rel", "").lower()
            as_hint = attrs_map.get("as", "").lower()
            if any(token in rel for token in ("stylesheet", "icon", "manifest", "preload", "prefetch")) or as_hint in {"style", "font", "image", "script"}:
                record("href")

        style_value = attrs_map.get("style", "")
        if style_value:
            for ref in extract_remote_css_references(style_value):
                self.remote_refs.append({"context": f"{tag_lower}[style]", "url": ref})
            for ref in extract_local_css_references(style_value):
                self.local_refs.append({"context": f"{tag_lower}[style]", "url": ref})

        srcset = attrs_map.get("srcset", "")
        if srcset:
            for part in srcset.split(","):
                url_part = part.strip().split(" ", 1)[0]
                if is_remote_reference(url_part):
                    self.remote_refs.append({"context": f"{tag_lower}[srcset]", "url": url_part})
                elif url_part and not url_part.lower().startswith(IGNORED_REFERENCE_PREFIXES):
                    self.local_refs.append({"context": f"{tag_lower}[srcset]", "url": url_part})


def extract_brand_tokens(css_files: list[Path]) -> tuple[list[str], list[str]]:
    color_counts: Counter[str] = Counter()
    font_counts: Counter[str] = Counter()

    for file_path in css_files:
        if not file_path.exists():
            continue
        text = file_path.read_text(encoding="utf-8", errors="ignore")
        for match in COLOR_RE.findall(text):
            normalized = " ".join(match.strip().split())
            if len(normalized) <= 40:
                color_counts[normalized] += 1
        for match in FONT_FAMILY_RE.findall(text):
            normalized = " ".join(match.strip().split())
            if len(normalized) <= 120:
                font_counts[normalized] += 1

    colors = [color for color, _ in color_counts.most_common(10)]
    fonts = [font for font, _ in font_counts.most_common(6)]
    return colors, fonts


def extract_remote_css_references(css_text: str) -> list[str]:
    refs = []
    css_text = CSS_COMMENT_RE.sub("", css_text)
    for regex in (CSS_URL_RE, CSS_IMPORT_RE):
        for match in regex.finditer(css_text):
            value = (match.group(1) or match.group(3) or "").strip().strip("\"'")
            if is_remote_reference(value):
                refs.append(value)
    return refs


def extract_local_css_references(css_text: str) -> list[str]:
    refs = []
    css_text = CSS_COMMENT_RE.sub("", css_text)
    for regex in (CSS_URL_RE, CSS_IMPORT_RE):
        for match in regex.finditer(css_text):
            value = (match.group(1) or match.group(3) or "").strip().strip("\"'")
            if not value or value.lower().startswith(IGNORED_REFERENCE_PREFIXES):
                continue
            if is_remote_reference(value):
                continue
            refs.append(value)
    return refs


def extract_remote_script_references(script_text: str) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for pattern in SCRIPT_REMOTE_PATTERNS:
        for match in pattern.finditer(script_text):
            ref = match.group(1)
            if ref in seen:
                continue
            seen.add(ref)
            refs.append(ref)
    return refs


def extract_local_script_references(script_text: str) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for pattern in SCRIPT_LOCAL_PATTERNS:
        for match in pattern.finditer(script_text):
            ref = match.group(1).strip()
            if not ref or ref.lower().startswith(IGNORED_REFERENCE_PREFIXES):
                continue
            if is_remote_reference(ref):
                continue
            if ref in seen:
                continue
            seen.add(ref)
            refs.append(ref)
    return refs


def ensure_static_script_stubs(output_dir: Path) -> dict[str, Path]:
    created: dict[str, Path] = {}
    assets_root = output_dir / "assets"
    assets_root.mkdir(parents=True, exist_ok=True)
    for relative_path, content in STATIC_SCRIPT_STUBS.items():
        stub_path = assets_root / relative_path
        stub_path.parent.mkdir(parents=True, exist_ok=True)
        if not stub_path.exists() or stub_path.read_text(encoding="utf-8", errors="ignore") != content:
            stub_path.write_text(content, encoding="utf-8")
        created[relative_path] = stub_path
    return created


def rewrite_script_for_static_bundle(
    script_text: str,
    destination: Path,
    stub_paths: dict[str, Path],
) -> str:
    rewritten = script_text
    for pattern, stub_relative_path in SCRIPT_REMOTE_REWRITE_RULES:
        stub_path = stub_paths[stub_relative_path]
        relative_stub_path = Path(os.path.relpath(stub_path, start=destination.parent)).as_posix()
        rewritten = pattern.sub(relative_stub_path, rewritten)
    return rewritten


def rewrite_copied_scripts(
    copied_assets: list[dict[str, Any]],
    output_dir: Path,
) -> None:
    stub_paths = ensure_static_script_stubs(output_dir)
    for item in copied_assets:
        destination = output_dir / item["bundle_path"]
        bundle_suffix = Path(item["bundle_path"]).suffix.lower()
        asset_types = set(item.get("types", []))
        if "script" not in asset_types and bundle_suffix not in SCRIPT_EXTENSIONS:
            continue
        if not destination.exists() or not destination.is_file():
            continue
        original = destination.read_text(encoding="utf-8", errors="ignore")
        rewritten = rewrite_script_for_static_bundle(
            original,
            destination=destination,
            stub_paths=stub_paths,
        )
        if rewritten != original:
            destination.write_text(rewritten, encoding="utf-8")


def sanitize_html_for_static_bundle(html_text: str) -> str:
    def replace_script(match: re.Match[str]) -> str:
        raw_tag = match.group(0)
        attrs: dict[str, str] = {}
        for attr_match in TAG_ATTR_RE.finditer(raw_tag):
            key = attr_match.group(1).lower()
            value = attr_match.group(2).strip().strip("\"'")
            attrs[key] = value

        script_src = attrs.get("src", "").strip()
        if not script_src:
            return ""
        lowered_src = script_src.lower()
        if is_remote_reference(lowered_src):
            return ""
        if lowered_src.startswith(IGNORED_REFERENCE_PREFIXES):
            return ""
        if is_non_essential_local_script(lowered_src):
            return ""
        return raw_tag

    def replace_link(match: re.Match[str]) -> str:
        raw_tag = match.group(0)
        attrs: dict[str, str] = {}
        for attr_match in TAG_ATTR_RE.finditer(raw_tag):
            key = attr_match.group(1).lower()
            value = attr_match.group(2).strip().strip("\"'")
            attrs[key] = value

        rel_tokens = {token.strip().lower() for token in attrs.get("rel", "").split() if token.strip()}
        as_hint = attrs.get("as", "").strip().lower()
        if "modulepreload" in rel_tokens or "preconnect" in rel_tokens or "dns-prefetch" in rel_tokens or "prefetch" in rel_tokens:
            return ""
        if "preload" in rel_tokens and as_hint in {"script", "fetch", "document"}:
            return ""
        if rel_tokens and rel_tokens.isdisjoint(STATIC_SAFE_LINK_RELS | {"preload"}):
            return ""
        return raw_tag

    def replace_iframe(match: re.Match[str]) -> str:
        raw_tag = match.group(0)
        attrs: dict[str, str] = {}
        for attr_match in TAG_ATTR_RE.finditer(raw_tag):
            key = attr_match.group(1).lower()
            value = attr_match.group(2).strip().strip("\"'")
            attrs[key] = value
        src = attrs.get("src", "").strip().lower()
        if src.startswith("about:") or "framer.com/edit" in src:
            return ""
        return raw_tag

    html_text = SCRIPT_BLOCK_RE.sub(replace_script, html_text)
    html_text = NOSCRIPT_BLOCK_RE.sub("", html_text)
    html_text = LINK_TAG_RE.sub(replace_link, html_text)
    html_text = IFRAME_TAG_RE.sub(replace_iframe, html_text)
    return html_text


def load_reference_html(
    reference_page: str,
    inventory: dict[str, Any],
    timeout: float,
    user_agent: str,
    ignore_ssl_errors: bool,
) -> tuple[str, str]:
    variants = load_reference_html_variants(
        reference_page=reference_page,
        inventory=inventory,
        timeout=timeout,
        user_agent=user_agent,
        ignore_ssl_errors=ignore_ssl_errors,
    )
    return variants["desktop"]["html"], variants["desktop"]["source"]


def load_reference_html_variants(
    reference_page: str,
    inventory: dict[str, Any],
    timeout: float,
    user_agent: str,
    ignore_ssl_errors: bool,
) -> dict[str, dict[str, str]]:
    normalized_reference = canonicalize_url(reference_page)
    variants: dict[str, dict[str, str]] = {}

    for item in inventory.get("rendered_pages", []):
        candidate_url = canonicalize_url(item.get("url", ""))
        html_path = item.get("html_path")
        if candidate_url != normalized_reference or not html_path:
            continue
        snapshot_path = Path(html_path)
        if not snapshot_path.exists():
            continue
        viewport = (item.get("viewport") or "desktop").strip().lower() or "desktop"
        variants[viewport] = {
            "html": snapshot_path.read_text(encoding="utf-8", errors="ignore"),
            "source": f"rendered_snapshot:{snapshot_path}",
        }

    if "desktop" not in variants or "mobile" not in variants:
        live_html = fetch_html(
            reference_page,
            timeout=timeout,
            user_agent=user_agent,
            ignore_ssl_errors=ignore_ssl_errors,
        )
        live_source = f"live_fetch:{reference_page}"
        variants.setdefault("desktop", {"html": live_html, "source": live_source})
        variants.setdefault("mobile", {"html": live_html, "source": live_source})

    return variants


def build_responsive_entrypoint_html(
    desktop_entry: str,
    mobile_entry: str,
    breakpoint: int = RESPONSIVE_BREAKPOINT,
) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Responsive Template Router</title>
  <script>
    (() => {{
      const isMobile = window.matchMedia("(max-width: {breakpoint}px)").matches;
      const target = isMobile ? "{escape(mobile_entry, quote=True)}" : "{escape(desktop_entry, quote=True)}";
      if (!window.location.pathname.endsWith(target)) {{
        window.location.replace(target + window.location.search + window.location.hash);
      }}
    }})();
  </script>
  <noscript>
    <meta http-equiv="refresh" content="0; url={escape(desktop_entry, quote=True)}" />
  </noscript>
</head>
<body></body>
</html>
"""


def build_editable_template(index_html: str) -> str:
    replacement_block = """
<section class="brand-hero">
  <h1>Page title</h1>
  <p>Edit this section while preserving the imported design language.</p>
</section>
<section class="brand-content-grid">
  <article>
    <h2>Section one</h2>
    <p>Replace this content with production copy.</p>
  </article>
  <article>
    <h2>Section two</h2>
    <p>Keep classes and spacing primitives from source stylesheets.</p>
  </article>
</section>
""".strip()

    match = MAIN_BLOCK_RE.search(index_html)
    if match:
        rebuilt_main = f"{match.group(1)}\n{replacement_block}\n{match.group(3)}"
        return MAIN_BLOCK_RE.sub(rebuilt_main, index_html, count=1)

    insertion = f"<main>\n{replacement_block}\n</main>\n"
    if "</body>" in index_html.lower():
        return re.sub(
            r"</body>",
            insertion + "</body>",
            index_html,
            count=1,
            flags=re.IGNORECASE,
        )
    return index_html + "\n" + insertion


def localize_reference_html(
    source_html: str,
    reference_page: str,
    absolute_map: dict[str, str],
    path_map: dict[str, str],
) -> str:
    rewriter = URLRewriter(
        page_url=reference_page,
        absolute_map=absolute_map,
        path_map=path_map,
    )
    rewriter.feed(source_html)
    rewriter.close()
    return sanitize_html_for_static_bundle(rewriter.result())


def create_showcase_page(assets: list[dict[str, Any]]) -> str:
    image_rows = []
    for item in assets:
        if item["status"] != "ok":
            continue
        if not set(item.get("types", [])).intersection({"image", "icon"}):
            continue
        image_rows.append(item["bundle_path"])
        if len(image_rows) >= 120:
            break

    cards = "\n".join(
        f"""
<figure class="asset-card">
  <img src="{escape(path)}" alt="{escape(Path(path).name)}" loading="lazy" />
  <figcaption>{escape(Path(path).name)}</figcaption>
</figure>
""".strip()
        for path in image_rows
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Brand Asset Showcase</title>
  <link rel="stylesheet" href="brand-tokens.css" />
  <style>
    body {{
      margin: 0;
      padding: 2rem;
      font-family: var(--brand-font-1, system-ui, sans-serif);
      background: #f8f8f8;
      color: #111;
    }}
    .asset-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
      gap: 1rem;
    }}
    .asset-card {{
      background: #fff;
      border-radius: 10px;
      box-shadow: 0 2px 16px rgba(0,0,0,0.08);
      padding: 0.75rem;
      margin: 0;
    }}
    .asset-card img {{
      max-width: 100%;
      width: 100%;
      height: 120px;
      object-fit: contain;
      display: block;
    }}
    .asset-card figcaption {{
      margin-top: 0.5rem;
      font-size: 0.75rem;
      word-break: break-all;
    }}
  </style>
</head>
<body>
  <h1>Brand Asset Showcase</h1>
  <p>Preview of downloaded images and logo/icon files used by the generated template.</p>
  <section class="asset-grid">
    {cards}
  </section>
</body>
</html>
"""


def write_token_file(path: Path, colors: list[str], fonts: list[str]) -> None:
    lines: list[str] = []
    lines.append(":root {")
    for idx, color in enumerate(colors, start=1):
        lines.append(f"  --brand-color-{idx}: {color};")
    for idx, font in enumerate(fonts, start=1):
        lines.append(f"  --brand-font-{idx}: {font};")
    lines.append("}")
    lines.append("")
    lines.append("/* Token file generated from source stylesheets. */")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def rewrite_copied_stylesheets(
    copied_assets: list[dict[str, Any]],
    output_dir: Path,
    absolute_map: dict[str, str],
    path_map: dict[str, str],
) -> None:
    for item in copied_assets:
        if "stylesheet" not in item.get("types", []):
            continue
        source_file = Path(item["local_path"])
        destination = output_dir / item["bundle_path"]
        if not source_file.exists() or not destination.exists():
            continue
        bundle_css_path = Path(item["bundle_path"])
        css_dir = bundle_css_path.parent

        def relativize(target: str) -> str:
            return Path(os.path.relpath(target, start=css_dir)).as_posix()

        css_absolute_map = {
            asset_url: relativize(bundle_path)
            for asset_url, bundle_path in absolute_map.items()
        }
        css_path_map = {
            asset_path: relativize(bundle_path)
            for asset_path, bundle_path in path_map.items()
        }
        css_text = source_file.read_text(encoding="utf-8", errors="ignore")
        rewritten = rewrite_css_urls(
            css_text,
            page_url=item["url"],
            absolute_map=css_absolute_map,
            path_map=css_path_map,
        )
        destination.write_text(rewritten, encoding="utf-8")


def resolve_bundle_reference(reference: str, source_file: Path, output_dir: Path) -> Path | None:
    parsed = urlparse(reference)
    path_part = parsed.path.strip()
    if not path_part:
        return None

    output_root = output_dir.resolve()
    if path_part.startswith("/"):
        return output_root / path_part.lstrip("/")

    candidate = (source_file.parent / path_part).resolve()
    if not candidate.is_relative_to(output_root):
        return None
    return candidate


def audit_bundle_for_remote_references(output_dir: Path) -> dict[str, Any]:
    html_refs: list[dict[str, str]] = []
    css_refs: list[dict[str, str]] = []
    js_refs: list[dict[str, str]] = []
    missing_local_refs: list[dict[str, str]] = []
    css_queue: list[Path] = []
    js_queue: list[Path] = []
    visited_css: set[Path] = set()
    visited_js: set[Path] = set()

    for html_file in sorted(output_dir.glob("*.html")):
        if not html_file.is_file():
            continue
        parser = RemoteReferenceParser()
        parser.feed(html_file.read_text(encoding="utf-8", errors="ignore"))
        parser.close()
        for ref in parser.remote_refs:
            html_refs.append({"file": html_file.name, **ref})
        for ref in parser.local_refs:
            resolved = resolve_bundle_reference(ref["url"], html_file, output_dir)
            if resolved is None or not resolved.exists():
                missing_local_refs.append(
                    {
                        "file": html_file.name,
                        "context": ref["context"],
                        "url": ref["url"],
                        "resolved_path": str(resolved) if resolved is not None else "",
                    }
                )
                continue
            suffix = resolved.suffix.lower()
            if suffix == ".css":
                css_queue.append(resolved)
            elif suffix in SCRIPT_EXTENSIONS:
                js_queue.append(resolved)

    while css_queue:
        css_file = css_queue.pop()
        if css_file in visited_css or not css_file.is_file():
            continue
        visited_css.add(css_file)
        css_text = css_file.read_text(encoding="utf-8", errors="ignore")
        for ref in extract_remote_css_references(css_text):
            css_refs.append({"file": css_file.relative_to(output_dir).as_posix(), "url": ref})
        for ref in extract_local_css_references(css_text):
            resolved = resolve_bundle_reference(ref, css_file, output_dir)
            if resolved is None or not resolved.exists():
                missing_local_refs.append(
                    {
                        "file": css_file.relative_to(output_dir).as_posix(),
                        "context": "css",
                        "url": ref,
                        "resolved_path": str(resolved) if resolved is not None else "",
                    }
                )
                continue
            if resolved.suffix.lower() == ".css":
                css_queue.append(resolved)

    while js_queue:
        js_file = js_queue.pop()
        if js_file in visited_js or not js_file.is_file():
            continue
        visited_js.add(js_file)
        script_text = js_file.read_text(encoding="utf-8", errors="ignore")
        for ref in extract_remote_script_references(script_text):
            js_refs.append({"file": js_file.relative_to(output_dir).as_posix(), "url": ref})
        for ref in extract_local_script_references(script_text):
            resolved = resolve_bundle_reference(ref, js_file, output_dir)
            if resolved is None or not resolved.exists():
                continue
            if resolved.suffix.lower() in SCRIPT_EXTENSIONS:
                js_queue.append(resolved)

    return {
        "html_refs": html_refs,
        "css_refs": css_refs,
        "js_refs": js_refs,
        "missing_local_refs": missing_local_refs,
        "all_local": not html_refs and not css_refs and not js_refs and not missing_local_refs,
    }


def choose_reference_page(inventory: dict[str, Any], source_url: str) -> str:
    pages = inventory.get("pages", [])
    if any(page.get("url") == source_url for page in pages):
        return source_url
    scored = sorted(
        pages,
        key=lambda page: (page.get("asset_candidates", 0), -(page.get("status") or 999)),
        reverse=True,
    )
    for candidate in scored:
        if candidate.get("status") and int(candidate["status"]) < 400:
            return candidate["url"]
    return source_url


def main() -> int:
    parser = argparse.ArgumentParser(description="Build static template bundle from downloaded assets.")
    parser.add_argument("--source-url", required=True, help="Original site root URL")
    parser.add_argument("--inventory", type=Path, required=True, help="Path to asset_inventory.json")
    parser.add_argument("--manifest", type=Path, required=True, help="Path to download_manifest.json")
    parser.add_argument("--reference-page", help="Optional page URL to use as index.html source")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Template bundle output directory (default: assets/templates/<domain>/bundle)",
    )
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP timeout while fetching reference page")
    parser.add_argument(
        "--user-agent",
        default="website-branding-extractor/1.0 (+https://local-agent)",
        help="HTTP User-Agent header",
    )
    parser.add_argument(
        "--ignore-ssl-errors",
        action="store_true",
        help="Allow fetching the reference page from endpoints with invalid TLS certificates",
    )
    args = parser.parse_args()

    if not args.inventory.exists():
        raise SystemExit(f"Inventory file not found: {args.inventory}")
    if not args.manifest.exists():
        raise SystemExit(f"Manifest file not found: {args.manifest}")

    source_url = canonicalize_url(args.source_url)
    domain = slug_domain(source_url)
    skill_root = Path(__file__).resolve().parents[1]
    output_dir = args.output_dir or (skill_root / "assets" / "templates" / domain / "bundle")
    output_dir.mkdir(parents=True, exist_ok=True)

    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    manifest_assets = manifest.get("assets", [])

    ok_assets = [item for item in manifest_assets if item.get("status") == "ok"]
    local_paths = [Path(item["local_path"]) for item in ok_assets if item.get("local_path")]
    if not local_paths:
        raise SystemExit("No successfully downloaded assets found in manifest.")

    common_root = Path(os.path.commonpath([str(path) for path in local_paths]))
    absolute_map: dict[str, str] = {}
    path_map: dict[str, str] = {}

    copied_assets = []
    source_domain = urlparse(source_url).netloc
    for item in ok_assets:
        source_file = Path(item["local_path"])
        if not source_file.exists():
            continue

        relative_src = source_file.relative_to(common_root)
        destination = output_dir / "assets" / relative_src
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, destination)

        bundle_path = Path("assets") / relative_src
        bundle_path_text = bundle_path.as_posix()

        asset_url = canonicalize_url(item["url"])
        absolute_map[asset_url] = bundle_path_text

        parsed = urlparse(asset_url)
        if parsed.netloc == source_domain:
            path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            path_map.setdefault(path_with_query, bundle_path_text)
            path_map.setdefault(parsed.path, bundle_path_text)

        copied = dict(item)
        copied["bundle_path"] = bundle_path_text
        copied_assets.append(copied)

    rewrite_copied_stylesheets(
        copied_assets=copied_assets,
        output_dir=output_dir,
        absolute_map=absolute_map,
        path_map=path_map,
    )
    rewrite_copied_scripts(
        copied_assets=copied_assets,
        output_dir=output_dir,
    )

    reference_page = args.reference_page or choose_reference_page(inventory, source_url)
    try:
        reference_variants = load_reference_html_variants(
            reference_page,
            inventory=inventory,
            timeout=args.timeout,
            user_agent=args.user_agent,
            ignore_ssl_errors=args.ignore_ssl_errors,
        )
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        raise SystemExit(f"Unable to fetch reference page {reference_page}: {exc}") from exc

    rewritten_desktop_html = localize_reference_html(
        reference_variants["desktop"]["html"],
        reference_page=reference_page,
        absolute_map=absolute_map,
        path_map=path_map,
    )
    rewritten_mobile_html = localize_reference_html(
        reference_variants["mobile"]["html"],
        reference_page=reference_page,
        absolute_map=absolute_map,
        path_map=path_map,
    )
    use_responsive_variants = rewritten_desktop_html.strip() != rewritten_mobile_html.strip()
    reference_html_source = reference_variants["desktop"]["source"]
    mobile_reference_html_source = reference_variants["mobile"]["source"]

    index_html_path = output_dir / "index.html"
    template_html_path = output_dir / "template-page.html"
    index_desktop_html_path = output_dir / "index.desktop.html"
    index_mobile_html_path = output_dir / "index.mobile.html"
    template_desktop_html_path = output_dir / "template-page.desktop.html"
    template_mobile_html_path = output_dir / "template-page.mobile.html"
    token_css_path = output_dir / "brand-tokens.css"
    showcase_path = output_dir / "asset-showcase.html"
    notes_path = output_dir / "template-notes.md"
    bundle_manifest_path = output_dir / "bundle_manifest.json"
    remote_audit_json_path = output_dir / "remote_reference_audit.json"
    remote_audit_md_path = output_dir / "remote_reference_audit.md"

    for stale_path in (
        index_desktop_html_path,
        index_mobile_html_path,
        template_desktop_html_path,
        template_mobile_html_path,
    ):
        if stale_path.exists():
            stale_path.unlink()

    if use_responsive_variants:
        index_desktop_html_path.write_text(rewritten_desktop_html, encoding="utf-8")
        index_mobile_html_path.write_text(rewritten_mobile_html, encoding="utf-8")
        index_html_path.write_text(
            build_responsive_entrypoint_html(
                desktop_entry=index_desktop_html_path.name,
                mobile_entry=index_mobile_html_path.name,
            ),
            encoding="utf-8",
        )
        template_desktop_html_path.write_text(
            build_editable_template(rewritten_desktop_html),
            encoding="utf-8",
        )
        template_mobile_html_path.write_text(
            build_editable_template(rewritten_mobile_html),
            encoding="utf-8",
        )
        template_html_path.write_text(
            build_responsive_entrypoint_html(
                desktop_entry=template_desktop_html_path.name,
                mobile_entry=template_mobile_html_path.name,
            ),
            encoding="utf-8",
        )
    else:
        index_html_path.write_text(rewritten_desktop_html, encoding="utf-8")
        template_html_path.write_text(build_editable_template(rewritten_desktop_html), encoding="utf-8")

    css_files = [Path(item["local_path"]) for item in copied_assets if "stylesheet" in item.get("types", [])]
    colors, fonts = extract_brand_tokens(css_files)
    write_token_file(token_css_path, colors=colors, fonts=fonts)
    showcase_path.write_text(create_showcase_page(copied_assets), encoding="utf-8")
    remote_audit = audit_bundle_for_remote_references(output_dir)
    remote_audit_json_path.write_text(
        json.dumps(remote_audit, indent=2, ensure_ascii=True),
        encoding="utf-8",
    )
    remote_audit_md_path.write_text(
        "\n".join(
            [
                "# Remote Reference Audit",
                "",
                f"- All local: `{remote_audit['all_local']}`",
                f"- HTML refs: `{len(remote_audit['html_refs'])}`",
                f"- CSS refs: `{len(remote_audit['css_refs'])}`",
                f"- JS refs: `{len(remote_audit['js_refs'])}`",
                f"- Missing local refs: `{len(remote_audit['missing_local_refs'])}`",
                "",
                "## HTML refs",
                *(
                    [
                        f"- `{item['file']}` {item['context']} -> `{item['url']}`"
                        for item in remote_audit["html_refs"]
                    ]
                    or ["None."]
                ),
                "",
                "## CSS refs",
                *(
                    [
                        f"- `{item['file']}` -> `{item['url']}`"
                        for item in remote_audit["css_refs"]
                    ]
                    or ["None."]
                ),
                "",
                "## JS refs",
                *(
                    [
                        f"- `{item['file']}` -> `{item['url']}`"
                        for item in remote_audit["js_refs"]
                    ]
                    or ["None."]
                ),
                "",
                "## Missing local refs",
                *(
                    [
                        f"- `{item['file']}` {item['context']} -> `{item['url']}`"
                        for item in remote_audit["missing_local_refs"]
                    ]
                    or ["None."]
                ),
                "",
            ]
        ),
        encoding="utf-8",
    )

    notes = f"""# Template Notes

- Source URL: `{source_url}`
- Reference page: `{reference_page}`
- Reference HTML source: `{reference_html_source}`
- Mobile reference HTML source: `{mobile_reference_html_source}`
- Generated at: `{datetime.now(timezone.utc).isoformat()}`
- Bundle directory: `{output_dir}`
- Responsive variants: `{use_responsive_variants}`

## Files

- `index.html`: entry page for the localized bundle.
- `template-page.html`: editable starter page preserving source visual language.
- `index.desktop.html` / `index.mobile.html`: viewport-specific localized reference pages when responsive variants are required.
- `template-page.desktop.html` / `template-page.mobile.html`: viewport-specific editable starter pages when responsive variants are required.
- `brand-tokens.css`: extracted color and typography tokens.
- `asset-showcase.html`: visual list of downloaded image/icon assets.
- `remote_reference_audit.json`: remaining remote or missing-local dependency audit for generated HTML/CSS.
- `assets/`: copied local asset files for static hosting.

## Static Hosting

Serve this folder directly with any static host or local server:

```bash
python -m http.server -d "{output_dir}" 8080
```
"""
    notes_path.write_text(notes, encoding="utf-8")

    bundle_manifest = {
        "source_url": source_url,
        "reference_page": reference_page,
        "reference_html_source": reference_html_source,
        "mobile_reference_html_source": mobile_reference_html_source,
        "responsive_variants": use_responsive_variants,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inventory_path": str(args.inventory.resolve()),
        "download_manifest_path": str(args.manifest.resolve()),
        "output_dir": str(output_dir.resolve()),
        "copied_assets": len(copied_assets),
        "files": [
            str(index_html_path.resolve()),
            str(template_html_path.resolve()),
            str(token_css_path.resolve()),
            str(showcase_path.resolve()),
            str(notes_path.resolve()),
            str(remote_audit_json_path.resolve()),
        ]
        + (
            [
                str(index_desktop_html_path.resolve()),
                str(index_mobile_html_path.resolve()),
                str(template_desktop_html_path.resolve()),
                str(template_mobile_html_path.resolve()),
            ]
            if use_responsive_variants
            else []
        ),
        "brand_tokens": {
            "colors": colors,
            "fonts": fonts,
        },
        "remote_reference_audit": remote_audit,
    }
    bundle_manifest_path.write_text(
        json.dumps(bundle_manifest, indent=2, ensure_ascii=True), encoding="utf-8"
    )

    print(f"[ok] Template bundle generated: {output_dir}")
    print(f"[ok] Bundle manifest: {bundle_manifest_path}")
    print(f"[info] Copied assets: {len(copied_assets)}")
    print(f"[info] Extracted colors: {len(colors)} | fonts: {len(fonts)}")
    if not remote_audit["all_local"]:
        remote_ref_count = (
            len(remote_audit["html_refs"])
            + len(remote_audit["css_refs"])
            + len(remote_audit["js_refs"])
        )
        print(
            f"[warn] Remaining remote refs: {remote_ref_count}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
