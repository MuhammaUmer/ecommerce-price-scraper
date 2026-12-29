# E-Commerce Price & Catalog Scraper

**Author:** Muhammad Umer
**Status:** Working scraper platform, tested on public storefronts.

## Problem
Stores need competitor price/stock intelligence and clean catalog data, but
every platform exposes products differently. This system extracts, normalizes,
and exports catalog data from public e-commerce storefronts into analysis-ready
CSV/Excel.

## Features
- Dual engines: fast HTTP (requests) and browser automation (Playwright)
  for JavaScript-heavy pages
- Platform detection and parsers (Shopify and generic storefronts)
- Catalog normalization: prices, variants, stock, margins
- Checkpoint/resume for long runs, deduplication, data validation
- CSV/Excel exporters, including an intelligence workbook
- Streamlit UI for non-technical operators

## Tech
Python, Playwright, requests, BeautifulSoup, pandas/openpyxl, Streamlit.

## Run
```bash
pip install -r requirements.txt
python -m agency_scraper.app   # or see README details below
```

## Honest status
Built and live-tested against public stores in Dec 2026. Respect each site's
robots.txt and terms; use only on data you are allowed to collect.

---

# Agency Data Scraper & Multi-Store E-Commerce Intelligence Platform

Production-grade Python B2B web scraping, data standardization, cross-store catalog intelligence, checkpoint/resume, and customer-ready Excel/CSV export system with a Streamlit UI.

## Windows One-Click Startup

Double-click **`run_app.bat`** inside `agency_scraper/`, or open PowerShell in `agency_scraper/` and run:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
playwright install chromium
streamlit run app.py
```

If PowerShell blocks script activation on first run, allow local virtual environment activation for the current user:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

## One-Command Prospect Pipeline (token-free, 2026-12-10)

The scraper does everything end-to-end — no LLM/token use in scraping,
matching or report generation. The agent only runs the command and sends
the generated files. Per prospect it automatically: verifies Shopify,
scrapes prospect + competitors (extraction cascade, disk cache, polite
rate limits), normalizes/dedupes/category-maps/junk-filters, matches exact
same products (GTIN/SKU/style-code/brand+title, labelled Similar
supplement, flags if under 20 matches), and writes THREE well-formatted
CSVs + `summary.json` + `email-draft.txt` per prospect.

Agent's job is only: select store + competitors, send the URLs. Scraper
makes the three CSVs (matching products, prospect products, competitor
products) + summary + email draft.

```bash
cd ~/workspace/scraper-v3
.venv/bin/python -m agency_scraper.pipeline \
  --prospect https://packershoes.com \
  --competitors https://bdgastore.com https://shop.extrabutterny.com \
  --email orders@packershoes.com \
  --out output/
```

Optional batch of 20 (config: JSON or YAML, see
`agency_scraper/prospects.example.json`):

```bash
.venv/bin/python -m agency_scraper.pipeline --config prospects.json \
  --out output/ --limit 20
```

Batch state lives in `<out>/state.json`: already-done prospects are
skipped on re-run (resume), failures are isolated per prospect and
retried next run, `--force` redoes everything. Log: `<out>/pipeline.log`.
Output per prospect: `<out>/<store>/{Store}-1-Prospect-Products.csv`,
`{Store}-2-Matching-Products.csv`, `{Store}-3-Competitor-Products.csv`,
`summary.json` (counts, cheaper split, biggest gaps, spot-check sample),
`email-draft.txt` (ready to send with the 3 CSVs attached).

## Running the Automated Test Suite

```powershell
.\.venv\Scripts\Activate.ps1
pytest -m "not live" -v
pytest -m live -v
```

## Supported Modes

### Mode A — Single Store Extraction (Preserved)
1. **Shopify Products**: Public `/products.json`, `/collections/<handle>/products.json`, product sitemaps/sitemap indexes, `/products/<handle>.json` & `.js` (cents conversion), embedded product JSON, JSON-LD, OpenGraph, and optional Playwright fallback with atomic checkpoint/resume.
2. **E-commerce Products**: Auto-detection or explicit adapter selection (`Shopify`, `WooCommerce`, `Magento`, `BigCommerce`, `Generic`), optional Playwright rendering, and custom CSS selectors.
3. **Business Listings**: Container + field selectors, attribute extraction (`href`, `src`, `content`, `data-*`), relative-to-absolute URL resolution, pagination, and custom fields.

### Mode B — Multi-Store Intelligence
1. **Coordinated Client + Competitor Jobs**: Configure one client Shopify store and one or more competitor Shopify stores with independent per-store product limits (recommended 250–500; customizable), platform verification via `PlatformDetector`, cross-store cookie/session isolation, partial-success preservation, and store-scoped checkpoints/resume.
2. **Standardization, Completeness & Quality Engine**: Preserves original store identity, deduplicates variants, cleans invalid compare-at prices, enforces variant-level min/max prices, flags mixed currencies, avoids placing `product_id` into SKU fields, and separates **Extraction Completion %** (extracted vs requested limit) from **Record Quality** (`Validated`, `Valid with warnings`, `Incomplete`, `Invalid`, `Unverified`).
3. **Category-Aware Product Matching Engine**: Conservative multi-tier matching (`GTIN/barcode`, `SKU + context`, `Brand + normalized title`, `Attribute-safe similarity`) with category-domain compatibility checks (preventing e.g. cosmetics vs clothing false matches), producing `Exact Match`, `Probable Match`, `Possible Match`, and `Unmatched` with explicit evidence and human-review flags.
4. **Price Comparison & Catalog Opportunity Analysis**: Computes `Competitor - Client` and `% Diff` strictly for positive, matching currencies (never assuming exchange rates), distinguishes all **Competitor-Only Products** from **Vetted Potential Catalog Opportunities Requiring Review** (filtering out gift cards, replacement parts, incomplete items, and out-of-scope categories without claiming demand or profitability), and summarizes category coverage.
5. **Customer-Ready Excel Workbooks**: Automatically exports three formatted, hyperlinked, filtered workbooks to `agency_scraper/output/`:
   - `Client_Store_Data.xlsx` (7 worksheets)
   - `Competitor_Stores_Data.xlsx` (7 worksheets)
   - `Ecommerce_Intelligence_Report.xlsx` (11 worksheets; uses Excel's <=31-character tab names `"Missing From Client Store"` and `"Missing From Competitor Stores"` with full titles in the sheet header banner)

## Known Limitations

- Public catalog scraping cannot observe or claim actual sales volume, revenue, profit margins, conversion rates, customer demand, or warehouse inventory turnover.
- Sites protected by strict bot/WAF firewalls (HTTP 401/403), CAPTCHAs, or store-wide HTTP 429 limits stop cleanly and preserve partial data without bypassing restrictions.
- Playwright browser rendering requires running `playwright install chromium` locally.

## Per-Gig Scrapers (2026-12-11)

Separate scraper per gig on the same engine — see
`agency_scraper/gigs/README.md`:
lead generation, recruiting leads, web scraping/extraction,
data entry/cleaning/enrichment, agency white-label.
PriceEye pipeline above is unchanged.


## Completeness gate (2026-12-11)
Only complete rows ship: every required field present and valid.
Missing fields are enriched from other public pages of the same site
first; rows still incomplete are excluded, flagged in
`<stem>-incomplete.csv`, and never counted. `<stem>-completeness.json`
reports total/complete/excluded and missing count + rate per field.
