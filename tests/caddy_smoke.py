"""Explicit loopback-only integration exercise with a real Caddy binary."""

import http.client
import json
import os
import shutil
import socket
import ssl
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from windows import manage, release, snapshots
from windows.runtime import Station

ROOT = Path(__file__).resolve().parents[1]


def run(root, exe):
    key = Ed25519PrivateKey.generate()
    public = root / "test.pub"
    public.write_text(key.public_key().public_bytes_raw().hex())
    (root / "bin").mkdir()
    shutil.copy2(exe, root / "bin" / "caddy.exe")
    shutil.copytree(
        ROOT / "windows", root / "windows", ignore=shutil.ignore_patterns("__pycache__")
    )
    initial = root / "initial.zip"
    candidate = root / "candidate.zip"
    release.build(ROOT, initial, key, "0.4.0")
    # Signed candidate is observably different from the original shell.
    build = root / "builder"
    shutil.copytree(
        ROOT / "pos_v2", build / "pos_v2", ignore=shutil.ignore_patterns("__pycache__", "test_erp")
    )
    shutil.copytree(ROOT / release.CONTRACTS, build / release.CONTRACTS)
    page = build / "pos_v2/static/index.html"
    page.write_bytes(page.read_bytes() + b"<!-- next-shell -->")
    release.build(build, candidate, key, "0.4.1")
    with patch.object(manage, "getpass", side_effect=["temp-owner-pass", "temp-worker-pass"]):
        manage.install(root, "127.0.0.1", initial, public)
    config = root / "settings.json"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config.write_text(json.dumps(dict(json.loads(config.read_text()), port=port)))
    station = Station(root)
    station.script = root / "windows" / "manage.py"
    original = station.current()

    def do(action, package=None):
        return manage.operate(station, action, package, say=lambda msg: None)

    try:
        with socket.socket() as foreign:
            foreign.bind(("127.0.0.1", 8765))
            foreign.listen()
            try:
                do("start")
                raise AssertionError("occupied port accepted")
            except snapshots.MaintenanceError as e:
                assert "佔用" in str(e)
            do("stop")
            assert foreign.getsockname()[1] == 8765
        print("PASS occupied backend port left untouched, stop with no host safe")
        assert "啟動成功" in do("start") and "啟動成功" in do("start")
        assert station.health(original) and "正常" in do("status")
        print("PASS actual Caddy -> Uvicorn /api/health, local CA verified; repeat start")
        context = ssl.create_default_context(cafile=str(station.ca))

        def request(method, path, body=None):
            client = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=5)
            client.request(
                method,
                path,
                json.dumps(body) if body else None,
                headers={
                    "Origin": station.origin,
                    "Content-Type": "application/json",
                    "X-Forwarded-Proto": "http",
                },
            )
            return client.getresponse()

        with request(
            "POST", "/api/login", {"username": "owner", "password": "temp-owner-pass"}
        ) as r:
            assert r.status == 200, r.read()
            cookie = r.getheader("set-cookie").split(";", 1)[0]
            r.read()
        with closing(http.client.HTTPConnection("127.0.0.1", 8765, timeout=4)) as backend:
            backend.request("GET", "/api/health", headers={"Host": f"127.0.0.1:{port}"})
            assert backend.getresponse().status == 403
        print("PASS HTTPS login, spoofed scheme replaced; direct HTTP rejected")
        assert "備份完成" in do("backup")
        for _ in range(60):
            if list(station.backups.glob("*-daily-*/ledger.sqlite3")):
                break
            time.sleep(0.1)
        daily = next(station.backups.glob("*-daily-*/ledger.sqlite3"))
        snapshots.verify(daily)
        print("PASS manual hot backup and automatic daily backup")
        with closing(
            http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=6)
        ) as stream:
            stream.request("GET", "/api/events", headers={"Cookie": cookie})
            with stream.getresponse() as response:
                assert response.status == 200 and response.readline().startswith(b"retry:")
                do("stop")
        assert not station.health(original)
        print("PASS graceful stop with an active SSE stream")
        do("start")
        broken = root / "broken.zip"
        entry = build / "pos_v2/__main__.py"
        entry.write_text("raise RuntimeError('bad release')", "ascii")
        release.build(build, broken, key, "0.4.1")
        try:
            do("update", broken)
            raise AssertionError("bad candidate imported")
        except snapshots.MaintenanceError as e:
            assert "試開失敗" in str(e)
        assert station.health(original)
        print("PASS signed but unloadable candidate rejected by preflight before stopping service")

        def fail_publish(*args):
            with request("GET", "/api/state") as r:
                assert r.status == 503
            raise OSError("injected final switch failure")

        with patch.object(manage, "publish", fail_publish):
            try:
                do("update", candidate)
                raise AssertionError("cutover unexpectedly passed")
            except snapshots.MaintenanceError as e:
                assert "原版本已重新啟動" in str(e), e
        assert station.current() == original and station.health(original)
        print("PASS candidate gated; final switch failure auto-restarted original through Caddy")
        with request("GET", "/") as r:
            assert r.status == 200 and b"next-shell" not in r.read()
        assert "更新成功" in do("update", candidate)
        with request("GET", "/") as r:
            assert r.status == 200 and b"next-shell" in r.read()
        assert station.current().startswith("0.4.1-") and station.health(station.current())
        assert station.ledger(original).is_file()
        with closing(
            http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=5)
        ) as c:
            c.request("GET", "/api/state", headers={"Cookie": cookie})
            assert c.getresponse().status == 200
        print("PASS retry of identical signed ZIP, verified new HTTPS host and restored session")
    except Exception:
        if (root / "service.log").exists():
            print((root / "service.log").read_text(errors="replace")[-1700:])
        raise
    finally:
        do("stop")
        assert not station.health(station.current())


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "測試 主機"
        root.mkdir()
        os.environ.update(HOME=tmp, XDG_DATA_HOME=tmp, XDG_CONFIG_HOME=tmp)
        run(root, binary)
