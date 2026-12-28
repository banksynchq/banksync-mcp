"""Start the bridge as a client does and talk to it over stdio."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

START = """
import sys
from banksync_mcp import server
server.REMOTE_URL = sys.argv[1]
server.main()
"""


class Remote(BaseHTTPRequestHandler):
    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((message["method"], self.headers["X-API-Key"]))
        if message["method"] == self.server.refuse:
            self.reply(429, message.get("id"), {})
        elif "id" not in message:
            self.reply(202)
        elif message["method"] == "initialize":
            self.reply(
                200,
                message["id"],
                {
                    "protocolVersion": message["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "remote", "version": "1"},
                },
            )
        else:
            self.reply(200, message["id"], {"tools": []})

    def do_GET(self):
        self.reply(405)

    def reply(self, status, request_id=None, result=None):
        body = b""
        if result is not None:
            body = json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def remote():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Remote)
    server.seen = []
    server.refuse = None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


class Bridge:
    def __init__(self, url):
        self.process = subprocess.Popen(
            [sys.executable, "-c", START, url],
            env={"BANKSYNC_API_KEY": "test-key"},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    def send(self, **message):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.process.stdin.flush()

    def ask(self, **message):
        self.send(**message)
        return json.loads(self.process.stdout.readline() or "null")

    def initialize(self):
        params = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "client", "version": "1"},
        }
        return self.ask(id=7, method="initialize", params=params)

    def close(self):
        self.process.stdin.close()
        return self.process.wait(timeout=10)


@pytest.fixture
def start():
    started = []

    def start(url):
        bridge = Bridge(url)
        watchdog = threading.Timer(20, bridge.process.kill)
        watchdog.start()
        started.append((bridge, watchdog))
        return bridge

    yield start
    for bridge, watchdog in started:
        watchdog.cancel()
        bridge.process.kill()


TOOLS = {"jsonrpc": "2.0", "id": "tools", "result": {"tools": []}}


def test_messages_pass_both_ways(remote, start):
    bridge = start(f"http://127.0.0.1:{remote.server_port}")
    answer = bridge.initialize()
    assert answer and answer["id"] == 7
    assert answer["result"]["serverInfo"]["name"] == "remote"

    bridge.send(method="notifications/initialized")
    assert bridge.ask(id="tools", method="tools/list") == TOOLS
    assert bridge.close() == 0
    assert sorted(remote.seen) == [
        ("initialize", "test-key"),
        ("notifications/initialized", "test-key"),
        ("tools/list", "test-key"),
    ]


def test_refused_request_is_answered_and_the_next_one_works(remote, start):
    bridge = start(f"http://127.0.0.1:{remote.server_port}")
    bridge.initialize()

    remote.refuse = "tools/list"
    answer = bridge.ask(id="tools", method="tools/list")
    assert answer and answer["id"] == "tools"
    assert "429" in answer["error"]["message"]

    remote.refuse = "notifications/initialized"
    bridge.send(method="notifications/initialized")
    assert bridge.ask(id="tools", method="tools/list") == TOOLS
    assert bridge.close() == 0


def test_unreachable_server_is_answered(start):
    bridge = start("http://127.0.0.1:1")
    answer = bridge.initialize()
    assert answer and answer["id"] == 7
    assert "Could not reach BankSync" in answer["error"]["message"]
    assert bridge.close() == 0
