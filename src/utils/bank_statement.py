"""
Reads the bookings of an account statement (PDF of the bank, layout of the Sparkasse). The numbers only count if
they add up to the cent: balance at the start + all bookings = balance at the end. A booking that was missed or
misread is thus noticed and the statement has no numbers instead of wrong ones.
"""
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import List, Optional
from pypdf import PdfReader

logger = logging.getLogger(__name__)

_DATE = r"(\d{2}\.\d{2}\.\d{4})"
# 1.234,56 with the sign in front (-32,49) or behind (32,49- / 32,49 S)
_AMOUNT = r"([+-]?)\s?((?:\d{1,3}(?:\.\d{3})+|\d+),\d{2})\s?([+-]|[SH]\b)?(?:\s*(?:EUR|€))?"
# Booking date, sometimes the value date, text, amount (in some layouts on the next line)
_BOOKING = re.compile(rf"^{_DATE}\s+(?:{_DATE}\s+)?(\S.*?)(?:\s+{_AMOUNT})?$")
_AMOUNT_ONLY = re.compile(rf"^{_AMOUNT}$")
_BALANCE = re.compile(r"^(?:(?:alter|neuer|anfangs|end)[- ]?)?(?:kontostand|saldo)\b", re.IGNORECASE)
_BALANCE_AMOUNT = re.compile(rf"(?:^|\s){_AMOUNT}$")
# Possible start of an IBAN (groups of four may be separated by spaces); checked with its length and check digits.
# Lookahead: candidates may overlap, e.g. a word that looks like the start of an IBAN right before the real one.
_IBAN_CANDIDATE = re.compile(r"(?=\b([A-Z]{2})(\d{2})((?: ?[A-Z0-9]){11,30}))")
# Length of the IBAN in the SEPA countries (ISO 13616 registry); accounts in other countries are not recognized
_IBAN_LENGTHS = {
    "AD": 24, "AL": 28, "AT": 20, "BE": 16, "BG": 22, "CH": 21, "CY": 28, "CZ": 24, "DE": 22, "DK": 18, "EE": 20,
    "ES": 24, "FI": 18, "FR": 27, "GB": 22, "GI": 23, "GR": 27, "HR": 21, "HU": 28, "IE": 22, "IS": 26, "IT": 27,
    "LI": 21, "LT": 20, "LU": 20, "LV": 21, "MC": 27, "MD": 24, "ME": 22, "MK": 19, "MT": 31, "NL": 18, "NO": 15,
    "PL": 28, "PT": 25, "RO": 24, "SE": 24, "SI": 19, "SK": 24, "SM": 27, "VA": 22,
}


@dataclass
class Booking:
    day: date
    amount: Decimal # negative: money going out
    text: str = ""


@dataclass
class Statement:
    """Without bookings if the numbers could not be read reliably."""
    account: str = ""
    start: Optional[date] = None
    end: Optional[date] = None
    opening: Decimal = Decimal(0)
    closing: Decimal = Decimal(0)
    bookings: List[Booking] = field(default_factory=list)


def compact_iban(text: str) -> str:
    return re.sub(r"\s", "", text or "").upper()


def valid_iban(iban: str) -> bool:
    """Length (for SEPA countries) and check digits of a compact IBAN (ISO 13616, modulo 97)."""
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", iban or ""):
        return False
    if len(iban) != _IBAN_LENGTHS.get(iban[:2], len(iban)):
        return False
    return int("".join(str(int(c, 36)) for c in iban[4:] + iban[:4])) % 97 == 1


def format_iban(iban: str) -> str:
    """In groups of four, as printed by banks."""
    return " ".join(re.findall(".{1,4}", compact_iban(iban)))


def find_iban(text: str) -> str:
    """The first valid IBAN of a SEPA country in the text (compact), "" if there is none."""
    for match in _IBAN_CANDIDATE.finditer(text):
        length = _IBAN_LENGTHS.get(match.group(1))
        candidate = (match.group(1) + match.group(2) + match.group(3).replace(" ", ""))[:length or 0]
        if length and len(candidate) == length and valid_iban(candidate):
            return candidate
    return ""


def _day(text: str) -> Optional[date]:
    try:
        return datetime.strptime(text, "%d.%m.%Y").date()
    except ValueError:
        return None


