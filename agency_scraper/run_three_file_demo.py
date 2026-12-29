"""Demo runner: 3-file output + 2-website same-niche client-ready test (2026-11-26).

Run from ~/workspace/scraper-v3/agency_scraper with the v3 venv:
    ~/workspace/scraper-v3/.venv/bin/python run_three_file_demo.py

Uses ONLY the already-scraped demo CSVs (no new scraping for the main
runs):
  - Full run: Packer Shoes (client) vs Bodega + Extra Butter
    -> ~/workspace/scraper-v3/output-demo/three-file/
  - Pair test: Packer Shoes vs Bodega only (same niche: footwear/sneakers)
    -> ~/workspace/scraper-v3/output-demo/three-file/pair-test-packer-bodega/
    + CLIENT_READY_CHECK.md with the YES/NO client-ready verdict.

Gemini use stays small: the module makes at most 1 summary call + 1 smart
-prediction call + top-10 product advice per report, reusing the cache in
output-demo/ai_advice_cache.json, with 10s gaps between live calls.
"""
import csv
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from intelligence.ai_advisor import GeminiAdvisor
from intelligence.intelligence_engine import IntelligenceEngine
from intelligence.models import StoreJobResult
from intelligence.three_file_output import (
    BANNED_PHRASES,
    REPORT_SECTIONS,
    build_three_file_output,
)

BASE = Path(__file__).resolve().parent.parent
RAW_DIR = Path(__file__).resolve().parent / "output"
OUTPUT_DEMO = BASE / "output-demo"
THREE_FILE_DIR = OUTPUT_DEMO / "three-file"
PAIR_DIR = THREE_FILE_DIR / "pair-test-packer-bodega"
CACHE_PATH = OUTPUT_DEMO / "ai_advice_cache.json"

STORES = [
    {
        "file": "raw_demo_packer_bodega_extrabutter__client_packershoes_com.csv",
        "store_id": "packershoes.com",
        "store_url": "https://packershoes.com",
        "store_domain": "packershoes.com",
        "store_name": "Packer Shoes",
        "store_role": "client",
    },
    {
        "file": "raw_demo_packer_bodega_extrabutter__competitor_1_bdgastore_com.csv",
        "store_id": "bdgastore.com",
        "store_url": "https://bdgastore.com",
        "store_domain": "bdgastore.com",
        "store_name": "Bodega",
        "store_role": "competitor",
    },
    {
        "file": "raw_demo_packer_bodega_extrabutter__competitor_2_shop_extrabutterny_com.csv",
        "store_id": "shop.extrabutterny.com",
        "store_url": "https://shop.extrabutterny.com",
        "store_domain": "shop.extrabutterny.com",
        "store_name": "Extra Butter",
        "store_role": "competitor",
    },
]


def _split_pipe(value):
    if not value:
        return []
    return [part.strip() for part in str(value).split("|") if part.strip()]


def _load_records(path):
    records = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            try:
                variants = json.loads(row.get("variants") or "[]")
                if not isinstance(variants, list):
                    variants = []
            except Exception:
                variants = []
            try:
                options = json.loads(row.get("options") or "[]")
                if not isinstance(options, list):
                    options = []
            except Exception:
                options = []
            record = dict(row)
            record["variants"] = variants
            record["options"] = options
            record["images"] = _split_pipe(row.get("images"))
            record["tags"] = _split_pipe(row.get("tags"))
            records.append(record)
    return records


def _store_result(spec):
    records = _load_records(RAW_DIR / spec["file"])
    return StoreJobResult(
        store_id=spec["store_id"],
        store_url=spec["store_url"],
        store_domain=spec["store_domain"],
        store_name=spec["store_name"],
        store_role=spec["store_role"],
        requested_limit=500,
        extracted_count=len(records),
        status="completed",
        platform_detected="shopify",
        currency="USD",
        records=records,
    )


