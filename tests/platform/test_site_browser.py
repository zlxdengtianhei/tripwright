"""The hosted site in a real Chrome: language, keyboard, widths, a change in one sentence and the built web app. Skipped
without Chrome, Node or a build. The model is played by a small server here."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from oauth_fakes import BOT_TOKEN, telegram_launch

ROOT = Path(__file__).parents[2]
SHELL = ROOT / "apps/web-shell/dist"
CHROME = next(filter(None, map(shutil.which, ("google-chrome", "chromium", "chrome"))), None)


# The site as it is started for real, with the model's address changed.
START = """
import sys
from tripwright.platform import cloud_server, model_router
cloud_server.AnthropicMessagesProvider = lambda key: model_router.AnthropicMessagesProvider(key, base_url=sys.argv[1])
cloud_server.main()
"""


class PlayedModel(BaseHTTPRequestHandler):
    """Moves the first stop of the trip to 20:15, after a second of thought."""

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        trip = json.loads(sent["messages"][0]["content"])["trip"]
        day = next(day for day in trip["days"] if day["stops"])
        answer = {
            "outcome": "change", "say": "The concert starts later, so there is time for dinner.", "new_requests": [], "unchecked": ["Start time of the concert"],
            "edits": [{"action": "edit", "stop": day["stops"][0]["id"], "date": day["date"], "start": "20:15", "end": "22:00", "kind": None,
                       "text": None, "place": None, "note": None, "why": "Leaves time for dinner"}],
            "requests": [{"id": trip["requests"][0]["id"], "status": "kept", "stops": [], "reason": "Nothing starts earlier than before"}],
        }
        time.sleep(1)
        body = json.dumps({"content": [{"type": "text", "text": json.dumps(answer)}], "stop_reason": "end_turn",
                           "usage": {"input_tokens": 3000, "output_tokens": 400}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.mark.skipif(not (CHROME and shutil.which("node") and (SHELL / "index.html").is_file()),
                    reason="needs Chrome, Node 22 and a built apps/web-shell")
def test_site_in_a_browser(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    env = {name: value for name, value in os.environ.items() if not name.startswith("TRIPWRIGHT_")}
    env |= {
        "TRIPWRIGHT_HOST": "127.0.0.1", "TRIPWRIGHT_PORT": str(port), "TRIPWRIGHT_DATA_DIR": str(tmp_path / "data"),
        "TRIPWRIGHT_UNIFIED_WORKSPACE": "1", "TRIPWRIGHT_ENABLE_LOCAL_TEST_AUTH": "1", "TRIPWRIGHT_WEB_SHELL_DIST": str(SHELL),
        "TRIPWRIGHT_TG_BOT_TOKEN": BOT_TOKEN,
        "TRIPWRIGHT_PROVIDERS": "synthetic", "TRIPWRIGHT_ANTHROPIC_API_KEY": "played-model",
    }
    model = ThreadingHTTPServer(("127.0.0.1", 0), PlayedModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    log = (tmp_path / "server.log").open("w")
    server = subprocess.Popen([sys.executable, "-c", START, f"http://127.0.0.1:{model.server_port}"], env=env, stdout=log, stderr=log)
    try:
        for _ in range(240):
            try:
                urllib.request.urlopen(origin + "/healthz", timeout=2).read()
                break
            except OSError:
                time.sleep(0.25)
        # Chrome puts a socket under its profile, so the profile needs a short path.
        run = subprocess.run(["node", str(Path(__file__).with_name("site_browser.mjs")), origin],
                             env={**os.environ, "CHROME": CHROME, "TMPDIR": "/tmp", "TELEGRAM_LAUNCH": telegram_launch(601, "Ada", age=-55)}, capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, run.stderr[-3000:] + (tmp_path / "server.log").read_text()[-2000:]
    finally:
        server.terminate()
        server.wait(20)
        model.shutdown()
        model.server_close()
        log.close()
