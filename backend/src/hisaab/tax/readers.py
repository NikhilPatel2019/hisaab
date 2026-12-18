"""Reading a broker's documents: Zerodha Console's tradebook (CSV or XLSX), Zerodha's contract
notes (PDF) and its Tax P&L (XLSX).

Each reader returns hisaab's own shapes and never anything from the file it didn't need: no
client id, no name, no PAN. Every message is fixed text, so nothing from a file leaks into one.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from hisaab.invest.num import dec

SHEET_MIMES = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
ISIN = re.compile(r"\bIN[A-Z0-9]{9}[0-9]\b")


class ReadError(Exception):
    """A document couldn't be read. The message is shown as-is."""


@dataclass
class Trade:
    isin: str | None
    symbol: str
    on: date
    side: str  # BUY | SELL
    quantity: Decimal
    price: Decimal
    trade_id: str
    exchange: str | None = None
    charges: Decimal = Decimal(0)  # brokerage and levies, without STT
    stt: Decimal = Decimal(0)

    @property
    def value(self) -> Decimal:
        return self.quantity * self.price


@dataclass
class TradeFile:
    kind: str  # tradebook | contract_note
    trades: list[Trade]
    warnings: list[str] = field(default_factory=list)
    period_start: date | None = None
    period_end: date | None = None


@dataclass
class PnlSale:
    """One row of a broker's Tax P&L: the units of one buy that one sale used."""

    isin: str | None
    symbol: str
    term: str  # short | long | intraday
    entry: date | None
    exit: date
    quantity: Decimal
    buy_value: Decimal
    sell_value: Decimal
    profit: Decimal


# --- shared helpers ---------------------------------------------------------------------------


def _norm(h: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(h or "").strip().lower()).strip("_")


def parse_date(v: object) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()[:19]
    for fmt in (
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d-%b-%Y",
        "%d %b %Y",
        "%d-%m-%y",
        "%d/%m/%y",
    ):
        try:
            return datetime.strptime(s if " " in fmt or "T" in fmt else s.split(" ")[0], fmt).date()
        except ValueError:
            continue
    return None


def _rows_from_xlsx(data: bytes) -> list[list[list[object]]]:
    """Every sheet's rows, as plain values."""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - zip and XML errors of many kinds
        raise ReadError("This spreadsheet couldn't be opened.") from exc
    out = []
    try:
        for ws in wb.worksheets:
            # Some brokers' files (Zerodha's among them) record a size of A1 for every sheet;
            # read-only mode trusts that and stops after one row unless it's told to look.
            ws.reset_dimensions()
            out.append([list(r) for r in ws.iter_rows(values_only=True)])
    finally:
        wb.close()
    return out


