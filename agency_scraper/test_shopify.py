from unittest.mock import patch

from main import AgencyScraper


def _run_shopify_test():
    scraper = AgencyScraper()

    sample_products = [
        {
            "title": "Cotton Shirt",
            "price": 29.99,
            "product_url": "https://example.com/products/shirt",
        },
        {
            "title": "Denim Jeans",
            "price": 49.99,
            "product_url": "https://example.com/products/jeans",
        },
        {
            "title": "Cotton Shirt",
            "price": 29.99,
            "product_url": "https://example.com/products/shirt",
        },
    ]

    try:
        with patch("main.ShopifyExtractor") as mock_extractor:
            mock_extractor.return_value.extract.return_value = sample_products
            result = scraper.scrape_shopify(
                "https://example.com", output_format="csv"
            )

        assert len(result) == 2
        assert result[0]["product_name"] == "Cotton Shirt"
        return result
    finally:
        scraper.close()


def test_shopify_pipeline():
    _run_shopify_test()


if __name__ == "__main__":
    res = _run_shopify_test()
    print("Products after processing:", len(res))
    for product in res:
        print(product)
    print("TEST PASSED: Shopify pipeline processed and exported products.")
