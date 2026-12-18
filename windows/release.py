"""Build and stage signed app-only ZIPs. The release key stays on the builder."""

import argparse
import hashlib
import json
import re
import tomllib
from getpass import getpass
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .snapshots import MaintenanceError

VERSION = r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}"
CONTRACTS = "docs/pos/v1.3/contracts/"
REQUIRED = {
    "pos_v2/__init__.py",
    "pos_v2/__main__.py",
    "pos_v2/static/app.js",
    "pos_v2/static/views.js",
    "pos_v2/static/updates.js",
    "pos_v2/static/outbox.js",
    "pos_v2/static/style.css",
    "pos_v2/static/bowl.svg",
    "pos_v2/api.py",
    "pos_v2/schema.sql",
    "pos_v2/static/index.html",
    "pos_v2/static/sw.js",
    CONTRACTS + "event.schema.json",
}
LIMIT = 32 * 1024 * 1024


def allowed(name):
    if not re.fullmatch(
        r"(?:pos_v2/(?:static/)?|docs/pos/v1\.3/contracts/)[A-Za-z0-9_][\w.-]*\.(?:py|sql|json|css|html|js|svg)",
        name,
        re.ASCII,
    ):
        return False
    return not re.fullmatch(
        "con|prn|aux|nul|com[0-9]|lpt[0-9]", name.split("/")[-1].split(".")[0], re.IGNORECASE
    )


def build(root, target, key, version):
    files = {}
    for folder in ("pos_v2", "pos_v2/static", CONTRACTS):
        for path in sorted((root / folder).iterdir()):
            name = path.relative_to(root).as_posix()
            if path.is_file() and not path.is_symlink() and allowed(name):
                files[name] = path.read_bytes()
    if not REQUIRED <= files.keys() or not re.fullmatch(VERSION, version):
        raise MaintenanceError("程式檔案或版本不完整。")
    manifest = json.dumps(
        {
            "format": "pos-v2-test/1",
            "version": version,
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    with ZipFile(target, "x") as z:
        z.writestr("manifest.json", manifest)
        z.writestr("manifest.sig", key.sign(manifest))
        for name, data in files.items():
            z.writestr(name, data)


def stage(package, versions, public, current=None):
    try:
        if package.stat().st_size > LIMIT:
            raise ValueError
        with ZipFile(package) as z:
            names = z.namelist()
            if (
                len(names) > 256
                or len({n.lower() for n in names}) != len(names)
                or sum(i.file_size for i in z.infolist()) > LIMIT
                or any(i.compress_type != 0 or i.flag_bits & 1 for i in z.infolist())
            ):
                raise ValueError
            raw = z.read("manifest.json")
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(
                z.read("manifest.sig"), raw
            )
            m = json.loads(raw)
            files = m["files"]
            version = m["version"]
            if (
                m["format"] != "pos-v2-test/1"
                or not re.fullmatch(VERSION, version)
                or not REQUIRED <= files.keys()
                or not all(map(allowed, files))
                or set(names) != set(files) | {"manifest.json", "manifest.sig"}
            ):
                raise ValueError
            if current and tuple(map(int, version.split("."))) <= tuple(
                map(int, current.split("."))
            ):
                raise MaintenanceError("此更新檔不是較新的版本，原版本保持不變。")
            # A new unique slot makes an interrupted attempt harmless on retry.
            slot = version + "-" + uuid4().hex
            folder = versions / slot
            folder.mkdir(parents=True)
            for name, digest in files.items():
                data = z.read(name)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as f:
                    f.write(data)
            return slot
    except (
        BadZipFile,
        InvalidSignature,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        NotImplementedError,
    ) as exc:
        raise MaintenanceError("更新檔的簽章、版本或內容不符，請取得正確的更新檔。") from exc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["keygen", "build"])
    parser.add_argument("key", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    secret = getpass("發行金鑰密碼：").encode()
    if args.action == "keygen":
        if not secret or secret != getpass("再輸入一次：").encode():
            raise SystemExit("密碼未填或兩次不同")
        key = Ed25519PrivateKey.generate()
        with args.key.open("xb") as f:
            f.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.BestAvailableEncryption(secret),
                )
            )
        with args.output.open("x", encoding="ascii") as f:
            f.write(key.public_key().public_bytes_raw().hex())
    else:
        key = serialization.load_pem_private_key(args.key.read_bytes(), secret)
        root = Path(__file__).resolve().parents[1]
        version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
        build(root, args.output, key, version)


if __name__ == "__main__":
    main()
