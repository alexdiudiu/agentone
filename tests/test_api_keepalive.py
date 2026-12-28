import http.client
import threading

from agentone.api import Handler, ThreadingHTTPServer


def test_api_http11_keepalive_reuses_connection():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        connection = http.client.HTTPConnection(
            "127.0.0.1", server.server_address[1], timeout=5)
        for _ in range(2):
            connection.request("GET", "/health")
            response = connection.getresponse()
            assert response.version == 11
            assert response.status == 200
            assert response.read() == b'{"status": "ok"}'
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