def _read_csv_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def _client_ready_check(pair_dir: Path, pair_data: dict) -> dict:
    """Check the pair-test output files and decide YES/NO for client supply."""
    file1 = _read_csv_rows(pair_dir / "All_Products_Compared.csv")
    file2 = _read_csv_rows(pair_dir / "Matching_Products.csv")
    file3 = _read_csv_rows(pair_dir / "Intelligence_Report_Gemini.csv")
    md_text = (pair_dir / "Intelligence_Report_Gemini.md").read_text(encoding="utf-8")

    stores_in_file1 = {}
    for row in file1:
        stores_in_file1[row["store_website"]] = stores_in_file1.get(row["store_website"], 0) + 1
    currencies = {row["currency"] for row in file1}
    match_counts = {}
    for row in file2:
        match_counts[row["match_type"]] = match_counts.get(row["match_type"], 0) + 1
    comparable = sum(1 for row in file2 if row["price_difference_usd"])
    reliable_comparable = sum(
        1 for row in file2
        if row["price_difference_usd"] and row["match_type"] in ("Exact", "Probable")
    )
    sections = {row["section"] for row in file3}
    sources = {row["source"] for row in file3}
    banned_found = []
    for path in ("All_Products_Compared.csv", "Matching_Products.csv",
                 "Intelligence_Report_Gemini.csv", "Intelligence_Report_Gemini.md"):
        text = (pair_dir / path).read_text(encoding="utf-8").lower()
        for phrase in BANNED_PHRASES:
            if phrase.lower() in text:
                banned_found.append(f"{path}: '{phrase}'")
    gaps_found = []
    if set(stores_in_file1) != {"packershoes.com", "bdgastore.com"}:
        gaps_found.append(f"File 1 stores wrong: {stores_in_file1}")
    if len(file1) != 1000:
        gaps_found.append(f"File 1 has {len(file1)} rows, expected 1000 (500+500)")
    if currencies != {"USD"}:
        gaps_found.append(f"File 1 currencies not USD-only: {currencies}")
    if not file2:
        gaps_found.append("File 2 has no matched products")
    if comparable == 0:
        gaps_found.append("File 2 has no comparable prices")
    if set(REPORT_SECTIONS) - sections:
        gaps_found.append(f"File 3 missing sections: {sorted(set(REPORT_SECTIONS) - sections)}")
    if banned_found:
        gaps_found.append(f"Invented-figure phrases found: {banned_found}")
    if "" in sources:
        gaps_found.append("File 3 has rows with no source label")
    if pair_data["possible_count"] + pair_data["probable_count"] > 0:
        gaps_found.append(
            f"Human review still needed: {pair_data['probable_count']} Probable + "
            f"{pair_data['possible_count']} Possible matches must be confirmed "
            "before the client acts on them (not a blocker for supply with the "
            "review warning attached)."
        )
    # Human-review need is a warning, not a supply blocker: the report flags
    # it. Only hard gaps block a YES.
    hard_gaps = [g for g in gaps_found if not g.startswith("Human review")]
    verdict = "YES" if not hard_gaps else "NO"
    return {
        "file1_rows": len(file1),
        "file1_stores": stores_in_file1,
        "file1_currencies": sorted(currencies),
        "file2_rows": len(file2),
        "file2_by_type": match_counts,
        "file2_comparable_prices": comparable,
        "file2_reliable_comparable_exact_probable": reliable_comparable,
        "file3_rows": len(file3),
        "file3_sections": sorted(sections),
        "file3_sources": sorted(sources),
        "banned_phrases_found": banned_found,
        "gaps": gaps_found,
        "verdict": verdict,
        "verdict_note": (
            "YES — the 3-file output is ready to supply to the client with "
            "its review warnings attached."
            if verdict == "YES" else
            "NO — fix the gaps listed above before supplying to a client."
        ),
    }


