from processors.progress_manager import ProgressManager


def _run_progress_test(progress_dir=None):
    manager = ProgressManager(progress_dir=progress_dir) if progress_dir else ProgressManager()
    job_name = "shopify_test"
    manager.clear_progress(job_name)

    try:
        product_one = {
            "title": "Cotton Shirt",
            "price": 29.99,
            "product_url": "https://example.com/products/shirt",
        }
        product_two = {
            "title": "Denim Jeans",
            "price": 49.99,
            "product_url": "https://example.com/products/jeans",
        }

        assert manager.add_product(
            job_name, product_one, product_one["product_url"]
        ) is True
        assert manager.add_product(
            job_name, product_two, product_two["product_url"]
        ) is True

        progress = manager.load_progress(job_name)
        assert len(progress["products"]) == 2
        assert len(progress["completed_urls"]) == 2

        added_again = manager.add_product(
            job_name, product_one, product_one["product_url"]
        )
        assert added_again is False
        return progress
    finally:
        manager.clear_progress(job_name)


def test_progress_manager_save_and_dedupe(tmp_path):
    _run_progress_test(progress_dir=tmp_path)


if __name__ == "__main__":
    prog = _run_progress_test()
    print("Saved products:", len(prog["products"]))
    print("Completed URLs:", len(prog["completed_urls"]))
    print("TEST PASSED: Progress saved and duplicate resume prevented.")
