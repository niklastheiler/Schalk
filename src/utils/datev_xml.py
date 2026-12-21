"""
File format "DATEV XML-Schnittstelle online" 6.0: a ZIP archive with the booking data (one ledger XML per
document), the receipts and a document.xml that assigns them to each other. DATEV Unternehmen online creates the
Belegsätze of the Rechnungseingangsbuch, Rechnungsausgangsbuch and Kassenbuch from it.

DATEV's schema files may not be passed on (Nutzungsbedingungen DATEV Developer Portal, E.2.3), so the rules for
the fields are written down here. The tests check the result against the original schemas.
"""
import os
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional
# Only written here, never parsed
import xml.etree.ElementTree as ET  # nosec B405

RECEIVABLE, PAYABLE, CASH = "accountsReceivableLedger", "accountsPayableLedger", "cashLedger"
RECEIPT_ONLY = "" # no booking data: the interface knows none for other receipts ("Sonstige")
DESCRIPTION_LENGTH = 40
GENERATING_SYSTEM = "Schalk"
MAX_FILE_SIZE = 20 * 1024 * 1024 # of one receipt
MAX_PACKAGE_SIZE = 465 * 1024 * 1024
MAX_DOCUMENTS = 4999
FOLDER_NAME_LENGTH = 40
XSI = "http://www.w3.org/2001/XMLSchema-instance"
DOCUMENT_NS = "http://xml.datev.de/bedi/tps/document/v06.0"
LEDGER_NS = "http://xml.datev.de/bedi/tps/ledger/v060"


class DatevError(Exception):
    """A record cannot be handed over (reason in German, shown to the user)."""


# Fields of a Belegsatz in the order DATEV demands: (element, label, pattern the whole value must match)
_DATE = r"\d{4}-\d{2}-\d{2}"
_FIELDS = [
    ("date", "Datum", _DATE),
    ("amount", "Betrag", r"-?([1-9]\d{0,9}|0)\.\d{2}"),
    ("tax", "Steuersatz", r"([1-9]\d|\d)\.\d{2}"),
    ("information", "Nachricht", r".{1,120}"),
    ("currencyCode", "Währung", r"[A-Z]{3}"),
    ("invoiceId", "Rechnungsnummer", r"[a-zA-Z0-9$%&*+\-/]{1,36}"),
    ("bookingText", "Belegtext", r".{1,60}"),
    ("ownVatId", "Eigene USt-IdNr.", r"[0-9a-zA-Z. _]{1,15}"),
    ("partyId", "Kundennummer", r".{1,15}"),
    ("paidAt", "Gezahlt am", _DATE),
    ("vatId", "USt-IdNr.", r"[0-9a-zA-Z. _]{1,15}"),
    ("iban", "IBAN", r"[A-Z]{2}\d\d[A-Za-z0-9]{11,30}"),
    ("dueDate", "Fällig am", _DATE),
    ("deliveryDate", "Leistungsdatum", _DATE),
    ("supplierName", "Lieferant", r".{1,50}"),
    ("supplierCity", "Ort des Lieferanten", r".{1,30}"),
    ("customerName", "Kunde", r".{1,50}"),
    ("customerCity", "Ort des Kunden", r".{1,30}"),
]
PATTERNS = {name: re.compile(pattern) for name, _, pattern in _FIELDS}

# Characters outside the DATEV character set (ASCII, § € ´ °, Latin-1, CJK, Hangul) with a usual replacement
_REPLACEMENTS = str.maketrans({
    "„": '"', "“": '"', "”": '"', "‟": '"', "‚": "'", "‘": "'", "’": "'", "‹": "'", "›": "'",
    "–": "-", "—": "-", "‒": "-", "‑": "-", "‐": "-", "−": "-", "…": "...", "•": "-", "™": "TM",
    "Ł": "L", "ł": "l", "Đ": "D", "đ": "d", "ı": "i", "Œ": "OE", "œ": "oe", "ẞ": "ß", "Ħ": "H", "ħ": "h",
})
_ALLOWED = re.compile(r"[\x20-\x7E€\u00A1-\u00FF\u4E00-\u9FFF\uAC00-\uD7A3]")
_ASCII = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})


