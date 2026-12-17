"""The nightly `tax` step, also run when broker documents or a CAS arrive: read new broker
documents, rebuild the lots and gains, run the checks."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from hisaab.docs.vault import Vault
from hisaab.secretstore import SecretBox
from hisaab.tax import checks, lots, trades


@dataclass
class Refresh:
    trades: trades.Summary
    sales: int
    mismatches: int
    sip_flags: int

    def text(self) -> str:
        parts = []
        if self.trades.read:
            parts.append(self.trades.text())
        parts.append(f"{self.sales} lots sold")
        if self.mismatches:
            parts.append(f"{self.mismatches} holdings don't add up")
        if self.sip_flags:
            parts.append(f"{self.sip_flags} SIP debits without units")
        return " · ".join(parts)

    @property
    def needs_you(self) -> bool:
        return bool(self.mismatches or self.sip_flags or self.trades.waiting)


def refresh(session: Session, vault: Vault | None, box: SecretBox | None) -> Refresh:
    summary = trades.Summary()
    if vault is not None:
        summary = trades.import_pending(session, vault, box)
    res = lots.rebuild(session)
    c = checks.run(session, res)
    return Refresh(summary, len(res.closed), len(c.mismatches), len(c.sip_flags))


def rebuild_only(session: Session) -> None:
    """After a change that doesn't need any document read (a tax class you set)."""
    res = lots.rebuild(session)
    checks.run(session, res)
