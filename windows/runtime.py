"""One supervisor owns Uvicorn and the handle of the Caddy process it created."""

import asyncio
import contextlib
import errno
import http.client
import ipaddress
import json
import os
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path
from uuid import uuid4

from .release import VERSION
from .snapshots import MaintenanceError, backup

# Three non-overlapping OS byte ranges beyond the end of the immutable installation settings.
# No bytes are written. Process exit releases all three, including after a crash.
ACTION, RUNNING, STOP = 1048576, 1048577, 1048578
LAUNCH_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def retry_pointer_io(operation, *args):
    """Allow up to ten 50 ms retries for transient NTFS sharing violations."""
    for _ in range(10):
        try:
            return operation(*args)
        except PermissionError:
            time.sleep(0.05)
    return operation(*args)


@contextlib.contextmanager
def claim(file, offset):
    file.seek(offset)
    if os.name == "nt":
        import msvcrt

        def change(acquire):
            file.seek(offset)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        def change(acquire):
            flags = fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN
            fcntl.lockf(file, flags, 1, offset)

    try:
        change(True)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        yield False
        return
    try:
        yield True
    finally:
        change(False)


def in_use(file, offset):
    with claim(file, offset) as acquired:
        return not acquired


def windows_job():
    # Joining before Popen makes the child part of the same job at birth.
    if os.name == "nt":
        import win32api
        import win32job

        # pywin32 312 expects a string. Give each supervisor its own named job.
        job = win32job.CreateJobObject(None, "PeiDingTest_" + uuid4().hex)
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        return job


def local_address(host):
    ip = ipaddress.IPv4Address(host)
    if not any(
        ip in ipaddress.ip_network(net)
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.1/32")
    ):
        raise MaintenanceError("請使用門市區網的固定 IPv4 位址。")
    return str(ip)


def valid_slot(slot):
    if not re.fullmatch(VERSION + "-[0-9a-f]{32}", slot):
        raise MaintenanceError("版本資料不完整，請保留資料並聯絡維護人員。")
    return slot


