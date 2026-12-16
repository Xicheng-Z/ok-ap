"""Read-only role verification. Never log the crops or the UID."""

import re
from hashlib import blake2s
from secrets import token_bytes

_KEY = token_bytes(32)
_UID = re.compile(r"UID\s*[:：]?\s*([0-9]{6,20})", re.ASCII | re.IGNORECASE)


def read_uid_text(rows):
    """Only accept a single confident, explicitly UID-labelled OCR result."""
    if len(rows) != 1:
        return None
    text, score = rows[0]
    if not isinstance(text, str) or type(score) not in (int, float) or not 0.97 <= score <= 1:
        return None
    match = _UID.fullmatch(text.strip())
    return match[1] if match else None


def read_warehouse_uid_crop(crop, recognize):
    """Read a HUD crop already isolated by the warehouse capture caller."""
    import cv2

    if getattr(crop, "ndim", 0) != 3 or crop.shape[2] != 3:
        return None
    height, width = crop.shape[:2]
    if not (8 <= height <= 64 and 40 <= width <= 320) or crop.dtype.name != "uint8":
        return None
    reads = []
    for factor in (3, 4):
        enlarged = cv2.resize(crop, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
        reads.append(read_uid_text(recognize(enlarged)))
    return reads[0] if reads[0] == reads[1] else None


def read_warehouse_uid_frame(frame, recognize, *, warehouse_verified):
    """Use only the UID HUD area in the calibrated 1920x1080 game client."""
    if warehouse_verified is not True or getattr(frame, "shape", None) != (1080, 1920, 3):
        return None
    return read_warehouse_uid_crop(frame[1050:1080, 124:293], recognize)


def role_tag(uid):
    if not isinstance(uid, str) or not re.fullmatch(r"[0-9]{6,20}", uid):
        return None
    return blake2s(uid.encode("ascii"), key=_KEY).digest()


def read_role(frame, recognize):
    # Called only for a confirmed warehouse or its measured modal.
    return role_tag(read_warehouse_uid_frame(frame, recognize, warehouse_verified=True))


def matches_binding(account, bindings, expected):
    # Local profile names never constitute game identity.
    if not account or not expected or not isinstance(bindings, dict):
        return False
    return (
        role_tag(bindings.get(account)) == expected and sum(role_tag(uid) == expected for uid in bindings.values()) == 1
    )


def valid_role_tag(value):
    # role_tag() is an opaque 32-byte, process-local digest, not a UID string.
    return type(value) is bytes and len(value) == 32
