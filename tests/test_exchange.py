import csv
import io
import zipfile
from copy import deepcopy
from hashlib import sha256

import pytest
from conftest import ROOT, fixture_data
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jsonschema import Draft202012Validator

from pos_v2 import exporter
from pos_v2.contracts import CONTRACTS, DomainError, event_digest, parse_json
from pos_v2.db import connection, now, uid
from pos_v2.exchange import FILES, MONEY_EFFECTS, validate_package, verify_receipt
from pos_v2.ledger import append, contracts
from pos_v2.test_erp.erp_adapter import ERPAdapter


def test_original_files(legacy):
    original = legacy.source / "docs/pos/v1.3/contracts"
    assert {p.name for p in CONTRACTS.iterdir() if p.is_file()} == {
        p.name for p in original.iterdir() if p.is_file()
    }
    baseline = {
        path: checksum
        for checksum, path in (
            line.split()
            for line in (ROOT / "tests/legacy-bank-baseline.sha256").read_text().splitlines()
        )
    }
    for row in (ROOT / "tests/reference.sha256").read_text().splitlines():
        known, path = row.split()
        other = legacy.source / path.replace("pos_v2/", "peiding_pos/")
        assert sha256((ROOT / path).read_bytes()).hexdigest() == known
        assert sha256(other.read_bytes()).hexdigest() == baseline.get(path, known)


def test_json_contracts():
    for path in CONTRACTS.glob("*.schema.json"):
        Draft202012Validator.check_schema(parse_json(path.read_bytes()))
    for kind in ("command", "event", "promotion"):
        for sample in fixture_data(kind + "-shape-examples"):
            contracts().validate(kind, sample)
    contracts().validate(
        "response",
        {
            "command_id": uid(),
            "entity_id": uid(),
            "revision": 1,
            "event_ids": [uid()],
            "server_time": now(),
            "result": {
                "resource_type": "order",
                "resource_id": uid(),
                "snapshot": fixture_data("data-example")["order_snapshots"][0],
                "task_state": None,
                "download_url": None,
                "warnings": [],
                "replayed": False,
            },
        },
    )
    for raw in ['{"x":1,"x":2}', '{"非ASCII":1}', '{"x":"e\\u0301"}', "[1.0]", "[NaN]"]:
        with pytest.raises(DomainError):
            parse_json(raw)


