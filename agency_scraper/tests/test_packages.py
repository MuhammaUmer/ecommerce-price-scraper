"""PriceEye packages + ad-spend rule (Umer, 2026-11-26).

TWO packages only — no third:
- Starter $100/month: monthly + weekly reports, cluster scan, Products To
  Add advice file, monitoring dashboard.
- Ads Management $200/month: everything in Starter + Weekly Sales Report,
  AI advisor, specialised / nearly-matching search, add new products from
  the dashboard, and full ads management (Meta + other networks).
- Ad spend: the customer connects their own accounts and pays the ad
  network; PriceEye never pays for ads.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpyxl

import config
from exporters.intelligence_excel_exporter import IntelligenceExcelExporter
from tests.test_priceeye_features import _demo_result


def _cover_text(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    assert "Cover" in wb.sheetnames
    ws = wb["Cover"]
    return "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)


def test_exactly_two_packages_with_confirmed_prices():
    pkgs = config.PRICEYE_PACKAGES
    assert set(pkgs) == {"Starter", "Ads Management"}
    assert pkgs["Starter"]["price_usd_per_month"] == 100
    assert pkgs["Starter"]["price_text"] == "$100/month"
    assert pkgs["Ads Management"]["price_usd_per_month"] == 200
    assert pkgs["Ads Management"]["price_text"] == "$200/month"
    # No third package, no TBD price anywhere.
    assert all(p["price_usd_per_month"] is not None for p in pkgs.values())
    assert not any("TBD" in p["price_text"] for p in pkgs.values())


def test_packages_have_different_services():
    starter = config.PRICEYE_PACKAGES["Starter"]
    ads = config.PRICEYE_PACKAGES["Ads Management"]
    assert "Cluster scan" in "; ".join(starter["services"])
    assert "Products To Add" in "; ".join(starter["services"])
    assert "Monitoring dashboard" in "; ".join(starter["services"])
    assert "Weekly Sales Report" in "; ".join(ads["services"])
    assert "Ads Management" in "; ".join(ads["services"])
    assert "AI advisor" in "; ".join(ads["services"])
    # Starter does not include the premium services.
    assert not any("AI advisor" in s for s in starter["services"])
    assert not any("Ads Management" in s for s in starter["services"])
    assert not any("Weekly Sales Report" in s for s in starter["services"])


def test_get_priceeye_package_falls_back_to_starter():
    assert config.get_priceeye_package("Ads Management")["name"] == "Ads Management"
    assert config.get_priceeye_package("NoSuchPackage")["name"] == "Starter"
    assert config.get_priceeye_package(None)["name"] == "Starter"


def test_ad_spend_rule_customer_pays():
    rule = config.PRICEYE_AD_SPEND_RULE
    assert "customer connects their own meta" in rule.lower()
    assert "never pays for ads" in rule
    assert "$100/month" in rule and "$200/month" in rule


def test_cover_shows_starter_package_and_price(tmp_path):
    result = _demo_result()
    paths = IntelligenceExcelExporter(output_dir=tmp_path, package="Starter").export_all(result)
    text = _cover_text(paths["intelligence_workbook"])
    assert "Starter — $100/month" in text
    assert "Cluster scan" in text
    assert "never pays for ads" in text


def test_cover_shows_ads_management_package_and_price(tmp_path):
    result = _demo_result()
    paths = IntelligenceExcelExporter(output_dir=tmp_path, package="Ads Management").export_all(result)
    text = _cover_text(paths["intelligence_workbook"])
    assert "Ads Management — $200/month" in text
    assert "Weekly Sales Report" in text
    assert "AI advisor" in text
    assert "customer connects their own meta" in text.lower()
    assert "never pays for ads" in text
