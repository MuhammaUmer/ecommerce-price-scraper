"""Demo runner: full live Packer demo + cluster scan + AI advice (2026-11-26).

Run from ~/workspace/scraper-v3/agency_scraper with the v3 venv:
    ~/workspace/scraper-v3/.venv/bin/python run_cluster_scan_demo.py

Steps:
1. Full live multi-store run (Packer Shoes vs Bodega + Extra Butter,
   limit 500, USD, fresh) into ~/workspace/scraper-v3/output-demo/.
   Headline should stay 67 matched / 36 comparable prices (or the script
   reports the new numbers honestly).
2. Cluster scan on Footwear + Apparel, per-cluster limit 50, AI advice on
   the first 20 rows -> output-demo/Cluster_Scan_Report.xlsx
3. AI advice on the top 20 Products To Add rows + 5 AI-predicted smart
   products -> re-export Products_To_Add_Advice.xlsx with the AI Advice
   column filled. Answers cached in output-demo/ai_advice_cache.json.
4. Prints a JSON summary for the test report.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from exporters.intelligence_excel_exporter import IntelligenceExcelExporter
from intelligence.ai_advisor import GeminiAdvisor
from intelligence.cluster_scan import build_cluster_scan, export_cluster_scan_workbook
from main import AgencyScraper

BASE = Path(__file__).resolve().parent.parent
OUTPUT_DEMO = BASE / "output-demo"
CACHE_PATH = OUTPUT_DEMO / "ai_advice_cache.json"


def main():
    t0 = time.monotonic()
    runner = AgencyScraper()
    try:
        intel_res, paths = runner.run_multi_store_intelligence(
            client_url="https://packershoes.com",
            client_limit=500,
            competitors=[
                {"url": "https://bdgastore.com", "limit": 500},
                {"url": "https://shop.extrabutterny.com", "limit": 500},
            ],
            job_prefix="demo_packer_bodega_extrabutter",
            resume=False,
            output_dir=str(OUTPUT_DEMO),
        )
    finally:
        runner.close()

    headline = {
        "matched": len(intel_res.matches),
        "comparable_prices": intel_res.price_summary.get("comparable_count"),
        "gaps": intel_res.catalog_summary.get("potential_catalog_gaps"),
        "opportunities": intel_res.catalog_summary.get("potential_opportunities_count"),
        "extracted": {
            intel_res.client_store.store_domain: intel_res.client_store.extracted_count,
            **{c.store_domain: c.extracted_count for c in intel_res.competitor_stores},
        },
    }

    advisor = GeminiAdvisor(cache_path=CACHE_PATH)

    # Cluster scan: Footwear + Apparel, per-cluster limit 50.
    # Pace the Gemini calls (4s apart): the free tier rate-limits bursts
    # (HTTP 429 after ~20 rapid calls), and the advisor also retries.
    scan = build_cluster_scan(
        intel_res.standardized_client_products,
        intel_res.standardized_competitor_products,
        ["Footwear", "Apparel"],
        per_cluster_limit=50,
    )
    ai_rows = 0
    ai_fallback_rows = 0
    for row in scan["rows"][:20]:
        advice, source = advisor.advise_row(row)
        row["ai_advice"] = advice
        row["ai_advice_source"] = source
        ai_rows += 1
        if "rule-based" in source:
            ai_fallback_rows += 1
        if "cached" not in source:
            time.sleep(4)
    cluster_path = export_cluster_scan_workbook(scan, OUTPUT_DEMO)

    # AI advice on the top 20 Products To Add rows + 5 smart predictions.
    advice_rows = list(getattr(intel_res, "products_to_add", None) or [])
    advice_ai_fallback_rows = 0
    for row in advice_rows[:20]:
        advice, source = advisor.advise_product(row)
        row["ai_advice"] = advice
        row["ai_advice_source"] = source
        if "rule-based" in source:
            advice_ai_fallback_rows += 1
        if "cached" not in source:
            time.sleep(4)
    smart = advisor.predict_smart_products(advice_rows, top_n=5)

    exporter = IntelligenceExcelExporter(output_dir=str(OUTPUT_DEMO))
    advice_path = exporter.export_products_to_add_workbook(intel_res)
    advice_csv_path = exporter.export_products_to_add_csv(intel_res)

    summary = {
        "headline": headline,
        "cluster_scan": {
            "clusters": scan["summary"]["clusters"],
            "per_cluster_limit": scan["summary"]["per_cluster_limit"],
            "client_scanned": scan["summary"]["client_products_scanned"],
            "competitor_scanned": scan["summary"]["competitor_products_scanned"],
            "total_rows": scan["summary"]["total_rows"],
            "matched_rows": scan["summary"]["matched_rows"],
            "near_match_rows": scan["summary"]["near_match_rows"],
            "add": scan["summary"]["add_count"],
            "watch": scan["summary"]["watch_count"],
            "keep": scan["summary"]["keep_count"],
            "skip": scan["summary"]["skip_count"],
            "ai_rows": ai_rows,
            "ai_fallback_rows": ai_fallback_rows,
            "file": cluster_path,
        },
        "products_to_add": {
            "rows": len(advice_rows),
            "ai_rows": min(20, len(advice_rows)),
            "ai_fallback_rows": advice_ai_fallback_rows,
            "file": advice_path,
            "csv": advice_csv_path,
        },
        "smart_products": smart,
        "elapsed_seconds": round(time.monotonic() - t0, 1),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    (OUTPUT_DEMO / "cluster_scan_demo_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
