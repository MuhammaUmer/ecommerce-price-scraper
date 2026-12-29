from unittest.mock import Mock

import requests

import engines.requests_engine as request_module
from engines.requests_engine import RequestsEngine


def _run_request_engine_test():
    engine = RequestsEngine(delay=0)

    response_429 = Mock()
    response_429.status_code = 429
    response_429.headers = {"Retry-After": "0"}
    response_429.raise_for_status.side_effect = requests.HTTPError(
        "429 Too Many Requests",
        response=response_429,
    )

    response_success = Mock()
    response_success.status_code = 200
    response_success.text = "<html>Products loaded successfully</html>"
    response_success.raise_for_status.return_value = None

    engine.session.get = Mock(side_effect=[response_429, response_success])
    original_sleep = request_module.time.sleep
    request_module.time.sleep = Mock()

    try:
        html = engine.get_html("https://example.com")
        assert "Products loaded successfully" in html
        assert engine.session.get.call_count == 2
        return html, engine.session.get.call_count
    finally:
        request_module.time.sleep = original_sleep
        engine.close()


def test_request_engine_429_recovery():
    _run_request_engine_test()


if __name__ == "__main__":
    result_html, calls = _run_request_engine_test()
    print("RESULT:", result_html)
    print("TOTAL REQUESTS:", calls)
    if calls == 2:
        print("TEST PASSED: Recovered after HTTP 429.")
