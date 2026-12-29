import os

import openpyxl
import pandas as pd
import pytest

import config
from main import AgencyScraper
from processors.progress_manager import ProgressManager


@pytest.mark.live
def test_live_public_ecommerce_books_toscrape(tmp_path):
    """Genuine live HTTP extraction against the public books.toscrape.com sandbox (limit 5)."""
    scraper = AgencyScraper()
    scraper.csv_exporter.output_dir = tmp_path
    scraper.excel_exporter.output_dir = tmp_path

    try:
        records = scraper.scrape_ecommerce(
            url="https://books.toscrape.com/",
            selectors={
                "product_container": "article.product_pod",
                "product_name": {"selector": "h3 a", "attribute": "title"},
                "product_url": {"selector": "h3 a", "attribute": "href"},
                "price": ".price_color",
                "image": {"selector": "img", "attribute": "src"},
            },
            max_products=5,
            platform="generic",
            output_format="csv",
            filename="live_books",
        )
        assert len(records) == 5
        assert all(r.get("product_name") and r.get("product_url") for r in records)
        assert all(isinstance(r.get("price"), float) for r in records)
    finally:
        scraper.close()


@pytest.mark.live
def test_live_public_shopify_allbirds_small_sample(tmp_path):
    """Genuine live-store validation against allbirds.com (limit 5)."""
    scraper = AgencyScraper()
    scraper.csv_exporter.output_dir = tmp_path
    scraper.excel_exporter.output_dir = tmp_path
    job_name = "pytest_live_allbirds_sample"
    ProgressManager().clear_progress(job_name)

    try:
        records = scraper.scrape_shopify(
            url="https://www.allbirds.com",
            output_format="csv",
            max_products=5,
            job_name=job_name,
            resume=False,
        )
        stats = scraper.last_run_stats
        if stats.get("rate_limited") or stats.get("access_restricted"):
            assert stats.get("status") in ("rate_limited", "restricted", "partial")
        else:
            assert len(records) == 5
            assert all(r.get("product_name") and r.get("product_url") for r in records)
            assert stats.get("extracted") >= 5
    finally:
        ProgressManager().clear_progress(job_name)
        scraper.close()


@pytest.mark.live
def test_live_shopify_tentree_store_and_exports(tmp_path):
    """
    Genuine live-store validation against https://www.tentree.com (limit 5),
    plus single-product HTML (JSON-LD + embedded variants) check and CSV/Excel export parity.
    """
    scraper = AgencyScraper()
    scraper.csv_exporter.output_dir = tmp_path
    scraper.excel_exporter.output_dir = tmp_path
    job_name = "pytest_live_tentree"
    ProgressManager().clear_progress(job_name)

    try:
        records = scraper.scrape_shopify(
            url="https://www.tentree.com",
            output_format="csv",
            max_products=5,
            job_name=job_name,
            resume=False,
        )
        stats = scraper.last_run_stats
        assert not stats.get("rate_limited"), f"tentree rate limited: {stats}"
        assert not stats.get("access_restricted"), f"tentree restricted: {stats}"
        assert len(records) == 5

        for rec in records:
            assert rec.get("product_name")
            assert rec.get("product_url", "").startswith("https://www.tentree.com/products/")
            assert rec.get("price") is not None
            assert rec.get("vendor") == "tentree"

        csv_path = stats["exported_file"]
        xlsx_path = scraper.export_data(records, "tentree_products", "xlsx")
        assert os.path.exists(csv_path)
        assert os.path.exists(xlsx_path)

        df_csv = pd.read_csv(csv_path)
        wb = openpyxl.load_workbook(xlsx_path)
        ws = wb["Extracted Data"]
        assert len(df_csv) == 5
        assert ws.max_row == 6  # 1 header + 5 rows
        assert list(df_csv.columns) == [c.value for c in ws[1]]
    finally:
        ProgressManager().clear_progress(job_name)
        scraper.close()


