"""The hosted site in a real Chrome: language, keyboard, widths and the built web app. Skipped without Chrome, Node or a build."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from oauth_fakes import BOT_TOKEN, telegram_launch

ROOT = Path(__file__).parents[2]
SHELL = ROOT / "apps/web-shell/dist"
CHROME = next(filter(None, map(shutil.which, ("google-chrome", "chromium", "chrome"))), None)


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
        "TRIPWRIGHT_PROVIDERS": "synthetic",
    }
    log = (tmp_path / "server.log").open("w")
    server = subprocess.Popen([sys.executable, "-m", "tripwright.platform.cloud_server"], env=env, stdout=log, stderr=log)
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
        log.close()
