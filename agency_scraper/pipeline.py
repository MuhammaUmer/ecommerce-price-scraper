"""One-command PriceEye prospect pipeline (2026-12-10, Umer).

Token-free: no LLM calls anywhere in this module. The agent only runs
the CLI and sends the generated files.

Per prospect, automatically:
  verify Shopify -> scrape prospect + competitors (extraction cascade,
  disk cache, polite rate limits) -> normalize/dedupe/category-map/
  junk-filter -> match exact same products (+ labelled Similar
  supplement) -> THREE well-formatted CSVs + summary.json +
  email-draft.txt.

Batch mode processes a config list (e.g. 20 prospects) with a state
file (skip already-done, resume), per-prospect error isolation and a
log file.

Usage: see README.md "One-command prospect pipeline".
"""
from __future__ import annotations

import argparse
import csv
import os as _os
import sys as _sys

# Allow `python -m agency_scraper.pipeline` from scraper-v3/ as well as
# `python pipeline.py` from agency_scraper/: internal modules use flat
# imports (engines.*, intelligence.*), so put this directory on sys.path.
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("pipeline")

MIN_MATCHES = 20
MIN_PRODUCTS_SCRAPED = 100

PROSPECT_COLUMNS = ["Store", "Product Title", "Brand", "SKU", "Image URL",
                    "Price USD", "Compare-At USD", "Variant", "Availability",
                    "Product URL", "Category"]
MATCHING_COLUMNS = ["Image URL", "Product", "Brand", "SKU", "Your Price USD",
                    "Competitor Store", "Competitor Product", "Competitor SKU",
                    "Competitor Price USD", "Difference USD (You - Competitor)",
                    "Who Is Cheaper", "Your Availability",
                    "Competitor Availability", "Your Product URL",
                    "Competitor Product URL", "Competitor Image URL",
                    "Match Basis"]


# ---------------------------------------------------------------- config
@dataclass
class Competitor:
    name: str
    domain: str


@dataclass
class Prospect:
    name: str
    domain: str
    email: str = ""
    competitors: List[Competitor] = field(default_factory=list)

    @property
    def slug(self) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "", self.name) or self.domain.split(".")[0]

    @property
    def key(self) -> str:
        return self.domain.lower().removeprefix("www.")


def _domain_of(value: str) -> str:
    v = str(value).strip().lower()
    v = re.sub(r"^https?://", "", v).split("/")[0]
    return v


def _competitor_from(raw: Any) -> Competitor:
    if isinstance(raw, dict):
        domain = _domain_of(raw.get("domain") or raw.get("url") or "")
        return Competitor(name=str(raw.get("name") or domain), domain=domain)
    text = str(raw).strip()
    if "=" in text:  # "Bodega=bdgastore.com"
        name, domain = text.split("=", 1)
        return Competitor(name=name.strip(), domain=_domain_of(domain))
    domain = _domain_of(text)
    return Competitor(name=domain, domain=domain)


def prospect_from_dict(raw: Dict[str, Any]) -> Prospect:
    domain = _domain_of(raw.get("domain") or raw.get("url") or "")
    if not domain:
        raise ValueError(f"prospect missing domain: {raw!r}")
    return Prospect(
        name=str(raw.get("name") or domain),
        domain=domain,
        email=str(raw.get("email") or raw.get("contact_email") or ""),
        competitors=[_competitor_from(c) for c in raw.get("competitors") or []],
    )


