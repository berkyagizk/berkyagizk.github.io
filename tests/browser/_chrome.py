"""Private localhost preview and CDP support for the browser regression tests."""

import base64
from collections import deque
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit


PAGES = ("index.html", "index-en.html", "hakkimda.html", "hakkimda-en.html")
CSS = ("assets/css/site.css", "assets/css/tailwind.css")
SCRIPT = "assets/js/navigation.js"
MIME = {
    **dict.fromkeys(PAGES, "text/html"),
    **dict.fromkeys(CSS, "text/css"),
    SCRIPT: "text/javascript",
    "profil.jpg": "image/jpeg",
    "Resume.pdf": "application/pdf",
}
FONT = "https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600&display=swap"
TIMEOUT = 8
MAX_MESSAGE = 8 * 1024 * 1024


def wait_for(probe, description, timeout=TIMEOUT, accept=bool):
    deadline = time.monotonic() + timeout
    while True:
        observed = probe()
        if accept(observed):
            return observed
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"{description}; last observed {observed!r}")
        time.sleep(min(0.03, remaining))


def http_get(port, path):
    conn = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


@contextmanager
def serve_site(root):
    requests = deque(maxlen=80)

    class Handler(BaseHTTPRequestHandler):
        timeout = 2

        def do_GET(self):
            path = urlsplit(self.path).path
            name = "index.html" if path == "/" else path.removeprefix("/")
            if path == "/favicon.ico":
                # Chrome may ask for this automatically. The site ships no favicon.
                self.send_response(204)
                self.end_headers()
                return
            if name not in MIME:
                self.send_error(404)
                return
            file = (root / name).resolve()
            if not file.is_relative_to(root) or not file.is_file():
                self.send_error(404)
                return
            content = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", MIME[name])
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, fmt, *args):
            requests.append((fmt % args)[:300])

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            def ready():
                try:
                    status, _ = http_get(server.server_port, "/")
                    return status == 200
                except OSError:
                    return False

            wait_for(ready, "expected HTTP 200 from the localhost preview")
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            # shutdown() waits for serve_forever(), which uses a short polling interval.
            stop = threading.Thread(target=server.shutdown, daemon=True)
            stop.start()
            worker.join(TIMEOUT)
            stop.join(TIMEOUT)
            if worker.is_alive() or stop.is_alive():
                raise RuntimeError("localhost preview did not shut down")


def _windows_chrome():
    import winreg

    key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ | view) as key:
                    yield Path(winreg.QueryValue(key, None))
            except (FileNotFoundError, PermissionError):
                continue
    for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if name in os.environ:
            yield Path(os.environ[name]) / "Google/Chrome/Application/chrome.exe"


def chrome_executable():
    override = os.environ.get("PORTFOLIO_CHROME_BIN")
    if override is not None:
        path = Path(override).expanduser()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise RuntimeError(f"PORTFOLIO_CHROME_BIN is not an executable file: {override!r}")
        return path.resolve()
    for name in ("google-chrome", "google-chrome-stable", "chrome", "chrome.exe"):
        if found := shutil.which(name):
            return Path(found).resolve()
    candidates = _windows_chrome() if os.name == "nt" else (Path("/opt/google/chrome/chrome"),)
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    raise RuntimeError("Chrome was not found. Set PORTFOLIO_CHROME_BIN to the installed executable.")


def temporary_parent(root):
    parent = Path(tempfile.gettempdir()).resolve()
    if parent.is_relative_to(root):
        raise RuntimeError("Set the temporary directory to a location outside the checkout.")
    return parent


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Chrome DevTools deadline exceeded")
    return remaining


