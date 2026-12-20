import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from pos_v2.contracts import parse_json
from pos_v2.db import connection, initialize

ROOT = Path(__file__).resolve().parents[1]
OWNER = "店主用合成密碼123"
WORKER = "廚房用合成密碼456"


def fixture_data(name):
    return parse_json((ROOT / "tests" / "fixtures" / f"{name}.json").read_bytes())


def pytest_addoption(parser):
    parser.addoption(
        "--legacy-source", type=Path, help="Read original POS source/ for cross-checks"
    )


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "isolated POS" / "test.sqlite3"
    initialize(path, "TEST_STORE", OWNER, WORKER)
    return path


@pytest.fixture
def sale(database):
    data = fixture_data("data-example")
    with connection(database) as db:
        store = dict(db.execute("SELECT * FROM store").fetchone())
    for entry in data["events"]:
        entry.pop("event_seq")
        entry.pop("body_sha256")
        entry["source_instance_id"] = store["source_instance_id"]
    return store, data["events"], data["order_snapshots"]


@pytest.fixture
def legacy(monkeypatch, tmp_path, request):
    """Load the original modules in place, suppressing even __pycache__ writes."""
    import sys
    from types import SimpleNamespace

    source = request.config.getoption("--legacy-source")
    if not source:
        source = ROOT.parent / "output" / "pos-delivery-094-r2-winfix2-20261218" / "repo" / "source"
    elif not source.is_absolute():
        # Earlier fixtures may already have changed into a temporary database directory.
        source = request.config.invocation_params.dir / source
    source = source.resolve()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.syspath_prepend(str(source))
    from peiding_pos import erp_adapter, exchange, exporter

    for module in (exchange, exporter, erp_adapter):
        assert Path(module.__file__).resolve().parent == source / "peiding_pos"
    return SimpleNamespace(
        source=source, exchange=exchange, exporter=exporter, adapter=erp_adapter.ERPAdapter
    )


@pytest.fixture
def erp(tmp_path, monkeypatch):
    return synthetic_erp(tmp_path, monkeypatch)


def synthetic_erp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.syspath_prepend(str(ROOT.parent))
    from peiding import menu, pos_package
    from peiding.auth import Auth
    from peiding.db import Database
    from peiding.service import ERP

    for mod in (menu, pos_package):
        assert Path(mod.__file__).resolve().parent == ROOT.parent / "peiding"
    database = Database(tmp_path / "synthetic-erp.sqlite3")
    admin = Auth(database).create("synthetic", "測試店主", "synthetic-erp-pass", setup=True)["id"]
    service = ERP(database)
    ingredient = service.save_menu_reference(
        admin, {"kind": "ingredient", "name": "測試麵線", "unit": "克"}
    )["data"]
    sauce = service.save_menu_reference(
        admin,
        {"kind": "sauce", "name": "測試辣醬", "unit": "酌量", "quantity_mode": "discretionary"},
    )["data"]
    category = service.menu_reference(admin)["categories"][0]
    product = service.save_menu(
        admin,
        {
            "name": "合成麵線",
            "category_id": category["id"],
            "status": "published",
            "sauce_policy": "allow_pending",
            "variants": [
                {
                    "name": "小",
                    "price": "65.00",
                    "status": "published",
                    "ingredients": [{"id": ingredient["id"], "minimum": "6", "maximum": "8"}],
                    "sauces": [{"id": sauce["id"], "allow_omit": True, "allow_extra": True}],
                },
                {
                    "name": "大",
                    "price": "85",
                    "status": "published",
                    "ingredients": [{"id": ingredient["id"], "quantity": "10"}],
                    "sauces": [{"id": sauce["id"], "allow_omit": False, "allow_extra": True}],
                },
                {"name": "研發", "price": None, "status": "draft", "route": "cashier_drink"},
            ],
        },
    )
    doc = service.export_menu(admin)
    return SimpleNamespace(
        service=service,
        admin=admin,
        package=pos_package,
        product=product,
        doc=doc,
        variants=product["variants"],
    )
