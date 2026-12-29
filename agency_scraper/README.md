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
6. **Three-File CSV Output** (`intelligence/three_file_output.py`, demo in `output-demo/three-file/`): `All_Products_Compared.csv` (one row per product, all stores), `Matching_Products.csv` (one row per matched pair only), and `Intelligence_Report_Gemini.csv` + `.md` (Gemini executive summary, top products to add, price gaps, missing products — every AI line source-labelled, no invented sales figures). A 2-website same-niche test (Packer Shoes vs Bodega) with a client-ready verdict lives in `output-demo/three-file/pair-test-packer-bodega/CLIENT_READY_CHECK.md`.
7. **Standard Client Dashboard** (`multi_store_ui.py`, sections in order): 1. PriceEye Package (Starter $100 / Ads Management $200, real gating), 2. Cluster Scan (selected product types only), 3. Client Product Research — the client types 1–10 products (name, description, quantity + optional brand/price), Gemini researches each against the current run's catalogue, and **Push Now** instantly exports all of them to `Client_Researched_Products.csv` (Shopify import format, with the client's typed quantities); 4. Add New Products from the dashboard; 5. Ads (Meta & other networks, honestly gated NOT CONNECTED — the client connects their own accounts and pays all ad spend); 6. Monitoring summary. No direct push into Shopify — that needs the client's Shopify access, which is not connected yet.
8. **Client Product Research module** (`intelligence/client_product_research.py`, tests in `tests/test_client_product_research.py`, sample in `output-demo/client-research-sample/`): pure functions for validation, Gemini prompt/parse, rule-based fallback (source-labelled, never invents sales or a competitor price), and the Shopify import mapping. A suggested price is only given when a matching/near-matching product exists in the current run's catalogue; otherwise the price is blank and the report says "no competitor price found".

## Known Limitations

- Public catalog scraping cannot observe or claim actual sales volume, revenue, profit margins, conversion rates, customer demand, or warehouse inventory turnover.
- Sites protected by strict bot/WAF firewalls (HTTP 401/403), CAPTCHAs, or store-wide HTTP 429 limits stop cleanly and preserve partial data without bypassing restrictions.
- Playwright browser rendering requires running `playwright install chromium` locally.
