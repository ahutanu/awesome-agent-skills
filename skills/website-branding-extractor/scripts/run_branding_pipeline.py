#!/usr/bin/env python3
"""Run the full branding extraction workflow in one command."""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse


def slug_domain(url: str) -> str:
    return "".join(c if c.isalnum() or c in "-." else "-" for c in urlparse(url).netloc.lower()).strip("-") or "site"


def run_step(cmd: list[str]) -> None:
    print(f"[run] {shlex.join(cmd)}", flush=True)
    completed = subprocess.run(cmd, check=False)
    if completed.returncode != 0:
        raise SystemExit(f"Step failed with code {completed.returncode}: {shlex.join(cmd)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Execute inventory -> download -> template -> validate pipeline.")
    parser.add_argument("--url", required=True, help="Source site URL")
    parser.add_argument("--use-playwright", action="store_true", help="Enable runtime asset capture in inventory step")
    parser.add_argument("--validate", action="store_true", help="Run visual fidelity validation at the end")
    parser.add_argument("--max-pages", type=int, default=300, help="Maximum pages for sitemap/page crawl")
    parser.add_argument(
        "--ignore-ssl-errors",
        action="store_true",
        help="Allow crawling and download steps to proceed when the source uses an invalid TLS certificate",
    )
    parser.add_argument(
        "--assets-root",
        type=Path,
        help="Override assets root (default: <skill>/assets)",
    )
    parser.add_argument("--threshold", type=float, default=2.5, help="Fidelity threshold percentage")
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    skill_root = script_dir.parent
    assets_root = args.assets_root or (skill_root / "assets")
    domain = slug_domain(args.url)

    inventory_dir = assets_root / "inventory" / domain
    raw_dir = assets_root / "raw" / domain
    template_dir = assets_root / "templates" / domain / "bundle"
    validation_dir = assets_root / "validation" / domain

    inventory_script = script_dir / "site_asset_inventory.py"
    download_script = script_dir / "download_assets.py"
    template_script = script_dir / "build_brand_template.py"
    validate_script = script_dir / "validate_template_fidelity.py"

    python = sys.executable

    inventory_cmd = [
        python,
        str(inventory_script),
        args.url,
        "--output-dir",
        str(inventory_dir),
        "--max-pages",
        str(args.max_pages),
    ]
    if args.use_playwright:
        inventory_cmd.append("--use-playwright")
    if args.ignore_ssl_errors:
        inventory_cmd.append("--ignore-ssl-errors")
    run_step(inventory_cmd)

    inventory_json = inventory_dir / "asset_inventory.json"
    run_step(
        [
            python,
            str(download_script),
            "--inventory",
            str(inventory_json),
            "--output-dir",
            str(raw_dir),
        ]
        + (["--ignore-ssl-errors"] if args.ignore_ssl_errors else [])
    )

    manifest_json = raw_dir / "download_manifest.json"
    run_step(
        [
            python,
            str(template_script),
            "--source-url",
            args.url,
            "--inventory",
            str(inventory_json),
            "--manifest",
            str(manifest_json),
            "--output-dir",
            str(template_dir),
        ]
        + (["--ignore-ssl-errors"] if args.ignore_ssl_errors else [])
    )

    if args.validate:
        run_step(
            [
                python,
                str(validate_script),
                "--source-url",
                args.url,
                "--template-dir",
                str(template_dir),
                "--output-dir",
                str(validation_dir),
                "--threshold",
                str(args.threshold),
            ]
        )

    print("")
    print("[done] Branding extraction pipeline completed.")
    print(f"[path] Inventory: {inventory_dir / 'asset_inventory.json'}")
    print(f"[path] Download manifest: {raw_dir / 'download_manifest.json'}")
    print(f"[path] Template bundle: {template_dir}")
    if args.validate:
        print(f"[path] Validation report: {validation_dir / 'fidelity_report.json'}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
