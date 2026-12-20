"""Typed online commands. Actor and station always come from the server session."""

from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from . import archive, auth, realtime
from .catalog import apply_menu, catalog, change_visibility
from .contracts import DomainError
from .db import connection, now
from .shifts import Shift, require_synced

Id = Annotated[
    str, Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
]
Money = Annotated[int, Field(ge=0, le=100_000_000_000, multiple_of=100)]
Suffix = Annotated[str, Field(pattern=r"^[0-9]{4,5}$")]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Command(Body):
    command_id: Id
    shift_id: Id


class Opening(Command):
    counts: dict[Annotated[str, Field(pattern=r"^[1-9][0-9]{2,5}$")], int]


class Counting(Opening):
    pending: int | None


class ClearMenu(Body):
    cursor: str = Field(min_length=1, max_length=128)
    pending: int | None
    password: SecretStr = Field(min_length=1, max_length=256)


class MenuVisibility(Body):
    menu_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    sku_ids: list[Id] = Field(min_length=1)
    hidden: bool
    password: SecretStr = Field(min_length=1, max_length=256)


class Difference(Command):
    count_id: Id
    reason: str = Field(min_length=1, max_length=500)
    password: SecretStr = Field(min_length=1, max_length=256)


class BankReconciliation(Command):
    actual_minor: Money
    previous_id: Id | None = None
    reason: str = Field(default="", max_length=500)
    password: SecretStr | None = None


class Closing(Counting):
    bank_check_id: Id | None = None
    count_id: Id
    exception: bool = False
    password: SecretStr | None = None


class Option(Body):
    addon_id: Id
    version_id: Id
    count: int = Field(ge=1, le=10)


class Line(Body):
    sku_id: Id
    catalog_version_id: Id
    note: str = Field(default="", max_length=200)
    sauces: dict[Id, Literal["normal", "none", "less", "extra"]] = {}
    addons: list[Option] = Field(default_factory=list, max_length=20)


class Payment(Command):
    order_id: Id
    lines: list[Line] = Field(min_length=1, max_length=200)
    expected_minor: Money
    method: Literal["bank", "cash"]
    tendered_minor: Money | None = None
    bank_suffix: Suffix | None = None
    bank_observed: bool = False
    captured_at: str | None = Field(
        default=None, max_length=40, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$"
    )


class Review(Body):
    original: Payment
    password: SecretStr = Field(min_length=1, max_length=256)
    reason: str = Field(min_length=1, max_length=500)


class Order(Command):
    order_id: Id
    revision: int = Field(ge=1)


class Progress(Order):
    action: Literal["accept", "start", "complete", "complete_drinks", "kitchen_fallback"]
    item_id: Id | None = None


class Remake(Order):
    item_ids: list[Id] = Field(min_length=1, max_length=200)
    reason: Literal["漏做", "製作錯誤", "其他"]
    detail: str = Field(default="", max_length=490)


class Quote(Body):
    shift_id: Id
    order_id: Id
    revision: int = Field(ge=1)
    item_ids: list[Id] = Field(min_length=1, max_length=200)


class Refund(Quote):
    command_id: Id
    amount_minor: Money
    reason: str = Field(min_length=1, max_length=500)
    password: SecretStr = Field(min_length=1, max_length=256)


class Delivery(Command):
    order_id: Id
    refund_id: Id


class BankCheck(Body):
    shift_id: Id
    order_id: Id
    bank_suffix: Suffix
    amount_minor: Money


class SoldOut(Command):
    sku_id: Id
    unavailable: bool


class Addon(Body):
    addon_id: Id
    version_id: Id
    name: str = Field(min_length=1, max_length=80)
    unit_price_minor: Money
    active: bool


