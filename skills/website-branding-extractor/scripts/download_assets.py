#!/usr/bin/env python3
"""Download assets from an inventory file into local assets/raw/<domain>/."""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import hashlib
import json
import mimetypes
import re
import ssl
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlparse, urlunparse
from urllib.request import Request, urlopen

DEFAULT_TYPES = {"image", "icon", "stylesheet", "font", "script", "media", "other"}
HTML_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}


def sanitize(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", text)
    cleaned = cleaned.strip("-")
    return cleaned or "item"


def slug_domain(url: str) -> str:
    domain = urlparse(url).netloc
    return sanitize(domain.lower())


def guess_extension(content_type: str, fallback_url: str) -> str:
    guessed = mimetypes.guess_extension(content_type.split(";", 1)[0].strip().lower()) if content_type else None
    if guessed:
        return guessed
    suffix = Path(urlparse(fallback_url).path).suffix
    if suffix:
        return suffix
    return ".bin"


def relative_path_for_url(asset_url: str) -> Path:
    parsed = urlparse(asset_url)
    host = sanitize(parsed.netloc.lower())
    decoded_path = unquote(parsed.path or "/")
    parts = [sanitize(part) for part in decoded_path.split("/") if part and part != "."]
    if not parts:
        parts = ["index"]
    filename = parts[-1]
    if "." not in filename:
        filename = f"{filename}.bin"
    if parsed.query:
        stem, suffix = Path(filename).stem, Path(filename).suffix
        query_hash = hashlib.sha1(parsed.query.encode("utf-8")).hexdigest()[:8]
        filename = f"{stem}__q{query_hash}{suffix}"
    parts[-1] = filename
    return Path(host).joinpath(*parts)


def looks_like_html_document(body: bytes) -> bool:
    prefix = body[:512].lstrip().decode("utf-8", errors="ignore").lstrip().lower()
    return prefix.startswith("<!doctype html") or prefix.startswith("<html")


def is_html_fallback(asset_types: set[str], content_type: str, body: bytes) -> bool:
    if not asset_types or asset_types <= {"other"}:
        return False
    normalized_content_type = content_type.split(";", 1)[0].strip().lower()
    if normalized_content_type in HTML_CONTENT_TYPES:
        return True
    return looks_like_html_document(body)


def normalize_request_url(url: str) -> str:
    parsed = urlparse(url.strip())
    normalized = parsed._replace(
        path=quote(unquote(parsed.path), safe="/:@-._~!$&'*,;=+") if parsed.path else parsed.path,
        query=quote(unquote(parsed.query), safe="=&/:?@-._~!$'*,;+%") if parsed.query else parsed.query,
        fragment="",
    )
    return urlunparse(normalized)


def fetch_binary(
    url: str,
    timeout: float,
    user_agent: str,
    ignore_ssl_errors: bool = False,
) -> tuple[int, str, bytes]:
    request = Request(
        normalize_request_url(url),
        headers={
            "User-Agent": user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        },
    )
    context = ssl._create_unverified_context() if ignore_ssl_errors else None
    with urlopen(request, timeout=timeout, context=context) as response:
        status = int(getattr(response, "status", 200))
        content_type = response.headers.get("Content-Type", "")
        body = response.read()
        content_encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if content_encoding in {"gzip", "x-gzip"}:
        body = gzip.decompress(body)
    elif content_encoding == "deflate":
        body = zlib.decompress(body)
    return status, content_type, body


def build_markdown_report(manifest: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# Asset Download Summary")
    lines.append("")
    lines.append(f"- Source URL: `{manifest['source_url']}`")
    lines.append(f"- Generated at: `{manifest['generated_at']}`")
    lines.append(f"- Output directory: `{manifest['output_dir']}`")
    lines.append(f"- Total requested: `{manifest['stats']['requested']}`")
    lines.append(f"- Downloaded: `{manifest['stats']['downloaded']}`")
    lines.append(f"- Failed: `{manifest['stats']['failed']}`")
    lines.append("")
    lines.append("## Failures")
    lines.append("")
    failures = [entry for entry in manifest["assets"] if entry["status"] != "ok"]
    if not failures:
        lines.append("No download failures.")
    else:
        for item in failures[:100]:
            lines.append(f"- `{item['url']}` -> {item.get('error', 'unknown error')}")
        if len(failures) > 100:
            lines.append(f"- ... {len(failures) - 100} more failures")
    lines.append("")
    lines.append("## Sample successful assets")
    lines.append("")
    lines.append("| URL | Relative Path | Bytes |")
    lines.append("|---|---|---:|")
    successes = [entry for entry in manifest["assets"] if entry["status"] == "ok"][:40]
    for item in successes:
        lines.append(
            f"| `{item['url']}` | `{item['relative_path']}` | {item['bytes']} |"
        )
    lines.append("")
    return "\n".join(lines)


def default_output_dir(inventory: dict[str, Any]) -> Path:
    skill_root = Path(__file__).resolve().parents[1]
    domain = slug_domain(inventory["source_url"])
    return skill_root / "assets" / "raw" / domain


def parse_types(raw_types: str) -> set[str]:
    values = {item.strip().lower() for item in raw_types.split(",") if item.strip()}
    return values or set(DEFAULT_TYPES)


def main() -> int:
    parser = argparse.ArgumentParser(description="Download assets discovered in asset_inventory.json")
    parser.add_argument(
        "--inventory",
        type=Path,
        required=True,
        help="Path to asset_inventory.json",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Directory where assets and manifest will be written (default: assets/raw/<domain>)",
    )
    parser.add_argument(
        "--types",
        default="image,icon,stylesheet,font,script,media,other",
        help="Comma-separated asset types to download",
    )
    parser.add_argument("--max-workers", type=int, default=16, help="Parallel download workers")
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP timeout in seconds")
    parser.add_argument(
        "--user-agent",
        default="website-branding-extractor/1.0 (+https://local-agent)",
        help="HTTP User-Agent header",
    )
    parser.add_argument(
        "--ignore-ssl-errors",
        action="store_true",
        help="Allow downloads from endpoints with invalid TLS certificates",
    )
    args = parser.parse_args()

    if not args.inventory.exists():
        raise SystemExit(f"Inventory file not found: {args.inventory}")

    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    include_types = parse_types(args.types)
    output_dir = args.output_dir or default_output_dir(inventory)
    output_dir.mkdir(parents=True, exist_ok=True)

    candidates = []
    for asset in inventory.get("assets", []):
        asset_types = {entry.lower() for entry in asset.get("types", [])}
        if asset_types and asset_types.isdisjoint(include_types):
            continue
        candidates.append(asset)

    seen_urls: set[str] = set()
    unique_candidates = []
    for item in candidates:
        url = item.get("url", "")
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        unique_candidates.append(item)

    path_collisions: dict[Path, int] = {}
    scheduled: list[tuple[dict[str, Any], Path]] = []
    for asset in unique_candidates:
        base_rel = relative_path_for_url(asset["url"])
        collision_count = path_collisions.get(base_rel, 0)
        path_collisions[base_rel] = collision_count + 1
        if collision_count:
            assigned_rel = base_rel.with_name(f"{base_rel.stem}-{collision_count}{base_rel.suffix}")
        else:
            assigned_rel = base_rel
        scheduled.append((asset, assigned_rel))

    def worker(asset: dict[str, Any], rel_path: Path) -> dict[str, Any]:
        url = asset["url"]
        destination = output_dir / rel_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        entry: dict[str, Any] = {
            "url": url,
            "types": sorted(asset.get("types", [])),
            "status": "error",
            "relative_path": rel_path.as_posix(),
            "local_path": str(destination.resolve()),
        }
        try:
            status, content_type, body = fetch_binary(
                url,
                timeout=args.timeout,
                user_agent=args.user_agent,
                ignore_ssl_errors=args.ignore_ssl_errors,
            )
            if status >= 400:
                entry["error"] = f"HTTP {status}"
                return entry
            normalized_content_type = content_type.split(";", 1)[0].strip().lower()
            if is_html_fallback(set(entry["types"]), content_type, body):
                entry["content_type"] = normalized_content_type
                entry["error"] = "HTML fallback received instead of the requested asset"
                return entry

            if destination.suffix == ".bin":
                preferred_ext = guess_extension(content_type, url)
                if preferred_ext and preferred_ext != ".bin":
                    destination = destination.with_suffix(preferred_ext)
                    entry["relative_path"] = destination.relative_to(output_dir).as_posix()
                    entry["local_path"] = str(destination.resolve())

            tmp_file = destination.with_suffix(destination.suffix + ".part")
            tmp_file.write_bytes(body)
            tmp_file.replace(destination)

            entry.update(
                {
                    "status": "ok",
                    "bytes": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "content_type": normalized_content_type,
                }
            )
        except (HTTPError, URLError, TimeoutError, ValueError, OSError) as exc:
            entry["error"] = str(exc)
        return entry

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as executor:
        futures = [executor.submit(worker, asset, rel_path) for asset, rel_path in scheduled]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    results.sort(key=lambda item: item["url"])
    downloaded = sum(1 for item in results if item["status"] == "ok")
    failed = len(results) - downloaded

    manifest = {
        "source_url": inventory.get("source_url"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "output_dir": str(output_dir.resolve()),
        "inventory_path": str(args.inventory.resolve()),
        "stats": {
            "requested": len(unique_candidates),
            "downloaded": downloaded,
            "failed": failed,
        },
        "assets": results,
    }

    manifest_json = output_dir / "download_manifest.json"
    manifest_md = output_dir / "download_manifest.md"
    failures_json = output_dir / "failed_downloads.json"

    manifest_json.write_text(json.dumps(manifest, indent=2, ensure_ascii=True), encoding="utf-8")
    manifest_md.write_text(build_markdown_report(manifest), encoding="utf-8")
    failures = [item for item in results if item["status"] != "ok"]
    failures_json.write_text(json.dumps(failures, indent=2, ensure_ascii=True), encoding="utf-8")

    print(f"[ok] Manifest written: {manifest_json}")
    print(f"[ok] Summary written:  {manifest_md}")
    print(f"[ok] Failures written: {failures_json}")
    print(f"[info] Downloaded: {downloaded} | Failed: {failed}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