class _WebSocket:
    """Text/control frames for one local Chrome DevTools endpoint."""

    def __init__(self, sock):
        self.sock = sock
        self.buffer = bytearray()

    @classmethod
    def connect(cls, endpoint, port):
        url = urlsplit(endpoint)
        if url.scheme != "ws" or url.netloc != f"127.0.0.1:{port}" or not url.path.startswith("/devtools/"):
            raise RuntimeError(f"Unexpected Chrome debugger endpoint: {endpoint!r}")
        sock = socket.create_connection(("127.0.0.1", port), timeout=TIMEOUT)
        conn = cls(sock)
        try:
            conn._upgrade(url, time.monotonic() + TIMEOUT)
        except BaseException:
            sock.close()
            raise
        return conn

    def _recv(self, deadline):
        self.sock.settimeout(_remaining(deadline))
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("Chrome closed the DevTools WebSocket")
        self.buffer.extend(chunk)

    def _read(self, size, deadline):
        while len(self.buffer) < size:
            self._recv(deadline)
        data = bytes(self.buffer[:size])
        del self.buffer[:size]
        return data

    def _upgrade(self, url, deadline):
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = url.path + ("?" + url.query if url.query else "")
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {url.netloc}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.settimeout(_remaining(deadline))
        self.sock.sendall(request.encode("ascii"))
        end = self.buffer.find(b"\r\n\r\n")
        while end < 0 and len(self.buffer) <= 16384:
            self._recv(deadline)
            end = self.buffer.find(b"\r\n\r\n")
        if not 0 <= end <= 16384:
            raise RuntimeError("Invalid or oversized DevTools WebSocket upgrade")
        lines = self._read(end + 4, deadline)[:-4].decode("ascii").split("\r\n")
        headers = {}
        for line in lines[1:]:
            name, value = line.split(":", 1)
            headers[name.lower()] = value.strip()
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if (lines[0].split()[:2] != ["HTTP/1.1", "101"]
                or headers.get("upgrade", "").lower() != "websocket"
                or "upgrade" not in [v.strip() for v in headers.get("connection", "").lower().split(",")]
                or headers.get("sec-websocket-accept") != expected
                or "sec-websocket-extensions" in headers or "sec-websocket-protocol" in headers):
            raise RuntimeError(f"DevTools rejected WebSocket upgrade: {lines[0]}")

    def send(self, opcode, payload, deadline):
        size = len(payload)
        if size > MAX_MESSAGE:
            raise ValueError("Outgoing DevTools message exceeds size limit")
        if size < 126:
            length = bytes([0x80 | size])
        elif size <= 0xFFFF:
            length = b"\xfe" + struct.pack("!H", size)
        else:
            length = b"\xff" + struct.pack("!Q", size)
        mask = os.urandom(4)
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self.sock.settimeout(_remaining(deadline))
        self.sock.sendall(bytes([0x80 | opcode]) + length + mask + masked)

    def message(self, deadline):
        message = bytearray()
        fragmented = False
        while True:
            first, second = self._read(2, deadline)
            final, opcode = bool(first & 0x80), first & 0x0F
            if first & 0x70 or second & 0x80:
                raise RuntimeError("Invalid flags in DevTools WebSocket frame")
            marker = second & 0x7F
            size = marker
            if marker == 126:
                size = struct.unpack("!H", self._read(2, deadline))[0]
                if size < 126:
                    raise RuntimeError("Noncanonical 16-bit DevTools frame length")
            elif marker == 127:
                size = struct.unpack("!Q", self._read(8, deadline))[0]
                if size < 65536 or size >= 1 << 63:
                    raise RuntimeError("Invalid 64-bit DevTools frame length")
            if opcode >= 8:
                if not final or size > 125 or opcode not in (8, 9, 10):
                    raise RuntimeError("Invalid DevTools WebSocket control frame")
                payload = self._read(size, deadline)
                if opcode == 8:
                    self.send(8, payload, deadline)
                    raise ConnectionError("Chrome closed the DevTools WebSocket")
                if opcode == 9:
                    self.send(10, payload, deadline)
                continue
            if opcode != (0 if fragmented else 1):
                raise RuntimeError("Unexpected DevTools WebSocket data frame")
            if len(message) + size > MAX_MESSAGE:
                raise RuntimeError("Incoming DevTools message exceeds size limit")
            message.extend(self._read(size, deadline))
            if final:
                return json.loads(message.decode("utf-8"))
            fragmented = True

    def close(self):
        self.sock.close()


class _CDP:
    def __init__(self, connection, on_event):
        self.connection = connection
        self.on_event = on_event
        self.next_id = 0
        self.pending = {}

    def _send(self, method, params, deadline):
        self.next_id += 1
        packet = {"id": self.next_id, "method": method, "params": params}
        self.connection.send(1, json.dumps(packet).encode("utf-8"), deadline)
        return self.next_id

    def respond_to_event(self, method, params, deadline):
        ident = self._send(method, params, deadline)
        self.pending[ident] = method

    def _route(self, packet, deadline):
        if "id" in packet:
            method = self.pending.pop(packet["id"], None)
            if method is None:
                raise RuntimeError(f"Unexpected DevTools response ID: {packet['id']}")
            if "error" in packet:
                raise RuntimeError(f"DevTools {method}: {packet['error']}")
        else:
            self.on_event(packet["method"], packet.get("params", {}), deadline)

    def call(self, method, **params):
        deadline = time.monotonic() + TIMEOUT
        ident = self._send(method, params, deadline)
        try:
            while True:
                packet = self.connection.message(deadline)
                if packet.get("id") == ident:
                    if "error" in packet:
                        raise RuntimeError(f"DevTools {method}: {packet['error']}")
                    return packet.get("result", {})
                self._route(packet, deadline)
        except (OSError, RuntimeError) as error:
            error.add_note(f"While waiting for Chrome DevTools {method}")
            raise

    def finish_interceptions(self):
        deadline = time.monotonic() + TIMEOUT
        while self.pending:
            self._route(self.connection.message(deadline), deadline)


