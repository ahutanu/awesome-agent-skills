# Proven Practices

Use these external standards as the baseline for this skill's behavior.

## Sitemap discovery

- Google Search Central documents that `robots.txt` can declare sitemap locations with the `Sitemap:` directive, so inventory should read `robots.txt` before assuming `/sitemap.xml`.
  Source: [Google Search Central, robots.txt intro](https://developers.google.com/search/docs/crawling-indexing/robots/intro)
- The Sitemaps protocol defines both `urlset` and `sitemapindex` documents, so the crawler must support both.
  Source: [sitemaps.org protocol](https://www.sitemaps.org/protocol.html)

## Asset fidelity validation

- Playwright documents full-page screenshots directly; use them for desktop and mobile parity evidence.
  Source: [Playwright Python screenshots](https://playwright.dev/python/docs/screenshots)
- Playwright marks `networkidle` as discouraged for testing. Prefer `load` plus explicit waits/assertions over relying on `networkidle`.
  Source: [Playwright Python `page.goto`](https://playwright.dev/python/docs/api/class-page#page-goto)
- Playwright documents request routing and interception; use route blocking during template validation so hidden outbound dependencies are surfaced as failures, not silently tolerated.
  Source: [Playwright Python network guide](https://playwright.dev/python/docs/network)

## Practical implications for this skill

- Separate page discovery from asset discovery. Ordinary navigation links are crawl targets, not downloadable assets.
- Rewrite copied stylesheet dependencies as well as HTML references, or the bundle is not truly self-contained.
- For responsive frameworks that emit different DOMs by breakpoint, preserve more than one rendered snapshot and route to the correct localized variant at runtime.
- Treat successful local rendering as insufficient evidence. Validation must also block outbound requests so hidden remote dependencies fail loudly.
- Do not claim "perfect match" when remote requests are blocked, remote audits fail, or screenshot parity remains outside threshold.
- Use a small per-pixel intensity threshold in image diffing so font rasterization noise does not masquerade as a real UI regression.
