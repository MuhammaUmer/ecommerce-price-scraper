"""One-command pipeline tests (2026-12-10): fixture data only, no network."""
import csv
import json

from pipeline import (Prospect, Competitor, load_config, run_batch,
                      run_prospect, _parse_simple_yaml)


def raw_product(title, vendor, sku, price, handle, available=True):
    return {
        "product_name": title, "vendor": vendor, "sku": sku,
        "price": price, "compare_at_price": None, "currency": "USD",
        "category": "FOOTWEAR", "handle": handle,
        "product_url": f"https://store.example/products/{handle}",
        "availability": "in_stock" if available else "out_of_stock",
        "images": [f"https://cdn.example/{handle}.jpg"],
        "variants": [{"variant_id": handle + "-1", "title": "10",
                      "sku": sku, "barcode": None, "price": price,
                      "compare_at_price": None, "available": available}],
        "tags": [], "platform": "shopify",
    }


def fixture_stores():
    prospect = [raw_product(f"Nike Shoe {i} DD1391-{100 + i}", "Nike",
                            f"DD1391-{100 + i}", 100 + i, f"shoe-{i}")
                for i in range(25)]
    prospect.append(raw_product("Gift Card", "Wish", "GC1", 50, "gift-card"))
    competitor = [raw_product(f"Dunk Shoe {i}", "Nike", f"DD1391-{100 + i}",
                              90 + i, f"dunk-{i}") for i in range(25)]
    competitor += [raw_product(f"Adidas Runner {i}", "Adidas", f"AD{i}",
                               80 + i, f"runner-{i}") for i in range(60)]
    return {"prospect.example": prospect, "competitor.example": competitor}


def fake_scrape_factory(stores):
    def fake_scrape(domain, role, job_prefix, max_products=3000):
        if domain not in stores:
            raise RuntimeError(f"{domain}: no products extracted")
        return list(stores[domain]), {"shopify_verified": True,
                                      "products_extracted": len(stores[domain])}
    return fake_scrape


def make_prospect():
    return Prospect(name="Test Store", domain="prospect.example",
                    email="orders@prospect.example",
                    competitors=[Competitor("Rival", "competitor.example")])


def test_run_prospect_generates_3_csvs_summary_email(tmp_path):
    summary = run_prospect(make_prospect(), tmp_path,
                           scrape_fn=fake_scrape_factory(fixture_stores()))
    assert summary["matches"]["total"] == 25
    assert summary["matches"]["by_tier"] == {"Exact": 25}
    assert summary["matches"]["cheaper_competitor"] == 25
    assert summary["matches"]["min_20_met"] is True
    assert summary["total_products_scraped"] == 25 + 85  # junk gift card filtered
    assert summary["flags"] == []
    for key in ("prospect_csv", "matching_csv", "competitor_csv",
                "summary_json", "email_draft"):
        assert (tmp_path / summary["files"][key].split("/")[-1]).exists()
    with open(summary["files"]["matching_csv"], newline="",
              encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 25
    assert rows[0]["Who Is Cheaper"] == "Competitor"
    assert rows[0]["Difference USD (You - Competitor)"] == "10.00"
    assert rows[0]["Image URL"].startswith("https://cdn.example/")
    assert "Exact" in rows[0]["Match Basis"]
    assert summary["validation"]["matching_csv"]["missing_prices"] == 0
    email = (tmp_path / "email-draft.txt").read_text(encoding="utf-8")
    assert "25 matching products" in email
    assert "$80/month" in email and "$200/month" in email
    assert "First week free" in email


def test_below_minimum_flagged(tmp_path):
    stores = fixture_stores()
    stores["competitor.example"] = stores["competitor.example"][:3]
    summary = run_prospect(make_prospect(), tmp_path,
                           scrape_fn=fake_scrape_factory(stores))
    assert summary["matches"]["min_20_met"] is False
    assert any("BELOW MINIMUM" in f for f in summary["flags"])


def test_batch_state_skip_resume_and_error_isolation(tmp_path):
    stores = fixture_stores()
    bad = Prospect(name="Bad", domain="missing.example", competitors=[])
    results = run_batch([make_prospect(), bad], tmp_path,
                        scrape_fn=fake_scrape_factory(stores))
    assert results["done"] == ["prospect.example"]
    assert results["failed"][0]["domain"] == "missing.example"
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["prospect.example"]["status"] == "done"
    assert state["missing.example"]["status"] == "failed"
    assert (tmp_path / "pipeline.log").exists()
    # Resume: done prospect skipped, failed retried (and fails again alone).
    results2 = run_batch([make_prospect(), bad], tmp_path,
                         scrape_fn=fake_scrape_factory(stores))
    assert results2["skipped"] == ["prospect.example"]
    assert results2["done"] == []
    # Force redoes it.
    results3 = run_batch([make_prospect()], tmp_path, force=True,
                         scrape_fn=fake_scrape_factory(stores))
    assert results3["done"] == ["prospect.example"]


def test_load_json_config(tmp_path):
    cfg = tmp_path / "prospects.json"
    cfg.write_text(json.dumps({"prospects": [{
        "name": "Wish ATL", "domain": "https://wishatl.com/",
        "email": "orders@wishatl.com",
        "competitors": [{"name": "Social Status",
                         "domain": "socialstatuspgh.com"},
                        "packershoes.com"]}]}), encoding="utf-8")
    prospects = load_config(cfg)
    assert prospects[0].domain == "wishatl.com"
    assert prospects[0].competitors[0].name == "Social Status"
    assert prospects[0].competitors[1].domain == "packershoes.com"


def test_parse_simple_yaml():
    rows = _parse_simple_yaml("""
prospects:
  - name: Wish ATL
    domain: wishatl.com
    email: orders@wishatl.com
    competitors:
      - name: Social Status
        domain: socialstatuspgh.com
      - packershoes.com
  - name: Packer Shoes
    domain: packershoes.com
    competitors:
      - bdgastore.com
""")
    assert rows[0]["name"] == "Wish ATL"
    assert rows[0]["competitors"][0]["domain"] == "socialstatuspgh.com"
    assert rows[0]["competitors"][1] == "packershoes.com"
    assert rows[1]["domain"] == "packershoes.com"
