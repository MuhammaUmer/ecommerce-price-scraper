from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from engines.requests_engine import RequestsEngine
from extractors.business import BusinessExtractor

HTML = """
<html>
<body>
    <div class="business">
        <h2 class="name">ABC Marketing</h2>
        <span class="email">contact@abc.com</span>
    </div>

    <div class="business">
        <h2 class="name">XYZ Solutions</h2>
        <span class="email">info@xyz.com</span>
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


def _run_business_test():
    server = HTTPServer(("127.0.0.1", 0), _TestHandler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    engine = RequestsEngine(delay=0)
    try:
        extractor = BusinessExtractor(engine)
        selectors = {
            "business_container": ".business",
            "fields": {
                "name": {"selector": ".name"},
                "email": {"selector": ".email"},
            },
        }
        records = extractor.extract(f"http://127.0.0.1:{port}", selectors)
        assert len(records) == 2
        assert records[0]["name"] == "ABC Marketing"
        assert records[0]["email"] == "contact@abc.com"
        assert records[1]["name"] == "XYZ Solutions"
        return records
    finally:
        engine.close()
        server.shutdown()
        server.server_close()


def test_business_extractor_basic():
    _run_business_test()


if __name__ == "__main__":
    extracted = _run_business_test()
    print("Businesses extracted:", len(extracted))
    print(extracted)