def clean_text(text, length: int) -> str:
    """Text in one line with only the characters DATEV accepts (Dvořák -> Dvorák), cut to the allowed length."""
    text = " ".join(unicodedata.normalize("NFC", str(text or "")).translate(_REPLACEMENTS).split())
    characters = []
    for char in text:
        if not _ALLOWED.fullmatch(char):
            char = "".join(c for c in unicodedata.normalize("NFKD", char) if _ALLOWED.fullmatch(c))
        characters.append(char)
    return "".join(characters)[:length].strip()


def clean_invoice_id(number) -> str:
    """Invoice number as DATEV accepts it: no spaces, dots or umlauts (2026.10 / 5 -> 2026-10/5)."""
    text = clean_text(number, 255).translate(_ASCII)
    text = re.sub(r"\s*([/+&-])\s*", r"\1", text)
    return re.sub(r"[^a-zA-Z0-9$%&*+\-/]+", "-", text).strip("-")[:36]


def clean_file_name(name: str) -> str:
    """File names in the package: ASCII only."""
    stem, extension = os.path.splitext(name)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", clean_text(stem, 255).translate(_ASCII)).strip("_")[:100]
    return (stem or "Beleg") + extension.lower()


def valid(name: str, value: str) -> str:
    """The value if DATEV accepts it for an optional field, otherwise '' (the field is left out)."""
    return value if value and PATTERNS[name].fullmatch(value) else ""


@dataclass
class Record:
    """One Belegsatz: gross amount of one tax rate (tax None = not known)."""
    amount: Decimal
    tax: Optional[float] = None
    fields: dict = field(default_factory=dict) # e.g. bookingText, where it differs per rate


@dataclass
class Document:
    """One invoice or cash entry with its receipt (RECEIPT_ONLY: just the receipt)."""
    ledger: str
    folder: str # Rechnungsordner or Kasse in DATEV Unternehmen online
    day: date # of the invoice or the cash entry
    name: str # base of the file names
    records: List[Record] = field(default_factory=list)
    fields: dict = field(default_factory=dict) # common to all records
    description: str = "" # of a receipt without booking data
    receipt: str = "" # path, "" = without receipt
    delivery_date: Optional[date] = None


def _records(document: Document) -> List[dict]:
    result = []
    for record in document.records:
        if not record.amount:
            continue # DATEV refuses 0.00
        values = {
            "date": document.day.isoformat(), "amount": f"{record.amount:.2f}",
            "tax": "" if record.tax is None else f"{record.tax:.2f}", "currencyCode": "EUR",
            "deliveryDate": document.delivery_date.isoformat() if document.delivery_date else "",
            **document.fields, **record.fields,
        }
        values = {name: value for name, value in values.items() if value} # empty elements are refused
        required = {"currencyCode", "bookingText" if document.ledger == CASH else "invoiceId"}
        for name, label, _ in _FIELDS:
            if name in values and not PATTERNS[name].fullmatch(values[name]):
                raise DatevError(f"{label} „{values[name]}“ kann nicht an DATEV übergeben werden")
            if name in required and name not in values:
                raise DatevError(f"{label} fehlt")
        result.append(values)
    if not result:
        raise DatevError("Betrag 0,00")
    return result


def _xml(root) -> bytes:
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def ledger_xml(document: Document, company: str) -> bytes:
    """Booking data of one document. Raises DatevError if DATEV would refuse it."""
    records = _records(document)
    root = ET.Element("LedgerImport", {
        "xmlns": LEDGER_NS, "xmlns:xsi": XSI,
        "xsi:schemaLocation": f"{LEDGER_NS} Belegverwaltung_online_ledger_import_v060.xsd",
        "version": "6.0", "generator_info": clean_text(company, 40) or GENERATING_SYSTEM,
        "generating_system": GENERATING_SYSTEM,
        "xml_data": "Kopie nur zur Verbuchung berechtigt nicht zum Vorsteuerabzug", # fixed text
    })
    # DATEV compares these values with the records
    head = {"consolidatedAmount": f"{sum(Decimal(r['amount']) for r in records):.2f}", "consolidatedDate": records[0]["date"]}
    if document.ledger != CASH:
        head["consolidatedInvoiceId"] = records[0]["invoiceId"]
    head["consolidatedCurrencyCode"] = records[0]["currencyCode"]
    if document.delivery_date:
        head["consolidatedDeliveryDate"] = records[0]["deliveryDate"]
    consolidate = ET.SubElement(root, "consolidate", head)
    for values in records:
        entry = ET.SubElement(consolidate, document.ledger)
        for name, _, _ in _FIELDS:
            if name in values:
                ET.SubElement(entry, name).text = values[name]
    return _xml(root)