class Station:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.settings = self.root / "settings.json"
        config = json.loads(self.settings.read_text("utf-8-sig"))
        self.host = local_address(config["host"])
        self.port = int(config.get("port", 443))
        self.origin = "https://" + self.host + (":" + str(self.port) if self.port != 443 else "")
        self.public = config["public"]
        self.pointer = self.root / "current.txt"
        self.versions = self.root / "versions"
        self.backups = self.root / "backups"
        self.ca = self.root / "tls" / "pki" / "authorities" / "local" / "root.crt"
        self.caddy = self.root / "bin" / "caddy.exe"
        self.script = Path(__file__).resolve().with_name("manage.py")

    def current(self):
        return valid_slot(retry_pointer_io(self.pointer.read_text, "ascii").strip())

    def ledger(self, slot):
        return self.root / "data" / valid_slot(slot) / "ledger.sqlite3"

    def command(self, action, slot, *args):
        exe = Path(sys.executable)
        if os.name == "nt":
            exe = exe.with_name("python.exe")
        return [str(exe), "-I", "-B", str(self.script), action, valid_slot(slot), *map(str, args)]

    def options(self, slot, database):
        folder = self.versions / valid_slot(slot)
        if not (folder / "pos_v2" / "__init__.py").is_file():
            raise MaintenanceError("指定版本缺少程式檔，請聯絡維護人員。")
        sys.path.insert(0, str(folder))
        from pos_v2.__main__ import server_options

        trust = self.root / "erp-trust.json"
        return server_options(database, self.origin, trust if trust.is_file() else None)

    def health(self, slot):
        try:
            ctx = ssl.create_default_context(cafile=str(self.ca))
            with contextlib.closing(
                http.client.HTTPSConnection(self.host, self.port, timeout=1, context=ctx)
            ) as client:
                client.request("GET", "/api/health")
                reply = client.getresponse()
                return (
                    reply.status == 200
                    and reply.getheader("X-POS-Slot") == slot
                    and json.loads(reply.read(4096)) == {"environment": "test", "status": "ok"}
                )
        except (OSError, ValueError, http.client.HTTPException):
            return False

    def worker(self, action, slot, *args):
        with (self.root / "service.log").open("ab") as log:
            return subprocess.Popen(
                self.command(action, slot, *args),
                cwd=self.root,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                creationflags=LAUNCH_FLAGS,
            )

    def launch(self, slot):
        # Report occupied ports without stopping any unrelated process.
        for address in [("127.0.0.1", 8765), (self.host, self.port)]:
            with socket.socket() as probe:
                if os.name == "nt":
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind(address)
                except OSError as exc:
                    raise MaintenanceError(
                        "門市網路位址無法使用或已有其他程式佔用。請確認網路，稍後再按啟動。"
                    ) from exc
        proc = self.worker("host", slot)
        deadline = time.monotonic() + 25
        while proc.poll() is None:
            if time.monotonic() >= deadline:
                raise MaintenanceError("未能通過門市連線檢查，請確認網路及安裝設定。")
            if self.health(slot):
                if proc.poll() is None:
                    return
                break
            time.sleep(0.2)
        raise MaintenanceError("POS 主服務啟動異常，請聯絡維護人員查看安裝資料夾內的 service.log。")

    def stop(self, guard):
        with claim(guard, STOP) as requested:
            if not requested:
                raise MaintenanceError("正在關閉，請稍候。")
            deadline = time.monotonic() + 40
            while in_use(guard, RUNNING):
                if time.monotonic() >= deadline:
                    raise MaintenanceError("仍在等候交易完成。請暫停操作，稍後再試安全關閉。")
                time.sleep(0.15)

    def start(self, guard, slot):
        if in_use(guard, RUNNING):
            if self.health(slot):
                return
            self.stop(guard)
        try:
            self.launch(slot)
        except Exception:
            self.stop(guard)
            raise

    def serve(self, slot):
        import uvicorn

        with self.settings.open("r+b", buffering=0) as guard, claim(guard, RUNNING) as first:
            if not first or in_use(guard, STOP):
                return
            # Keep the Windows job alive until interpreter exit, including during exception cleanup.
            self._job = windows_job()
            db = self.ledger(slot)
            config = self.options(slot, db)
            app = config["app"]
            stopping = app.state.stopping = threading.Event()

            @app.middleware("http")
            async def cutover(request, call_next):
                from starlette.responses import Response

                # Only health is accessible on a candidate until the atomic switch.
                if request.url.path != "/api/health" and (
                    stopping.is_set() or await asyncio.to_thread(self.current) != slot
                ):
                    return Response(status_code=503, headers={"Cache-Control": "no-store"})
                response = await call_next(request)
                if request.url.path == "/api/health":
                    response.headers["X-POS-Slot"] = slot
                return response

            server = uvicorn.Server(uvicorn.Config(**config))
            env = dict(os.environ, POS_HOST=self.host, POS_PORT=str(self.port))
            child = subprocess.Popen(
                [
                    str(self.caddy),
                    "run",
                    "--config",
                    str(self.script.with_name("Caddyfile")),
                    "--adapter",
                    "caddyfile",
                ],
                env=env,
                cwd=self.root,
                creationflags=LAUNCH_FLAGS,
                stdin=subprocess.DEVNULL,
            )

            def monitor():
                deadline = time.monotonic() + 45
                while not stopping.wait(0.2):
                    try:
                        if child.poll() is not None or in_use(guard, STOP):
                            break
                        if time.monotonic() > deadline and self.current() != slot:
                            break
                    except (OSError, ValueError, MaintenanceError):
                        break
                stopping.set()
                server.should_exit = True

            def daily():
                last = None
                while not stopping.wait(1):
                    if self.current() != slot:
                        continue
                    if last != date.today():
                        try:
                            backup(db, self.backups, "daily")
                            last = date.today()
                        except (OSError, sqlite3.Error, MaintenanceError):
                            import traceback

                            traceback.print_exc()
                            stopping.wait(300)
                    else:
                        stopping.wait(60)

            watcher = threading.Thread(target=monitor)
            routine = threading.Thread(target=daily)
            try:
                watcher.start()
                routine.start()
                server.run()
            finally:
                stopping.set()
                try:
                    if child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(timeout=8)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait(timeout=5)
                finally:
                    for thread in (watcher, routine):
                        if thread.ident is not None:
                            thread.join()