def _parse_simple_yaml(text: str) -> List[Dict[str, Any]]:
    """Minimal YAML subset for prospect configs (no pyyaml dependency).

    Supports:
        prospects:
          - name: Wish ATL
            domain: wishatl.com
            email: orders@wishatl.com
            competitors:
              - name: Social Status
                domain: socialstatuspgh.com
              - packershoes.com
    """
    prospects: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    current_comp: Optional[Dict[str, Any]] = None
    in_competitors = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip() or line.strip() == "prospects:":
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if stripped.startswith("- ") and indent <= 2:
            current = {}
            prospects.append(current)
            current_comp, in_competitors = None, False
            stripped = stripped[2:].strip()
            if not stripped:
                continue
        if current is None:
            continue
        if stripped == "competitors:":
            current["competitors"] = []
            in_competitors, current_comp = True, None
            continue
        if in_competitors and stripped.startswith("- "):
            item = stripped[2:].strip()
            if ":" in item:
                k, v = item.split(":", 1)
                current_comp = {k.strip(): v.strip().strip("'\"")}
                current["competitors"].append(current_comp)
            else:
                current_comp = None
                current["competitors"].append(item.strip("'\""))
            continue
        if ":" in stripped:
            k, v = stripped.split(":", 1)
            target = current_comp if (in_competitors and current_comp is not None
                                      and indent >= 6) else current
            if target is current:
                in_competitors = False
            target[k.strip()] = v.strip().strip("'\"")
    return prospects


def load_config(path: str | Path) -> List[Prospect]:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml  # optional, if installed
            data = yaml.safe_load(text)
            rows = data.get("prospects", data) if isinstance(data, dict) else data
        except ImportError:
            rows = _parse_simple_yaml(text)
    else:
        data = json.loads(text)
        rows = data.get("prospects", data) if isinstance(data, dict) else data
    return [prospect_from_dict(r) for r in rows]


# ---------------------------------------------------------------- scrape
def scrape_store(domain: str, role: str, job_prefix: str,
                 max_products: int = 3000, currency: str = "USD",
                 engine: Any = None) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Verify Shopify + scrape one store via the extraction cascade.

    Returns (raw_products, stats). Raises RuntimeError if the store
    yields no products (non-Shopify / blocked / empty).
    """
    from engines.requests_engine import RequestsEngine
    from extractors.shopify import ShopifyExtractor

    engine = engine or RequestsEngine(cache_enabled=True)
    # Rendered public-page leg (lazy: browser launches only if HTTP
    # legs are restricted). Identifying UA, no challenge evasion.
    browser_engine = None
    try:
        from engines.playwright_engine import PlaywrightEngine
        browser_engine = PlaywrightEngine()
    except Exception:
        browser_engine = None
    extractor = ShopifyExtractor(engine, browser_engine=browser_engine)
    job_name = f"{job_prefix}__{role}_{domain.replace('.', '_').replace('-', '_')}"
    try:
        products = extractor.extract(
            f"https://{domain}", max_products=max_products,
            job_name=job_name, resume=True, currency=currency)
    finally:
        if browser_engine is not None:
            browser_engine.close()
    stats = dict(getattr(extractor, "last_stats", {}) or {})
    if not products:
        raise RuntimeError(
            f"{domain}: no products extracted "
            f"(status={stats.get('status')}, message={stats.get('message')}) "
            f"— non-Shopify, blocked or empty; marked failed, not retried blindly")
    stats["shopify_verified"] = True
    stats["products_extracted"] = len(products)
    return products, stats


# ------------------------------------------------------------- normalize
def normalize_products(raw: List[Dict[str, Any]], store_name: str,
                       domain: str, role: str) -> tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Standardize + dedupe + category-map + junk-filter one store."""
    from intelligence.catalog_gap import CatalogGapAnalyzer
    from intelligence.category_mapping import canonical_category
    from intelligence.models import StoreJobResult
    from intelligence.standardizer import DataStandardizer

    result = StoreJobResult(
        store_id=domain, store_url=f"https://{domain}", store_domain=domain,
        store_name=store_name, store_role=role, requested_limit=len(raw),
        records=raw)
    unique, dupes = DataStandardizer.standardize_store_products(result)
    kept, junk = [], 0
    for prod in unique:
        if CatalogGapAnalyzer._is_utility_or_gift_card(prod):
            junk += 1
            continue
        # Standardizer keeps raw type in `category`; matching expects
        # product_type. Unify so no None reaches the matching engine.
        prod["product_type"] = prod.get("product_type") or prod.get("category") or ""
        prod["title"] = prod.get("title") or ""
        prod["vendor"] = prod.get("vendor") or ""
        prod["category_mapped"] = canonical_category(
            prod.get("title"), prod.get("product_type"))
        kept.append(prod)
    return kept, {"raw": len(raw), "unique": len(unique),
                  "duplicates_merged": len(dupes), "junk_filtered": junk,
                  "kept": len(kept)}