def _write_check_md(pair_dir: Path, check: dict, pair_data: dict) -> Path:
    lines = [
        "# 2-Website Same-Niche Test — Client-Ready Check",
        "",
        "Pair: **Packer Shoes (packershoes.com, client) vs Bodega (bdgastore.com, "
        "competitor)** — same niche: footwear / sneakers. Both catalogues are "
        "the already-scraped demo data (500 products each, USD). No new scrape.",
        "",
        f"## Verdict: {check['verdict']}",
        "",
        check["verdict_note"],
        "",
        "## 1. File 1 — All_Products_Compared.csv",
        "",
        f"- Rows: **{check['file1_rows']}** (expected 1000 = 500 client + 500 competitor)",
        f"- Stores: {check['file1_stores']}",
        f"- Currencies: {check['file1_currencies']} (USD only: "
        f"{check['file1_currencies'] == ['USD']})",
        "",
        "## 2. File 2 — Matching_Products.csv",
        "",
        f"- Matched rows: **{check['file2_rows']}** — by type: {check['file2_by_type']}",
        f"- Comparable prices (price_difference_usd filled): "
        f"**{check['file2_comparable_prices']}** of {check['file2_rows']} "
        f"(reliable Exact+Probable comparable: "
        f"{check['file2_reliable_comparable_exact_probable']} — Possible-match "
        "differences are shown in File 2 but flagged 'confirm match first')",
        "- Price comparison is USD-only (both prices must be USD to compare; "
        "the price engine never converts currencies).",
        "",
        "## 3. File 3 — Intelligence_Report_Gemini.csv / .md",
        "",
        f"- Rows: {check['file3_rows']}",
        f"- Sections present: {check['file3_sections']}",
        f"- Source labels present: {check['file3_sources']}",
        "- Invented sales/demand figures found: "
        f"{check['banned_phrases_found'] or 'none'}",
        "- Top products to add, top price gaps and top missing products all "
        "come from the real matched / unmatched catalogue data in Files 1–2.",
        "",
        "## 4. Gaps / what is still needed",
        "",
    ]
    if check["gaps"]:
        lines += [f"- {gap}" for gap in check["gaps"]]
    else:
        lines.append("- None. Human review of Probable/Possible matches is flagged "
                     "inside the report itself.")
    lines += [
        "",
        "## Honest limitations",
        "",
        "- Every store hit the 500-product cap, so the gap list is truncated; "
        "for a paying client re-run with a higher limit.",
        "- No sales, demand, stock or rating figures exist in public catalogue "
        "data, so the report claims none — 'top products to add' is a "
        "cross-competitor-evidence ranking, not a sales ranking.",
        f"- Probable + Possible matches needing human review: "
        f"{pair_data['probable_count'] + pair_data['possible_count']}.",
    ]
    path = pair_dir / "CLIENT_READY_CHECK.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main():
    t0 = time.monotonic()
    engine = IntelligenceEngine()
    advisor = GeminiAdvisor(cache_path=CACHE_PATH)

    # --- Full run: Packer vs Bodega + Extra Butter -------------------------
    full_results = [_store_result(spec) for spec in STORES]
    full_res = engine.analyze(full_results)
    full = build_three_file_output(
        full_res.standardized_client_products,
        full_res.standardized_competitor_products,
        full_res.matches,
        client_name="Packer Shoes",
        competitor_names=["Bodega", "Extra Butter"],
        output_dir=THREE_FILE_DIR,
        advisor=advisor,
        products_to_add=full_res.products_to_add,
        unmatched_competitor=full_res.unmatched_competitor_products,
        sleep_seconds=10.0,
    )

    # --- Pair test: Packer vs Bodega only ----------------------------------
    pair_results = [_store_result(STORES[0]), _store_result(STORES[1])]
    pair_res = engine.analyze(pair_results)
    pair = build_three_file_output(
        pair_res.standardized_client_products,
        pair_res.standardized_competitor_products,
        pair_res.matches,
        client_name="Packer Shoes",
        competitor_names=["Bodega"],
        output_dir=PAIR_DIR,
        advisor=advisor,
        products_to_add=pair_res.products_to_add,
        unmatched_competitor=pair_res.unmatched_competitor_products,
        sleep_seconds=10.0,
    )
    from intelligence.three_file_output import build_report_data
    pair_data = build_report_data(
        pair_res.standardized_client_products,
        pair_res.standardized_competitor_products,
        pair_res.matches,
        products_to_add=pair_res.products_to_add,
        unmatched_competitor=pair_res.unmatched_competitor_products,
        client_name="Packer Shoes",
        competitor_names=["Bodega"],
    )
    check = _client_ready_check(PAIR_DIR, pair_data)
    check_path = _write_check_md(PAIR_DIR, check, pair_data)

    summary = {
        "full_run": {
            "client": "Packer Shoes (packershoes.com)",
            "competitors": ["Bodega (bdgastore.com)", "Extra Butter (shop.extrabutterny.com)"],
            "files": full,
            "headline": {
                "matched": len(full_res.matches),
                "exact": sum(
                    1 for m in full_res.matches if m["classification"] == "Exact Match"),
                "probable": sum(1 for m in full_res.matches if m["classification"] == "Probable Match"),
                "possible": sum(1 for m in full_res.matches if m["classification"] == "Possible Match"),
                "comparable_prices": full_res.price_summary.get("comparable_count"),
            },
        },
        "pair_test": {
            "client": "Packer Shoes (packershoes.com)",
            "competitor": "Bodega (bdgastore.com)",
            "niche": "footwear / sneakers",
            "files": pair,
            "headline": {
                "matched": len(pair_res.matches),
                "exact": pair_data["exact_count"],
                "probable": pair_data["probable_count"],
                "possible": pair_data["possible_count"],
                "comparable_prices": pair_data["comparable_count"],
            },
            "client_ready_check": check,
            "check_file": str(check_path),
        },
        "elapsed_seconds": round(time.monotonic() - t0, 1),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    (THREE_FILE_DIR / "three_file_demo_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
