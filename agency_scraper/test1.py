from main import AgencyScraper


def _run_smoke_check():
    scraper = AgencyScraper()
    try:
        sample = [
            {
                "product_name": "Smoke Product",
                "product_url": "https://example.com/products/smoke-product",
                "price": "$19.99",
            }
        ]
        processed = scraper.process_data(
            sample,
            unique_fields=["product_url"],
            required_fields=["product_name", "product_url"],
        )
        assert len(processed) == 1
        assert processed[0]["price"] == 19.99
        assert processed[0]["validation_status"] == "valid"
        return processed
    finally:
        scraper.close()


def test_smoke_agency_scraper_pipeline():
    _run_smoke_check()


if __name__ == "__main__":
    print("Smoke test passed:", _run_smoke_check())
