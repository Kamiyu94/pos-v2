"""Console-only bootstrap. No default password or automatic database creation at startup."""

import argparse
from getpass import getpass
from pathlib import Path

import uvicorn

from .api import create_app
from .db import initialize


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init-test")
    init.add_argument("database", type=Path)
    init.add_argument("--store", default="TEST_STORE")
    serve = sub.add_parser("serve")
    serve.add_argument("database", type=Path)
    serve.add_argument("--origin", required=True)
    serve.add_argument("--erp-trust", type=Path, help="Local TEST ERP public key configuration")
    serve.add_argument(
        "--proxy-headers",
        action="store_true",
        default=True,
        help="Trust local Caddy (always enabled)",
    )
    serve.add_argument("--forwarded-allow-ips", default="127.0.0.1", choices=["127.0.0.1"])
    args = parser.parse_args()
    if args.command == "init-test":
        initialize(args.database, args.store, getpass("店主密碼："), getpass("出餐人員密碼："))
        return
    config = server_options(
        args.database,
        args.origin,
        args.erp_trust,
        proxy_headers=args.proxy_headers,
        forwarded_allow_ips=args.forwarded_allow_ips,
    )
    uvicorn.run(config.pop("app"), **config)


def server_options(
    database, origin, erp_trust=None, *, proxy_headers=True, forwarded_allow_ips="127.0.0.1"
):
    """Shared by CLI and the fixed Windows supervisor. Bind only to local Caddy."""
    trust = None
    if erp_trust:
        from base64 import b64decode

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        from .contracts import parse_json

        config = parse_json(erp_trust.read_bytes())
        public = Ed25519PublicKey.from_public_bytes(
            b64decode(config["public_key_base64"], validate=True)
        )
        trust = (public, config["key_id"], config["instance_id"])
    return {
        "app": create_app(database, origin, erp_trust=trust),
        "host": "127.0.0.1",
        "port": 8765,
        "proxy_headers": proxy_headers,
        "forwarded_allow_ips": forwarded_allow_ips,
        "access_log": False,
    }


if __name__ == "__main__":
    main()
