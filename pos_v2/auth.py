"""Server-side sessions. Owner confirmation applies to one operation in its transaction."""

import hashlib
import hmac
import secrets
import time
from enum import StrEnum

from .contracts import DomainError

ROUNDS = 600_000
LIFETIME = 12 * 3600
COOKIE = "__Host-pos-v2"


class SensitiveAction(StrEnum):
    TRANSFER = "resolve_transfer"
    REFUND = "approve_refund"
    DIFFERENCE = "resolve_difference"
    EXCEPTION = "exception_close"
    KITCHEN_FALLBACK = "kitchen_fallback"
    ACCOUNT = "manage_account"
    CLEAR_MENU = "clear_test_menu"
    MENU_ORDER = "menu_order"
    MENU_VISIBILITY = "menu_visibility"
    INGREDIENT_POLICY = "ingredient_policy"
    DEVICE = "disable_device"
    OFFLINE = "review_offline_payment"


def _derive(password: str, salt: bytes, rounds: int):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds).hex()


def hash_password(password: str):
    if not 8 <= len(password) <= 256 or not password.strip():
        raise DomainError("PASSWORD_INVALID")
    salt = secrets.token_bytes(16)
    return f"pbkdf2-sha256${ROUNDS}${salt.hex()}${_derive(password, salt, ROUNDS)}"


def matches(password: str, encoded: str):
    scheme, rounds, salt, expected = encoded.split("$")
    if scheme != "pbkdf2-sha256" or not password or len(password) > 256:
        return False
    return hmac.compare_digest(_derive(password, bytes.fromhex(salt), int(rounds)), expected)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def login(db, username: str, password: str, previous: str | None):
    user = db.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
    if not user or not matches(password, user["password_hash"]):
        raise DomainError("LOGIN_FAILED")
    token = secrets.token_urlsafe(32)
    timestamp = int(time.time())
    db.execute(
        "DELETE FROM sessions WHERE expires_at<=? OR token_hash=?",
        (timestamp, token_hash(previous or "")),
    )
    db.execute(
        "INSERT INTO sessions VALUES (?,?,?)", (token_hash(token), user["id"], timestamp + LIFETIME)
    )
    return token


def current(db, token: str | None):
    user = db.execute(
        "SELECT users.id,username FROM sessions JOIN users ON users.id=sessions.user_id "
        "WHERE token_hash=? AND expires_at>? AND active=1",
        (token_hash(token or ""), int(time.time())),
    ).fetchone()
    if not user:
        raise DomainError("LOGIN_REQUIRED")
    return dict(user)


def require_owner(db, token: str | None, action: SensitiveAction, password: str | None):
    if not db.in_transaction or not isinstance(action, SensitiveAction):
        raise ValueError("transaction and sensitive action required")
    actor = current(db, token)
    if actor["username"] != "owner":
        raise DomainError("OWNER_REQUIRED")
    row = db.execute("SELECT password_hash FROM users WHERE id=?", (actor["id"],)).fetchone()
    if not password or not matches(password, row[0]):
        raise DomainError("OWNER_CONFIRMATION_FAILED")
    return actor["id"]


def change_password(db, token, owner_password, username, new_password):
    require_owner(db, token, SensitiveAction.ACCOUNT, owner_password)
    target = db.execute("SELECT password_hash FROM users WHERE username=?", (username,)).fetchone()
    if not target:
        raise DomainError("ACCOUNT_UNKNOWN")
    if matches(new_password, target[0]):
        raise DomainError("PASSWORD_UNCHANGED")
    other = db.execute("SELECT password_hash FROM users WHERE username<>?", (username,)).fetchone()
    if matches(new_password, other[0]):
        raise DomainError("PASSWORDS_MUST_DIFFER")
    updated = db.execute(
        "UPDATE users SET password_hash=? WHERE username=?", (hash_password(new_password), username)
    )
    if updated.rowcount != 1:
        raise DomainError("ACCOUNT_UNKNOWN")
    db.execute(
        "DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE username=?)", (username,)
    )
