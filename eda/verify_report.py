"""Verify the offline report in headless Chromium through CDP."""
from pathlib import Path
import base64
import csv
import json
import socket
import subprocess
import tempfile
import time
import urllib.request

import websocket

ROOT = Path(__file__).resolve().parent
REPORT = ROOT / "out" / "rustore_eda_report.html"
OUT = ROOT / "out"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class CDP:
    def __init__(self, url):
        self.socket = websocket.create_connection(url, timeout=20, origin="http://127.0.0.1")
        self.next_id = 0
        self.events = []

    def call(self, method, params=None):
        self.next_id += 1
        message_id = self.next_id
        self.socket.send(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.socket.recv())
            if message.get("id") == message_id:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message.get("result", {})
            self.events.append(message)

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"])
        return result["result"].get("value")

    def wait_event(self, name, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for event in self.events:
                if event.get("method") == name:
                    self.events.remove(event)
                    return event
            self.socket.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                message = json.loads(self.socket.recv())
            except websocket.WebSocketTimeoutException:
                continue
            self.events.append(message)
        raise TimeoutError(name)

    def screenshot(self, path):
        result = self.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
        path.write_bytes(base64.b64decode(result["data"]))


def main():
    with (ROOT / "out" / "candidates.csv").open(encoding="utf-8", newline="") as handle:
        candidate_rows = list(csv.DictReader(handle))
    with (ROOT / "out" / "excluded.csv").open(encoding="utf-8", newline="") as handle:
        excluded_rows = list(csv.DictReader(handle))
    with (ROOT / "out" / "visual_notes.csv").open(encoding="utf-8", newline="") as handle:
        visual_rows = list(csv.DictReader(handle))
    visual_manifest = json.loads((ROOT / "data" / "visual" / "manifest.json").read_text(encoding="utf-8"))
    expected_images = sum(len(package["screenshots"]) for package in visual_manifest["packages"])
    expected_filters = {
        "pass": sum(row["gap_screen_pass"] == "True" for row in candidate_rows),
        "control": sum(row["gap_screen_pass"] != "True" for row in candidate_rows),
        "L1": sum(row["asset_class"].startswith("L1") for row in visual_rows),
        "all": len(candidate_rows),
    }
    subprocess.run([str(ROOT.parent / ".venv" / "bin" / "python"), str(ROOT / "build_report.py")], check=True)
    port = free_port()
    with tempfile.TemporaryDirectory(prefix="rustore-eda-chromium-") as profile:
        process = subprocess.Popen([
            "/snap/bin/chromium", "--headless=new", f"--remote-debugging-port={port}",
            "--remote-allow-origins=*", "--no-sandbox", "--disable-gpu", "--no-first-run",
            "--no-default-browser-check", f"--user-data-dir={profile}", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cdp = None
        try:
            deadline = time.monotonic() + 20
            pages = []
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1) as response:
                        pages = json.load(response)
                    if any(page.get("type") == "page" for page in pages):
                        break
                except Exception:
                    time.sleep(0.1)
            page = next(page for page in pages if page.get("type") == "page")
            cdp = CDP(page["webSocketDebuggerUrl"])
            cdp.call("Page.enable")
            cdp.call("Runtime.enable")
            cdp.call("Network.enable")
            cdp.call("Log.enable")
            cdp.call("Emulation.setDeviceMetricsOverride", {"width": 360, "height": 800, "deviceScaleFactor": 1, "mobile": True})
            cdp.call("Page.navigate", {"url": REPORT.as_uri()})
            cdp.wait_event("Page.loadEventFired")
            cdp.evaluate("document.querySelectorAll('img').forEach(image => image.loading = 'eager')")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                ready = cdp.evaluate("Array.from(document.images).every(image => image.complete)")
                if ready:
                    break
                time.sleep(0.05)

            metrics = cdp.evaluate("""(() => ({
              viewport: innerWidth,
              documentWidth: document.documentElement.scrollWidth,
              bodyWidth: document.body.scrollWidth,
              sections: document.querySelectorAll('main section').length,
              svgCharts: document.querySelectorAll('.chart svg').length,
              images: document.images.length,
              brokenImages: Array.from(document.images).filter(image => !image.complete || image.naturalWidth === 0).length,
              candidateCards: document.querySelectorAll('[data-candidate]').length,
              visibleCandidates: Array.from(document.querySelectorAll('[data-candidate]')).filter(card => !card.hidden).length,
              tocTargetsMissing: Array.from(document.querySelectorAll('.toc a')).filter(link => !document.querySelector(link.getAttribute('href'))).length,
              excludedRows: document.querySelectorAll('.excluded tbody tr').length,
              csp: document.querySelector('meta[http-equiv="Content-Security-Policy"]').content,
              title: document.title
            }))()""")
            assert metrics["viewport"] == 360
            assert metrics["documentWidth"] <= metrics["viewport"], metrics
            assert metrics["bodyWidth"] <= metrics["viewport"], metrics
            assert metrics["sections"] == 7
            assert metrics["svgCharts"] >= 5
            assert metrics["images"] == expected_images
            assert metrics["brokenImages"] == 0
            assert metrics["candidateCards"] == 12
            assert metrics["visibleCandidates"] == 12
            assert metrics["tocTargetsMissing"] == 0
            assert metrics["excludedRows"] == len(excluded_rows)
            assert "default-src 'none'" in metrics["csp"]

            responsive = {}
            for width in (320, 360, 480):
                cdp.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 800, "deviceScaleFactor": 1, "mobile": True})
                size = cdp.evaluate("({viewport: innerWidth, documentWidth: document.documentElement.scrollWidth, bodyWidth: document.body.scrollWidth})")
                if size["documentWidth"] > width or size["bodyWidth"] > width:
                    offenders = cdp.evaluate("""Array.from(document.querySelectorAll('body *')).map(element => {
                      const rect = element.getBoundingClientRect();
                      return {tag: element.tagName, cls: element.className, left: rect.left, right: rect.right, width: rect.width, scrollable: !!element.closest('.shots,.table-wrap'), text: (element.textContent || '').trim().slice(0, 80)};
                    }).filter(item => !item.scrollable && (item.right > """ + str(width) + """ + 0.5 || item.left < -0.5)).sort((a, b) => b.right - a.right).slice(0, 12)""")
                    raise AssertionError((size, offenders))
                responsive[str(width)] = size
            cdp.call("Emulation.setDeviceMetricsOverride", {"width": 360, "height": 800, "deviceScaleFactor": 1, "mobile": True})

            filters = {}
            for key, expected in expected_filters.items():
                cdp.evaluate(f"document.querySelector('[data-filter=\"{key}\"]').click()")
                count = cdp.evaluate("Array.from(document.querySelectorAll('[data-candidate]')).filter(card => !card.hidden).length")
                assert count == expected, (key, count, expected)
                filters[key] = count
            cdp.evaluate("document.querySelector('.toc a[href=\"#candidates\"]').click()")
            anchor = cdp.evaluate("location.hash")
            assert anchor == "#candidates", anchor

            external_requests = []
            console_errors = []
            for event in cdp.events:
                if event.get("method") == "Network.requestWillBeSent":
                    url = event["params"]["request"]["url"]
                    if url.startswith(("http://", "https://")):
                        external_requests.append(url)
                if event.get("method") == "Runtime.exceptionThrown":
                    console_errors.append(str(event["params"]["exceptionDetails"]))
                if event.get("method") == "Log.entryAdded" and event["params"]["entry"].get("level") == "error":
                    console_errors.append(event["params"]["entry"].get("text", ""))
            assert not external_requests, external_requests
            assert not console_errors, console_errors

            cdp.evaluate("window.scrollTo(0, 0)")
            cdp.screenshot(OUT / "report_mobile_top.png")
            cdp.evaluate("document.documentElement.style.scrollBehavior = 'auto'; document.querySelector('#candidate-1').scrollIntoView({block:'start'})")
            cdp.screenshot(OUT / "report_mobile_candidate.png")
            result = {
                "status": "PASS",
                "browser": "Chromium headless via CDP",
                "viewport": "360x800",
                "file_bytes": REPORT.stat().st_size,
                "metrics": metrics,
                "filters": filters,
                "responsive": responsive,
                "toc_hash_after_click": anchor,
                "external_requests": external_requests,
                "console_errors": console_errors,
                "screenshots": ["report_mobile_top.png", "report_mobile_candidate.png"],
            }
            (OUT / "report_validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            cdp.socket.close()
        finally:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as response:
                    version = json.load(response)
                browser = websocket.create_connection(version["webSocketDebuggerUrl"], timeout=3, origin="http://127.0.0.1")
                browser.send(json.dumps({"id": 1, "method": "Browser.close"}))
                browser.recv()
                browser.close()
                process.wait(timeout=5)
            except Exception:
                pass


if __name__ == "__main__":
    main()
