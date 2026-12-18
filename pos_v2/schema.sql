CREATE TABLE store (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    id TEXT NOT NULL CHECK (length(id) BETWEEN 1 AND 32 AND id NOT GLOB '*[^A-Z0-9_-]*'),
    source_instance_id TEXT NOT NULL UNIQUE,
    environment TEXT NOT NULL CHECK (environment = 'test')
) STRICT;

CREATE TABLE users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE CHECK (username IN ('owner','worker')),
    password_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
) STRICT;

CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    expires_at INTEGER NOT NULL
) STRICT;

CREATE TABLE commands (
    command_id TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL,
    first_seq INTEGER NOT NULL UNIQUE CHECK(first_seq >= 1),
    last_seq INTEGER NOT NULL CHECK(last_seq >= first_seq),
    committed_at TEXT NOT NULL
) STRICT;

CREATE TABLE events (
    event_seq INTEGER PRIMARY KEY CHECK (event_seq > 0),
    command_id TEXT NOT NULL REFERENCES commands(command_id),
    body_json TEXT NOT NULL CHECK (json_valid(body_json)),
    event_id TEXT GENERATED ALWAYS AS (json_extract(body_json,'$.event_id')) STORED NOT NULL UNIQUE,
    event_type TEXT GENERATED ALWAYS AS (json_extract(body_json,'$.event_type')) STORED NOT NULL,
    entity_id TEXT GENERATED ALWAYS AS (json_extract(body_json,'$.entity_id')) STORED NOT NULL,
    entity_revision INTEGER GENERATED ALWAYS AS (json_extract(body_json,'$.entity_revision')) STORED NOT NULL,
    CHECK (event_seq IS json_extract(body_json,'$.event_seq'))
) STRICT;
CREATE UNIQUE INDEX entity_history ON events(entity_id,entity_revision);
CREATE INDEX command_events ON events(command_id);
CREATE UNIQUE INDEX payment_once ON events(json_extract(body_json,'$.payload.payment_id'))
    WHERE event_type='payment_confirmed';
CREATE UNIQUE INDEX delivery_once ON events(json_extract(body_json,'$.payload.refund_id'))
    WHERE event_type='refund_delivered';

CREATE TRIGGER events_insert BEFORE INSERT ON events BEGIN
    SELECT RAISE(ABORT,'INVALID_EVENT_SEQUENCE')
    WHERE NEW.event_seq <> COALESCE((SELECT max(event_seq) FROM events),0)+1
       OR NOT EXISTS (SELECT 1 FROM commands WHERE command_id=NEW.command_id
                      AND NEW.event_seq BETWEEN first_seq AND last_seq);
    SELECT RAISE(ABORT,'EVENT_ID_CONFLICT')
    WHERE EXISTS (SELECT 1 FROM events WHERE event_id=NEW.event_id)
       OR EXISTS (SELECT 1 FROM events WHERE entity_id=NEW.entity_id AND entity_revision=NEW.entity_revision)
       OR (NEW.event_type='order_placed' AND EXISTS (
            SELECT 1 FROM events WHERE event_type='order_placed' AND entity_id=NEW.entity_id))
       OR (NEW.event_type='payment_confirmed' AND EXISTS (
            SELECT 1 FROM events WHERE event_type='payment_confirmed'
            AND json_extract(body_json,'$.payload.order_id')=json_extract(NEW.body_json,'$.payload.order_id')))
       OR (NEW.event_type='payment_confirmed' AND EXISTS (
            SELECT 1 FROM events WHERE event_type='payment_confirmed'
            AND json_extract(body_json,'$.payload.payment_id')=json_extract(NEW.body_json,'$.payload.payment_id')))
       OR (NEW.event_type='refund_delivered' AND EXISTS (
            SELECT 1 FROM events WHERE event_type='refund_delivered'
            AND json_extract(body_json,'$.payload.refund_id')=json_extract(NEW.body_json,'$.payload.refund_id')));
END;
CREATE TRIGGER commands_insert BEFORE INSERT ON commands BEGIN
    SELECT RAISE(ABORT,'COMMAND_CONFLICT')
    WHERE NEW.first_seq <> COALESCE((SELECT max(last_seq) FROM commands),0)+1
       OR EXISTS (SELECT 1 FROM commands WHERE command_id=NEW.command_id);
END;
CREATE TRIGGER events_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER events_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER commands_update BEFORE UPDATE ON commands BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;
CREATE TRIGGER commands_delete BEFORE DELETE ON commands BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END;

CREATE TABLE menu_imports (
    version INTEGER PRIMARY KEY CHECK(version > 0),
    batch_id TEXT NOT NULL UNIQUE,
    document TEXT NOT NULL CHECK(json_valid(document)),
    receipt TEXT NOT NULL CHECK(json_valid(receipt))
) STRICT;

CREATE TABLE shifts (
    id TEXT PRIMARY KEY,
    cashier_id TEXT NOT NULL,
    business_date TEXT NOT NULL,
    first_seq INTEGER NOT NULL UNIQUE REFERENCES events(event_seq),
    last_seq INTEGER UNIQUE REFERENCES events(event_seq),
    coverage TEXT CHECK(coverage IS NULL OR json_valid(coverage)),
    retained TEXT CHECK(retained IS NULL OR json_valid(retained)),
    CHECK ((last_seq IS NULL) = (retained IS NULL)),
    CHECK ((last_seq IS NULL) = (coverage IS NULL))
) STRICT;
CREATE UNIQUE INDEX one_open_shift ON shifts((1)) WHERE last_seq IS NULL;
CREATE TRIGGER lock_shift BEFORE UPDATE ON shifts WHEN OLD.last_seq IS NOT NULL
BEGIN SELECT RAISE(ABORT,'SHIFT_CLOSED'); END;
CREATE TRIGGER keep_shift BEFORE DELETE ON shifts BEGIN SELECT RAISE(ABORT,'KEEP_SHIFT'); END;

CREATE TABLE quarantined (event_id TEXT PRIMARY KEY, reason TEXT NOT NULL);
CREATE UNIQUE INDEX order_placed_once ON events(entity_id) WHERE event_type='order_placed';
CREATE UNIQUE INDEX order_paid_once ON events(json_extract(body_json,'$.payload.order_id'))
    WHERE event_type='payment_confirmed';

CREATE TABLE bank_checks (
    payment_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES events(event_id),
    actor_id TEXT NOT NULL REFERENCES users(id),
    checked_at TEXT NOT NULL
) STRICT;

CREATE TABLE addons (
    seq INTEGER PRIMARY KEY,
    addon_id TEXT NOT NULL,
    version_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 80),
    unit_price_minor INTEGER NOT NULL CHECK(unit_price_minor BETWEEN 100 AND 100000000000 AND unit_price_minor%100=0),
    active INTEGER NOT NULL CHECK(active IN (0,1))
) STRICT;

CREATE TABLE availability (
    sku_id TEXT PRIMARY KEY,
    unavailable INTEGER NOT NULL CHECK(unavailable IN (0,1)),
    revision INTEGER NOT NULL
) STRICT;

-- ERP events carry sauce IDs only. Keep the label shown at sale even after a new import.
CREATE TABLE ordered_sauces (
    shift_id TEXT NOT NULL REFERENCES shifts(id),
    item_id TEXT NOT NULL,
    sauce_id TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY(shift_id,item_id,sauce_id)
) STRICT;