def _rows_from_csv(data: bytes) -> list[list[object]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    return [list(r) for r in csv.reader(io.StringIO(text))]


def is_xlsx(data: bytes) -> bool:
    return data[:4] == b"PK\x03\x04"


def sheet_text(data: bytes, limit: int = 4000) -> str:
    """The first rows of a CSV or XLSX as text, for filing it in the Postbox."""
    try:
        sheets = _rows_from_xlsx(data) if is_xlsx(data) else [_rows_from_csv(data)]
    except (ReadError, csv.Error):
        return ""
    lines: list[str] = []
    for rows in sheets:
        for r in rows[:40]:
            cells = [str(c) for c in r if c not in (None, "")]
            if cells:
                lines.append(" ".join(cells))
    return "\n".join(lines)[:limit]


# --- tradebook --------------------------------------------------------------------------------

_TB_NEEDS = {"trade_date", "trade_type", "quantity", "price"}


def _find_header(rows: list[list[object]], needs: set[str]) -> int | None:
    for i, r in enumerate(rows[:60]):
        names = {_norm(c) for c in r}
        if needs <= names:
            return i
    return None


def read_tradebook(data: bytes) -> TradeFile:
    """Zerodha Console → Reports → Tradebook, equity segment, as CSV or XLSX."""
    sheets = _rows_from_xlsx(data) if is_xlsx(data) else [_rows_from_csv(data)]
    out = TradeFile("tradebook", [])
    found = False
    skipped_segments = 0
    for rows in sheets:
        h = _find_header(rows, _TB_NEEDS)
        if h is None:
            continue
        found = True
        cols = {_norm(c): j for j, c in enumerate(rows[h])}

        def cell(r: list[object], name: str, cols: dict[str, int] = cols) -> object:
            j = cols.get(name)
            return r[j] if j is not None and j < len(r) else None

        for r in rows[h + 1 :]:
            if not any(c not in (None, "") for c in r):
                continue
            segment = str(cell(r, "segment") or "EQ").strip().upper()
            if segment not in ("EQ", "EQUITY", ""):
                skipped_segments += 1
                continue
            on = parse_date(cell(r, "trade_date"))
            side = str(cell(r, "trade_type") or "").strip().upper()
            qty, price = dec(cell(r, "quantity")), dec(cell(r, "price"))
            if on is None or side not in ("BUY", "SELL") or not qty or price is None:
                continue
            isin = str(cell(r, "isin") or "").strip().upper() or None
            trade_id = str(cell(r, "trade_id") or "").strip()
            if trade_id.endswith(".0"):
                trade_id = trade_id[:-2]
            out.trades.append(
                Trade(
                    isin=isin if isin and ISIN.fullmatch(isin) else None,
                    symbol=str(cell(r, "symbol") or "").strip().upper(),
                    on=on,
                    side=side,
                    quantity=abs(qty),
                    price=price,
                    trade_id=trade_id,
                    exchange=(str(cell(r, "exchange") or "").strip().upper() or None),
                )
            )
    if not found:
        raise ReadError("This isn't a tradebook we can read: no Trade Date / Trade Type columns.")
    if skipped_segments:
        out.warnings.append(
            f"{skipped_segments} F&O or other non-equity trades left out: business income, "
            "not capital gains."
        )
    if out.trades:
        out.period_start = min(t.on for t in out.trades)
        out.period_end = max(t.on for t in out.trades)
    return out


# --- contract note ------------------------------------------------------------------------------

# Zerodha's annexure row: order no, time, trade no, time, SYMBOL-EQ/ISIN, B or S, exchange,
# quantity, brokerage per unit, net rate per unit (after brokerage), then the net total.
_TRADE_LINE = re.compile(
    r"^(?P<order>\d{6,20})\s+(?P<otime>\d{1,2}:\d{2}(?::\d{2})?)\s+"
    r"(?P<trade>\d{3,20})\s+(?P<ttime>\d{1,2}:\d{2}(?::\d{2})?)\s+"
    r"(?P<desc>.+?)\s+(?P<side>B|S|BUY|SELL)\s+(?:(?P<ex>NSE|BSE)\s+)?"
    r"(?P<qty>-?[\d,]+(?:\.\d+)?)\s+(?P<brok>-?[\d,]+\.\d+)\s+"
    r"(?P<rate>[\d,]+(?:\.\d+)?)(?:\s|$)",
    re.IGNORECASE,
)
_TRADE_DATE = re.compile(
    r"Trade\s*Date\s*:?\s*(\d{1,2}[/-](?:\d{1,2}|[A-Za-z]{3})[/-]\d{2,4})", re.IGNORECASE
)
_NUM = re.compile(r"\(?-?[\d,]+\.\d+\)?")
# (label pattern, what it is). Each summary line's last number is the net across exchanges.
_CHARGES = (
    (re.compile(r"^Taxable\s+value\s+of\s+Supply", re.I), "charges"),
    (re.compile(r"^Brokerage", re.I), "charges"),
    (re.compile(r"^Exchange\s+transaction\s+charges", re.I), "charges"),
    (re.compile(r"^Clearing\s+charges", re.I), "charges"),
    (re.compile(r"^(?:CGST|SGST|IGST|UTGST)\b", re.I), "charges"),
    (re.compile(r"^SEBI\s+turnover\s+fees?", re.I), "charges"),
    (re.compile(r"^Stamp\s+duty", re.I), "charges"),
    (re.compile(r"^(?:IPFT|Investor\s+Protection)", re.I), "charges"),
    (re.compile(r"^Securities\s+transaction\s+tax", re.I), "stt"),
)


def _num(s: str) -> Decimal:
    neg = s.startswith("(") or s.startswith("-")
    d = dec(s.strip("()-")) or Decimal(0)
    return -d if neg else d


def read_contract_note_lines(lines: list[str]) -> TradeFile:
    """A Zerodha combined equity contract note, as text lines (one per printed row)."""
    out = TradeFile("contract_note", [])
    on: date | None = None
    for ln in lines:
        m = _TRADE_DATE.search(ln)
        if m:
            on = parse_date(m.group(1).replace("/", "-"))
            break
    if on is None:
        raise ReadError("This contract note has no trade date we can read.")
    exchange: str | None = None
    totals = {"charges": Decimal(0), "stt": Decimal(0)}
    seen_brokerage_supply = False
    for i, ln in enumerate(lines):
        text = ln.strip()
        if re.fullmatch(r"(?:NSE|BSE)(?:[\s-]*(?:EQ|Equity|Cash|CM))?", text, re.I):
            exchange = text[:3].upper()
            continue
        m = _TRADE_LINE.match(text)
        if m:
            desc = m.group("desc")
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            isin_m = ISIN.search(desc) or ISIN.search(nxt)
            symbol = re.split(r"[\s/-]", ISIN.sub("", desc).strip(), maxsplit=1)[0].upper()
            ex = m.group("ex").upper() if m.group("ex") else exchange
            side = m.group("side").upper()[0]
            # The net rate includes brokerage; the brokerage is counted in the charges below.
            brok = abs(dec(m.group("brok")) or Decimal(0))
            net = dec(m.group("rate")) or Decimal(0)
            price = net - brok if side == "B" else net + brok
            out.trades.append(
                Trade(
                    isin=isin_m.group(0) if isin_m else None,
                    symbol=symbol,
                    on=on,
                    side="BUY" if side == "B" else "SELL",
                    quantity=abs(dec(m.group("qty")) or Decimal(0)),
                    price=price,
                    trade_id=m.group("trade"),
                    exchange=ex,
                )
            )
            continue
        for pat, what in _CHARGES:
            if pat.search(text):
                nums = _NUM.findall(text)
                if not nums:
                    break
                if pat.pattern.startswith("^Taxable"):
                    seen_brokerage_supply = True
                elif pat.pattern.startswith("^Brokerage") and seen_brokerage_supply:
                    break  # the same brokerage, already counted as the taxable supply
                totals[what] += abs(_num(nums[-1]))
                break
    if not out.trades:
        raise ReadError("No trades found in this contract note.")
    _allocate(out.trades, totals["charges"], "charges")
    _allocate(out.trades, totals["stt"], "stt")
    out.period_start = out.period_end = on
    return out


def _allocate(trades: list[Trade], total: Decimal, attr: str) -> None:
    """Share a note-level total across its trades by value, to the paisa, adding up exactly."""
    if not total:
        return
    whole = sum((t.value for t in trades), Decimal(0))
    left = total
    for i, t in enumerate(trades):
        if i == len(trades) - 1:
            part = left
        else:
            part = (total * t.value / whole).quantize(Decimal("0.01")) if whole else Decimal(0)
        left -= part
        setattr(t, attr, part)


def read_contract_note(data: bytes, password: str = "", *, encrypted: bool = False) -> TradeFile:
    from hisaab.statements.words import ScanError, StatementError, read_pages

    try:
        pages = read_pages(data, password, encrypted=encrypted)
    except ScanError as exc:
        raise ReadError("This contract note is a scan and can't be read.") from exc
    except StatementError as exc:
        raise ReadError(str(exc)) from exc
    lines = [" ".join(w.text for w in line.words) for line in pages.lines]
    return read_contract_note_lines(lines)


# --- Tax P&L ------------------------------------------------------------------------------------

_PNL_NEEDS = {"symbol", "quantity"}


def _section_term(label: str) -> str | None:
    t = label.lower()
    if "intraday" in t or "speculat" in t:
        return "intraday"
    if "short" in t:
        return "short"
    if "long" in t:
        return "long"
    return None


def read_tax_pnl(data: bytes) -> list[PnlSale]:
    """Zerodha Console → Reports → Tax P&L (XLSX): the equity sales, short and long term."""
    if not is_xlsx(data):
        raise ReadError("A Tax P&L is read from its XLSX download.")
    out: list[PnlSale] = []
    found = False
    for rows in _rows_from_xlsx(data):
        term: str | None = None
        cols: dict[str, int] | None = None
        for r in rows:
            cells = [c for c in r if c not in (None, "")]
            if not cells:
                cols = None if term is None else cols
                continue
            if len(cells) <= 2 and isinstance(cells[0], str) and _section_term(cells[0]):
                term, cols = _section_term(cells[0]), None
                continue
            names = {_norm(c) for c in r}
            if names >= _PNL_NEEDS and ({"exit_date", "sell_date"} & names):
                cols = {_norm(c): j for j, c in enumerate(r)}
                found = True
                continue
            if cols is None or term is None:
                continue

            def get(*names: str, r: list[object] = r, cols: dict[str, int] = cols) -> object:
                for n in names:
                    j = cols.get(n)
                    if j is not None and j < len(r) and r[j] not in (None, ""):
                        return r[j]
                return None

            exit_ = parse_date(get("exit_date", "sell_date"))
            qty = dec(get("quantity"))
            if exit_ is None or not qty:
                continue
            isin = str(get("isin") or "").strip().upper()
            out.append(
                PnlSale(
                    isin=isin if ISIN.fullmatch(isin) else None,
                    symbol=str(get("symbol") or "").strip().upper(),
                    term=term,
                    entry=parse_date(get("entry_date", "buy_date")),
                    exit=exit_,
                    quantity=abs(qty),
                    buy_value=dec(get("buy_value")) or Decimal(0),
                    sell_value=dec(get("sell_value")) or Decimal(0),
                    profit=dec(get("profit", "realized_p_l", "realised_p_l")) or Decimal(0),
                )
            )
    if not found:
        raise ReadError("This isn't a Tax P&L we can read: no Symbol / Exit Date columns.")
    return out


def looks_like(text: str) -> str | None:
    """Which broker document a sheet's or PDF's text is: tradebook, contract_note or tax_pnl."""
    t = text.lower()
    if re.search(r"trade[\s_]*date", t) and re.search(r"trade[\s_]*type", t):
        return "tradebook"
    # A contract note has a trade date; other broker mail only mentions contract notes.
    if re.search(r"contract\s+note", t) and re.search(r"trade\s*date", t):
        return "contract_note"
    if re.search(r"tax\s*p\s*&?\s*l|tradewise\s+exits", t) or (
        "exit date" in t and "entry date" in t
    ):
        return "tax_pnl"
    return None