# ------------------------------------------------------------------ CSVs
def _money(value: Any) -> str:
    return f"{float(value):.2f}" if isinstance(value, (int, float)) else ""


def _image(prod: Dict[str, Any]) -> str:
    images = prod.get("images") or []
    if images:
        first = images[0]
        return first.get("src", "") if isinstance(first, dict) else str(first)
    return str(prod.get("main_image") or "")


def _availability(prod: Dict[str, Any]) -> str:
    variants = prod.get("variants") or []
    if variants:
        in_stock = sum(1 for v in variants if v.get("available"))
        return f"{in_stock}/{len(variants)} variants in stock"
    return str(prod.get("availability") or "")


def product_rows(store_name: str, products: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per variant (template file 1 / file 3)."""
    rows = []
    for prod in products:
        variants = prod.get("variants") or [{}]
        for var in variants:
            price = var.get("price", prod.get("price"))
            rows.append({
                "Store": store_name,
                "Product Title": prod.get("title") or "",
                "Brand": prod.get("vendor") or "",
                "SKU": var.get("sku") or prod.get("sku") or "",
                "Image URL": _image(prod),
                "Price USD": _money(price),
                "Compare-At USD": _money(var.get("compare_at_price")
                                          or prod.get("compare_at_price")),
                "Variant": var.get("title") or "",
                "Availability": ("In stock" if var.get("available")
                                 else "Out of stock") if variants != [{}]
                                else _availability(prod),
                "Product URL": prod.get("product_url") or "",
                "Category": prod.get("product_type") or prod.get("category")
                            or prod.get("category_mapped") or "",
            })
    rows.sort(key=lambda r: (r["Store"].lower(), r["Brand"].lower(),
                             r["Product Title"].lower(), r["Variant"].lower()))
    return rows


def matching_rows(matches: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for m in matches:
        p, c = m["prospect"], m["competitor"]
        diff = m.get("price_diff")
        cheaper = ("You" if diff is not None and diff < 0 else
                   "Competitor" if diff is not None and diff > 0 else "Same")
        rows.append({
            "Image URL": _image(p),
            "Product": p.get("title") or "",
            "Brand": p.get("vendor") or "",
            "SKU": p.get("sku") or "",
            "Your Price USD": _money(m.get("prospect_price")),
            "Competitor Store": m.get("competitor_store", ""),
            "Competitor Product": c.get("title") or "",
            "Competitor SKU": c.get("sku") or "",
            "Competitor Price USD": _money(m.get("competitor_price")),
            "Difference USD (You - Competitor)": _money(diff) if diff is not None else "",
            "Who Is Cheaper": cheaper,
            "Your Availability": _availability(p),
            "Competitor Availability": _availability(c),
            "Your Product URL": p.get("product_url") or "",
            "Competitor Product URL": c.get("product_url") or "",
            "Competitor Image URL": _image(c),
            "Match Basis": f"{m['tier']}: {m['basis']}",
            "_abs_diff": abs(diff) if diff is not None else -1,
        })
    rows.sort(key=lambda r: -r["_abs_diff"])
    for r in rows:
        del r["_abs_diff"]
    return rows


def write_csv(path: Path, columns: List[str], rows: List[Dict[str, Any]]) -> Dict[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    # Validate by re-reading: counts, missing prices/images stated honestly.
    with path.open(newline="", encoding="utf-8") as fh:
        read_back = list(csv.DictReader(fh))
    price_col = "Your Price USD" if "Your Price USD" in columns else "Price USD"
    return {
        "rows": len(read_back),
        "missing_prices": sum(1 for r in read_back if not r.get(price_col)),
        "missing_image_links": sum(1 for r in read_back if not r.get("Image URL")),
    }


# --------------------------------------------------------------- pipeline
def run_prospect(prospect: Prospect, out_dir: Path, max_products: int = 3000,
                 job_prefix: str = "pipeline",
                 scrape_fn: Callable = scrape_store) -> Dict[str, Any]:
    """Full pipeline for one prospect. Returns summary dict."""
    from intelligence.standard_pipeline import match_standard, price_intelligence

    started = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    stores: Dict[str, Any] = {}

    raw, stats = scrape_fn(prospect.domain, "client", job_prefix, max_products)
    prospect_products, norm = normalize_products(
        raw, prospect.name, prospect.domain, "client")
    stores[prospect.domain] = {"name": prospect.name, "role": "prospect",
                               "scrape": stats, "normalize": norm}

    competitor_products: List[tuple[Competitor, List[Dict[str, Any]]]] = []
    for i, comp in enumerate(prospect.competitors, 1):
        raw_c, stats_c = scrape_fn(comp.domain, f"competitor_{i}",
                                   job_prefix, max_products)
        products_c, norm_c = normalize_products(raw_c, comp.name, comp.domain,
                                               "competitor")
        competitor_products.append((comp, products_c))
        stores[comp.domain] = {"name": comp.name, "role": "competitor",
                               "scrape": stats_c, "normalize": norm_c}

    matches: List[Dict[str, Any]] = []
    for comp, products_c in competitor_products:
        for m in match_standard(prospect_products, products_c):
            m["competitor_store"] = comp.name
            matches.append(m)

    slug = prospect.slug
    files = {
        "prospect_csv": out_dir / f"{slug}-1-Prospect-Products.csv",
        "matching_csv": out_dir / f"{slug}-2-Matching-Products.csv",
        "competitor_csv": out_dir / f"{slug}-3-Competitor-Products.csv",
    }
    # Completeness gate (Umer 2026-12-11): client CSVs contain ONLY
    # complete usable rows; incomplete rows are flagged separately and
    # never counted in match/sample numbers.
    try:
        from gigs.completeness import gate_rows, write_gated_csv
    except ImportError:  # package import context
        from agency_scraper.gigs.completeness import gate_rows, write_gated_csv
    validation = {
        "prospect_csv": write_gated_csv(
            files["prospect_csv"], PROSPECT_COLUMNS,
            product_rows(prospect.name, prospect_products),
            "priceeye_product"),
        "matching_csv": write_gated_csv(
            files["matching_csv"], MATCHING_COLUMNS,
            matching_rows(matches), "white_label_matching",
            sort_keys=[]),
        "competitor_csv": write_gated_csv(
            files["competitor_csv"], PROSPECT_COLUMNS,
            [row for comp, prods in competitor_products
             for row in product_rows(comp.name, prods)],
            "priceeye_product"),
    }
    for _rep in validation.values():  # backward-compatible keys
        _rep["rows"] = _rep["complete_rows"]
        _rep["missing_prices"] = sum(
            v for k, v in _rep["missing_per_field"].items()
            if "Price" in k)
        _rep["missing_image_links"] = _rep["missing_per_field"].get(
            "Image URL", 0)
    complete_match_rows, _, _ = gate_rows(
        matching_rows(matches), "white_label_matching", sort_keys=[])
    complete_keys = {(r["Your Product URL"], r["Competitor Product URL"])
                     for r in complete_match_rows}
    complete_matches = [
        m for m in matches
        if (m["prospect"].get("product_url", ""),
            m["competitor"].get("product_url", "")) in complete_keys]
    priced = [m for m in complete_matches if m.get("price_diff") is not None]
    cheaper_you = sum(1 for m in priced if m["price_diff"] < 0)
    cheaper_comp = sum(1 for m in priced if m["price_diff"] > 0)
    same = sum(1 for m in priced if m["price_diff"] == 0)
    tiers: Dict[str, int] = {}
    for m in complete_matches:
        tiers[m["tier"]] = tiers.get(m["tier"], 0) + 1
    biggest = sorted(priced, key=lambda m: -abs(m["price_diff"]))[:5]
    matches = complete_matches
    total_scraped = len(prospect_products) + sum(
        len(p) for _, p in competitor_products)

    # Deterministic accuracy spot-check sample for human/agent verification.
    sample = matches[:: max(1, len(matches) // 12)][:12] if matches else []
    summary = {
        "prospect": prospect.name, "domain": prospect.domain,
        "email": prospect.email,
        "competitors": [{"name": c.name, "domain": c.domain}
                        for c in prospect.competitors],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": round(time.time() - started, 1),
        "stores": stores,
        "total_products_scraped": total_scraped,
        "matches": {"total": len(matches), "by_tier": tiers,
                    "cheaper_you": cheaper_you,
                    "cheaper_competitor": cheaper_comp, "same_price": same,
                    "min_20_met": len(matches) >= MIN_MATCHES,
                    "min_100_scraped_met": total_scraped >= MIN_PRODUCTS_SCRAPED},
        "price_intelligence": price_intelligence(complete_matches),
        "completeness": validation,
        "biggest_gaps": [{
            "product": m["prospect"].get("title"),
            "your_price": m["prospect_price"],
            "competitor_store": m["competitor_store"],
            "competitor_price": m["competitor_price"],
            "difference": m["price_diff"], "basis": m["basis"],
        } for m in biggest],
        "accuracy_spot_check_sample": [{
            "product": m["prospect"].get("title"),
            "your_url": m["prospect"].get("product_url"),
            "your_price": m["prospect_price"],
            "competitor_store": m["competitor_store"],
            "competitor_url": m["competitor"].get("product_url"),
            "competitor_price": m["competitor_price"],
            "tier": m["tier"], "basis": m["basis"],
        } for m in sample],
        "files": {k: str(v) for k, v in files.items()},
        "validation": validation,
        "flags": ([] if len(matches) >= MIN_MATCHES else
                  [f"BELOW MINIMUM: {len(matches)} matches < {MIN_MATCHES} — "
                   "improve matching / add competitor before sending"])
                 + ([] if total_scraped >= MIN_PRODUCTS_SCRAPED else
                    [f"BELOW MINIMUM: {total_scraped} products scraped < "
                     f"{MIN_PRODUCTS_SCRAPED}"]),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, default=str), encoding="utf-8")
    (out_dir / "email-draft.txt").write_text(
        email_draft(prospect, summary), encoding="utf-8")
    summary["files"]["summary_json"] = str(out_dir / "summary.json")
    summary["files"]["email_draft"] = str(out_dir / "email-draft.txt")
    return summary


def email_draft(prospect: Prospect, summary: Dict[str, Any]) -> str:
    m = summary["matches"]
    comp_names = ", ".join(c.name for c in prospect.competitors) or "competitors"
    return f"""To: {prospect.email}
Subject: {prospect.name}: {m['total']} matching products vs competitors — 3 CSV files attached

Hi {prospect.name} team,

We compared your store with {comp_names} and found {m['total']} exact matching products you both sell. Attached, 3 CSV files:
1. Your full product list
2. Matching products head-to-head — your price vs competitor price, with images (you are cheaper on {m['cheaper_you']}, competitor cheaper on {m['cheaper_competitor']}, same price on {m['same_price']})
3. Competitor product lists

This is PriceEye by Vexlera Agentic AI. First week free, then $80/month for weekly competitor monitoring reports ($200/month with ads management).

Reply to start your free week.

Muhammad Umer
Vexlera Agentic AI
umermir1033@gmail.com | +923169230397
"""


# ------------------------------------------------------------------ batch
def run_batch(prospects: List[Prospect], out_root: Path,
              max_products: int = 3000, job_prefix: str = "pipeline",
              force: bool = False, scrape_fn: Callable = scrape_store,
              limit: Optional[int] = None) -> Dict[str, Any]:
    out_root.mkdir(parents=True, exist_ok=True)
    state_path = out_root / "state.json"
    state: Dict[str, Any] = {}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))

    log_path = out_root / "pipeline.log"
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(file_handler)
    logger.setLevel(logging.INFO)

    results = {"done": [], "skipped": [], "failed": []}
    todo = prospects[:limit] if limit else prospects
    try:
        for prospect in todo:
            prior = state.get(prospect.key, {})
            if prior.get("status") == "done" and not force:
                logger.info("SKIP %s (already done)", prospect.domain)
                results["skipped"].append(prospect.domain)
                continue
            try:
                summary = run_prospect(
                    prospect, out_root / prospect.slug.lower(),
                    max_products=max_products, job_prefix=job_prefix,
                    scrape_fn=scrape_fn)
                state[prospect.key] = {
                    "status": "done", "name": prospect.name,
                    "matches": summary["matches"]["total"],
                    "flags": summary["flags"],
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "summary": summary["files"]["summary_json"],
                }
                results["done"].append(prospect.domain)
                logger.info("DONE %s matches=%s flags=%s", prospect.domain,
                            summary["matches"]["total"], summary["flags"])
            except Exception as exc:  # per-prospect error isolation
                state[prospect.key] = {
                    "status": "failed", "name": prospect.name,
                    "error": str(exc),
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                }
                results["failed"].append(
                    {"domain": prospect.domain, "error": str(exc)})
                logger.exception("FAILED %s", prospect.domain)
            state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    finally:
        logger.removeHandler(file_handler)
        file_handler.close()
    return results


# -------------------------------------------------------------------- CLI
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pipeline",
        description="PriceEye one-command prospect pipeline (token-free): "
                    "scrape -> match -> 3 CSVs + summary + email draft.")
    parser.add_argument("--prospect",
                        help="prospect store URL, e.g. https://store.com")
    parser.add_argument("--competitors", nargs="+", default=[],
                        help="competitor store URLs, e.g. "
                             "https://comp1.com https://comp2.com")
    parser.add_argument("--config",
                        help="optional JSON/YAML prospect list (batch mode)")
    parser.add_argument("--name", help="prospect name (default: from domain)")
    parser.add_argument("--domain", help="alias of --prospect")
    parser.add_argument("--email", default="", help="prospect contact email")
    parser.add_argument("--competitor", action="append", default=[],
                        help="competitor domain or Name=domain (repeatable)")
    parser.add_argument("--out", default="output/pipeline",
                        help="output root directory")
    parser.add_argument("--max-products", type=int, default=3000)
    parser.add_argument("--job-prefix", default="pipeline",
                        help="checkpoint job prefix (resume/cache reuse)")
    parser.add_argument("--limit", type=int, help="process at most N prospects")
    parser.add_argument("--force", action="store_true",
                        help="redo prospects already marked done in state.json")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s | %(levelname)s | %(message)s")
    prospect_url = args.prospect or args.domain
    if args.config:
        prospects = load_config(args.config)
    elif prospect_url:
        domain = _domain_of(prospect_url)
        # Name defaults to the store's domain label, e.g. packershoes.com
        # -> Packershoes. Pass --name for a nicer display name.
        default_name = domain.removeprefix("www.").split(".")[0].title()
        competitors = [_competitor_from(c)
                       for c in list(args.competitors) + list(args.competitor)]
        prospects = [Prospect(
            name=args.name or default_name, domain=domain,
            email=args.email, competitors=competitors)]
    else:
        parser.error("give --prospect URL --competitors URL... "
                     "(or --config for batch)")

    results = run_batch(prospects, Path(args.out),
                        max_products=args.max_products,
                        job_prefix=args.job_prefix, force=args.force,
                        limit=args.limit)
    print(json.dumps(results, indent=2))
    return 1 if results["failed"] and not results["done"] else 0


if __name__ == "__main__":
    sys.exit(main())
