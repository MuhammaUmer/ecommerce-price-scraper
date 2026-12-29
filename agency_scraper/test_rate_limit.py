from unittest.mock import Mock

import pytest
import requests

from engines.exceptions import RateLimitError
import engines.requests_engine as request_module
from engines.requests_engine import RequestsEngine


def test_rate_limit_stops_on_persistent_429_without_hammering():
    engine = RequestsEngine(delay=0, max_429_retries=1, max_retry_after=10)

    response_429 = Mock()
    response_429.status_code = 429
    response_429.headers = {"Retry-After": "0"}
    response_429.raise_for_status.side_effect = requests.HTTPError(
        "429 Too Many Requests", response=response_429
    )

    engine.session.get = Mock(return_value=response_429)
    original_sleep = request_module.time.sleep
    request_module.time.sleep = Mock()

    try:
        with pytest.raises(RateLimitError) as exc_info:
            engine.get_html("https://example.com/products.json")
        assert exc_info.value.status_code == 429
        assert engine.session.get.call_count == 2  # 1 initial + 1 bounded retry
    finally:
        request_module.time.sleep = original_sleep
        engine.close()


def test_rate_limit_stops_immediately_when_retry_after_too_large():
    engine = RequestsEngine(delay=0, max_429_retries=1, max_retry_after=10)

    response_429 = Mock()
    response_429.status_code = 429
    response_429.headers = {"Retry-After": "120"}
    response_429.raise_for_status.side_effect = requests.HTTPError(
        "429 Too Many Requests", response=response_429
    )

    engine.session.get = Mock(return_value=response_429)
    original_sleep = request_module.time.sleep
    request_module.time.sleep = Mock()

    try:
        with pytest.raises(RateLimitError) as exc_info:
            engine.get_html("https://example.com/products.json")
        assert exc_info.value.retry_after == 120.0
        assert engine.session.get.call_count == 1
        assert request_module.time.sleep.call_count == 0
    finally:
        request_module.time.sleep = original_sleep
        engine.close()
