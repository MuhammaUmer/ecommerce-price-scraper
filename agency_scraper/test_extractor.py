from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from engines.requests_engine import RequestsEngine
from extractors.ecommerce import EcommerceExtractor

HTML = """
<html>
<body>
    <div class="product">
        <h2 class="title">Laptop</h2>
        <span class="price">$500</span>
    </div>

    <div class="product">
        <h2 class="title">Keyboard</h2>
        <span class="price">$30</span>
    </div>
</body>
</html>
"""


class _TestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(HTML.encode("utf-8"))

    def log_message(self, format, *args):
        pass


def _run_extractor_test():
    server = HTTPServer(("127.0.0.1", 0), _TestHandler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    engine = RequestsEngine(delay=0)
    try:
        extractor = EcommerceExtractor(engine)
        selectors = {
            "product_container": ".product",
            "fields": {
                "title": {"selector": ".title"},
                "price": {"selector": ".price"},
            },
        }
        records = extractor.extract(f"http://127.0.0.1:{port}", selectors)
        assert len(records) == 2
        assert records[0]["product_name"] == "Laptop"
        assert records[0]["price"] == 500.0
        assert records[1]["product_name"] == "Keyboard"
        assert records[1]["price"] == 30.0
        return records
    finally:
        engine.close()
        server.shutdown()
        server.server_close()


def test_ecommerce_custom_selector_extraction():
    _run_extractor_test()


if __name__ == "__main__":
    extracted = _run_extractor_test()
    print("Products extracted:", len(extracted))
    print(extracted)
