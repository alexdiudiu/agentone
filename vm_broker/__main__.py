import json
import logging
import os
import socketserver
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from .manager import Manager

manager = None
rpc_lock = threading.RLock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != "/op" or not 0 < size < 200000:
                raise ValueError("Invalid broker request")
            request = json.loads(self.rfile.read(size))
            op = request.get("op")
            if op == "list":
                result = manager.list_managed()
            elif op == 'capabilities':
                result = manager.capabilities()
            else:
                incoming = request["lease"]
                lease = {"id": incoming["id"], "execution_id": incoming["execution_id"]}
                if op == "create":
                    result = manager.create(lease)
                elif op == "destroy":
                    result = manager.destroy(lease)
                elif op in {"exec", "ping"}:
                    with rpc_lock:
                        result = manager.guest(lease, {"op": op, "args": request.get("args", [])})
                else:
                    raise ValueError("Invalid broker operation")
            payload = {"ok": True, "result": result}
        except Exception as error:
            logging.exception("VM broker operation failed")
            payload = {"ok": False, "error": type(error).__name__, "detail": str(error)[:1500]}
        raw = json.dumps(payload).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    os.umask(0o077)
    manager = Manager()
    root = Path("/run/agentone-vm")
    root.mkdir(exist_ok=True)
    os.chown(root, 0, 10001)
    os.chmod(root, 0o750)
    path = root / "broker.sock"
    path.unlink(missing_ok=True)
    with Server(str(path), Handler) as server:
        os.chown(path, 0, 10001)
        os.chmod(path, 0o660)
        server.serve_forever()
