"""The gateway (DESIGN 12.5), through real sockets: uvicorn serves two real instances with the fake maa, a recording
stand-in for an instance, and the gateway in front of them. Routing and slugs, proxying (methods, bodies, the size
limit, status codes, 304, the event stream, slow and dead instances), the guards on the gateway's own routes and on
proxied ones, path tricks, and the selector with the timer switch."""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
from support import ServerThread, TempDirMixin, free_port

from maa_webui.app import create_app
from maa_webui.gateway import GatewaySettings, create_gateway, is_page, normalize_path, pick_lang, rewrite_location
from maa_webui.guards import MAX_BODY
from maa_webui.settings import PACKAGE_DIR

WRITE = {"X-MAA-WebUI": "1"}


class Answer:
    def __init__(self, status: int, headers: http.client.HTTPMessage, body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


def ask(port: int, method: str, path: str, headers: dict[str, str] | None = None, body: bytes | None = None, host: str | None = None, timeout: float = 15) -> Answer:
    """One request with the path sent exactly as given (http.client does not normalise it)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers={"Host": f"127.0.0.1:{port}" if host is None else host, **(headers or {})})
        response = conn.getresponse()
        return Answer(response.status, response.headers, response.read())
    finally:
        conn.close()


def raw_exchange(port: int, data: bytes, timeout: float = 15) -> bytes:
    """Send bytes as they are and read one answer (with a Content-Length), or until the server closes."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(data)
        received = b""
        while True:
            head, _, body = received.partition(b"\r\n\r\n")
            length = re.search(rb"(?im)^content-length:\s*(\d+)", head)
            if _ and length and len(body) >= int(length.group(1)):
                return received
            chunk = sock.recv(65536)
            if not chunk:
                return received
            received += chunk


class Recorder:
    """A stand-in for an instance: records every request (method, the path as sent, headers, body) and answers by path."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def handle_one_request(self) -> None:
                try:
                    super().handle_one_request()
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

            def body(self) -> bytes:
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    data = b""
                    while True:
                        size = int(self.rfile.readline().strip(), 16)
                        if size == 0:
                            self.rfile.readline()
                            return data
                        data += self.rfile.read(size)
                        self.rfile.readline()
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def reply(self, status: int, payload: bytes = b"", headers: list[tuple[str, str]] | None = None) -> None:
                self.send_response(status)
                for name, value in headers or []:
                    self.send_header(name, value)
                if status not in (204, 304):
                    self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if self.command != "HEAD" and status not in (204, 304):
                    self.wfile.write(payload)

            def handle_any(self) -> None:
                body = self.body()
                recorder.seen.append({"method": self.command, "path": self.path, "headers": {name.lower(): value for name, value in self.headers.items()}, "names": [name.lower() for name in self.headers], "body": body})
                path = self.path
                if "slow-headers" in path:
                    time.sleep(2.5)
                    self.reply(200, b"{}", [("Content-Type", "application/json")])
                elif "slow-body" in path:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for index in range(3):
                        part = f"part {index}\n".encode()
                        self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.5)
                    self.wfile.write(b"0\r\n\r\n")
                elif path.startswith("/status/"):
                    code = int(path.split("/")[2])
                    self.reply(code, b"" if code in (204, 304) else json.dumps({"error": f"status {code}"}).encode(), [("Content-Type", "application/json")])
                elif path.startswith("/redirect/"):
                    target = {"absolute": f"http://{self.headers['Host']}/farm?x=1", "relative": "/settings", "external": "http://example.org/x", "plain": "niuza"}[path.split("/")[2]]
                    self.reply(302, b"", [("Location", target)])
                else:
                    headers = [
                        ("Content-Type", "application/json"),
                        ("Set-Cookie", "session=from-the-instance; Path=/"),
                        ("Connection", "X-Listed-Hop"),
                        ("X-Listed-Hop", "1"),
                        ("Keep-Alive", "timeout=5"),
                        ("X-Kept", "1"),
                        ("Cache-Control", "max-age=60"),
                        ("Content-Security-Policy", "default-src 'none'"),
                    ]
                    self.reply(200, json.dumps({"path": path, "method": self.command, "body": body.decode("latin-1")}).encode(), headers)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = handle_any  # noqa: N815

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def proxied(self) -> list[dict[str, Any]]:
        """The requests the gateway passed on (not its own state questions)."""
        return [entry for entry in self.seen if "x-forwarded-prefix" in entry["headers"]]

    def paths(self) -> list[str]:
        return [entry["path"] for entry in self.proxied()]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class GatewayTestBase(TempDirMixin, unittest.TestCase):
    """A checkout with the main instance and `second` (both real, fake maa), `echo` (the recorder) and `gone` (nothing
    listens), and a gateway in front of it."""

    answer_timeout = 10.0

    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        self.root.mkdir()
        self.main = self.serve(lambda port: create_app(self.make_settings(port=port, data_dir=self.tmp / "main-data", catalog_dir=PACKAGE_DIR / "catalog")))
        slow_run = {"FAKE_MAA_SLEEP": "0.25", "FAKE_MAA_HOLD": "2", "FAKE_MAA_RECORD": str(self.tmp / "record.jsonl")}
        self.second = self.serve(lambda port: create_app(self.make_settings(port=port, data_dir=self.tmp / "second-data", name="Second device", catalog_dir=PACKAGE_DIR / "catalog", extra_env=slow_run)))
        self.recorder = Recorder()
        self.addCleanup(self.recorder.close)
        self.write_env("local.env", f"MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT={self.main.port}\n")
        self.add("second", self.second.port, "MAA_WEBUI_NAME='Second device'\n")
        self.add("echo", self.recorder.port)
        self.gone_port = free_port()
        self.add("gone", self.gone_port)
        self.gateway = self.serve(lambda port: create_gateway(GatewaySettings(port=port, root=self.root, allowed_hosts=("maa.example:3000",), list_ttl=0, status_ttl=0, answer_timeout=self.answer_timeout, connect_timeout=2)))
        self.gw = self.gateway.port
        self.host = f"127.0.0.1:{self.gw}"

    def serve(self, factory: Any) -> ServerThread:
        server = ServerThread(factory).start()
        self.addCleanup(server.stop)
        return server

    def write_env(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def add(self, folder: str, port: int, extra: str = "") -> None:
        self.write_env(f"instances/{folder}/local.env", f"MAA_WEBUI_PORT={port}\n{extra}")

    def get(self, path: str, **kwargs: Any) -> Answer:
        return ask(self.gw, "GET", path, **kwargs)

    def post(self, path: str, body: Any = None, headers: dict[str, str] | None = None) -> Answer:
        payload = None if body is None else json.dumps(body).encode()
        extra = {"Content-Type": "application/json"} if payload is not None else {}
        return ask(self.gw, "POST", path, headers={**WRITE, **extra, **(headers or {})}, body=payload)

    def subscribers(self, server: ServerThread) -> int:
        return len(server.app.state.controller.runner._subscribers)

    def wait_for(self, check: Any, timeout: float = 10.0, what: str = "condition") -> None:
        deadline = time.monotonic() + timeout
        while not check():
            if time.monotonic() > deadline:
                self.fail(f"timed out waiting for {what}")
            time.sleep(0.02)


class RoutingTest(GatewayTestBase):
    def test_selector_and_instance_pages(self) -> None:
        page = self.get("/")
        self.assertEqual(page.status, 200)
        self.assertIn("default-src 'self'", page.headers["Content-Security-Policy"])
        listed = json.loads(re.search(r"data-instances='([^']*)'", page.text).group(1).replace("&#34;", '"'))
        ports = {"second": self.second.port, "echo": self.recorder.port, "gone": self.gone_port}
        self.assertEqual(listed, [{"slug": "main", "name": "", "main": True}, *({"slug": slug, "name": slug if slug != "second" else "Second device", "main": False} for slug in sorted(ports, key=ports.get))])
        self.assertIn('src="/static/js/selector.js"', page.text)
        # An instance's page through the gateway: every URL carries the prefix, the badge links back to /.
        farm = self.get("/second/farm")
        self.assertEqual(farm.status, 200)
        self.assertIn('data-prefix="/second"', farm.text)
        for url in ("/second/static/app.css", "/second/static/js/main.js", "/second/static/icon.svg", "/second/farm", "/second/niuza", "/second/settings"):
            self.assertIn(f'"{url}"', farm.text)
        self.assertEqual(re.findall(r'(?:href|src)="(/(?!second/)[^"]*)"', farm.text), ["/?list"])
        self.assertIn('<a class="instance-name" href="/?list" title="返回实例列表">Second device</a>', farm.text)
        self.assertIn("default-src 'self'", farm.headers["Content-Security-Policy"])
        main = self.get("/main/settings")
        self.assertIn('<a class="instance-name" href="/?list" title="返回实例列表">主实例</a>', main.text)
        self.assertIn('data-initial-view="settings"', main.text)
        self.assertEqual(self.get("/second/static/js/prefix.js").status, 200)
        self.assertEqual(self.get("/static/js/prefix.js").status, 200)  # the gateway's own copy, for the selector
        for url in ("/second/static/js/prefix.js", "/static/js/prefix.js"):
            self.assertEqual(self.get(url).headers["Cache-Control"], "no-cache")  # never old scripts after an update

    def test_redirects(self) -> None:
        for path, target in (("/second", "/second/farm"), ("/second/", "/second/farm"), ("/second?lang=en", "/second/farm?lang=en"), ("/SECOND/niuza", "/second/niuza"), ("/Second", "/second/farm")):
            with self.subTest(path=path):
                answer = self.get(path)
                self.assertEqual((answer.status, answer.headers["Location"]), (302, target))
        # A redirect of the instance itself comes back with the prefix (here Starlette's trailing slash rule).
        answer = self.get("/second/farm/")
        self.assertIn(answer.status, (301, 302, 307, 308))
        self.assertEqual(answer.headers["Location"], "/second/farm")
        for kind, location in (("absolute", "/echo/farm?x=1"), ("relative", "/echo/settings"), ("external", "http://example.org/x"), ("plain", "niuza")):
            with self.subTest(kind=kind):
                answer = self.get(f"/echo/redirect/{kind}")
                self.assertEqual((answer.status, answer.headers["Location"]), (302, location))  # never followed by the gateway
        self.assertEqual(self.recorder.paths(), ["/redirect/absolute", "/redirect/relative", "/redirect/external", "/redirect/plain"])
        # Only pages are redirected for letter case; a changing request with the wrong case finds nothing.
        self.assertEqual(self.post("/SECOND/api/stop").status, 404)

    def test_unknown_reserved_and_duplicate_slugs(self) -> None:
        unknown = self.get("/nope/farm")
        self.assertEqual(unknown.status, 404)
        self.assertIn('href="/?list"', unknown.text)
        self.assertIn("/nope", unknown.text)
        self.assertEqual(self.get("/nope/api/state").json(), {"error": "no instance /nope behind this gateway"})
        self.assertEqual(self.get("/api/state").status, 404)  # an instance's API is under /<slug>/api/
        self.assertEqual(self.get("/api").status, 404)
        # Reserved words and a slug claimed twice: those instances are left out, the gateway goes on working.
        self.add("static", self.recorder.port)
        self.add("API", self.recorder.port)
        self.add("dup", self.recorder.port)
        self.add("DUP", self.recorder.port)
        self.write_env("local.env", f"MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT={self.main.port}\nMAA_WEBUI_SLUG=Home\n")
        with self.assertLogs("maa_webui.instances", "WARNING") as logs:
            slugs = [entry["slug"] for entry in self.get("/api/instances").json()]
        self.assertEqual(slugs[0], "home")
        self.assertEqual(sorted(slugs[1:]), ["echo", "gone", "second"])
        text = "\n".join(logs.output)
        for word in ("/static is reserved", "/api is reserved", "/dup left out"):
            self.assertIn(word, text)
        self.assertEqual(self.get("/static/app.css").status, 200)  # the gateway's own files
        self.assertEqual(self.get("/dup/farm").status, 404)
        self.assertEqual(self.get("/home/farm").status, 200)
        self.assertEqual(self.get("/main/farm").status, 404)
        self.assertEqual(self.recorder.proxied(), [])

    def test_instances_added_and_removed_without_a_restart(self) -> None:
        self.assertEqual(self.get("/later/farm").status, 404)
        self.add("later", self.second.port)
        self.assertEqual(self.get("/later/farm").status, 200)
        self.assertIn("later", [entry["slug"] for entry in self.get("/api/instances").json()])
        (self.root / "instances" / "later" / "local.env").unlink()
        self.assertEqual(self.get("/later/farm").status, 404)

    def test_the_instance_still_works_on_its_own_port(self) -> None:
        direct = ask(self.second.port, "GET", "/farm")
        self.assertEqual(direct.status, 200)
        self.assertIn('data-prefix=""', direct.text)
        self.assertIn('href="/static/app.css"', direct.text)
        self.assertNotIn('<a class="instance-name"', direct.text)  # no selector to go back to
        self.assertEqual(ask(self.second.port, "GET", "/").status, 200)
        self.assertIn('data-initial-view="farm"', ask(self.second.port, "GET", "/").text)
        self.assertEqual(ask(self.second.port, "GET", "/api/instances").status, 404)
        self.assertEqual(ask(self.second.port, "POST", "/api/instances/enabled", headers=WRITE).status, 404)
        # ... while the same instance is used through the gateway.
        self.assertIn('data-prefix="/second"', self.get("/second/farm").text)
        self.assertEqual(ask(self.second.port, "GET", "/api/state").json()["boot"], self.get("/second/api/state").json()["boot"])


class ProxyTest(GatewayTestBase):
    def test_methods_bodies_and_status_codes(self) -> None:
        queue = self.get("/second/api/queue").json()
        tasks = queue["tasks"][:2]
        answer = ask(self.gw, "PUT", "/second/api/queue", headers={**WRITE, "Content-Type": "application/json"}, body=json.dumps({"tasks": tasks, "rev": queue["rev"]}).encode())
        self.assertEqual(answer.status, 200)
        self.assertEqual(len(ask(self.second.port, "GET", "/api/queue").json()["tasks"]), 2)
        stale = ask(self.gw, "PUT", "/second/api/queue", headers={**WRITE, "Content-Type": "application/json"}, body=json.dumps({"tasks": tasks, "rev": queue["rev"]}).encode())
        self.assertEqual(stale.status, 409)
        self.assertEqual(self.get("/second/api/options/nope").status, 404)
        self.assertEqual(ask(self.gw, "DELETE", "/second/api/queue", headers=WRITE).status, 405)
        bad = self.post("/second/api/run", {"kind": "dance"})
        self.assertEqual((bad.status, bad.json()["field"]), (400, "kind"))
        head = ask(self.gw, "HEAD", "/second/static/app.css")
        self.assertEqual((head.status, head.body), (200, b""))
        self.assertGreater(int(head.headers["Content-Length"]), 1000)
        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            with self.subTest(method=method):
                answer = ask(self.gw, method, "/echo/api/thing", headers={**WRITE, "Content-Type": "application/json"}, body=b'{"a": 1}')
                self.assertEqual((answer.status, answer.json()["method"], answer.json()["body"]), (200, method, '{"a": 1}'))
        for code in (201, 204, 400, 418, 500, 503):
            with self.subTest(code=code):
                self.assertEqual(self.get(f"/echo/status/{code}").status, code)

    def test_headers_passed_on_and_back(self) -> None:
        answer = self.get("/echo/api/x?a=1&b=%2F", headers={"Cookie": "login=secret", "Origin": f"http://{self.host}", "Connection": "keep-alive, X-Client-Hop", "X-Client-Hop": "1", "X-Forwarded-For": "192.0.2.1", "X-Forwarded-Prefix": "/evil", "Forwarded": "for=192.0.2.1", "Sec-Fetch-Site": "same-origin", "If-None-Match": '"v1"'})
        self.assertEqual(answer.status, 200)
        seen = self.recorder.proxied()[-1]
        self.assertEqual(seen["path"], "/api/x?a=1&b=%2F")
        headers = seen["headers"]
        self.assertEqual(headers["host"], f"127.0.0.1:{self.recorder.port}")
        self.assertEqual((headers["x-forwarded-prefix"], seen["names"].count("x-forwarded-prefix"), seen["names"].count("host")), ("/echo", 1, 1))
        for name in ("cookie", "origin", "x-client-hop", "x-forwarded-for", "forwarded"):
            self.assertNotIn(name, headers)
        self.assertEqual((headers["sec-fetch-site"], headers["if-none-match"]), ("same-origin", '"v1"'))
        # Back: hop-by-hop and listed headers, cookies and the instance's Date/Server are dropped; the rest is kept.
        self.assertIsNone(answer.headers["Set-Cookie"])
        self.assertIsNone(answer.headers["X-Listed-Hop"])
        self.assertIsNone(answer.headers["Keep-Alive"])
        self.assertEqual((answer.headers["X-Kept"], answer.headers["Cache-Control"], answer.headers["Content-Security-Policy"]), ("1", "max-age=60", "default-src 'none'"))
        self.assertEqual(len(answer.headers.get_all("Date")), 1)
        self.assertEqual(answer.headers["X-Content-Type-Options"], "nosniff")

    def test_static_files_with_etag_and_304(self) -> None:
        first = self.get("/second/static/app.css")
        self.assertEqual(first.status, 200)
        etag = first.headers["ETag"]
        self.assertTrue(etag and first.headers["Last-Modified"])
        again = self.get("/second/static/app.css", headers={"If-None-Match": etag})
        self.assertEqual((again.status, again.body, again.headers["ETag"]), (304, b"", etag))
        self.assertEqual(self.get("/echo/status/304").status, 304)

    def test_request_body_limit(self) -> None:
        # Announced too large: refused at once, nothing reaches the instance.
        head = f"PUT /echo/api/big HTTP/1.1\r\nHost: {self.host}\r\nX-MAA-WebUI: 1\r\nContent-Type: application/json\r\nContent-Length: {MAX_BODY + 1}\r\n\r\n".encode()
        self.assertTrue(raw_exchange(self.gw, head).startswith(b"HTTP/1.1 413 "))
        # Chunked: counted while it is passed on; past the limit the answer is 413 and the instance gets no more.
        chunk = b"x" * 65536
        chunks = b"".join(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n" for _ in range(MAX_BODY // len(chunk))) + b"1\r\nx\r\n"
        head = f"PUT /second/api/queue HTTP/1.1\r\nHost: {self.host}\r\nX-MAA-WebUI: 1\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n".encode()
        answer = raw_exchange(self.gw, head + chunks)
        self.assertTrue(answer.startswith(b"HTTP/1.1 413 "), answer[:200])
        self.assertIn(b"request body too large", answer)
        # Within the limit, chunked bodies arrive whole.
        queue = self.get("/second/api/queue").json()
        body = json.dumps({"tasks": queue["tasks"][:1], "rev": queue["rev"]}).encode()
        head = f"PUT /second/api/queue HTTP/1.1\r\nHost: {self.host}\r\nX-MAA-WebUI: 1\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n".encode()
        answer = raw_exchange(self.gw, head + f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 200 "), answer[:300])
        self.assertEqual(len(ask(self.second.port, "GET", "/api/queue").json()["tasks"]), 1)

    def test_instance_stopped_while_the_gateway_runs(self) -> None:
        self.assertEqual(self.get("/second/api/state").status, 200)
        self.second.stop()
        self.assertEqual(self.get("/second/api/state").status, 502)
        self.assertEqual(self.get("/second/farm").status, 502)
        self.assertEqual(self.get("/main/api/state").status, 200)
        self.assertEqual(self.get("/").status, 200)


class SlowInstanceTest(GatewayTestBase):
    answer_timeout = 1.5

    def test_slow_and_dead_instances(self) -> None:
        # Slow headers: 502 after the gateway's wait, JSON for the API, the page with a link back otherwise.
        started = time.monotonic()
        api = self.get("/echo/api/slow-headers")
        self.assertLess(time.monotonic() - started, 2.4)
        self.assertEqual(api.status, 502)
        self.assertIn("did not answer within 1.5 s", api.json()["error"])
        page = self.get("/echo/slow-headers")
        self.assertEqual(page.status, 502)
        self.assertIn('<a class="btn" href="/?list">', page.text)
        self.assertIn("default-src 'self'", page.headers["Content-Security-Policy"])
        # A slow body has no time limit and arrives part by part.
        with httpx.Client(base_url=f"http://{self.host}", trust_env=False, timeout=10) as client, client.stream("GET", "/echo/slow-body") as response:
            arrivals = [(time.monotonic(), line) for line in response.iter_lines()]
        self.assertEqual([line for _, line in arrivals], ["part 0", "part 1", "part 2"])
        self.assertGreater(arrivals[2][0] - arrivals[0][0], 0.7)
        # Nothing listens: the same two answers, at once; the others go on.
        dead = self.get("/gone/api/state")
        self.assertEqual(dead.status, 502)
        self.assertRegex(dead.json()["error"], r"^instance gone \(/gone\) is not answering \(Connect")
        page = self.get("/gone/farm")
        self.assertEqual(page.status, 502)
        self.assertIn("gone", page.text)
        self.assertIn('href="/?list"', page.text)
        self.assertEqual(self.get("/second/api/state").status, 200)
        states = {entry["slug"]: entry["state"] for entry in self.get("/api/instances").json()}
        self.assertEqual(states["gone"], "offline")
        self.assertEqual(states["second"], "idle")


class EventStreamTest(GatewayTestBase):
    def stream_lines(self, response: httpx.Response, until: Any, timeout: float = 15) -> list[tuple[float, str]]:
        seen: list[tuple[float, str]] = []
        deadline = time.monotonic() + timeout
        for line in response.iter_lines():
            seen.append((time.monotonic(), line))
            if until(seen) or time.monotonic() > deadline:
                break
        return seen

    def test_lines_arrive_one_by_one_and_the_upstream_ends_with_the_client(self) -> None:
        before = self.subscribers(self.second)
        last_seq = self.get("/second/api/log").json()["last_seq"]
        client = httpx.Client(base_url=f"http://{self.host}", trust_env=False, timeout=httpx.Timeout(10, read=20))
        self.addCleanup(client.close)
        with client.stream("GET", f"/second/api/log/stream?after={last_seq}") as response:
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
            self.assertEqual(response.headers["cache-control"], "no-cache")
            lines = response.iter_lines()
            self.assertEqual(next(lines), "retry: 3000")
            self.wait_for(lambda: self.subscribers(self.second) == before + 1, what="the instance's subscriber")
            self.assertEqual(self.post("/second/api/run", {"kind": "queue"}).status, 200)
            arrivals: list[tuple[float, str, str]] = []
            for line in lines:
                if line.startswith("data: ") and '"seq"' in line:
                    state = ask(self.second.port, "GET", "/api/state").json()["run"]["state"]
                    arrivals.append((time.monotonic(), line, state))
                if len(arrivals) >= 8:
                    break
        # Each line came while the run was still going, spread out as the fake maa printed them.
        self.assertTrue(all(state != "idle" for _, _, state in arrivals), arrivals)
        self.assertGreater(arrivals[-1][0] - arrivals[0][0], 0.4)
        # The browser left: the instance's end of the stream is closed too.
        self.wait_for(lambda: self.subscribers(self.second) == before, timeout=5, what="the upstream stream to end")
        ask(self.gw, "POST", "/second/api/stop", headers=WRITE)

    def test_two_streams_at_once(self) -> None:
        clients = [httpx.Client(base_url=f"http://{self.host}", trust_env=False, timeout=httpx.Timeout(10, read=20)) for _ in range(2)]
        for client in clients:
            self.addCleanup(client.close)
        before = self.subscribers(self.second)
        with clients[0].stream("GET", "/second/api/log/stream") as first, clients[1].stream("GET", "/second/api/log/stream") as second:
            self.wait_for(lambda: self.subscribers(self.second) == before + 2, what="two subscribers")
            self.assertEqual(self.post("/second/api/run", {"kind": "queue"}).status, 200)
            texts = []
            for response in (first, second):
                lines = [line for _, line in self.stream_lines(response, lambda seen: sum(1 for _, text in seen if text.startswith("data: ") and '"seq"' in text) >= 3)]
                texts.append([line for line in lines if '"seq"' in line][:3])
            self.assertEqual(texts[0], texts[1])
        self.wait_for(lambda: self.subscribers(self.second) == before, timeout=5, what="both streams to end")
        ask(self.gw, "POST", "/second/api/stop", headers=WRITE)


class GuardTest(GatewayTestBase):
    PATHS = ("/", "/static/app.css", "/api/instances", "/second", "/second/farm", "/second/api/state", "/second/static/app.css", "/echo/api/x")

    def test_host(self) -> None:
        for host in ("evil.example", f"evil.example:{self.gw}", f"127.0.0.1:{self.second.port}", "127.0.0.1", f"192.0.2.5:{self.gw}", ""):
            for path in self.PATHS:
                with self.subTest(host=host, path=path):
                    self.assertEqual(self.get(path, host=host).status, 421)
            with self.subTest(host=host, method="POST"):
                self.assertEqual(ask(self.gw, "POST", "/echo/api/x", headers=WRITE, host=host).status, 421)
        for host in (self.host, f"localhost:{self.gw}", f"[::1]:{self.gw}", "maa.example:3000", "MAA.EXAMPLE:3000"):
            with self.subTest(host=host):
                self.assertEqual(self.get("/echo/api/ok", host=host).status, 200)
        self.assertEqual(self.recorder.paths(), ["/api/ok"] * 5)
        self.assertIn("MAA_WEBUI_GATEWAY_ALLOWED_HOSTS", self.get("/", host="evil.example").json()["error"])

    def test_origin(self) -> None:
        for origin in ("http://evil.example", f"http://127.0.0.1:{self.second.port}", "null", f"http://{self.host}.evil.example"):
            for path in self.PATHS:
                with self.subTest(origin=origin, path=path):
                    self.assertEqual(self.get(path, headers={"Origin": origin}).status, 403)
            with self.subTest(origin=origin, method="POST"):
                self.assertEqual(self.post("/echo/api/x", {}, headers={"Origin": origin}).status, 403)
        self.assertEqual(self.recorder.proxied(), [])
        for origin in (f"http://{self.host}", "https://maa.example:3000"):
            with self.subTest(origin=origin):
                self.assertEqual(self.post("/echo/api/x", {}, headers={"Origin": origin}).status, 200)
                self.assertNotIn("origin", self.recorder.proxied()[-1]["headers"])  # checked here, not passed on

    def test_cross_site(self) -> None:
        cross = {"Sec-Fetch-Site": "cross-site"}
        navigate = {**cross, "Sec-Fetch-Mode": "navigate"}
        for path in self.PATHS:
            with self.subTest(path=path):
                self.assertEqual(self.get(path, headers=cross).status, 403)
        # A link from elsewhere may open the selector and an instance's pages, nothing else.
        for path, status in (("/", 200), ("/second", 302), ("/second/", 302), ("/second/farm", 200), ("/second/settings", 200), ("/nope/farm", 404)):
            with self.subTest(path=path):
                self.assertEqual(self.get(path, headers=navigate).status, status)
        for path in ("/api/instances", "/static/app.css", "/second/api/state", "/second/static/app.css", "/echo/api/x", "/echo/farm/x"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path, headers=navigate).status, 403)
        self.assertEqual(self.post("/echo/api/x", {}, headers=navigate).status, 403)
        self.assertEqual(self.recorder.proxied(), [])
        for site in ("same-origin", "same-site", "none"):
            with self.subTest(site=site):
                self.assertEqual(self.post("/echo/api/x", {}, headers={"Sec-Fetch-Site": site}).status, 200)

    def test_custom_header_and_content_type(self) -> None:
        for path in ("/api/instances/enabled", "/second/api/stop", "/echo/api/x"):
            with self.subTest(path=path):
                self.assertEqual(ask(self.gw, "POST", path).status, 403)
                self.assertEqual(ask(self.gw, "POST", path, headers={"X-MAA-WebUI": "0"}).status, 403)
                answer = ask(self.gw, "POST", path, headers={**WRITE, "Content-Type": "text/plain"}, body=b'{"enabled": false}')
                self.assertEqual(answer.status, 415)
        self.assertEqual(ask(self.gw, "OPTIONS", "/echo/api/x", headers={"Origin": "http://evil.example"}).status, 403)
        self.assertEqual(self.recorder.proxied(), [])
        self.assertTrue(self.get("/second/api/state").json()["enabled"])

    def test_path_tricks(self) -> None:
        # Normalised before anything is checked or routed; the instance gets the normalised path and nothing else.
        for path, sent in (("//echo/x", "/x"), ("/echo//x", "/x"), ("/second/../echo/x", "/x"), ("/second/%2e%2e/echo/x", "/x"), ("/second/%2E%2E/echo/./y/../x", "/x"), ("/echo/x/.", "/x/"), ("/echo/%78", "/x")):
            with self.subTest(path=path):
                self.assertEqual(self.get(path).status, 200)
                self.assertEqual(self.recorder.paths()[-1], sent)
        count = len(self.recorder.proxied())
        for path in ("/echo/a%2fb", "/echo/a%2Fb", "/second/static/..%2f..%2fapp.py", "/echo/a%5cb", "/echo/a\\b", "/echo\\..\\second/farm", "/echo/%00", "/echo/a%0ab"):
            with self.subTest(path=path):
                answer = self.get(path)
                self.assertEqual(answer.status, 400)
                self.assertIn("path not accepted", answer.json()["error"])
        for path, status in (("/echo/%2e%2e/%2e%2e/x", 404), ("/echo/..", 200), ("/second/static/%2e%2e/%2e%2e/maa_webui/app.py", 404), ("/echo/%2e%2e/api/instances", 200)):
            with self.subTest(path=path):
                self.assertEqual(self.get(path).status, status)
        self.assertEqual(len(self.recorder.proxied()), count)  # none of these reached the instance
        # The guards judge the normalised path: no page in disguise for a cross-site request.
        navigate = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
        self.assertEqual(self.get("/second/farm/../../echo/api/x", headers=navigate).status, 403)
        self.assertEqual(self.get("/echo/../second/farm", headers=navigate).status, 200)
        self.assertEqual(len(self.recorder.proxied()), count)


class SelectorAndSwitchTest(GatewayTestBase):
    def test_states_and_switch_through_the_gateway(self) -> None:
        entries = {entry["slug"]: entry for entry in self.get("/api/instances").json()}
        self.assertEqual(list(entries)[0], "main")
        self.assertEqual(entries["main"], {"slug": "main", "name": "", "main": True, "state": "idle", "label": "", "next_timer": None, "enabled": True})
        self.assertEqual((entries["second"]["name"], entries["second"]["main"], entries["gone"]["state"], entries["echo"]["state"]), ("Second device", False, "offline", "offline"))
        # The main instance's switch, from the selector.
        answer = self.post("/api/instances/enabled", {"slug": "main", "enabled": False})
        self.assertEqual((answer.status, answer.json()), (200, {"slug": "main", "enabled": False}))
        self.assertFalse(ask(self.main.port, "GET", "/api/state").json()["enabled"])
        self.assertFalse({entry["slug"]: entry for entry in self.get("/api/instances").json()}["main"]["enabled"])
        self.assertTrue(ask(self.second.port, "GET", "/api/state").json()["enabled"])
        # Another one's, from its own top bar (proxied).
        state = self.post("/second/api/enabled", {"enabled": False})
        self.assertEqual((state.status, state.json()["enabled"]), (200, False))
        self.assertFalse({entry["slug"]: entry for entry in self.get("/api/instances").json()}["second"]["enabled"])
        self.assertTrue(self.post("/api/instances/enabled", {"slug": "second", "enabled": True}).json()["enabled"])
        self.assertTrue(ask(self.second.port, "GET", "/api/state").json()["enabled"])
        # Unknown, offline, not an instance, bad bodies.
        answer = self.post("/api/instances/enabled", {"slug": "nope", "enabled": False})
        self.assertEqual((answer.status, answer.json()["field"]), (404, "slug"))
        answer = self.post("/api/instances/enabled", {"slug": "gone", "enabled": False})
        self.assertEqual(answer.status, 502)
        self.assertIn("instance gone (/gone) is offline", answer.json()["error"])
        self.assertEqual(self.post("/api/instances/enabled", {"slug": "echo", "enabled": False}).status, 502)
        for body, field in (({"port": 3001, "enabled": False}, "port"), ({"slug": 5, "enabled": False}, "slug"), ({"slug": "main"}, "enabled"), ({"slug": "main", "enabled": "no"}, "enabled")):
            with self.subTest(body=body):
                answer = self.post("/api/instances/enabled", body)
                self.assertEqual((answer.status, answer.json()["field"]), (400, field))
        self.assertEqual(ask(self.gw, "GET", "/api/instances/enabled").status, 405)
        # POST /api/instances adds a user (DESIGN 12.5, tests/test_adduser.py): without a name a 400; other methods 405.
        answer = self.post("/api/instances")
        self.assertEqual((answer.status, answer.json()["field"]), (400, "name"))
        self.assertEqual(ask(self.gw, "PUT", "/api/instances", headers=WRITE).status, 405)

    def test_selector_language(self) -> None:
        def title(**kwargs: Any) -> str:
            return re.search(r'<h1 class="selector-title">([^<]*)</h1>', self.get("/", **kwargs).text).group(1)

        self.assertEqual(title(), "选择实例")
        self.assertEqual(title(headers={"Accept-Language": "en-GB,en;q=0.9"}), "Choose an instance")
        self.assertEqual(title(headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}), "选择实例")
        self.assertEqual(title(headers={"Accept-Language": "de-DE,en;q=0.5"}), "Choose an instance")
        self.assertEqual(self.get("/?lang=en", headers={"Accept-Language": "zh-CN"}).status, 200)
        self.assertIn("Choose an instance", self.get("/?lang=en", headers={"Accept-Language": "zh-CN"}).text)


class HelpersTest(unittest.TestCase):
    def test_normalize_path(self) -> None:
        cases = {
            "/": "/",
            "//": "/",
            "/a/b": "/a/b",
            "/a/b/": "/a/b/",
            "//a///b": "/a/b",
            "/a/./b": "/a/b",
            "/a/../b": "/b",
            "/../../a": "/a",
            "/a/b/..": "/a/",
            "/a/b/.": "/a/b/",
            "/a/..": "/",
            "/a/b..": "/a/b..",
            "/a/.b": "/a/.b",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(normalize_path(path, path.encode()), expected)
        self.assertEqual(normalize_path("/a/../b", b"/a/%2e%2e/b"), "/b")
        for raw, path in ((b"/a%2fb", "/a/b"), (b"/a%2Fb", "/a/b"), (b"/a%5cb", "/a\\b"), (b"/a\\b", "/a\\b"), (b"/a%00", "/a\x00"), (b"/a%7f", "/a\x7f"), (b"a", "a"), (b"", "")):
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_path(path, raw))

    def test_pages_for_cross_site_navigation(self) -> None:
        for path in ("/", "/second", "/second/", "/second/farm", "/second/niuza", "/second/settings", "/Second/farm"):
            self.assertTrue(is_page(path), path)
        for path in ("/api/instances", "/static/app.css", "/second/api/state", "/second/static/app.css", "/second/farm/", "/second/farm/x", "/-x/farm", "//"):
            self.assertFalse(is_page(path), path)

    def test_language_and_location(self) -> None:
        self.assertEqual(pick_lang("en", "zh-CN"), "en")
        self.assertEqual(pick_lang("fr", "en-US,en"), "en")
        self.assertEqual(pick_lang(None, "zh-TW"), "zh")
        self.assertEqual(pick_lang(None, ""), "zh")
        self.assertEqual(pick_lang(None, "enx, fr"), "zh")
        base = "http://127.0.0.1:3002"
        self.assertEqual(rewrite_location("http://127.0.0.1:3002/farm?x=1", base, "/second"), "/second/farm?x=1")
        self.assertEqual(rewrite_location("HTTP://127.0.0.1:3002", base, "/second"), "/second/")
        self.assertEqual(rewrite_location("/settings", base, "/second"), "/second/settings")
        self.assertEqual(rewrite_location("//evil.example/x", base, "/second"), "//evil.example/x")
        self.assertEqual(rewrite_location("http://127.0.0.1:3003/farm", base, "/second"), "http://127.0.0.1:3003/farm")
        self.assertEqual(rewrite_location("niuza", base, "/second"), "niuza")

    def test_settings(self) -> None:
        settings = GatewaySettings.from_env({})
        self.assertEqual((settings.host, settings.port, settings.allowed_hosts), ("127.0.0.1", 3000, ()))
        settings = GatewaySettings.from_env({"MAA_WEBUI_GATEWAY_HOST": "192.0.2.10", "MAA_WEBUI_GATEWAY_PORT": "3005", "MAA_WEBUI_GATEWAY_ALLOWED_HOSTS": " Maa.Example:3005 ,,192.0.2.10:3005"})
        self.assertEqual((settings.host, settings.port, settings.allowed_hosts), ("192.0.2.10", 3005, ("maa.example:3005", "192.0.2.10:3005")))
        for bad in ("abc", "0", "70000", "-1", "²"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                GatewaySettings.from_env({"MAA_WEBUI_GATEWAY_PORT": bad})


if __name__ == "__main__":
    unittest.main()
