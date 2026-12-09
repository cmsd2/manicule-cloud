"""HTTP server for the EC2 spike: the Lambda handler (app.py) behind
http.server, so the same code runs on an instance.

GET /health answers as soon as the server is up.  POST /check takes the same
JSON as a Lambda event ({"code", "header", "prefetch_threads"} or
{"action": "probe", ...}) and returns the handler's result, plus how long the
machine had been booted.
"""

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, "/opt/spike")
import app  # noqa: E402

BOOTED_AT = time.time() - float(open("/proc/uptime").read().split()[0])
LOCK = __import__("threading").Lock()


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.reply(200, {"uptime_s": round(time.time() - BOOTED_AT, 3)})
        else:
            self.reply(404, {})

    def do_POST(self):
        if self.path != "/check":
            return self.reply(404, {})
        event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        received = time.time()
        with LOCK:  # one REPL: one check at a time
            try:
                result = app.handler(event, None)
            except Exception as err:  # report rather than drop the connection
                return self.reply(500, {"error": repr(err)})
        result["uptime_at_request_s"] = round(received - BOOTED_AT, 3)
        self.reply(200, result)

    def log_message(self, *args):
        pass


# Loopback only: nothing outside the instance can reach it
ThreadingHTTPServer(("127.0.0.1", 8080), Handler).serve_forever()
