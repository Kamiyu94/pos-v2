"""Only generated TEST keys, temporary stations, SQLite snapshots and disposable releases."""

import codecs
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import DEFAULT, Mock, call, patch
from uuid import UUID
from zipfile import ZipFile

import pytest
from conftest import OWNER, ROOT
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pos_v2 import auth
from pos_v2.db import connection, uid
from pos_v2.ledger import append, read_events
from windows import manage, release, runtime, snapshots
from windows.snapshots import MaintenanceError


def inspect_ledger(path):
    with connection(path) as db:
        assert db.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchone() is None
        return read_events(db)


def test_wal_backup_restores_exact_ledger_and_accounts(database, sale, tmp_path):
    _, events, _ = sale
    folder = tmp_path / "備份 TEST"
    with closing(sqlite3.connect(database, isolation_level=None)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with connection(database, write=True) as db:
            saved = append(db, uid(), events)
        # Prove a main-file copy would be stale.
        assert Path(str(database) + "-wal").stat().st_size > 0
        with closing(snapshots.read(database, sealed=True)) as main_only:
            assert main_only.execute("SELECT count(*) FROM events").fetchone() == (0,)
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE users SET active=0")
        archive = snapshots.backup(database, folder)
        writer.execute("ROLLBACK")
    assert snapshots.verify(archive) == snapshots.checksum(archive)
    target = tmp_path / "全新資料夾" / "restored.sqlite3"
    snapshots.restore(archive, target)
    assert inspect_ledger(target) == inspect_ledger(database) == saved
    with connection(target, write=True) as db:
        assert auth.login(db, "owner", OWNER, None)
    with pytest.raises(FileExistsError):
        snapshots.restore(archive, target)
    assert inspect_ledger(target) == saved


def test_restore_rejects_bad_hash_integrity_and_sidecars(database, tmp_path):
    archive = snapshots.backup(database, tmp_path / "secure")
    target = tmp_path / "restore" / "ledger.sqlite3"
    target.parent.mkdir()
    Path(str(target) + "-wal").touch()
    with pytest.raises(FileExistsError):
        snapshots.restore(archive, target)
    archive.write_bytes(b"invalid")
    with pytest.raises(MaintenanceError, match="驗證碼"):
        snapshots.restore(archive, target)
    archive.with_suffix(".sha256").write_text(snapshots.checksum(archive))
    with pytest.raises(sqlite3.DatabaseError):
        snapshots.restore(archive, target)
    assert not target.exists()


def test_backup_failure_no_published_pair(database, tmp_path):
    folder = tmp_path / "backups"
    with pytest.raises(sqlite3.OperationalError):
        snapshots.backup(tmp_path / "missing", folder)
    assert not (tmp_path / "missing").exists()
    with closing(sqlite3.connect(database, isolation_level=None)) as db:
        db.execute("PRAGMA application_id=0")
        with pytest.raises(MaintenanceError):
            snapshots.backup(database, folder)
        db.execute("PRAGMA application_id=0x50445632")
    with connection(database, write=True) as db:
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute("UPDATE store SET environment='other'")
    with pytest.raises(MaintenanceError):
        snapshots.backup(database, folder)
    assert not list(folder.iterdir())


@pytest.fixture
def station(tmp_path, database, monkeypatch):
    root = tmp_path / "門市 TEST"
    root.mkdir()
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw().hex()
    (root / "settings.json").write_text(json.dumps({"host": "127.0.0.1", "public": public}))
    first = tmp_path / "first.zip"
    release.build(ROOT, first, key, "0.4.0")
    s = runtime.Station(root)
    s.original = release.stage(first, s.versions, public)
    s.package = tmp_path / "new.zip"
    release.build(ROOT, s.package, key, "0.4.1")
    snapshots.restore(snapshots.backup(database, s.backups), s.ledger(s.original))
    manage.publish(s, s.original)
    s.calls = []
    monkeypatch.setattr(s, "stop", lambda guard: s.calls.append("stop"))
    monkeypatch.setattr(s, "launch", lambda slot: s.calls.append(slot))
    return s


def test_signed_update_contains_no_control_or_ledger(station):
    with ZipFile(station.package) as z:
        names = z.namelist()
        assert all(
            n.startswith(("pos_v2/", "docs/pos/v1.3/contracts/", "manifest.")) for n in names
        )
        assert not any(n.endswith((".ps1", ".exe", ".sqlite3", ".pem", "manage.py")) for n in names)
    assert not any(
        release.allowed(name)
        for name in (
            "windows/manage.py",
            "../pos_v2/api.py",
            "pos_v2/../evil.py",
            "pos_v2/CON.py",
            "pos_v2/S:db.py",
            r"pos_v2\foo.py",
            "pos_v2/static/a.ps1",
        )
    )
    with pytest.raises(MaintenanceError):
        release.stage(station.package, station.versions, "00" * 32)
    with pytest.raises(MaintenanceError):
        release.stage(station.package, station.versions, station.public, "0.4.1")


def test_transient_permission_errors_during_cutover(station, preflight):
    with (
        patch.object(runtime.time, "sleep") as sleep,
        patch.object(
            os,
            "replace",
            wraps=os.replace,
            side_effect=[PermissionError(), PermissionError(), DEFAULT],
        ) as replace,
    ):
        manage.operate(station, "update", station.package)
        assert replace.call_count == 3
        assert sleep.call_args_list == [call(0.05)] * 2
    with (
        patch.object(runtime.time, "sleep") as sleep,
        patch.object(
            Path,
            "read_text",
            wraps=station.pointer.read_text,
            side_effect=[PermissionError(), DEFAULT],
        ),
    ):
        current = station.current()
        sleep.assert_called_once_with(0.05)
    assert current.startswith("0.4.1-")
    assert station.calls == ["stop", current]


def test_pointer_retry_limit_and_unrelated_errors(station):
    with (
        patch.object(runtime.time, "sleep") as sleep,
        patch.object(os, "replace", side_effect=PermissionError) as replace,
        pytest.raises(PermissionError),
    ):
        manage.publish(station, "0.4.1-" + "a" * 32)
    assert replace.call_count == 11
    assert sleep.call_args_list == [call(0.05)] * 10
    assert station.current() == station.original
    with (
        patch.object(runtime.time, "sleep") as sleep,
        patch.object(Path, "read_text", side_effect=FileNotFoundError),
        pytest.raises(FileNotFoundError),
    ):
        station.current()
    sleep.assert_not_called()


def test_windows_job_uses_unique_name_and_owns_process():
    api = Mock()
    job = Mock(JobObjectExtendedLimitInformation=9, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=0x2000)
    names = set()
    with (
        patch.object(runtime.os, "name", "nt"),
        patch.dict(sys.modules, {"win32job": job, "win32api": api}),
    ):
        for _ in range(2):
            api.reset_mock()
            job.reset_mock()
            job.QueryInformationJobObject.return_value = {
                "BasicLimitInformation": {"LimitFlags": 1}
            }
            handle = runtime.windows_job()
            job.CreateJobObject.assert_called_once()
            security, name = job.CreateJobObject.call_args.args
            assert security is None
            identifier = UUID(name.removeprefix("PeiDingTest_"))
            assert identifier.version == 4 and name == "PeiDingTest_" + identifier.hex
            names.add(name)
            assert handle is job.CreateJobObject.return_value
            job.QueryInformationJobObject.assert_called_once_with(handle, 9)
            job.SetInformationJobObject.assert_called_once_with(
                handle, 9, {"BasicLimitInformation": {"LimitFlags": 0x2001}}
            )
            api.GetCurrentProcess.assert_called_once_with()
            job.AssignProcessToJobObject.assert_called_once_with(
                handle, api.GetCurrentProcess.return_value
            )
    assert len(names) == 2


@pytest.mark.parametrize("exit_code", [1, 0])
def test_launch_reports_early_worker_exit(station, exit_code):
    host = runtime.Station(station.root)
    with (
        patch.object(runtime.socket, "socket"),
        patch.object(host, "worker") as worker,
        patch.object(host, "health") as health,
        pytest.raises(MaintenanceError, match=r"主服務啟動異常.*service\.log") as error,
    ):
        worker.return_value.poll.return_value = exit_code
        host.launch(station.original)
    worker.assert_called_once_with("host", station.original)
    health.assert_not_called()
    assert "未能通過門市連線檢查" not in str(error.value)


def test_launch_rechecks_worker_after_successful_health_probe(station):
    host = runtime.Station(station.root)
    with (
        patch.object(runtime.socket, "socket"),
        patch.object(host, "worker") as worker,
        patch.object(host, "health", return_value=True) as health,
        pytest.raises(MaintenanceError, match=r"主服務啟動異常.*service\.log"),
    ):
        worker.return_value.poll.side_effect = [None, 1]
        host.launch(station.original)
    health.assert_called_once_with(station.original)


def test_launch_reports_timeout_only_for_running_worker(station):
    host = runtime.Station(station.root)
    with (
        patch.object(runtime.socket, "socket"),
        patch.object(host, "worker") as worker,
        patch.object(host, "health", return_value=False) as health,
        patch.object(runtime.time, "monotonic", side_effect=[0, 1, 25]),
        patch.object(runtime.time, "sleep"),
        pytest.raises(MaintenanceError, match="未能通過門市連線檢查"),
    ):
        worker.return_value.poll.return_value = None
        host.launch(station.original)
    health.assert_called_once_with(station.original)


@pytest.mark.parametrize("timeouts", [0, 1, 2])
def test_caddy_shutdown_always_joins_threads(station, timeouts):
    child = Mock()
    child.poll.return_value = None
    child.wait.side_effect = [subprocess.TimeoutExpired("caddy", n) for n in (8, 5)[:timeouts]] + [
        0
    ]
    threads = [Mock(), Mock()]
    app = Mock()
    with (
        patch.object(runtime, "windows_job"),
        patch.object(station, "options", return_value={"app": app}),
        patch("uvicorn.Server"),
        patch("uvicorn.Config"),
        patch.object(runtime.subprocess, "Popen", return_value=child),
        patch.object(runtime.threading, "Thread", side_effect=threads),
        pytest.raises(subprocess.TimeoutExpired) if timeouts == 2 else nullcontext(),
    ):
        station.serve(station.original)
    expected = [call.poll(), call.terminate(), call.wait(timeout=8)]
    if timeouts:
        expected += [call.kill(), call.wait(timeout=5)]
    assert child.method_calls == expected
    assert app.state.stopping.is_set()
    for thread in threads:
        thread.join.assert_called_once_with()


@pytest.mark.parametrize("corruption", ["payload", "signature", "extra"])
def test_broken_update_never_stops_live_host(station, tmp_path, corruption):
    bad = tmp_path / "broken.zip"
    with ZipFile(station.package) as source, ZipFile(bad, "x") as out:
        for item in source.namelist():
            raw = source.read(item)
            if (item == "pos_v2/api.py" and corruption == "payload") or (
                item == "manifest.sig" and corruption == "signature"
            ):
                raw += b"!"
            out.writestr(item, raw)
        if corruption == "extra":
            out.writestr("../escaped.txt", b"x")
    with pytest.raises(MaintenanceError):
        manage.operate(station, "update", bad)
    assert station.current() == station.original and station.calls == []
    assert not (station.versions / "escaped.txt").exists()


@pytest.fixture
def preflight(station, monkeypatch):
    class Child:
        def wait(self, timeout):
            return 0

    def worker(action, slot, db):
        assert action == "check" and db != station.ledger(station.original)
        inspect_ledger(db)
        return Child()

    monkeypatch.setattr(station, "worker", worker)


def test_open_shift_forbids_update_but_allows_manual_backup(station):
    db = station.ledger(station.current())
    from pos_v2.shifts import Shift

    with connection(db, write=True) as con:
        token = auth.login(con, "owner", OWNER, None)
    Shift(db, token, uid(), uid()).open(uid(), {})
    with pytest.raises(MaintenanceError, match="關帳"):
        manage.operate(station, "update", station.package)
    assert "備份完成" in manage.operate(station, "backup")
    assert station.calls == []


def test_update_rechecks_after_drain_and_copies_last_commit(station, sale, preflight, monkeypatch):
    original = station.ledger(station.original)
    _, events, _ = sale

    def drain(guard):
        with connection(original, write=True) as db:
            append(db, uid(), events)

    monkeypatch.setattr(station, "stop", drain)
    manage.operate(station, "update", station.package)
    current = station.current()
    assert current.startswith("0.4.1-") and station.calls == [current]
    assert inspect_ledger(station.ledger(current)) == inspect_ledger(original) != []
    assert list(station.backups.glob("*-before-*/ledger.sqlite3"))
    assert list(station.backups.glob("*-cutover-*/ledger.sqlite3"))


@pytest.mark.parametrize("fault", ["backup", "check", "restore", "health", "switch", "restart"])
def test_failed_step_keeps_old_and_allows_retry(station, preflight, fault, monkeypatch):
    original = station.ledger(station.original)
    before = snapshots.checksum(original)

    def fail(*args, **kwargs):
        raise OSError("injected")

    with monkeypatch.context() as mp:
        if fault == "backup":
            mp.setattr(snapshots, "backup", fail)
        elif fault == "check":
            mp.setattr(station, "worker", fail)
        elif fault == "restore":
            real = snapshots.restore

            def restore(source, target):
                if target.parent.parent.name == "data":
                    fail()
                real(source, target)

            mp.setattr(snapshots, "restore", restore)
        elif fault in ("health", "restart"):

            def launch(slot):
                if slot != station.original or fault == "restart":
                    fail()
                station.calls.append(slot)

            mp.setattr(station, "launch", launch)
        else:
            mp.setattr(os, "replace", fail)
        with pytest.raises((MaintenanceError, OSError)):
            manage.operate(station, "update", station.package)
    assert station.current() == station.original and snapshots.checksum(original) == before
    if fault in ("backup", "check"):
        assert not station.calls
    elif fault != "restart":
        assert station.calls[-1] == station.original
    assert "啟動成功" in manage.operate(station, "start")
    assert "更新成功" in manage.operate(station, "update", station.package)


def test_abrupt_lock_owner_exit_does_not_strand_station(station):
    code = """from windows.runtime import claim,ACTION
import sys,os
with open(sys.argv[1],'r+b',buffering=0) as f,claim(f,ACTION) as ok:
    assert ok
    print('ready',flush=True)
    sys.stdin.readline()
    os._exit(12)
"""
    with subprocess.Popen(
        [sys.executable, "-B", "-c", code, str(station.settings)],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            assert proc.stdout.readline().strip() == b"ready"
            with pytest.raises(MaintenanceError, match="另一項"):
                manage.operate(station, "start")
        finally:
            proc.communicate(b"exit\n", timeout=10)
    assert proc.returncode == 12
    assert "啟動成功" in manage.operate(station, "start")


def test_ps51_static_subset_and_single_entry():
    files = list((ROOT / "windows").rglob("*.ps1"))
    assert [p.name for p in files] == ["Desktop.ps1"]
    assert files[0].read_bytes().startswith(codecs.BOM_UTF8)
    source = files[0].read_text("utf-8-sig")
    assert source.startswith("#requires -Version 5.1")
    assert not re.search(
        r"[?]|&&|[|][|]|-Parallel|Join-String|ForEach-Object|Invoke-Expression|pwsh",
        source,
        re.IGNORECASE,
    )
    assert not re.search(r"[\\/]", source)
    assert set(re.findall(r"' = '(\w+)'", source)) == set(manage.LABELS)
    assert "[System.IO.Path]::GetFullPath($link.TargetPath)" in source
    assert source.count("desktop {1}") == 1 and "pythonw.exe" in source
    for line in source.splitlines():
        if re.search(r" -(?:eq|ne|like|match) ", line):
            assert "[System.IO.Path]::GetFullPath" in line


def test_https_private_only():
    assert runtime.local_address("192.168.8.5") == "192.168.8.5"
    with pytest.raises(MaintenanceError):
        runtime.local_address("0.0.0.0")
    cfg = (ROOT / "windows/Caddyfile").read_text()
    for text in (
        "admin off",
        "skip_install_trust",
        "disable_redirects",
        "tls internal",
        "reverse_proxy http://127.0.0.1:8765",
        "bind {$POS_HOST:127.0.0.1}",
    ):
        assert text in cfg


def test_new_shift_during_preflight_prevents_cutover(station, preflight, monkeypatch):
    from pos_v2.shifts import Shift

    db = station.ledger(station.original)

    def drain(guard):
        if not station.calls:
            with connection(db, write=True) as con:
                token = auth.login(con, "owner", OWNER, None)
            Shift(db, token, uid(), uid()).open(uid(), {})
        station.calls.append("stop")

    monkeypatch.setattr(station, "stop", drain)
    with pytest.raises(MaintenanceError, match="原版本已重新啟動"):
        manage.operate(station, "update", station.package)
    assert station.current() == station.original and station.calls[-1] == station.original
    assert inspect_ledger(db)[-1]["event_type"] == "shift_opened"


def test_backup_rejects_integrity_violation_and_disk_failure(database, tmp_path, monkeypatch):
    folder = tmp_path / "archive"

    def disk_full(*args):
        raise OSError("simulated disk full")

    with monkeypatch.context() as mp:
        mp.setattr(snapshots, "checksum", disk_full)
        with pytest.raises(OSError, match="disk full"):
            snapshots.backup(database, folder)
    assert not list(folder.iterdir())
    with connection(database, write=True) as con:
        con.execute("PRAGMA ignore_check_constraints=ON")
        con.execute("UPDATE users SET active=9 WHERE username='owner'")
    with pytest.raises(MaintenanceError, match="完整性"):
        snapshots.backup(database, folder)
    assert not list(folder.iterdir())
