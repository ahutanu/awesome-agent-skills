# Workflow and Quality Gates

## Standard Execution

1. Run inventory:
```bash
python scripts/site_asset_inventory.py "https://example.com" --use-playwright
```

2. Run asset download:
```bash
python scripts/download_assets.py \
  --inventory assets/inventory/example.com/asset_inventory.json
```

3. Build template bundle:
```bash
python scripts/build_brand_template.py \
  --source-url "https://example.com" \
  --inventory assets/inventory/example.com/asset_inventory.json \
  --manifest assets/raw/example.com/download_manifest.json
```

4. Validate fidelity:
```bash
python scripts/validate_template_fidelity.py \
  --source-url "https://example.com" \
  --template-dir assets/templates/example.com/bundle \
  --threshold 2.5
```

## Acceptance Criteria

- Crawl all discovered sitemap URLs up to configured limits.
- Include both static HTML/CSS extraction and runtime network extraction for JS-heavy pages.
- Capture desktop and mobile rendered snapshots when Playwright is enabled, so responsive DOM variants are not collapsed into a single breakpoint.
- Download manifest must exist and list each successful asset with checksum.
- Template bundle must be self-contained (`assets/templates/<domain>/bundle`) and render without remote asset dependencies.
- When desktop and mobile DOMs diverge materially, emit localized `index.desktop.html` and `index.mobile.html` plus a single router `index.html`.
- `remote_reference_audit.json` must exist and show no unresolved HTML/CSS/JS network dependencies before claiming a self-contained bundle.
- Validation report must include desktop and mobile results, plus diff artifacts and the active per-pixel diff threshold.

## Failure Policy

- If Playwright is unavailable, run static crawl and report gap explicitly.
- If some assets fail download, still build template from available assets, but list unresolved URLs.
- If visual diff fails threshold, report failure and keep artifacts for manual tuning.
- If runtime-blocked requests appear during validation, treat the bundle as non-self-contained even when static HTML/CSS audits look clean.
- Do not treat anti-aliased text noise as a real regression; use a small pixel-intensity threshold so the gate reflects meaningful visual differences.
- Never claim "perfect match" without successful fidelity report.
