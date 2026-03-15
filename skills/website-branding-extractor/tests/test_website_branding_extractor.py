from __future__ import annotations

import base64
import functools
import importlib.util
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / "scripts"
INVENTORY_SCRIPT = SCRIPTS_DIR / "site_asset_inventory.py"
DOWNLOAD_SCRIPT = SCRIPTS_DIR / "download_assets.py"
BUILD_SCRIPT = SCRIPTS_DIR / "build_brand_template.py"
PIPELINE_SCRIPT = SCRIPTS_DIR / "run_branding_pipeline.py"
VALIDATE_SCRIPT = SCRIPTS_DIR / "validate_template_fidelity.py"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


inventory_module = load_module("site_asset_inventory", INVENTORY_SCRIPT)
download_module = load_module("download_assets", DOWNLOAD_SCRIPT)
build_module = load_module("build_brand_template", BUILD_SCRIPT)
pipeline_module = load_module("run_branding_pipeline", PIPELINE_SCRIPT)
validate_module = load_module("validate_template_fidelity", VALIDATE_SCRIPT)


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO6N8nQAAAAASUVORK5CYII="
)


class SilentHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args):  # noqa: A003
        return


class LocalSite:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.server: ThreadingHTTPServer | None = None
        self.thread: Thread | None = None
        self.base_url: str | None = None

    def __enter__(self) -> "LocalSite":
        handler = functools.partial(SilentHandler, directory=str(self.directory))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        assert self.server is not None
        self.server.shutdown()
        self.server.server_close()
        assert self.thread is not None
        self.thread.join(timeout=5)