def document_xml(documents: list, created: datetime) -> bytes:
    """documents: [(Document, name of the ledger file or '', name of the receipt file or '')]"""
    root = ET.Element("archive", {
        "xmlns": DOCUMENT_NS, "xmlns:xsi": XSI, "xsi:schemaLocation": f"{DOCUMENT_NS} Document_v060.xsd",
        "version": "6.0", "generatingSystem": GENERATING_SYSTEM,
    })
    ET.SubElement(ET.SubElement(root, "header"), "date").text = created.strftime("%Y-%m-%dT%H:%M:%S")
    content = ET.SubElement(root, "content")
    for document, ledger_name, receipt_name in documents:
        if document.ledger == RECEIPT_ONLY:
            # processID 1: into the Posteingang like a receipt uploaded by hand. The type can only be Rechnungseingang
            # or Rechnungsausgang; without one DATEV takes the Belegtyp of the directory in Belegtransfer.
            node = ET.SubElement(content, "document", {"processID": "1"})
            if document.description:
                ET.SubElement(node, "description").text = document.description
        else:
            node = ET.SubElement(content, "document")
            ledger = ET.SubElement(node, "extension", {"xsi:type": document.ledger, "datafile": ledger_name})
            ET.SubElement(ledger, "property", {"key": "1", "value": document.day.strftime("%Y-%m")})
            ET.SubElement(ledger, "property", {"key": "3", "value": document.folder})
        if receipt_name:
            ET.SubElement(node, "extension", {"xsi:type": "File", "name": receipt_name})
    return _xml(root)


class Package:
    """Collects the documents and writes the ZIP archive."""

    def __init__(self, company: str):
        self.company = company
        self.documents = []
        self._files = {} # name -> bytes or source path
        self._names = {"document.xml"}

    def _unique(self, stem: str, extension: str) -> str:
        name = clean_file_name(stem + extension)
        base, extension = os.path.splitext(name)
        number = 2
        while name.lower() in self._names:
            name = f"{base}_{number}{extension}"
            number += 1
        self._names.add(name.lower())
        return name

    def add(self, document: Document):
        """Raises DatevError if the document cannot be handed over; the package stays as it was."""
        ledger = ledger_xml(document, self.company) if document.ledger != RECEIPT_ONLY else None
        if document.receipt and os.path.getsize(document.receipt) > MAX_FILE_SIZE:
            raise DatevError("Der Beleg ist größer als 20 MB")
        receipt_name = ""
        if document.receipt:
            receipt_name = self._unique(document.name, os.path.splitext(document.receipt)[1])
            self._files[receipt_name] = document.receipt
        ledger_name = ""
        if ledger:
            ledger_name = self._unique(f"{document.name}_Daten", ".xml")
            self._files[ledger_name] = ledger
        self.documents.append((document, ledger_name, receipt_name))

    def write(self, target: str):
        if len(self.documents) > MAX_DOCUMENTS:
            raise DatevError(f"DATEV nimmt höchstens {MAX_DOCUMENTS} Belege je Datei an. Bitte einen kürzeren Zeitraum wählen.")
        partial = target + ".part" # an interrupted export leaves no incomplete ZIP behind
        try:
            # strict_timestamps=False: a receipt dated before 1980 must not stop the export
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
                archive.writestr("document.xml", document_xml(self.documents, datetime.now()))
                for name, content in self._files.items():
                    if isinstance(content, bytes):
                        archive.writestr(name, content)
                    else:
                        archive.write(content, name)
            if os.path.getsize(partial) > MAX_PACKAGE_SIZE:
                raise DatevError("Die Datei wäre größer als 465 MB und würde von DATEV abgelehnt. "
                                 "Bitte einen kürzeren Zeitraum wählen.")
            os.replace(partial, target)
        finally:
            if os.path.exists(partial):
                os.remove(partial)
