"""Time-based one-time passwords (RFC 6238), so hisaab can make a broker's daily token itself.

Standard library only: a TOTP is an HMAC of a counter, nothing more.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import struct
import time


class TotpError(ValueError):
    pass


def normalise_seed(seed: str) -> str:
    """Accept the seed as brokers show it: spaced, lower-case, or as an otpauth:// link."""
    seed = seed.strip()
    m = re.search(r"[?&]secret=([^&]+)", seed)
    if seed.lower().startswith("otpauth://") and m:
        seed = m.group(1)
    seed = re.sub(r"[\s-]", "", seed).upper().rstrip("=")
    if not seed or not re.fullmatch(r"[A-Z2-7]+", seed):
        raise TotpError("That TOTP key should be letters A–Z and digits 2–7.")
    return seed


def _key(seed: str) -> bytes:
    s = normalise_seed(seed)
    try:
        return base64.b32decode(s + "=" * (-len(s) % 8))
    except (binascii.Error, ValueError) as exc:
        raise TotpError("That TOTP key couldn't be read.") from exc


def hotp(key: bytes, counter: int, digits: int = 6) -> str:
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    code = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % 10**digits).zfill(digits)


def totp(seed: str, at: float | None = None, *, digits: int = 6, step: int = 30) -> str:
    now = time.time() if at is None else at
    return hotp(_key(seed), int(now // step), digits)