def router(path: Path, erp_trust=None):
    routes = APIRouter(prefix="/api")

    def token(req):
        return req.cookies.get(auth.COOKIE)

    def station(req, body):
        with connection(path) as db:
            actor = auth.current(db, token(req))
            if (
                isinstance(body, Progress)
                and actor["username"] == "owner"
                and body.action not in ("complete_drinks", "kitchen_fallback")
            ):
                raise DomainError("ACTION_INVALID")
            device = realtime.terminal(db, actor)
        return Shift(path, token(req), device, body.shift_id)

    @routes.get("/state")
    def get_state(request: Request):
        return realtime.state(path, token(request))

    @routes.get("/events")
    def events(request: Request):
        return realtime.stream(path, token(request), getattr(request.app.state, "stopping", None))

    @routes.post("/menu")
    async def menu(request: Request):
        from fastapi.concurrency import run_in_threadpool

        raw = await request.body()
        if len(raw) > 8 * 1024 * 1024:
            raise DomainError("MENU_INVALID")
        return await run_in_threadpool(apply_menu, path, token(request), raw)

    @routes.post("/menu/visibility")
    def visibility(request: Request, body: MenuVisibility):
        with connection(path, write=True) as db:
            actor_id = auth.require_owner(
                db,
                token(request),
                auth.SensitiveAction.MENU_VISIBILITY,
                body.password.get_secret_value(),
            )
            menu = catalog(db, include_hidden=True)
            if body.menu_token != realtime.menu_token(db, menu):
                raise DomainError("MENU_SELECTION_STALE")
            change_visibility(db, actor_id, menu, body.sku_ids, body.hidden)
        return {"changed": len(body.sku_ids)}

    @routes.post("/menu/clear")
    def clear_menu(request: Request, body: ClearMenu):
        # connection() refuses non-TEST stores. Serialize with imports and shift opening.
        with connection(path, write=True) as db:
            actor_id = auth.require_owner(
                db,
                token(request),
                auth.SensitiveAction.CLEAR_MENU,
                body.password.get_secret_value(),
            )
            if db.execute("SELECT 1 FROM shifts WHERE last_seq IS NULL").fetchone():
                raise DomainError("SHIFT_EXISTS")
            require_synced(db, body.pending)
            if body.cursor != realtime.cursor(db):
                raise DomainError("MENU_RESET_STALE")
            # Keep original documents and receipts, outside the new source's price history.
            archived = db.execute(
                """INSERT INTO cleared_menu_imports
                   SELECT ?,?,?,version,batch_id,document,receipt FROM menu_imports""",
                (realtime.menu_revision(db) + 1, now(), actor_id),
            )
            if not archived.rowcount:
                raise DomainError("MENU_RESET_STALE")
            db.execute("DELETE FROM menu_imports")
            db.execute("DELETE FROM hidden_skus")
            db.execute("DELETE FROM availability")
        return {"cleared": True}

    @routes.get("/reports")
    def reports(request: Request):
        return archive.report(path, token(request))

    @routes.get("/fulfillment")
    def fulfillment(request: Request, business_date: date | None = None):
        return realtime.fulfillment(path, token(request), business_date)

    @routes.get("/shifts/{shift_id}/export")
    def export_zip(request: Request, shift_id: Id):
        raw = archive.download(path, token(request), shift_id)
        return Response(
            raw,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="peiding-closing-{shift_id}.zip"'
            },
        )

    @routes.post("/receipts")
    async def receipt(request: Request):
        from fastapi.concurrency import run_in_threadpool

        raw = await request.body()
        if len(raw) > 16 * 1024 * 1024:
            raise DomainError("INVALID_INPUT")
        return await run_in_threadpool(archive.import_receipt, path, token(request), raw, erp_trust)

    @routes.post("/addons")
    def addon(request: Request, body: Addon):
        with connection(path, write=True) as db:
            if auth.current(db, token(request))["username"] != "owner":
                raise DomainError("OWNER_REQUIRED")
            if not body.name.strip() or not body.unit_price_minor:
                raise DomainError("INVALID_INPUT")
            params = (body.addon_id, body.version_id, body.name, body.unit_price_minor, body.active)
            old = db.execute(
                "SELECT addon_id,version_id,name,unit_price_minor,active FROM addons WHERE version_id=?",
                (body.version_id,),
            ).fetchone()
            if old and tuple(old) != params:
                raise DomainError("IDEMPOTENCY_CONFLICT")
            if not old:
                db.execute(
                    "INSERT INTO addons(addon_id,version_id,name,unit_price_minor,active) VALUES (?,?,?,?,?)",
                    params,
                )
        return {"saved": True}

    @routes.post("/shifts/open")
    def open_shift(request: Request, body: Opening):
        return station(request, body).open(
            body.command_id, {int(k): v for k, v in body.counts.items()}
        )

    @routes.post("/shifts/count")
    def count(request: Request, body: Counting):
        return station(request, body).count(
            body.command_id, {int(k): v for k, v in body.counts.items()}, pending=body.pending
        )

    @routes.post("/shifts/recount")
    def recount(request: Request, body: Counting):
        return station(request, body).recount(
            body.command_id, {int(k): v for k, v in body.counts.items()}, pending=body.pending
        )

    @routes.post("/shifts/approve")
    def approve_difference(request: Request, body: Difference):
        return station(request, body).approve(
            body.command_id, body.reason, body.password.get_secret_value(), count_id=body.count_id
        )

    @routes.post("/shifts/bank")
    def reconcile_bank(request: Request, body: BankReconciliation):
        return station(request, body).reconcile_bank(
            body.command_id,
            body.actual_minor,
            previous_id=body.previous_id,
            reason=body.reason,
            password=body.password.get_secret_value() if body.password else None,
        )

    @routes.post("/shifts/close")
    def close(request: Request, body: Closing):
        return station(request, body).close(
            body.command_id,
            {int(k): v for k, v in body.counts.items()},
            pending=body.pending,
            exception=body.exception,
            bank_check_id=body.bank_check_id,
            password=body.password.get_secret_value() if body.password else None,
            count_id=body.count_id,
        )

    def record(request, body, **approval):
        shift = station(request, body)
        if body.captured_at:
            try:
                datetime.fromisoformat(body.captured_at)
            except ValueError as exc:
                raise DomainError("INVALID_INPUT") from exc
        if body.method == "bank":
            if not body.bank_observed or not body.bank_suffix or body.tendered_minor is not None:
                raise DomainError("BANK_CONFIRMATION_REQUIRED")
        elif body.tendered_minor is None or body.bank_suffix is not None or body.bank_observed:
            raise DomainError("INVALID_SALE")
        return shift.pay(
            body.command_id,
            body.order_id,
            [line.model_dump() for line in body.lines],
            tendered_minor=body.tendered_minor,
            bank_suffix=body.bank_suffix,
            expected_minor=body.expected_minor,
            captured_at=body.captured_at,
            **approval,
        )

    @routes.post("/payments")
    def pay(request: Request, body: Payment):
        return record(request, body)

    @routes.post("/payments/review")
    def review(request: Request, body: Review):
        if not body.reason.strip():
            raise DomainError("INVALID_INPUT")
        return record(
            request,
            body.original,
            review_reason=body.reason,
            password=body.password.get_secret_value(),
        )

    @routes.post("/payments/check")
    def check(request: Request, body: BankCheck):
        return station(request, body).check_bank(body.order_id, body.bank_suffix, body.amount_minor)

    @routes.post("/progress")
    def progress(request: Request, body: Progress):
        return station(request, body).progress(
            body.command_id,
            body.order_id,
            body.action,
            revision=body.revision,
            item_id=body.item_id,
        )

    @routes.post("/handover")
    def handover(request: Request, body: Order):
        return station(request, body).handover(body.command_id, body.order_id, body.revision)

    @routes.post("/remake")
    def remake(request: Request, body: Remake):
        detail = body.detail.strip()
        if body.reason == "其他" and not detail:
            raise DomainError("REMAKE_DETAIL_REQUIRED")
        reason = f"{body.reason} · {detail}" if detail else body.reason
        return station(request, body).remake(
            body.command_id, body.order_id, body.revision, body.item_ids, reason
        )

    @routes.post("/availability")
    def availability(request: Request, body: SoldOut):
        return station(request, body).availability(body.command_id, body.sku_id, body.unavailable)

    @routes.post("/refunds/quote")
    def quote(request: Request, body: Quote):
        return station(request, body).quote_refund(**body.model_dump(exclude={"shift_id"}))

    @routes.post("/refunds/approve")
    def approve(request: Request, body: Refund):
        return station(request, body).approve_refund(
            **body.model_dump(exclude={"shift_id", "password"}),
            password=body.password.get_secret_value(),
        )

    @routes.post("/refunds/deliver")
    def deliver(request: Request, body: Delivery):
        return station(request, body).deliver_refund(body.command_id, body.order_id, body.refund_id)

    return routes