def check_layout(raw, legacy, monkeypatch):
    """Compare unzipped bytes with equal timestamp and batch, including manifest hashes."""
    package = validate_package(raw)
    m, d, files = package["manifest"], package["data"], package["files"]
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        assert len(z.infolist()) == 8 and set(z.namelist()) == FILES
        assert all(x.compress_type == zipfile.ZIP_STORED for x in z.infolist())
    rows = {entry["path"]: entry["rows"] for entry in m["files"]}
    for name, columns in parse_json((CONTRACTS / "csv-layouts.json").read_bytes())["files"].items():
        content = files[name]
        assert content.startswith(b"\xef\xbb\xbf") and content.endswith(b"\r\n")
        header, *lines = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""))
        assert header == columns and rows[name] == len(lines)
        assert all(len(line) == len(columns) for line in lines)
    events = d["events"]
    report = parse_json(files["reconciliation.json"])
    expected_closings = [
        {
            "closing_id": c["closing_id"],
            "cash_difference_minor": c["difference_minor"],
            "cash_difference_reason": next(
                (v["reason"] for v in c["exceptions"] if v["kind"] == "cash_difference"), None
            ),
            "bank_reconciliation": c["bank_reconciliation"],
        }
        for c in d["closing_snapshots"]
        if "bank_reconciliation" in c
    ]
    assert report.pop("closings", []) == expected_closings
    assert report == {
        "money_unit": "TWD minor (100 = 1 yuan)",
        "event_count": len(events),
        "effects": {k: sum(e["effects"][k] for e in events) for k in MONEY_EFFECTS},
    }
    store = {
        "id": m["store_id"],
        "source_instance_id": m["source_instance_id"],
        "environment": "test",
    }
    monkeypatch.setattr(legacy.exporter, "now", lambda: m["created_at"])
    # Produce a real pre-extension archive for the same sales using the frozen exporter.
    original = deepcopy(d)
    original["events"] = [e for e in original["events"] if e["event_type"] != "bank_reconciled"]
    for seq, e in enumerate(original["events"], m["sequence_from_exclusive"] + 1):
        e["event_seq"] = seq
        e["payload"].pop("bank_reconciliation", None)
        e["body_sha256"] = event_digest(e)
    for c in original["closing_snapshots"]:
        c.pop("bank_reconciliation", None)
    other = legacy.exporter.build_package(
        store,
        m["exported_by_id"],
        original["events"],
        d["order_snapshots"],
        start=m["sequence_from_exclusive"],
        end=m["sequence_from_exclusive"] + len(original["events"]),
        package_type=m["package_type"],
        batch=m["export_batch_id"],
        coverage=m["coverage"],
        campaigns=d["campaign_snapshots"],
        closings=original["closing_snapshots"],
    )
    old = legacy.exchange.validate_package(other)
    assert old == validate_package(other)
    assert old["data"] == original
    legacy.last_package = (other, old)
    expected = dict(old["files"])
    expected["README.txt"] += (
        "補做僅記錄於事件與出餐記錄，remedy_completed 不會自動扣 ERP 庫存，請於盤點時人工核對耗用。\n"
        "含付費加料的訂單請在 ERP 人工核對耗用。\n"
        "data.json 的 order_snapshots[].items[] 保留下單原始快照供 ERP 防竄改核對，"
        "preparation_state 不隨製作進度更新。實際完成與出餐狀態請看 events 與 handover_state。\n"
    ).encode()
    for name in ("README.txt", "orders.csv", "order_items.csv", "payments_refunds.csv"):
        assert expected[name] == files[name]

    def cash_rows(parts):
        return list(csv.reader(io.StringIO(parts["cash_and_closings.csv"].decode("utf-8-sig"))))

    base, extended = cash_rows(expected), cash_rows(files)
    assert extended[0][:-6] == base[0]
    for left, right in zip(base[1:], extended[1:], strict=True):
        # One new bank-check event shifts the final sequence number.
        if left[1] == "closing_recorded":
            left[3] = str(int(left[3]) + len(events) - len(original["events"]))
        assert left == right[:-6]
    assert {
        k: v for k, v in m.items() if k not in ("files", "sequence_to_inclusive", "closure_refs")
    } == {
        k: v
        for k, v in old["manifest"].items()
        if k not in ("files", "sequence_to_inclusive", "closure_refs")
    }
    assert m["sequence_to_inclusive"] == m["sequence_from_exclusive"] + len(events)
    assert [r["cutoff_sequence"] for r in m["closure_refs"]] == [
        e["event_seq"] for e in events if e["event_type"] == "closing_recorded"
    ]
    assert all(
        entry["rows"] == 1
        for entry in m["files"]
        if entry["path"] in ("README.txt", "reconciliation.json")
    )
    return package


def check_adapter(raw, package, adapter, tmp_path, legacy):
    if adapter is legacy.adapter and any(
        "bank_reconciliation" in c for c in package["data"]["closing_snapshots"]
    ):
        old_raw, old = legacy.last_package
        old_preview = check_adapter(old_raw, old, adapter, tmp_path / "old", legacy)
        new_preview = check_adapter(raw, package, ERPAdapter, tmp_path / "extended", legacy)
        assert old_preview["totals"] == new_preview["totals"]
        return new_preview
    m = package["manifest"]
    store = {
        "id": m["store_id"],
        "source_instance_id": m["source_instance_id"],
        "environment": "test",
    }
    items = [
        {
            "sku_id": i["sku_id"],
            "version_id": i["catalog_version_id"],
            "operating_quantities": i["operating_quantities"],
        }
        for order in package["data"]["order_snapshots"]
        for i in order["items"]
    ]
    key = Ed25519PrivateKey.generate()
    db = adapter(tmp_path / "test-adapter.db", key)
    db.configure_test_source(store, {"items": items, "addons": []}, cutover_date="2020-01-01")
    preview = db.preview(raw)
    assert preview["created"] == len(package["data"]["events"]) and preview["pending"] == 0
    assert all(total == 0 for total in db.totals().values())
    with pytest.raises(ValueError, match="PREVIEW_STALE"):
        db.commit(raw, "bad-fingerprint")
    receipt = db.commit(raw, preview["fingerprint"])
    assert db.totals() == preview["totals"]
    assert db.commit(raw, preview["fingerprint"]) == receipt
    identity = db.identity()
    args = (key.public_key(), package, identity["key_id"], identity["instance_id"])
    for verify in (legacy.exchange.verify_receipt, verify_receipt):
        assert verify(receipt, *args)["financial_state"] == "posted"
        assert verify(receipt, *args)["source_received"]
        with pytest.raises(ValueError, match="RECEIPT_SIGNATURE_INVALID"):
            verify(dict(receipt, committed_at="2025-01-01T00:00:00Z"), *args)
        with pytest.raises(ValueError, match="RECEIPT_IDENTITY_MISMATCH"):
            verify(receipt, *args[:-1], uid())
    return preview


