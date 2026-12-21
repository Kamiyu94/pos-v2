"""Online HTTP surface. TLS terminates at the local reverse proxy."""

from collections import deque
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from . import archive, auth, transfers
from .contracts import DomainError
from .db import connection, prepare_cash_exchanges, prepare_menu_visibility
from .routes import router


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Literal["owner", "worker"]
    password: SecretStr = Field(min_length=1, max_length=256)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_password: SecretStr = Field(min_length=1, max_length=256)
    new_password: SecretStr = Field(min_length=8, max_length=256)


def create_app(path: Path, origin: str, *, erp_trust=None) -> FastAPI:
    url = urlsplit(origin)
    if not url.hostname or url.username is not None or origin != f"https://{url.netloc}":
        raise ValueError("Expected an HTTPS origin with no path")
    with connection(path) as db:
        if db.execute("SELECT count(*) FROM users").fetchone()[0] != 2:
            raise DomainError("ACCOUNTS_INCOMPLETE")
    with connection(path, write=True) as db:
        archive.prepare(db)
        prepare_menu_visibility(db)
        prepare_cash_exchanges(db)
        transfers.prepare(db)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    attempts = deque()

    def check_attempts():
        now = monotonic()
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= 20:
            return False
        attempts.append(now)
        return True

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.scheme != "https" or request.headers.get("host") != url.netloc:
            return JSONResponse({"error": "HTTPS_HOST_REQUIRED"}, 403)
        if request.method != "GET":
            if request.headers.get("origin") != origin:
                return JSONResponse({"error": "SAME_ORIGIN_REQUIRED"}, 403)
            sensitive = request.url.path in (
                "/api/login",
                "/api/menu/clear",
                "/api/menu/visibility",
                "/api/menu/order",
                "/api/menu/ingredient-policy",
                "/api/refunds/approve",
                "/api/payments/review",
                "/api/payments/resolve",
                "/api/shifts/approve",
                "/api/shifts/bank",
                "/api/shifts/close",
            ) or request.url.path.startswith("/api/accounts/")
            # One host process for this store. Bound the PBKDF work, including in-flight requests.
            if sensitive and not check_attempts():
                return JSONResponse({"error": "TRY_AGAIN_LATER"}, 429)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request, exc):
        status = {
            "TRY_AGAIN_LATER": 429,
            "LOGIN_FAILED": 401,
            "LOGIN_REQUIRED": 401,
            "OWNER_REQUIRED": 403,
            "KITCHEN_REQUIRED": 403,
            "KITCHEN_ONLINE": 409,
            "BANK_ALREADY_RESOLVED": 409,
            "OWNER_CONFIRMATION_FAILED": 403,
            "ORDER_CHANGED": 409,
            "IDEMPOTENCY_CONFLICT": 409,
            "ORDER_ALREADY_PAID": 409,
        }.get(exc.code, 400)
        return JSONResponse({"error": exc.code}, status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        # FastAPI's default validation detail may echo credentials.
        return JSONResponse({"error": "INVALID_INPUT"}, 422)

    @app.get("/api/health")
    def health():
        with connection(path):
            return {"status": "ok", "environment": "test"}

    @app.post("/api/login")
    def login(body: Credentials, request: Request, response: Response):
        with connection(path, write=True) as db:
            token = auth.login(
                db,
                body.username,
                body.password.get_secret_value(),
                request.cookies.get(auth.COOKIE),
            )
            actor = auth.current(db, token)
        response.set_cookie(
            auth.COOKIE,
            token,
            secure=True,
            httponly=True,
            samesite="strict",
            max_age=auth.LIFETIME,
            path="/",
        )
        return actor

    @app.get("/api/me")
    def me(request: Request):
        with connection(path) as db:
            return auth.current(db, request.cookies.get(auth.COOKIE))

    @app.post("/api/logout", status_code=204)
    def logout(request: Request, response: Response):
        with connection(path, write=True) as db:
            db.execute(
                "DELETE FROM sessions WHERE token_hash=?",
                (auth.token_hash(request.cookies.get(auth.COOKIE, "")),),
            )
        response.delete_cookie(auth.COOKIE, secure=True, httponly=True, samesite="strict")

    @app.post("/api/accounts/{username}/password", status_code=204)
    def password_change(
        username: Literal["owner", "worker"], body: PasswordChange, request: Request
    ):
        with connection(path, write=True) as db:
            auth.change_password(
                db,
                request.cookies.get(auth.COOKIE),
                body.owner_password.get_secret_value(),
                username,
                body.new_password.get_secret_value(),
            )

    static = Path(__file__).with_name("static")
    # A change to any asset invalidates the SW script, even without a manual version bump.
    assets = sorted(f for f in static.iterdir() if f.is_file())
    build = sha256(b"".join(f.name.encode() + b"\0" + f.read_bytes() for f in assets)).hexdigest()[
        :20
    ]
    worker = (static / "sw.js").read_text(encoding="utf-8").replace("__BUILD__", build)

    @app.get("/sw.js")
    def service_worker():
        return Response(worker, media_type="text/javascript")

    app.include_router(router(path, erp_trust, check_attempts=check_attempts))
    app.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True))
    return app
