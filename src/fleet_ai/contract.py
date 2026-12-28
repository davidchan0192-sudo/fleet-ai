"""The receipt every command prints, and its exit codes."""
import hashlib
import json

SCHEMA_VERSION = "1"
EXIT_CODES = {"usable": 0, "blocked": 2, "error": 1}
FIELDS = ("schema_version", "operation_id", "input_digest", "status", "reason_codes",
          "next_action", "evidence_refs", "delta", "live_receipt")


class InputError(ValueError):
    """The input or settings cannot be used. The shell turns it into an error receipt."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def digest(value):
    """sha256 of bytes, or of any JSON value whatever its key order."""
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                           allow_nan=False).encode()
    return hashlib.sha256(value).hexdigest()


def receipt(operation, input_digest, status, *, reason_codes=(), next_action="",
            evidence_refs=(), delta=None, live_receipt=None):
    """Build a receipt. The same operation on the same input always gets the same operation_id."""
    return check({
        "schema_version": SCHEMA_VERSION,
        "operation_id": f"{operation}-{digest([operation, input_digest])[:16]}",
        "input_digest": input_digest,
        "status": status,
        "reason_codes": sorted(set(reason_codes)),
        "next_action": next_action,
        "evidence_refs": list(evidence_refs),
        "delta": {} if delta is None else delta,
        "live_receipt": live_receipt,
    })


def check(value):
    """Return the receipt, or raise ValueError when it breaks the contract."""
    if not isinstance(value, dict) or set(value) != set(FIELDS):
        raise ValueError("a receipt has exactly these fields: " + ", ".join(FIELDS))
    if value["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {SCHEMA_VERSION!r}")
    if value["status"] not in EXIT_CODES:
        raise ValueError("status must be usable, blocked or error")
    for name in ("operation_id", "input_digest", "next_action"):
        if not isinstance(value[name], str):
            raise ValueError(f"{name} must be text")
    for name in ("reason_codes", "evidence_refs"):
        if not isinstance(value[name], list):
            raise ValueError(f"{name} must be a list")
    if not all(isinstance(code, str) for code in value["reason_codes"]):
        raise ValueError("reason_codes must hold text")
    if not isinstance(value["delta"], dict):
        raise ValueError("delta must be an object")
    if value["live_receipt"] is not None and not isinstance(value["live_receipt"], dict):
        raise ValueError("live_receipt must be null or an object read back from a served page")
    if value["status"] != "usable" and not value["reason_codes"]:
        raise ValueError("a blocked or error receipt needs a reason code")
    json.dumps(value, allow_nan=False)  # raises here, not later, when it cannot be printed
    return value
