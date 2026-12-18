"""The only desktop/CLI entry point, installed outside versions/."""

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import traceback
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from windows import release, snapshots
from windows.runtime import (
    ACTION,
    RUNNING,
    Station,
    claim,
    in_use,
    local_address,
    retry_pointer_io,
    valid_slot,
)
from windows.snapshots import MaintenanceError


def publish(station, slot):
    # Same-volume replacement is the final fallible step. Never rename/delete a live slot.
    tmp = station.pointer.with_name("next-" + valid_slot(slot) + ".tmp")
    with tmp.open("w", encoding="ascii") as f:
        f.write(slot)
        f.flush()
        os.fsync(f.fileno())
    retry_pointer_io(os.replace, tmp, station.pointer)


def install(root, host, package, keyfile):
    # First install only. Never initialize a replacement when an existing ledger is missing.
    settings = root / "settings.json"
    if (root / "current.txt").exists() or (root / "data").exists():
        raise MaintenanceError("已有帳本或版本，不能重新初始化。請使用更新入口。")
    public = keyfile.read_text("ascii").strip()
    config = {"host": local_address(host), "public": public}
    slot = release.stage(package, root / "versions", public)
    if settings.exists() and json.loads(settings.read_text("utf-8")) != config:
        raise MaintenanceError("安裝設定不同，請先請維護人員核對。")
    if not settings.exists():
        with settings.open("x", encoding="utf-8") as f:
            json.dump(config, f)
    station = Station(root)
    sys.path.insert(0, str(station.versions / slot))
    from pos_v2.__main__ import server_options
    from pos_v2.db import initialize

    with TemporaryDirectory(dir=root) as tmp:
        db = Path(tmp) / "ledger.sqlite3"
        initialize(db, "TEST_STORE", getpass("店主密碼："), getpass("出餐人員密碼："))
        server_options(db, station.origin)
        snap = snapshots.backup(db, station.backups, "initial")
        snapshots.restore(snap, station.ledger(slot))
    publish(station, slot)


def update(station, guard, current, package, say):
    db = station.ledger(current)
    snapshots.require_closed(db)
    say("正在核對更新檔的發行簽章與版本…")
    slot = release.stage(package, station.versions, station.public, current.split("-")[0])
    say("正在備份原帳本、驗證完整性並試開新版…")
    trial = snapshots.backup(db, station.backups, "before")
    with TemporaryDirectory(dir=station.root) as tmp:
        clone = Path(tmp) / "trial" / "ledger.sqlite3"
        snapshots.restore(trial, clone)
        proc = station.worker("check", slot, clone)
        try:
            code = proc.wait(timeout=45)
        except subprocess.TimeoutExpired:
            proc.kill()  # Only this private preflight child, running on the disposable clone.
            proc.wait()
            raise MaintenanceError("新版試開逾時，請保留原版本。") from None
        if code:
            raise MaintenanceError("新版試開失敗，原版本與帳本均已保留。")

    say("試開通過。正在等候原版交易完成…")
    station.stop(guard)
    try:
        # Recheck after drain. Never promote the earlier hot snapshot.
        snapshots.require_closed(db)
        say("正在保留關閉後的最終帳本…")
        final = snapshots.backup(db, station.backups, "cutover")
        snapshots.restore(final, station.ledger(slot))
        say("正在透過門市 HTTPS 檢查新版…")
        station.launch(slot)
        publish(station, slot)
    except Exception as failure:
        say("更新未完成，正在重新啟動原版本…")
        try:
            station.stop(guard)
            station.start(guard, current)
        except Exception as recovery:
            raise MaintenanceError(
                "原版本與帳本仍保留。請確認網路及磁碟後，按「啟動 POS」重試。"
            ) from recovery
        raise MaintenanceError("更新未完成，原版本已重新啟動並通過連線檢查。") from failure
    return "更新成功。請在平板出現新版提示後按「重新載入」。"