class Chrome:
    def __init__(self, connection, origin):
        self.origin = origin
        self.cdp = _CDP(connection, self._event)
        self.clear_events()
        for domain in ("Page", "Network", "Runtime", "Log"):
            self.cdp.call(domain + ".enable")
        self.cdp.call("Network.setCacheDisabled", cacheDisabled=True)
        self.cdp.call("Fetch.enable", patterns=[{"urlPattern": pattern, "requestStage": "Request"}
                                               for pattern in ("http://*", "https://*")])

    def clear_events(self):
        self.responses = {}
        self.requests = {}
        self.blocked_fonts = set()
        self.errors = deque(maxlen=30)
        self.events = deque(maxlen=80)

    def _event(self, method, p, deadline):
        if method == "Fetch.requestPaused":
            url = p["request"]["url"]
            local = url.startswith(self.origin + "/")
            if not local:
                if url == FONT:
                    self.blocked_fonts.add(p.get("networkId"))
                else:
                    title = "Tailwind Play CDN" if urlsplit(url).hostname == "cdn.tailwindcss.com" else "unexpected external request"
                    self.errors.append(f"{title}: {url[:300]}")
            action = "continueRequest" if local else "failRequest"
            params = {"requestId": p["requestId"]}
            if not local:
                params["errorReason"] = "BlockedByClient"
            self.events.append(f"{action} {url[:260]}")
            self.cdp.respond_to_event("Fetch." + action, params, deadline)
        elif method == "Network.requestWillBeSent":
            self.requests[p["requestId"]] = p["request"]["url"]
        elif method == "Network.responseReceived":
            response = p["response"]
            url = response["url"]
            self.responses[url] = (response["status"], response["mimeType"])
            self.events.append(f"HTTP {response['status']} {url[:260]}")
            if url.startswith(self.origin + "/") and response["status"] >= 400:
                self.errors.append(f"local resource returned HTTP {response['status']}: {url[:300]}")
        elif method == "Network.loadingFailed":
            ident = p["requestId"]
            url = self.requests.get(ident, "<unknown>")
            # Chrome versions differ in how they spell our intentional Fetch block.
            intentional = url == FONT and ident in self.blocked_fonts and p["errorText"] in {
                "net::ERR_BLOCKED_BY_CLIENT", "net::ERR_BLOCKED_BY_CLIENT.Inspector",
            }
            if not intentional:
                self.errors.append(f"load failed for {url[:300]}: {p['errorText']}")
        elif method == "Runtime.exceptionThrown":
            error = p["exceptionDetails"]
            self.errors.append(f"page exception: {error.get('exception', {}).get('description', error['text'])[:400]}")
        elif method == "Runtime.consoleAPICalled" and p["type"] == "error":
            self.errors.append(f"console.error: {str(p['args'])[:400]}")
        elif method == "Log.entryAdded" and p["entry"]["level"] == "error":
            entry = p["entry"]
            if not (entry["source"] == "network" and entry.get("url") == FONT
                    and self.blocked_fonts and "ERR_BLOCKED_BY_CLIENT" in entry["text"]):
                self.errors.append(f"browser log: {entry['text'][:400]}")

    def inspect(self, expression):
        # DevTools inspection is an inspector action. It does not re-enable page scripts.
        result = self.cdp.call("Runtime.evaluate", expression=expression, returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(f"DevTools inspection failed: {result['exceptionDetails']['text']}")
        return result["result"].get("value")

    def navigate(self, url):
        result = self.cdp.call("Page.navigate", url=url)
        if "errorText" in result:
            raise RuntimeError(f"Could not navigate to {url}: {result['errorText']}")
        self.loaded(url)

    def loaded(self, url):
        expected = [url, "complete"]
        def document_state():
            try:
                return self.inspect("[location.href, document.readyState]")
            except RuntimeError as error:
                # A navigation can replace the execution context while DevTools is querying it.
                if not any(text in str(error) for text in ("Cannot find context with specified id",
                                                           "Execution context was destroyed")):
                    raise
                return str(error)

        wait_for(document_state, f"expected URL and complete document {expected!r}",
                 accept=lambda observed: observed == expected)
        self.cdp.finish_interceptions()

    def check_events(self, boundary="case check"):
        self.inspect("true")
        self.cdp.finish_interceptions()
        self._raise_event_errors(boundary)

    def _raise_event_errors(self, boundary):
        if self.errors:
            raise AssertionError(f"unexpected browser/network errors during {boundary}:\n"
                                 + "\n".join(self.errors))

    def finish_case(self):
        self.check_events()
        # Keep accounting active while the old document is torn down.
        self.navigate("about:blank")
        self.check_events()

    def reset(self):
        self.navigate("about:blank")
        self.cdp.call("Emulation.setScriptExecutionDisabled", value=False)
        self.media()
        self.cdp.call("Emulation.clearDeviceMetricsOverride")
        self.move(0, 0)
        # Reset commands can deliver events from the previous case.
        self.check_events("case reset")
        self.clear_events()

    def viewport(self, width, height):
        self.cdp.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                      deviceScaleFactor=1, mobile=False)

    def media(self, motion="no-preference", colors="none"):
        features = [("prefers-reduced-motion", motion), ("forced-colors", colors),
                    ("prefers-color-scheme", "light")]
        self.cdp.call("Emulation.setEmulatedMedia", media="screen",
                      features=[{"name": name, "value": value} for name, value in features])

    def key(self, name):
        key, vk, text = {
            "Tab": ("Tab", 9, None), "Enter": ("Enter", 13, "\r"),
            "Escape": ("Escape", 27, None), "Space": (" ", 32, " "),
        }[name]
        args = {"key": key, "code": name, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}
        self.cdp.call("Input.dispatchKeyEvent", type="keyDown", **args,
                      **({"text": text, "unmodifiedText": text} if text else {}))
        self.cdp.call("Input.dispatchKeyEvent", type="keyUp", **args)

    def move(self, x, y):
        self.cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)


