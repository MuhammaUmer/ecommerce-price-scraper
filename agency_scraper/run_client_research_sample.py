"""Sample run for Client Product Research (no live Gemini — rule-based).

Uses the real already-scraped demo catalogues (Packer Shoes client,
Bodega competitor) and researches 3 typed-in products, then writes the
instant-push CSV. Run once from agency_scraper/ with the project venv.
"""
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from intelligence.client_product_research import (
    research_products,
    write_researched_csv,
)

BASE = Path(__file__).resolve().parent


def _load(raw_path, domain):
    products = []
    with open(raw_path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            products.append({
                "title": row.get("product_name") or "",
                "vendor": row.get("brand") or "",
                "product_type": row.get("category") or "",
                "price": row.get("price") or None,
                "currency": row.get("currency") or "USD",
                "store_domain": domain,
                "product_url": row.get("product_url") or "",
            })
    return products


def main():
    client = _load(BASE / "output" / "raw_demo_packer_bodega_extrabutter__client_packershoes_com.csv", "packershoes.com")
    competitor = _load(BASE / "output" / "raw_demo_packer_bodega_extrabutter__competitor_1_bdgastore_com.csv", "bdgastore.com")
    catalogue = {"client_products": client, "competitor_products": competitor}
    typed = [
        {"product_name": "Nike Air Max 90", "description": "Classic running sneakers, white and black",
         "quantity": 10, "brand": "Nike", "price_usd": None},
        {"product_name": "Adidas Samba OG", "description": "Retro indoor football sneakers, leather upper",
         "quantity": 5, "brand": "Adidas", "price_usd": None},
        {"product_name": "Blue Cotton Hoodie", "description": "Heavyweight cotton hoodie for men, blue",
         "quantity": 20, "brand": "", "price_usd": None},
    ]
    # advisor=None -> rule-based research (no live Gemini call, no quota used).
    researched = research_products(typed, None, catalogue, sleep_seconds=0)
    out_dir = Path(__file__).resolve().parent.parent / "output-demo" / "client-research-sample"
    path = write_researched_csv(researched, out_dir / "Client_Researched_Products.csv")
    for row in researched:
        print(f"- {row['product_name']} x{row['quantity']} | {row['suggested_category']} | "
              f"price={row['suggested_price_usd']} | match={row['match_found']} "
              f"({row['matched_store']}) | source={row['ai_source']}")
        print(f"  advice: {row['ai_advice']}")
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