def operate(station, action, package=None, say=print):
    with station.settings.open("r+b", buffering=0) as guard, claim(guard, ACTION) as acquired:
        if not acquired:
            raise MaintenanceError("另一項操作正在進行。請等候完成後再試。")
        if action == "stop":
            say("正在等候交易完成，請勿關機…")
            station.stop(guard)
            return "本機 POS 已安全關閉。"
        slot = station.current()
        if action == "status":
            if in_use(guard, RUNNING) and station.health(slot):
                return "門市連線正常。" + station.origin
            if in_use(guard, RUNNING):
                raise MaintenanceError("門市連線異常，請檢查網路後按「啟動 POS」。")
            return "本機 POS 尚未啟動。"
        if action == "start":
            say("正在啟動收銀與廚房服務、檢查門市連線…")
            station.start(guard, slot)
            return "啟動成功。請在平板開啟 " + station.origin
        if action == "backup":
            say("正在備份並核對帳本，可繼續營業…")
            saved = snapshots.backup(station.ledger(slot), station.backups)
            return "備份完成，完整性與驗證碼均正確。\n" + str(saved.parent)
        if action == "update":
            return update(station, guard, slot, package, say)
        raise ValueError(action)


LABELS = {"start": "啟動 POS", "stop": "安全關閉 POS", "backup": "備份 POS", "update": "更新 POS"}


def desktop(action):
    import tkinter as tk
    from tkinter import filedialog, ttk

    window = tk.Tk()
    window.title("沛鼎 · 測試門市")
    window.resizable(False, False)
    window.protocol("WM_DELETE_WINDOW", lambda: None)
    ttk.Label(window, text=LABELS[action], font=("Microsoft JhengHei", 18, "bold")).pack(pady=18)
    msg = tk.StringVar(value="正在準備…")
    ttk.Label(
        window, textvariable=msg, font=("Microsoft JhengHei", 13), wraplength=465, width=48
    ).pack(padx=22, pady=15)
    done = ttk.Button(window, text="完成", command=window.destroy, state="disabled")
    done.pack(pady=18)
    package = None
    if action == "update":
        value = filedialog.askopenfilename(
            parent=window, title="請選擇收到的 POS 更新檔", filetypes=[("POS 更新檔", "*.zip")]
        )
        if not value:
            window.destroy()
            return
        package = Path(value).resolve()
    messages = queue.Queue()

    def run():
        try:
            result = operate(
                Station(ROOT), action, package, lambda text: messages.put((False, text))
            )
        except Exception as exc:  # noqa: BLE001 - always finish the desktop dialog
            result = (
                str(exc)
                if isinstance(exc, MaintenanceError)
                else "操作未完成。請確認門市網路與磁碟空間後重試。若仍失敗，請聯絡維護人員。"
            )
            try:
                with (ROOT / "service.log").open("a", encoding="utf-8") as log:
                    traceback.print_exc(file=log)
            except OSError:
                pass
        messages.put((True, result))

    def tick():
        while not messages.empty():
            finished, text = messages.get()
            msg.set(text)
            if finished:
                done.configure(state="normal")
                window.protocol("WM_DELETE_WINDOW", window.destroy)
                return
        window.after(100, tick)

    threading.Thread(target=run).start()
    tick()
    window.mainloop()


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("setup")
    init.add_argument("host")
    init.add_argument("package", type=Path)
    init.add_argument("public", type=Path)
    for action in ("start", "stop", "status", "backup"):
        commands.add_parser(action)
    commands.add_parser("update").add_argument("package", type=Path)
    commands.add_parser("desktop").add_argument("button", choices=LABELS)
    commands.add_parser("host").add_argument("slot")
    test = commands.add_parser("check")
    test.add_argument("slot")
    test.add_argument("database", type=Path)
    restore = commands.add_parser("restore")
    restore.add_argument("source", type=Path)
    restore.add_argument("new_folder", type=Path)
    args = parser.parse_args()
    if args.action == "desktop":
        desktop(args.button)
    elif args.action == "setup":
        install(ROOT, args.host, args.package, args.public)
        print("測試帳本安裝完成。")
    elif args.action == "host":
        Station(ROOT).serve(args.slot)
    elif args.action == "check":
        Station(ROOT).options(args.slot, args.database)
    elif args.action == "restore":
        snapshots.restore(args.source, args.new_folder.resolve() / "ledger.sqlite3")
        print("已還原到新資料夾並完成檢查，現用帳本未變更。")
    else:
        print(operate(Station(ROOT), args.action, getattr(args, "package", None)))


if __name__ == "__main__":
    try:
        main()
    except MaintenanceError as exc:
        raise SystemExit(str(exc)) from exc