def _signed(before: str, digits: str, behind: str) -> Decimal:
    value = Decimal(digits.replace(".", "").replace(",", "."))
    return -value if before == "-" or behind in ("-", "S") else value


def _lines(text: str) -> List[str]:
    text = re.sub(r"[\u2212\u2013]", "-", text.replace("\u00a0", " "))
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def parse_text(text: str, own_iban: str = "") -> Statement:
    """Statement from the text of the PDF; without bookings if they do not add up."""
    bookings: List[Booking] = []
    balances = [] # (day or None, amount, number of bookings before it)
    open_booking = None # its amount follows on one of the next lines
    open_balance = None
    account = ""
    for line in _lines(text):
        if not account and not bookings:
            account = find_iban(line)
        if _BALANCE.match(line):
            open_booking = None
            match = re.search(_DATE, line)
            day = _day(match.group(1)) if match else None
            amount = _BALANCE_AMOUNT.search(line)
            if amount:
                balances.append((day, _signed(*amount.groups()), len(bookings)))
                open_balance = None
            else:
                open_balance = (day,)
            continue
        amount = _AMOUNT_ONLY.match(line)
        if amount and open_balance:
            balances.append((open_balance[0], _signed(*amount.groups()), len(bookings)))
            open_balance = None
            continue
        if amount and open_booking:
            open_booking.amount = _signed(*amount.groups())
            bookings.append(open_booking)
            open_booking = None
            continue
        match = _BOOKING.match(line)
        day = _day(match.group(1)) if match else None
        if day:
            open_balance = None
            booking = Booking(day, Decimal(0), match.group(3))
            if match.group(5):
                booking.amount = _signed(*match.group(4, 5, 6))
                bookings.append(booking)
                open_booking = None
            else:
                open_booking = booking
        elif open_booking:
            open_booking.text += f" {line}"
        elif bookings and (not balances or balances[-1][2] < len(bookings)):
            bookings[-1].text += f" {line}" # purpose, payee
    own = compact_iban(own_iban)
    if own and own in re.sub(r"\s", "", text):
        account = own # not the one of a business partner
    statement = Statement(account=account)
    days = [d for d, *_ in balances if d] + [b.day for b in bookings]
    if days:
        statement.start, statement.end = min(days), max(days)
    if not _adds_up(bookings, balances):
        logger.info("Kontoauszug ohne Zahlen: %d Buchungen, %d Kontostände", len(bookings), len(balances))
        return statement
    first, last = balances[0], balances[-1]
    if bookings[0].day > bookings[-1].day: # newest first
        first, last = last, first
    statement.opening, statement.closing = first[1], last[1]
    if first[0]:
        # "Kontostand am 30.06." is the balance after that day
        statement.start = min(first[0] + timedelta(days=1), *(b.day for b in bookings))
    statement.end = last[0] or statement.end
    statement.bookings = sorted(bookings, key=lambda b: b.day)
    return statement


def _adds_up(bookings: list, balances: list) -> bool:
    """Every balance on the statement must fit the bookings since the one before (several statements in one PDF)."""
    seen, distinct = set(), []
    for day, amount, position in balances:
        if (day, amount) not in seen: # printed again at the top of each page
            seen.add((day, amount))
            distinct.append((amount, position))
    if len(distinct) < 2 or not bookings or distinct[0][1] != 0 or distinct[-1][1] != len(bookings):
        return False
    direction = -1 if bookings[0].day > bookings[-1].day else 1
    return all(amount + direction * sum(b.amount for b in bookings[position:next_position]) == next_amount
               for (amount, position), (next_amount, next_position) in zip(distinct, distinct[1:]))


def read_statement(path: str, own_iban: str = "") -> Statement:
    """Never raises: an unreadable PDF is a statement without numbers."""
    best = Statement()
    try:
        pages = PdfReader(path).pages
        # The order of the text in the PDF or, if that does not add up, its arrangement on the page
        for options in ({}, {"extraction_mode": "layout"}):
            statement = parse_text("\n".join(page.extract_text(**options) or "" for page in pages), own_iban)
            if statement.bookings:
                return statement
            best = best if best.end else statement
    except Exception:
        logger.warning("Kontoauszug %s konnte nicht gelesen werden", path, exc_info=True)
    return best