def _debug_endpoint(process, profile):
    if process.poll() is not None:
        raise RuntimeError(f"Chrome exited during startup with code {process.returncode}")
    try:
        port = int((profile / "DevToolsActivePort").read_text(encoding="ascii").splitlines()[0])
        status, body = http_get(port, "/json/list")
    except (OSError, IndexError, ValueError):
        return None
    if status == 200:
        for page in json.loads(body):
            if page.get("type") == "page":
                return page["webSocketDebuggerUrl"], port
    return None


def _stop(process):
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


@contextmanager
def open_chrome(executable, root, origin):
    with tempfile.TemporaryDirectory(prefix="portfolio-06b-chrome-", dir=temporary_parent(root)) as tmp:
        profile = Path(tmp) / "profile"
        log_path = Path(tmp) / "chrome.log"
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                [str(executable), "--headless=new", "--remote-debugging-port=0",
                 "--remote-debugging-address=127.0.0.1", f"--user-data-dir={profile}",
                 "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
                 "--disable-component-update", "about:blank"],
                stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        socket_connection = browser = None
        try:
            endpoint, port = wait_for(lambda: _debug_endpoint(process, profile),
                                      f"Chrome debugger must start at {executable}", timeout=15)
            socket_connection = _WebSocket.connect(endpoint, port)
            browser = Chrome(socket_connection, origin)
            browser.version = browser.cdp.call("Browser.getVersion")["product"]
            yield browser
        except Exception as error:
            with log_path.open("rb") as log:
                log.seek(max(0, log_path.stat().st_size - 2000))
                error.add_note(f"Chrome startup/host log: {log.read().decode('utf-8', 'replace')}")
            raise
        finally:
            try:
                if browser is not None:
                    try:
                        browser.check_events("final suite check")
                    finally:
                        if process.poll() is None:
                            try:
                                browser.cdp.call("Browser.close")
                            except (ConnectionError, TimeoutError):
                                # Chrome may close its debugger before acknowledging the command.
                                pass
                    browser._raise_event_errors("browser shutdown")
            finally:
                if socket_connection is not None:
                    socket_connection.close()
                _stop(process)
