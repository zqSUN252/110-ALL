"""Run the unified workbench browser suites against test-only loopback servers."""
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
import os
import socket
import subprocess
import sys
import time

import uvicorn
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
COMMAND = ["node", "node_modules/@playwright/test/cli.js", "test", "--workers=1", "--reporter=list"]


@contextmanager
def serve(app):
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        host, port = listener.getsockname()
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 35
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(.05)
            if not server.started:
                raise RuntimeError("Synthetic application startup failed")
            yield f"http://{host}:{port}"
        finally:
            server.should_exit = True
            thread.join(12)


def run(ownership=False):
    fixture = ROOT / "private" / "ui-validation"
    profile = Path((fixture / "latest-profile.txt").read_text("utf-8").strip()).resolve()
    if not profile.is_relative_to(fixture.resolve()) or not profile.parent.name.startswith("test_ui_"):
        raise RuntimeError("Run tools/ui_fixture.py first")
    os.environ["MCSTAR_CONFIG"] = str(profile)
    os.environ["PYTHONPATH"] = str(ROOT / "backend")
    from app.settings import load_settings
    from app.main import create_app
    from tools import customer_browser_server, http_acceptance, ui_assets, ui_fixture
    settings = load_settings()
    url = make_url(settings.database_url)
    if (url.host != "127.0.0.1" or url.query.get("options") != "-csearch_path=" + profile.parent.name
            or settings.private_root.resolve() != profile.parent or settings.sending_enabled
            or settings.collection_enabled or settings.model_calls_enabled or settings.phone_delivery_enabled):
        raise RuntimeError("A local test schema with external actions disabled is required")
    ui_assets.main()
    if ownership:
        with serve(customer_browser_server.create()) as portal:
            env = dict(os.environ, MCSTAR_TEST_URL=portal, MCSTAR_CUSTOMER_TEST_URL=portal)
            return subprocess.run(COMMAND + ["final-wave.spec.ts"], cwd=ROOT / "web", env=env).returncode
    with serve(create_app(settings)) as origin:
        http_acceptance.run(origin)
        with serve(customer_browser_server.create()) as portal:
            env = dict(os.environ, MCSTAR_TEST_URL=origin, MCSTAR_CUSTOMER_TEST_URL=portal)
            worker = subprocess.Popen([sys.executable, "tools/local_jobs.py"], cwd=ROOT, env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                status = subprocess.run(COMMAND + ["--grep-invert", r"final-wave\.spec\.ts"], cwd=ROOT / "web", env=env).returncode
            finally:
                worker.terminate()
                worker.wait(timeout=15)
    if status:
        return status
    # The ownership suite has its own export worker. Its phone tests use a new
    # isolated schema so the previous suite's verification quota stays intact.
    ui_fixture.main()
    return run(ownership=True)


if __name__ == "__main__":
    raise SystemExit(run())