def write_file(path: Path, content: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


class WebsiteBrandingExtractorTests(unittest.TestCase):
    def test_download_fetch_binary_can_ignore_ssl_verification(self) -> None:
        calls: dict[str, object] = {}

        class FakeResponse:
            status = 200
            headers = {
                "Content-Type": "image/png",
                "Content-Encoding": "",
            }

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

            def read(self) -> bytes:
                return PNG_BYTES

        def fake_urlopen(request, timeout=None, context=None):
            calls["timeout"] = timeout
            calls["context"] = context
            return FakeResponse()

        with mock.patch.object(download_module, "urlopen", side_effect=fake_urlopen):
            status, content_type, body = download_module.fetch_binary(
                "https://example.com/logo.png",
                timeout=3.0,
                user_agent="test-agent",
                ignore_ssl_errors=True,
            )

        self.assertEqual(status, 200)
        self.assertEqual(content_type, "image/png")
        self.assertEqual(body, PNG_BYTES)
        self.assertEqual(calls["timeout"], 3.0)
        self.assertIsNotNone(calls["context"])

    def test_build_fetch_html_can_ignore_ssl_verification(self) -> None:
        calls: dict[str, object] = {}

        class FakeResponse:
            headers = {"Content-Encoding": ""}

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

            def read(self) -> bytes:
                return b"<html><body>ok</body></html>"

        def fake_urlopen(request, timeout=None, context=None):
            calls["timeout"] = timeout
            calls["context"] = context
            return FakeResponse()

        with mock.patch.object(build_module, "urlopen", side_effect=fake_urlopen):
            html = build_module.fetch_html(
                "https://example.com",
                timeout=5.0,
                user_agent="test-agent",
                ignore_ssl_errors=True,
            )

        self.assertEqual(html, "<html><body>ok</body></html>")
        self.assertEqual(calls["timeout"], 5.0)
        self.assertIsNotNone(calls["context"])

    def test_inventory_canonicalize_url_percent_encodes_spaces(self) -> None:
        canonical = inventory_module.canonicalize_url(
            "https://example.com/static/download (22).png?name=hero image"
        )

        self.assertEqual(
            canonical,
            "https://example.com/static/download%20%2822%29.png?name=hero%20image",
        )

    def test_download_fetch_binary_percent_encodes_unsafe_url_characters(self) -> None:
        calls: dict[str, object] = {}

        class FakeResponse:
            status = 200
            headers = {
                "Content-Type": "image/png",
                "Content-Encoding": "",
            }

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

            def read(self) -> bytes:
                return PNG_BYTES

        def fake_urlopen(request, timeout=None, context=None):
            calls["full_url"] = request.full_url
            return FakeResponse()

        with mock.patch.object(download_module, "urlopen", side_effect=fake_urlopen):
            status, content_type, body = download_module.fetch_binary(
                "https://example.com/static/download (22).png?name=hero image",
                timeout=3.0,
                user_agent="test-agent",
                ignore_ssl_errors=False,
            )

        self.assertEqual(status, 200)
        self.assertEqual(content_type, "image/png")
        self.assertEqual(body, PNG_BYTES)
        self.assertEqual(
            calls["full_url"],
            "https://example.com/static/download%20%2822%29.png?name=hero%20image",
        )

    def test_pipeline_threads_ignore_ssl_errors_to_network_steps(self) -> None:
        commands: list[list[str]] = []

        def fake_run_step(cmd: list[str]) -> None:
            commands.append(cmd)

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_root = Path(tmp_dir) / "assets"
            argv = [
                str(PIPELINE_SCRIPT),
                "--url",
                "https://example.com",
                "--assets-root",
                str(output_root),
                "--validate",
                "--ignore-ssl-errors",
            ]
            with mock.patch.object(pipeline_module, "run_step", side_effect=fake_run_step):
                with mock.patch.object(sys, "argv", argv):
                    result = pipeline_module.main()

        self.assertEqual(result, 0)
        self.assertEqual(len(commands), 4)
        for cmd in commands[:3]:
            self.assertIn("--ignore-ssl-errors", cmd)
        self.assertNotIn("--ignore-ssl-errors", commands[3])

    def test_download_marks_html_fallback_asset_as_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            site_dir = Path(tmp_dir) / "site"
            write_file(
                site_dir / "broken-icon.svg",
                "<!doctype html><html><body>not-an-asset</body></html>",
            )

            with LocalSite(site_dir) as site:
                inventory_path = Path(tmp_dir) / "asset_inventory.json"
                inventory_path.write_text(
                    json.dumps(
                        {
                            "source_url": site.base_url,
                            "assets": [
                                {
                                    "url": f"{site.base_url}/broken-icon.svg",
                                    "types": ["icon"],
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )

                output_dir = Path(tmp_dir) / "raw"
                subprocess.run(
                    [
                        sys.executable,
                        str(DOWNLOAD_SCRIPT),
                        "--inventory",
                        str(inventory_path),
                        "--output-dir",
                        str(output_dir),
                    ],
                    check=True,
                )

                manifest = json.loads((output_dir / "download_manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["stats"]["downloaded"], 0)
                self.assertEqual(manifest["stats"]["failed"], 1)
                self.assertEqual(manifest["assets"][0]["status"], "error")
                self.assertIn("HTML fallback", manifest["assets"][0]["error"])

    def test_extract_stylesheet_urls_from_assets_includes_runtime_discovered_stylesheets(self) -> None:
        urls = inventory_module.extract_stylesheet_urls_from_assets(
            [
                {"url": "https://fonts.googleapis.com/css2?family=Source+Code+Pro", "types": ["other", "stylesheet"]},
                {"url": "https://example.com/app.css", "types": ["stylesheet"]},
                {"url": "https://example.com/logo.png", "types": ["image"]},
            ]
        )
        self.assertEqual(
            urls,
            {
                "https://fonts.googleapis.com/css2?family=Source+Code+Pro",
                "https://example.com/app.css",
            },
        )

    def test_classify_asset_treats_img_png_as_image(self) -> None:
        candidate = inventory_module.Candidate(
            raw_url="/images/logo.png",
            tag="img",
            attr="src",
            attrs={},
            source="html_attribute",
        )
        asset_type = inventory_module.classify_asset(candidate, "https://example.com/images/logo.png")
        self.assertEqual(asset_type, "image")

    def test_css_url_extraction_ignores_commented_imports(self) -> None:
        css_text = textwrap.dedent(
            """
            /* @import "compass/css3/columns"; */
            body { background-image: url("/images/bg.png"); }
            """
        )
        refs = inventory_module.extract_css_urls(css_text)
        self.assertEqual(refs, ["/images/bg.png"])

    def test_remote_script_reference_detection_looks_for_real_network_patterns(self) -> None:
        script = textwrap.dedent(
            """
            // https://example.com/in-comment
            fetch("https://api.example.com/status");
            var note = "https://docs.example.com/help";
            $.ajax({ url: "https://cdn.example.com/data.json" });
            """
        )
        refs = build_module.extract_remote_script_references(script)
        self.assertEqual(
            refs,
            [
                "https://api.example.com/status",
                "https://cdn.example.com/data.json",
            ],
        )

    def test_inventory_discovers_internal_pages_and_skips_anchor_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            site_dir = Path(tmp_dir) / "site"
            write_file(
                site_dir / "index.html",
                textwrap.dedent(
                    """
                    <!doctype html>
                    <html>
                    <head>
                      <link rel="stylesheet" href="/styles/site.css" />
                    </head>
                    <body>
                      <a href="/about.html">About</a>
                      <img src="/images/logo.png" alt="Logo" />
                    </body>
                    </html>
                    """
                ).strip(),
            )
            write_file(
                site_dir / "about.html",
                textwrap.dedent(
                    """
                    <!doctype html>
                    <html>
                    <body>
                      <img src="/images/about.png" alt="About" />
                    </body>
                    </html>
                    """
                ).strip(),
            )
            write_file(
                site_dir / "styles" / "site.css",
                'body { background-image: url("/images/bg.png"); } '
                '@font-face { font-family: "Brand"; src: url("/fonts/brand.woff2"); }',
            )
            write_file(site_dir / "images" / "logo.png", PNG_BYTES)
            write_file(site_dir / "images" / "about.png", PNG_BYTES)
            write_file(site_dir / "images" / "bg.png", PNG_BYTES)
            write_file(site_dir / "fonts" / "brand.woff2", b"fakefont")

            with LocalSite(site_dir) as site:
                output_dir = Path(tmp_dir) / "out"
                subprocess.run(
                    [
                        sys.executable,
                        str(INVENTORY_SCRIPT),
                        f"{site.base_url}/index.html",
                        "--output-dir",
                        str(output_dir),
                        "--max-pages",
                        "10",
                    ],
                    check=True,
                )

                inventory = json.loads((output_dir / "asset_inventory.json").read_text(encoding="utf-8"))
                page_urls = {page["url"] for page in inventory["pages"]}
                asset_urls = {asset["url"] for asset in inventory["assets"]}

                self.assertIn(f"{site.base_url}/index.html", page_urls)
                self.assertIn(f"{site.base_url}/about.html", page_urls)
                self.assertIn(f"{site.base_url}/images/logo.png", asset_urls)
                self.assertIn(f"{site.base_url}/images/about.png", asset_urls)
                self.assertIn(f"{site.base_url}/images/bg.png", asset_urls)
                self.assertIn(f"{site.base_url}/fonts/brand.woff2", asset_urls)
                self.assertNotIn(f"{site.base_url}/about.html", asset_urls)

    def test_inventory_uses_off_host_sitemap_from_robots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            primary_dir = Path(tmp_dir) / "primary"
            sitemap_dir = Path(tmp_dir) / "sitemap"

            write_file(
                primary_dir / "index.html",
                "<html><body><img src='/images/home.png' alt='home' /></body></html>",
            )
            write_file(
                primary_dir / "landing.html",
                "<html><body><img src='/images/landing.png' alt='landing' /></body></html>",
            )
            write_file(primary_dir / "images" / "home.png", PNG_BYTES)
            write_file(primary_dir / "images" / "landing.png", PNG_BYTES)

            with LocalSite(primary_dir) as primary, LocalSite(sitemap_dir) as sitemap_host:
                write_file(
                    primary_dir / "robots.txt",
                    f"Sitemap: {sitemap_host.base_url}/sitemap.xml\n",
                )
                write_file(
                    sitemap_dir / "sitemap.xml",
                    textwrap.dedent(
                        f"""
                        <?xml version="1.0" encoding="UTF-8"?>
                        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
                          <url><loc>{primary.base_url}/index.html</loc></url>
                          <url><loc>{primary.base_url}/landing.html</loc></url>
                        </urlset>
                        """
                    ).strip(),
                )

                output_dir = Path(tmp_dir) / "inventory-offhost"
                subprocess.run(
                    [
                        sys.executable,
                        str(INVENTORY_SCRIPT),
                        f"{primary.base_url}/index.html",
                        "--output-dir",
                        str(output_dir),
                        "--max-pages",
                        "10",
                    ],
                    check=True,
                )

                inventory = json.loads((output_dir / "asset_inventory.json").read_text(encoding="utf-8"))
                page_urls = {page["url"] for page in inventory["pages"]}
                self.assertIn(f"{primary.base_url}/landing.html", page_urls)

    def test_build_template_rewrites_css_and_audits_remote_refs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            site_dir = Path(tmp_dir) / "site"
            write_file(
                site_dir / "index.html",
                textwrap.dedent(
                    """
                    <!doctype html>
                    <html>
                    <head>
                      <link rel="stylesheet" href="/styles/site.css" />
                    </head>
                    <body>
                      <img src="/images/logo.png" alt="Logo" />
                    </body>
                    </html>
                    """
                ).strip(),
            )
            write_file(
                site_dir / "styles" / "site.css",
                'body { background-image: url("/images/bg.png"); } '
                '@font-face { font-family: "Brand"; src: url("/fonts/brand.woff2"); }',
            )
            write_file(site_dir / "images" / "logo.png", PNG_BYTES)
            write_file(site_dir / "images" / "bg.png", PNG_BYTES)
            write_file(site_dir / "fonts" / "brand.woff2", b"fakefont")

            with LocalSite(site_dir) as site:
                inventory_dir = Path(tmp_dir) / "inventory"
                raw_dir = Path(tmp_dir) / "raw"
                bundle_dir = Path(tmp_dir) / "bundle"

                subprocess.run(
                    [
                        sys.executable,
                        str(INVENTORY_SCRIPT),
                        f"{site.base_url}/index.html",
                        "--output-dir",
                        str(inventory_dir),
                        "--max-pages",
                        "10",
                    ],
                    check=True,
                )
                subprocess.run(
                    [
                        sys.executable,
                        str(DOWNLOAD_SCRIPT),
                        "--inventory",
                        str(inventory_dir / "asset_inventory.json"),
                        "--output-dir",
                        str(raw_dir),
                    ],
                    check=True,
                )
                subprocess.run(
                    [
                        sys.executable,
                        str(BUILD_SCRIPT),
                        "--source-url",
                        f"{site.base_url}/index.html",
                        "--inventory",
                        str(inventory_dir / "asset_inventory.json"),
                        "--manifest",
                        str(raw_dir / "download_manifest.json"),
                        "--output-dir",
                        str(bundle_dir),
                    ],
                    check=True,
                )

                audit = json.loads((bundle_dir / "remote_reference_audit.json").read_text(encoding="utf-8"))
                self.assertTrue(audit["all_local"])

                css_files = list(bundle_dir.rglob("site.css"))
                self.assertEqual(len(css_files), 1)
                css_text = css_files[0].read_text(encoding="utf-8")
                self.assertIn("../images/bg.png", css_text)
                self.assertIn("../fonts/brand.woff2", css_text)
                self.assertNotIn("http://", css_text)
                self.assertNotIn("https://", css_text)

    def test_bundle_audit_flags_missing_root_relative_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            bundle_dir = Path(tmp_dir) / "bundle"
            write_file(
                bundle_dir / "index.html",
                textwrap.dedent(
                    """
                    <!doctype html>
                    <html>
                    <head>
                      <link rel="icon" href="/missing.ico?cache=1" />
                    </head>
                    <body>
                      <img src="assets/logo.png" alt="Logo" />
                    </body>
                    </html>
                    """
                ).strip(),
            )
            write_file(bundle_dir / "assets" / "logo.png", PNG_BYTES)

            audit = build_module.audit_bundle_for_remote_references(bundle_dir)

            self.assertFalse(audit["all_local"])
            self.assertEqual(audit["html_refs"], [])
            self.assertEqual(audit["css_refs"], [])
            self.assertEqual(audit["js_refs"], [])
            self.assertEqual(len(audit["missing_local_refs"]), 1)
            self.assertEqual(audit["missing_local_refs"][0]["url"], "/missing.ico?cache=1")

    def test_bundle_audit_ignores_directories_with_js_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            bundle_dir = Path(tmp_dir) / "bundle"
            write_file(
                bundle_dir / "index.html",
                "<!doctype html><html><body><script src=\"assets/app.js\"></script></body></html>",
            )
            write_file(bundle_dir / "assets" / "app.js", "console.log('ok');")
            write_file(
                bundle_dir / "assets" / "vendor.js" / "nested.js",
                "console.log('nested');",
            )

            audit = build_module.audit_bundle_for_remote_references(bundle_dir)

            self.assertTrue(audit["all_local"])
            self.assertEqual(audit["js_refs"], [])
            self.assertEqual(audit["missing_local_refs"], [])

    def test_bundle_audit_ignores_unreferenced_remote_js_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            bundle_dir = Path(tmp_dir) / "bundle"
            write_file(
                bundle_dir / "index.html",
                "<!doctype html><html><body><h1>Static</h1></body></html>",
            )
            write_file(
                bundle_dir / "assets" / "unused.js",
                'fetch("https://api.example.com/data");',
            )

            audit = build_module.audit_bundle_for_remote_references(bundle_dir)

            self.assertTrue(audit["all_local"])
            self.assertEqual(audit["js_refs"], [])

    def test_sanitize_static_html_removes_scripts_and_script_preloads(self) -> None:
        html = textwrap.dedent(
            """
            <!doctype html>
            <html>
            <head>
              <link rel="preload" as="script" href="/app.js" />
              <link rel="stylesheet" href="/site.css" />
              <link rel="preload" as="font" href="/font.woff2" />
              <script src="assets/runtime.js"></script>
              <script src="https://cdn.example.com/remote.js"></script>
            </head>
            <body>
              <h1>Hello</h1>
              <script>window.test = true;</script>
            </body>
            </html>
            """
        ).strip()

        sanitized = build_module.sanitize_html_for_static_bundle(html)

        self.assertIn('rel="stylesheet"', sanitized)
        self.assertIn('as="font"', sanitized)
        self.assertNotIn('as="script"', sanitized)
        self.assertIn('src="assets/runtime.js"', sanitized)
        self.assertNotIn("cdn.example.com/remote.js", sanitized)
        self.assertNotIn("window.test = true", sanitized)

    def test_sanitize_static_html_drops_localized_tracking_scripts_but_keeps_app_runtime(self) -> None:
        html = textwrap.dedent(
            """
            <!doctype html>
            <html>
            <head>
              <script src="assets/widget.intercom.io/widget/wa62ypoh.bin"></script>
              <script src="assets/www.googletagmanager.com/gtm__q49ea1d71.js"></script>
              <script src="assets/events.framer.com/script__qf67bbdbf.js"></script>
              <script src="assets/www.example.com/.netlify/scripts/rum.bin"></script>
              <script src="assets/framerusercontent.com/sites/site/script_main.DtozGZBv.mjs"></script>
              <script src="assets/www.example.com/static/app.js"></script>
            </head>
            <body></body>
            </html>
            """
        ).strip()

        sanitized = build_module.sanitize_html_for_static_bundle(html)

        self.assertNotIn("widget.intercom.io", sanitized)
        self.assertNotIn("www.googletagmanager.com", sanitized)
        self.assertNotIn("events.framer.com", sanitized)
        self.assertNotIn(".netlify/scripts/rum", sanitized)
        self.assertIn("framerusercontent.com/sites/site/script_main", sanitized)
        self.assertIn("assets/www.example.com/static/app.js", sanitized)

    def test_sanitize_static_html_removes_framer_editor_iframes(self) -> None:
        html = textwrap.dedent(
            """
            <!doctype html>
            <html>
            <body>
              <iframe src="https://framer.com/edit?foo=bar"></iframe>
              <iframe src="about:blank"></iframe>
              <iframe src="https://www.youtube.com/embed/demo"></iframe>
            </body>
            </html>
            """
        ).strip()

        sanitized = build_module.sanitize_html_for_static_bundle(html)

        self.assertNotIn("framer.com/edit", sanitized)
        self.assertNotIn("about:blank", sanitized)
        self.assertIn("youtube.com/embed/demo", sanitized)

    def test_extract_remote_script_references_detects_dynamic_module_imports(self) -> None:
        script = textwrap.dedent(
            """
            await import("https://framer.com/edit/init.mjs");
            import editor from "https://cdn.example.com/editor.mjs";
            importScripts("//cdn.example.com/worker.js");
            """
        ).strip()

        refs = build_module.extract_remote_script_references(script)

        self.assertIn("https://framer.com/edit/init.mjs", refs)
        self.assertIn("https://cdn.example.com/editor.mjs", refs)
        self.assertIn("//cdn.example.com/worker.js", refs)

    def test_rewrite_copied_scripts_localizes_framer_editor_import_to_stub(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            source_js = Path(tmp_dir) / "raw" / "framer" / "script_main.mjs"
            write_file(
                source_js,
                'export async function boot() { return import("https://framer.com/edit/init.mjs"); }',
            )
            bundle_dir = Path(tmp_dir) / "bundle"
            bundle_path = "assets/framerusercontent.com/sites/site/script_main.mjs"
            write_file(bundle_dir / bundle_path, source_js.read_text(encoding="utf-8"))

            build_module.rewrite_copied_scripts(
                copied_assets=[
                    {
                        "local_path": str(source_js),
                        "bundle_path": bundle_path,
                    }
                ],
                output_dir=bundle_dir,
            )

            rewritten = (bundle_dir / bundle_path).read_text(encoding="utf-8")
            stub_path = bundle_dir / "assets" / "__stubs__" / "framer-edit-init.mjs"

            self.assertNotIn("https://framer.com/edit/init.mjs", rewritten)
            self.assertIn("__stubs__/framer-edit-init.mjs", rewritten)
            self.assertTrue(stub_path.exists())
            self.assertIn("createEditorBar", stub_path.read_text(encoding="utf-8"))

    def test_load_reference_html_prefers_rendered_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            rendered_path = Path(tmp_dir) / "rendered.html"
            rendered_path.write_text("<html><body>rendered snapshot</body></html>", encoding="utf-8")
            inventory = {
                "rendered_pages": [
                    {
                        "url": "https://example.com/",
                        "html_path": str(rendered_path),
                    }
                ]
            }

            html, source = build_module.load_reference_html(
                reference_page="https://example.com/",
                inventory=inventory,
                timeout=3.0,
                user_agent="test-agent",
                ignore_ssl_errors=False,
            )

            self.assertEqual(html, "<html><body>rendered snapshot</body></html>")
            self.assertEqual(source, f"rendered_snapshot:{rendered_path}")

    def test_load_reference_html_variants_prefers_viewport_specific_snapshots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            desktop_path = Path(tmp_dir) / "desktop.html"
            mobile_path = Path(tmp_dir) / "mobile.html"
            desktop_path.write_text("<html><body>desktop snapshot</body></html>", encoding="utf-8")
            mobile_path.write_text("<html><body>mobile snapshot</body></html>", encoding="utf-8")
            inventory = {
                "rendered_pages": [
                    {
                        "url": "https://example.com/",
                        "viewport": "desktop",
                        "html_path": str(desktop_path),
                    },
                    {
                        "url": "https://example.com/",
                        "viewport": "mobile",
                        "html_path": str(mobile_path),
                    },
                ]
            }

            variants = build_module.load_reference_html_variants(
                reference_page="https://example.com/",
                inventory=inventory,
                timeout=3.0,
                user_agent="test-agent",
                ignore_ssl_errors=False,
            )

            self.assertEqual(variants["desktop"]["html"], "<html><body>desktop snapshot</body></html>")
            self.assertEqual(variants["mobile"]["html"], "<html><body>mobile snapshot</body></html>")
            self.assertEqual(variants["desktop"]["source"], f"rendered_snapshot:{desktop_path}")
            self.assertEqual(variants["mobile"]["source"], f"rendered_snapshot:{mobile_path}")

    def test_build_responsive_entrypoint_routes_between_variants(self) -> None:
        html = build_module.build_responsive_entrypoint_html(
            desktop_entry="index.desktop.html",
            mobile_entry="index.mobile.html",
            breakpoint=767,
        )

        self.assertIn("matchMedia", html)
        self.assertIn("index.desktop.html", html)
        self.assertIn("index.mobile.html", html)
        self.assertIn("767px", html)

    def test_calculate_changed_pixel_percentage_ignores_low_intensity_noise(self) -> None:
        histogram = [0] * 256
        histogram[0] = 90
        histogram[3] = 5
        histogram[10] = 5

        diff_percent = validate_module.calculate_changed_pixel_percentage(
            histogram=histogram,
            total_pixels=100,
            pixel_threshold=4,
        )

        self.assertEqual(diff_percent, 5.0)


if __name__ == "__main__":
    unittest.main()
