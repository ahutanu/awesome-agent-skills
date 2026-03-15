#!/usr/bin/env python3
"""Validate visual fidelity between source site and generated static template."""

from __future__ import annotations

import argparse
import functools
import json
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import urlparse


@dataclass(frozen=True)
class Viewport:
    name: str
    width: int
    height: int


VIEWPORTS = {
    "desktop": Viewport("desktop", 1440, 1024),
    "mobile": Viewport("mobile", 390, 844),
}
DEFAULT_PIXEL_DIFF_THRESHOLD = 4


class SilentHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        return


@contextmanager
def static_server(directory: Path) -> str:
    handler = functools.partial(SilentHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def parse_viewports(raw: str) -> list[Viewport]:
    names = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if not names:
        return [VIEWPORTS["desktop"], VIEWPORTS["mobile"]]
    viewports = []
    for name in names:
        if name not in VIEWPORTS:
            raise SystemExit(f"Unsupported viewport '{name}'. Valid values: {', '.join(VIEWPORTS)}")
        viewports.append(VIEWPORTS[name])
    return viewports


def calculate_changed_pixel_percentage(
    histogram: list[int],
    total_pixels: int,
    pixel_threshold: int,
) -> float:
    if total_pixels <= 0:
        return 0.0
    changed_pixels = sum(histogram[min(max(pixel_threshold, 0) + 1, len(histogram)) :])
    return (changed_pixels / total_pixels) * 100


def compare_images(
    source_path: Path,
    template_path: Path,
    diff_path: Path,
    pixel_threshold: int = DEFAULT_PIXEL_DIFF_THRESHOLD,
) -> dict[str, Any]:
    try:
        from PIL import Image, ImageChops
    except ImportError as exc:  # pragma: no cover - dependency gate
        raise RuntimeError(
            "Pillow is required. Install with: python -m pip install pillow"
        ) from exc

    source = Image.open(source_path).convert("RGBA")
    template = Image.open(template_path).convert("RGBA")
    resized = False
    if source.size != template.size:
        template = template.resize(source.size)
        resized = True

    diff = ImageChops.difference(source, template)
    diff.save(diff_path)

    grayscale = diff.convert("L")
    histogram = grayscale.histogram()
    total_pixels = source.size[0] * source.size[1]
    diff_percent = calculate_changed_pixel_percentage(
        histogram=histogram,
        total_pixels=total_pixels,
        pixel_threshold=pixel_threshold,
    )

    return {
        "source_size": source.size,
        "template_size": template.size,
        "resized_template": resized,
        "diff_percent": diff_percent,
        "pixel_threshold": pixel_threshold,
    }


def load_existing_remote_audit(template_dir: Path | None) -> dict[str, Any] | None:
    if template_dir is None:
        return None
    audit_path = template_dir / "remote_reference_audit.json"
    if not audit_path.exists():
        return None
    try:
        return json.loads(audit_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {
            "all_local": False,
            "html_refs": [],
            "css_refs": [],
            "js_refs": [],
            "missing_local_refs": [],
            "error": f"Invalid JSON in {audit_path}",
        }


def capture_screenshots(
    source_url: str,
    template_url: str,
    viewports: list[Viewport],
    output_dir: Path,
    timeout_ms: int,
    pixel_threshold: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - dependency gate
        raise RuntimeError(
            "Playwright is required. Install with: "
            "python -m pip install playwright && python -m playwright install chromium"
        ) from exc

    comparisons: list[dict[str, Any]] = []
    blocked_requests: list[dict[str, Any]] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for viewport in viewports:
                for label, url in (("source", source_url), ("template", template_url)):
                    context = browser.new_context(
                        viewport={"width": viewport.width, "height": viewport.height},
                        ignore_https_errors=True,
                    )
                    allowed_netloc = urlparse(template_url).netloc.lower() if label == "template" else None
                    try:
                        if allowed_netloc:
                            def route_handler(route: Any) -> None:
                                parsed = urlparse(route.request.url)
                                if parsed.scheme in {"http", "https"} and parsed.netloc.lower() != allowed_netloc:
                                    blocked_requests.append(
                                        {
                                            "viewport": viewport.name,
                                            "label": label,
                                            "resource_type": route.request.resource_type,
                                            "url": route.request.url,
                                        }
                                    )
                                    route.abort()
                                    return
                                route.continue_()

                            context.route("**/*", route_handler)

                        page = context.new_page()
                        try:
                            page.goto(url, wait_until="load", timeout=timeout_ms)
                            page.wait_for_timeout(1200)
                            screenshot_path = output_dir / f"{viewport.name}-{label}.png"
                            page.screenshot(path=str(screenshot_path), full_page=True)
                        except PlaywrightTimeoutError:
                            screenshot_path = output_dir / f"{viewport.name}-{label}.png"
                            page.screenshot(path=str(screenshot_path), full_page=True)
                        finally:
                            page.close()
                    finally:
                        context.close()

                source_image = output_dir / f"{viewport.name}-source.png"
                template_image = output_dir / f"{viewport.name}-template.png"
                diff_image = output_dir / f"{viewport.name}-diff.png"
                comparison = compare_images(
                    source_image,
                    template_image,
                    diff_image,
                    pixel_threshold=pixel_threshold,
                )
                comparisons.append(
                    {
                        "viewport": viewport.name,
                        "width": viewport.width,
                        "height": viewport.height,
                        "source_image": str(source_image.resolve()),
                        "template_image": str(template_image.resolve()),
                        "diff_image": str(diff_image.resolve()),
                        **comparison,
                    }
                )
        finally:
            browser.close()
    return comparisons, blocked_requests


def markdown_report(
    source_url: str,
    template_url: str,
    threshold: float,
    pixel_threshold: int,
    comparisons: list[dict[str, Any]],
    blocked_requests: list[dict[str, Any]],
    remote_audit: dict[str, Any] | None,
) -> str:
    lines: list[str] = []
    lines.append("# Visual Fidelity Report")
    lines.append("")
    lines.append(f"- Source URL: `{source_url}`")
    lines.append(f"- Template URL: `{template_url}`")
    lines.append(f"- Threshold: `{threshold:.2f}%`")
    lines.append(f"- Pixel threshold: `{pixel_threshold}`")
    lines.append("")
    lines.append("| Viewport | Size | Diff % | Pass |")
    lines.append("|---|---|---:|---|")
    for item in comparisons:
        status = "PASS" if item["diff_percent"] <= threshold else "FAIL"
        lines.append(
            f"| `{item['viewport']}` | `{item['width']}x{item['height']}` | "
            f"{item['diff_percent']:.2f}% | {status} |"
        )
    lines.append("")
    lines.append("## Remote Dependency Checks")
    lines.append("")
    if remote_audit is not None:
        lines.append(f"- Bundle audit all-local: `{remote_audit.get('all_local')}`")
        lines.append(f"- Bundle audit HTML refs: `{len(remote_audit.get('html_refs', []))}`")
        lines.append(f"- Bundle audit CSS refs: `{len(remote_audit.get('css_refs', []))}`")
        lines.append(f"- Bundle audit JS refs: `{len(remote_audit.get('js_refs', []))}`")
        lines.append(f"- Bundle audit missing local refs: `{len(remote_audit.get('missing_local_refs', []))}`")
    else:
        lines.append("- Bundle audit: unavailable")
    lines.append(f"- Blocked runtime remote requests: `{len(blocked_requests)}`")
    if blocked_requests:
        for item in blocked_requests[:30]:
            lines.append(
                f"  - `{item['viewport']}` `{item['resource_type']}` -> `{item['url']}`"
            )
        if len(blocked_requests) > 30:
            lines.append(f"  - ... {len(blocked_requests) - 30} more")
    lines.append("")
    lines.append("## Artifacts")
    lines.append("")
    for item in comparisons:
        lines.append(f"- `{item['viewport']}` source: `{item['source_image']}`")
        lines.append(f"- `{item['viewport']}` template: `{item['template_image']}`")
        lines.append(f"- `{item['viewport']}` diff: `{item['diff_image']}`")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate template visual fidelity against source page.")
    parser.add_argument("--source-url", required=True, help="Source URL to compare against")
    parser.add_argument("--template-url", help="Template URL to compare")
    parser.add_argument("--template-dir", type=Path, help="Local directory to serve if template URL is not provided")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Directory for screenshots and reports (default: assets/validation/<domain>)",
    )
    parser.add_argument("--threshold", type=float, default=2.5, help="Maximum allowed diff percent")
    parser.add_argument(
        "--pixel-threshold",
        type=int,
        default=DEFAULT_PIXEL_DIFF_THRESHOLD,
        help="Minimum grayscale delta before a pixel is counted as changed",
    )
    parser.add_argument(
        "--viewports",
        default="desktop,mobile",
        help="Comma-separated viewport names (desktop,mobile)",
    )
    parser.add_argument("--timeout-ms", type=int, default=30000, help="Page navigation timeout")
    args = parser.parse_args()

    if not args.template_url and not args.template_dir:
        raise SystemExit("Pass either --template-url or --template-dir")
    if args.template_dir and not args.template_dir.exists():
        raise SystemExit(f"Template directory not found: {args.template_dir}")

    source_domain = "".join(c if c.isalnum() or c in "-." else "-" for c in args.source_url.split("//")[-1].split("/")[0].lower()).strip("-") or "site"
    skill_root = Path(__file__).resolve().parents[1]
    output_dir = args.output_dir or (skill_root / "assets" / "validation" / source_domain)
    output_dir.mkdir(parents=True, exist_ok=True)

    selected_viewports = parse_viewports(args.viewports)
    template_dir = args.template_dir.resolve() if args.template_dir else None
    remote_audit = load_existing_remote_audit(template_dir)

    @contextmanager
    def target_url_context() -> Any:
        if args.template_url:
            yield args.template_url
            return
        assert template_dir is not None
        with static_server(template_dir) as base_url:
            yield f"{base_url}/index.html"

    with target_url_context() as template_url:
        comparisons, blocked_requests = capture_screenshots(
            source_url=args.source_url,
            template_url=template_url,
            viewports=selected_viewports,
            output_dir=output_dir,
            timeout_ms=args.timeout_ms,
            pixel_threshold=args.pixel_threshold,
        )

        remote_audit_passed = bool(remote_audit.get("all_local")) if remote_audit is not None else True
        blocked_requests_passed = not blocked_requests
        report = {
            "source_url": args.source_url,
            "template_url": template_url,
            "threshold": args.threshold,
            "pixel_threshold": args.pixel_threshold,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "results": comparisons,
            "blocked_remote_requests": blocked_requests,
            "remote_audit": remote_audit,
            "all_passed": (
                all(item["diff_percent"] <= args.threshold for item in comparisons)
                and remote_audit_passed
                and blocked_requests_passed
            ),
        }
        json_report = output_dir / "fidelity_report.json"
        markdown = output_dir / "fidelity_report.md"
        json_report.write_text(json.dumps(report, indent=2, ensure_ascii=True), encoding="utf-8")
        markdown.write_text(
            markdown_report(
                source_url=args.source_url,
                template_url=template_url,
                threshold=args.threshold,
                pixel_threshold=args.pixel_threshold,
                comparisons=comparisons,
                blocked_requests=blocked_requests,
                remote_audit=remote_audit,
            ),
            encoding="utf-8",
        )

    print(f"[ok] Fidelity report JSON: {json_report}")
    print(f"[ok] Fidelity report MD:   {markdown}")

    if report["all_passed"]:
        print("[ok] All viewports passed the fidelity threshold.")
        return 0
    print("[warn] Fidelity threshold failed for one or more viewports.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
