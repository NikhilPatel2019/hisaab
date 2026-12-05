from __future__ import annotations

import pytest

from hisaab.invest.brokers.totp import TotpError, normalise_seed, totp

# RFC 6238 appendix B, SHA-1: the seed is ASCII "12345678901234567890".
SEED = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


@pytest.mark.parametrize(
    ("at", "code"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_rfc6238_vectors(at: int, code: str) -> None:
    assert totp(SEED, at, digits=8) == code
    assert totp(SEED, at) == code[-6:]


def test_seeds_are_accepted_the_way_brokers_show_them() -> None:
    spaced = "gezd gnbv gy3t qojq gezd gnbv gy3t qojq"
    assert normalise_seed(spaced) == SEED
    link = f"otpauth://totp/Groww:me?secret={SEED.lower()}&issuer=Groww"
    assert totp(link, 59) == totp(SEED, 59)
    with pytest.raises(TotpError):
        normalise_seed("not a seed! 0189")