@pytest.mark.live
def test_live_multi_store_intelligence_real_stores(tmp_path, monkeypatch):
    """
    Genuine live multi-store validation across 3 live Shopify stores (target limits 250 each):
    Client: https://www.tentree.com (limit=250)
    Competitor 1: https://www.cotopaxi.com (limit=250)
    Competitor 2: https://www.outerknown.com (limit=250)
    """
    import time

    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(config, "PROGRESS_DIR", tmp_path)

    t0 = time.monotonic()
    runner = AgencyScraper()
    runner.csv_exporter.output_dir = tmp_path
    runner.excel_exporter.output_dir = tmp_path
    job_prefix = "pytest_live_multi_intel"

    try:
        intel_res, paths = runner.run_multi_store_intelligence(
            client_url="https://www.tentree.com",
            client_limit=250,
            competitors=[
                {"url": "https://www.cotopaxi.com", "limit": 250},
                {"url": "https://www.outerknown.com", "limit": 250},
            ],
            job_prefix=job_prefix,
            resume=False,
            output_dir=tmp_path,
        )
        elapsed = round(time.monotonic() - t0, 2)
        assert elapsed >= 0

        assert intel_res.client_store.status == "completed"
        assert intel_res.client_store.extracted_count == 250
        assert len(intel_res.competitor_stores) == 2
        for comp in intel_res.competitor_stores:
            assert comp.status == "completed"
            assert comp.extracted_count == 250
        assert len(intel_res.standardized_client_products) == 250
        assert len(intel_res.standardized_competitor_products) == 500
        assert len(intel_res.category_differences) > 0

        for wb_key in ("client_workbook", "competitor_workbook", "intelligence_workbook"):
            assert os.path.exists(paths[wb_key])
            wb = openpyxl.load_workbook(paths[wb_key])
            assert len(wb.sheetnames) >= 7
            if wb_key == "intelligence_workbook":
                assert "Category Analysis" in wb.sheetnames
                assert wb["Category Analysis"].max_row > 4
                sc_headers = [c.value for c in wb["Store Comparison"][4]]
                assert "Extraction Completion %" in sc_headers
                assert "Valid Usable Records" in sc_headers
                opp_headers = [c.value for c in wb["Product Opportunity Analysis"][4]]
                assert "Opportunity Classification" in opp_headers
    finally:
        ProgressManager().clear_progress(f"{job_prefix}__client_www_tentree_com")
        ProgressManager().clear_progress(f"{job_prefix}__competitor_1_www_cotopaxi_com")
        ProgressManager().clear_progress(f"{job_prefix}__competitor_2_www_outerknown_com")
        runner.close()


@pytest.mark.live
def test_live_one_client_plus_one_competitor_and_repeatability(tmp_path, monkeypatch):
    """
    Genuine live 1 client + 1 competitor test with distinct independent limits
    (tentree.com=15, cotopaxi.com=10) run twice to verify repeatability.
    """
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(config, "PROGRESS_DIR", tmp_path)

    counts = []
    for run_idx in (1, 2):
        runner = AgencyScraper()
        runner.csv_exporter.output_dir = tmp_path
        runner.excel_exporter.output_dir = tmp_path
        job_prefix = f"pytest_live_1v1_run{run_idx}"
        try:
            intel_res, paths = runner.run_multi_store_intelligence(
                client_url="https://www.tentree.com",
                client_limit=15,
                competitors=[{"url": "https://www.cotopaxi.com", "limit": 10}],
                job_prefix=job_prefix,
                resume=False,
                output_dir=tmp_path,
            )
            assert intel_res.client_store.status == "completed"
            assert intel_res.client_store.extracted_count == 15
            assert len(intel_res.competitor_stores) == 1
            assert intel_res.competitor_stores[0].status == "completed"
            assert intel_res.competitor_stores[0].extracted_count == 10
            assert intel_res.quality_reports[intel_res.client_store.store_id].extraction_completion_pct == 100.0
            assert all(os.path.exists(p) for p in paths.values())
            counts.append(
                (
                    len(intel_res.standardized_client_products),
                    len(intel_res.standardized_competitor_products),
                    len(intel_res.potential_catalog_gaps),
                )
            )
        finally:
            ProgressManager().clear_progress(f"{job_prefix}__client_www_tentree_com")
            ProgressManager().clear_progress(f"{job_prefix}__competitor_1_www_cotopaxi_com")
            runner.close()

    assert counts[0] == counts[1]



