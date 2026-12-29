"""Second live pair test: Cocokind vs Hero Cosmetics (skincare, cap 100/store).

Optional check requested by Umer (2026-11-26): a second 2-website
same-niche pair, live-scraped with a SMALL cap so it stays fast.
If the live scrape fails or Gemini returns 429, the failure is recorded
here and the Packer-vs-Bodega pair test remains the final verdict.

Run from ~/workspace/scraper-v3/agency_scraper with the v3 venv:
    ~/workspace/scraper-v3/.venv/bin/python run_second_pair_demo.py
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from intelligence.ai_advisor import GeminiAdvisor
from intelligence.three_file_output import build_three_file_output

BASE = Path(__file__).resolve().parent.parent
OUTPUT_DEMO = BASE / "output-demo"
OUT_DIR = OUTPUT_DEMO / "three-file" / "second-pair-cocokind-hero"
CACHE_PATH = OUTPUT_DEMO / "ai_advice_cache.json"


def main():
    t0 = time.monotonic()
    from main import AgencyScraper

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    runner = AgencyScraper()
    try:
        intel_res, paths = runner.run_multi_store_intelligence(
            client_url="https://cocokind.com",
            client_limit=100,
            competitors=[{"url": "https://herocosmetics.com", "limit": 100}],
            job_prefix="second_pair_cocokind_hero",
            resume=False,
            output_dir=str(OUT_DIR),
        )
    except Exception as exc:  # live scrape failed: record and stop
        result = {
            "pair": "Cocokind (cocokind.com) vs Hero Cosmetics (herocosmetics.com)",
            "niche": "skincare",
            "status": "FAILED",
            "error": str(exc),
            "note": "Live scrape failed. Packer-vs-Bodega pair test remains the final verdict.",
            "elapsed_seconds": round(time.monotonic() - t0, 1),
        }
        print(json.dumps(result, indent=2, ensure_ascii=False))
        (OUT_DIR / "second_pair_result.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return
    finally:
        runner.close()

    advisor = GeminiAdvisor(cache_path=CACHE_PATH)
    files = build_three_file_output(
        intel_res.standardized_client_products,
        intel_res.standardized_competitor_products,
        intel_res.matches,
        client_name="Cocokind",
        competitor_names=["Hero Cosmetics"],
        output_dir=OUT_DIR,
        advisor=advisor,
        products_to_add=intel_res.products_to_add,
        unmatched_competitor=intel_res.unmatched_competitor_products,
        sleep_seconds=10.0,
    )
    result = {
        "pair": "Cocokind (cocokind.com) vs Hero Cosmetics (herocosmetics.com)",
        "niche": "skincare",
        "status": "OK",
        "extracted": {
            intel_res.client_store.store_domain: intel_res.client_store.extracted_count,
            **{c.store_domain: c.extracted_count for c in intel_res.competitor_stores},
        },
        "headline": {
            "matched": len(intel_res.matches),
            "exact": sum(1 for m in intel_res.matches if m["classification"] == "Exact Match"),
            "probable": sum(1 for m in intel_res.matches if m["classification"] == "Probable Match"),
            "possible": sum(1 for m in intel_res.matches if m["classification"] == "Possible Match"),
            "comparable_prices": intel_res.price_summary.get("comparable_count"),
        },
        "files": files,
        "elapsed_seconds": round(time.monotonic() - t0, 1),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    (OUT_DIR / "second_pair_result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