@pytest.mark.parametrize("method", ["cash", "bank"])
def test_sale_refund_and_posting(database, sale, legacy, tmp_path, monkeypatch, method):
    _, entries, orders = sale
    if method == "bank":
        orders[0]["payment_method"] = "bank"
        entries[0]["payload"]["order"]["payment_method"] = "bank"
        payment = entries[1]
        payment["payload"]["movement"]["account"] = "bank"
        payment["payload"].update(
            bank_observed_at=payment["occurred_at"],
            bank_suffix="00123",
            tendered_minor=None,
            change_minor=None,
        )
        payment["effects"].update(bank_delta_minor=8500, cash_delta_minor=0)
    with connection(database, write=True) as db:
        append(db, uid(), entries)
    with connection(database) as db:
        raw = exporter.export_range(db, uid(), orders, package_type="adjustment")
    package = check_layout(raw, legacy, monkeypatch)
    assert package["manifest"]["coverage"]["complete"] is False
    if method == "bank":
        assert b"'00123" in package["files"]["payments_refunds.csv"]
    preview = check_adapter(raw, package, legacy.adapter, tmp_path / "original", legacy)
    local = check_adapter(raw, package, ERPAdapter, tmp_path / "local", legacy)
    assert preview["totals"] == local["totals"]
    assert preview["totals"]["cash_delta_minor"] == (-8500 if method == "bank" else 0)
    assert preview["totals"]["revenue_delta_minor"] == 0


def test_tampering_and_test_boundary(sale):
    store, _, orders = sale
    events = fixture_data("data-example")["events"]
    store["source_instance_id"] = events[0]["source_instance_id"]
    with pytest.raises(DomainError, match="TEST_ONLY"):
        exporter.build_package(dict(store, environment="production"), uid(), events, orders)
    tampered = deepcopy(events)
    tampered[0]["payload"]["order"]["items"][0]["name"] = "改寫"
    with pytest.raises(DomainError, match="EVENT_HASH_MISMATCH"):
        exporter.build_package(store, uid(), tampered, orders)
    with pytest.raises(DomainError, match="EVENT_SEQUENCE_GAP"):
        exporter.build_package(store, uid(), events[1:], orders)
    raw = exporter.build_package(store, uid(), events, orders)
    parts = validate_package(raw)["files"]
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        for name, content in parts.items():
            z.writestr(name, content + b"x" if name == "orders.csv" else content)
    with pytest.raises(DomainError, match="FILE_HASH_MISMATCH"):
        validate_package(output.getvalue())


@pytest.mark.parametrize(
    "coverage",
    [
        None,
        {"complete": True, "unresolved_ids": [], "devices": []},
        {"complete": True, "unresolved_ids": [uid()]},
        {
            "complete": True,
            "unresolved_ids": [],
            "devices": [{"pending_count": None, "last_seen_at": now(), "status": "online"}],
        },
    ],
)
def test_cannot_export_unknown_coverage_as_complete(coverage):
    with pytest.raises(DomainError, match="COVERAGE_INCOMPLETE"):
        exporter.build_package(
            {"environment": "test"}, uid(), [], [], package_type="closing", coverage=coverage
        )
