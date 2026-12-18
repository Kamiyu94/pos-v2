"""Strict JSON and local-only contract validation for the frozen POS design."""

from hashlib import sha256
import json
from pathlib import Path
import unicodedata

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource


CONTRACTS = Path(__file__).resolve().parents[1] / "docs/pos/v1.3/contracts"


class DomainError(ValueError):
    def __init__(self, code, message=None):
        self.code = code
        super().__init__(message or code)


def _json_value(value, depth=0):
    if depth > 64:
        raise DomainError("JSON_TOO_DEEP")
    if value is None or type(value) is bool:
        return
    if type(value) is int:
        if abs(value) > 2**53 - 1:
            raise DomainError("INTEGER_RANGE")
        return
    if type(value) is str:
        if unicodedata.normalize("NFC", value) != value:
            raise DomainError("TEXT_NOT_NFC")
        try:
            value.encode("utf-8")
        except UnicodeError as exc:
            raise DomainError("INVALID_UNICODE") from exc
        return
    if type(value) is list:
        for item in value:
            _json_value(item, depth + 1)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str or not key.isascii():
                raise DomainError("INVALID_JSON_KEY")
            _json_value(item, depth + 1)
        return
    raise DomainError("JSON_TYPE_UNSUPPORTED")


def canonical(value):
    _json_value(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return sha256(canonical(value)).hexdigest()


def parse_json(raw):
    def pairs(entries):
        result = {}
        for key, value in entries:
            if key in result:
                raise DomainError("DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    def no_constant(_):
        raise DomainError("NONFINITE_JSON_NUMBER")

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=no_constant)
    except DomainError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise DomainError("BAD_JSON") from exc
    _json_value(value)
    return value


def event_digest(event):
    transport = {"event_seq", "synced_at", "body_sha256"}
    return digest({key: value for key, value in event.items() if key not in transport})


class Contracts:
    def __init__(self, path=CONTRACTS):
        self.schemas = {p.name.split(".")[0]: parse_json(p.read_bytes())
                        for p in Path(path).glob("*.schema.json")}
        self.schemas["command"] = parse_json((Path(__file__).parent/"command-1.1.schema.json").read_bytes())
        self.schemas["event"] = parse_json((Path(__file__).parent/"event-1.1.schema.json").read_bytes())
        registry = Registry().with_resources(
            (schema["$id"], Resource.from_contents(schema))
            for schema in self.schemas.values())
        checker = FormatChecker()

        @checker.checks("date-time", raises=(ValueError, TypeError))
        def timestamp(value):
            from datetime import datetime
            return isinstance(value, str) and datetime.fromisoformat(
                value.replace("Z", "+00:00")).tzinfo is not None

        self.validators = {}
        for name, schema in self.schemas.items():
            Draft202012Validator.check_schema(schema)
            self.validators[name] = Draft202012Validator(
                schema, registry=registry, format_checker=checker)

    def validate(self, name, value):
        canonical(value)
        error = next(self.validators[name].iter_errors(value), None)
        if error:
            raise DomainError("SCHEMA_INVALID", "欄位格式或必要內容不符契約")
        return value
