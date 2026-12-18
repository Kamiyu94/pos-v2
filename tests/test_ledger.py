import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from pos_v2.contracts import DomainError, event_digest
from pos_v2.db import connection, initialize, uid
from pos_v2.exporter import export_range
from pos_v2.ledger import append, read_events


def test_database_guards(database, tmp_path):
    with connection(database) as db:
        for setting, value in [
            ("journal_mode", "wal"),
            ("synchronous", 2),
            ("foreign_keys", 1),
            ("query_only", 1),
            ("integrity_check", "ok"),
        ]:
            assert db.execute(f"PRAGMA {setting}").fetchone()[0] == value
    other = tmp_path / "other.db"
    with pytest.raises(sqlite3.OperationalError), connection(other):
        pass
    assert not other.exists()
    with closing(sqlite3.connect(other)) as db:
        db.execute("CREATE TABLE unrelated(id)")
    before = other.read_bytes()
    with (
        pytest.raises(DomainError, match="DATABASE_WRONG_APPLICATION"),
        connection(other, write=True),
    ):
        pass
    with pytest.raises(FileExistsError):
        initialize(other, "TEST", "only-test1", "only-test2")
    assert other.read_bytes() == before


def test_rollback_and_replay(database, sale):
    _, events, orders = sale
    command = uid()
    with pytest.raises(RuntimeError, match="interrupt"), connection(database, write=True) as db:
        append(db, command, events)
        raise RuntimeError("interrupt")
    with connection(database, write=True) as db:
        assert read_events(db) == []
        first = append(db, command, events)
        assert [e["event_seq"] for e in first] == [1, 2, 3, 4]
        assert all(e["body_sha256"] == event_digest(e) for e in first)
        assert append(db, command, events) == first
        with pytest.raises(DomainError, match="IDEMPOTENCY_CONFLICT"):
            append(db, command, events[:1])
        with pytest.raises(DomainError, match="EXPORT_BOUNDARY_INSIDE_COMMAND"):
            export_range(db, uid(), orders, end=1)
    with connection(database) as db:
        assert read_events(db) == first


def test_append_only_even_with_replace(database, sale):
    _, events, _ = sale
    with connection(database, write=True) as db:
        first = append(db, uid(), events)
        db.execute("PRAGMA recursive_triggers=OFF")
        for sql in [
            "DELETE FROM events",
            "UPDATE events SET event_seq=33",
            "DELETE FROM commands",
            "UPDATE commands SET last_seq=100",
            "REPLACE INTO events SELECT event_seq,command_id,body_json FROM events",
            "REPLACE INTO commands SELECT * FROM commands",
        ]:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)
        assert read_events(db) == first


def test_caught_duplicate_rolls_back_whole_group(database, sale):
    _, events, _ = sale
    with connection(database, write=True) as db:
        append(db, uid(), events[:2])
        for duplicate in [events[1], dict(events[1], event_id=uid())]:
            with pytest.raises(sqlite3.IntegrityError):
                append(db, uid(), [events[2], duplicate])
        assert db.execute("SELECT count(*) FROM commands").fetchone()[0] == 1
        assert append(db, uid(), events[2:])[0]["event_seq"] == 3


@pytest.mark.parametrize("amount", [1.0, True, 8501, 2**53])
def test_reject_invalid_money(database, sale, amount):
    _, entries, _ = sale
    entries[1]["effects"]["cash_delta_minor"] = amount
    with connection(database, write=True) as db:
        with pytest.raises(DomainError):
            append(db, uid(), entries)
        assert read_events(db) == []


def test_wrong_source(database, sale):
    _, entries, _ = sale
    with (
        connection(database, write=True) as db,
        pytest.raises(DomainError, match="SOURCE_MISMATCH"),
    ):
        append(db, uid(), [dict(entries[0], source_instance_id=uid())])


def test_concurrent_writers(database, sale):
    _, events, _ = sale
    command = uid()

    def write(_):
        with connection(database, write=True) as db:
            return append(db, command, events[:2])

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(write, range(12)))
    with connection(database) as db:
        assert all(row == read_events(db) for row in results)
        assert len(results[0]) == 2


def test_replace_cannot_hide_a_paid_order(database, sale):
    _, entries, _ = sale
    with connection(database, write=True) as db:
        original = append(db, uid(), entries[:2])
        db.execute("PRAGMA recursive_triggers=OFF")
        key = uid()
        db.execute("SAVEPOINT replace_check")
        db.execute("INSERT INTO commands VALUES (?,?,3,3,'TEST')", (key, "irrelevant"))
        for seq in (1, 2):
            with pytest.raises(sqlite3.IntegrityError, match="EVENT_ID_CONFLICT"):
                db.execute(
                    """INSERT OR REPLACE INTO events(event_seq,command_id,body_json)
                    SELECT 3,?,json_set(body_json,'$.event_seq',3,'$.event_id',?,
                    '$.payload.payment_id',?) FROM events WHERE event_seq=?""",
                    (key, uid(), uid(), seq),
                )
        db.execute("ROLLBACK TO replace_check")
        assert read_events(db) == original


def test_unique_revision_constraint(database, sale):
    _, entries, _ = sale
    with connection(database, write=True) as db:
        assert (
            db.execute("""SELECT "unique" FROM pragma_index_list('events')
                           WHERE name='entity_history'""").fetchone()[0]
            == 1
        )
        append(db, uid(), entries[:1])
        with pytest.raises(sqlite3.IntegrityError):
            append(db, uid(), [dict(entries[1], entity_revision=1)])
        assert len(read_events(db)) == 1
