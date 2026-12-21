"""
DATEV export for DATEV Unternehmen online / the tax advisor: invoices, received invoices and cash book entries
as booking data together with the documents exactly as issued or received (DATEV XML-Schnittstelle online).
Account and posting key are left to the tax advisor: they depend on the chart of accounts Schalk does not know.
"""
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from src.controllers.db_controller import DBController, GoBDError
from src.utils import paths
from src.utils.archive import verify_file
from src.utils.calculations import tax_breakdown
from src.utils.datev_xml import (CASH, DESCRIPTION_LENGTH, FOLDER_NAME_LENGTH, PAYABLE, RECEIPT_ONLY, RECEIVABLE, DatevError,
                                 Document, Package, Record, clean_invoice_id, clean_text, valid)
# Document libraries: loaded on first use, they took about a second at start (PEP 810)
lazy from src.utils.einvoice_parser import read_einvoice
lazy from src.utils.invoice_documents import build_invoice_pdf

logger = logging.getLogger(__name__)

# Setting -> name DATEV Unternehmen online suggests for the Rechnungsordner and the Kasse
FOLDERS = {
    "datev_receivable_folder": "Ausgangsrechnungen",
    "datev_payable_folder": "Eingangsrechnungen",
    "datev_cash_name": "Kasse",
}


@dataclass(frozen=True)
class Area:
    """One of the Belegtypen of DATEV Unternehmen online, as the user knows them from uploading by hand."""
    title: str
    document_type: str # name of the records in the history


OUTGOING = Area("Ausgangsrechnungen", "Invoice")
INCOMING = Area("Eingangsrechnungen", "IncomingInvoice")
CASHBOOK = Area("Kasse", "Cashbook")
OTHER = Area("Sonstige", "IncomingInvoice")
BANK = Area("Kontoauszüge (als Sonstige)", "BankStatement")
AREAS = (INCOMING, OUTGOING, CASHBOOK, OTHER, BANK)


@dataclass
class ExportResult:
    exported: dict = field(default_factory=dict) # {area: records}
    skipped: list = field(default_factory=list) # "RE202610001: Betrag 0,00"

    @property
    def count(self) -> int:
        return sum(len(records) for records in self.exported.values())


def _day(value):
    return value.date() if isinstance(value, datetime) else value


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _compact(value) -> str:
    return (value or "").replace(" ", "").upper()


class DatevGenerator:
    def __init__(self, db_controller: DBController):
        self.db_controller = db_controller

    # --- Selection ---
    def candidates(self, area: Area) -> list:
        """Everything of an area that may be handed over: final and not cancelled."""
        c = self.db_controller
        if area == OUTGOING:
            # A cancelled invoice and its Stornorechnung cancel each other out, both are left out
            return [i for i in c.get_invoices() if c.is_finalized(i) and i.status != "Storniert" and not i.cancels_invoice_id]
        if area == CASHBOOK:
            # Like a cancelled invoice: neither the cancelled entry nor its Storno-Gegenbuchung
            cancelled = c.cancelled_cashbook_ids()
            entries = [e for e in c.get_cashbook_entries() if e.finalized_at and not e.is_storno and e.id not in cancelled]
            return sorted(entries, key=lambda e: (_day(e.entry_date), e.receipt_number))
        if area == BANK:
            return c.get_bank_statements(include_cancelled=False)
        return c.get_incoming_invoices("Lieferant" if area == INCOMING else "Sonstige", include_cancelled=False)

    def draft_invoices(self, year: int, month: int) -> list:
        """Invoices of the month still to be finalized: the month is not complete without them."""
        c = self.db_controller
        return [i for i in c.get_invoices() if not c.is_finalized(i) and (i.invoice_date.year, i.invoice_date.month) == (year, month)]

    @staticmethod
    def day_of(area: Area, record):
        column = {OUTGOING: "invoice_date", CASHBOOK: "entry_date", BANK: "end_date"}.get(area, "date")
        return _day(getattr(record, column))

    # --- Export ---
    def export(self, selection: dict, filepath: str) -> ExportResult:
        """
        selection: {area: records}. One ZIP archive for all areas; DATEV sorts the documents itself.
        Writes no file if nothing is left to export. Raises DatevError or OSError if it cannot be written.
        """
        build = {OUTGOING: self._invoice, INCOMING: self._incoming_invoice, CASHBOOK: self._cashbook_entry,
                 OTHER: self._other, BANK: self._bank_statement}
        label = {OUTGOING: lambda r: r.invoice_number, CASHBOOK: lambda r: r.receipt_number,
                 BANK: lambda r: f"Kontoauszug {r.period}"}
        seller = self.db_controller.current_seller()
        package = Package(seller["company_name"] or f"{seller['first_name']} {seller['last_name']}")
        result = ExportResult()
        for area, records in selection.items():
            for record in records:
                try:
                    package.add(build[area](record))
                except (DatevError, GoBDError, OSError) as e:
                    name = label.get(area, lambda r: r.description)(record)
                    logger.warning("Nicht an DATEV übergeben: %s: %s", name, e)
                    result.skipped.append(f"{name}: {e}")
                else:
                    result.exported.setdefault(area, []).append(record)
        if result.exported:
            package.write(filepath)
        return result

    def _folder(self, key: str) -> str:
        return clean_text(self.db_controller.get_setting(key), FOLDER_NAME_LENGTH) or FOLDERS[key]

    @staticmethod
    def _receipt(stored_path: str, stored_hash: str) -> str:
        path = paths.resolve(stored_path)
        if not os.path.isfile(path):
            raise DatevError("Der Beleg fehlt im Archiv")
        if stored_hash and not verify_file(path, stored_hash):
            raise DatevError("Der Beleg im Archiv wurde verändert")
        return path

    # --- Records ---
    def _invoice(self, invoice) -> Document:
        invoice = self.db_controller.get_invoice(invoice.id) # with items
        seller, buyer = self.db_controller.seller_of(invoice), self.db_controller.buyer_of(invoice)
        day = _day(invoice.invoice_date)
        start, end = _day(invoice.delivery_date), _day(invoice.delivery_end_date)
        period = f"Leistung {start:%d.%m.%Y}-{end:%d.%m.%Y}" if end and end != start else ""
        delivered = end or start
        due = _day(self.db_controller.get_due_date(invoice))
        records = []
        for rate, (net, tax) in tax_breakdown(invoice.items, invoice.credit_amount).items():
            title = next(i.title for i in invoice.items if float(i.tax_percent or 0) == rate)
            # The reason for 0 % decides about the account (§ 19, § 13b, innergemeinschaftlich ...)
            information = [invoice.tax_exemption_reason if not rate else "", period]
            records.append(Record(_money(net) + _money(tax), rate, {
                "bookingText": clean_text(title, 60),
                "information": clean_text(", ".join(filter(None, information)), 120),
            }))
        if sum(r.amount for r in records) != _money(invoice.gross_amount):
            raise DatevError("Die Summe der Steuersätze weicht vom Rechnungsbetrag ab")
        abroad = (buyer["country"] or "DE").strip().upper() != "DE"
        return Document(
            RECEIVABLE, self._folder("datev_receivable_folder"), day, f"Rechnung_{invoice.invoice_number}", records,
            {
                "invoiceId": clean_invoice_id(invoice.invoice_number),
                "ownVatId": valid("ownVatId", _compact(seller.get("vat_id"))) if abroad else "",
                "partyId": str(invoice.customer_id), # the Kundennr. printed on the invoice
                # Everything is handed over as paid; without a payment in Schalk as of today
                "paidAt": (_day(invoice.paid_at) or date.today()).isoformat(),
                "vatId": valid("vatId", _compact(buyer["vat_id"])),
                "dueDate": due.isoformat() if due > day else "",
                "customerName": clean_text(buyer["name"], 50),
                "customerCity": clean_text(buyer["city"], 30),
            },
            receipt=build_invoice_pdf(self.db_controller, invoice),
            delivery_date=delivered if delivered <= day else None) # DATEV ignores a later one

    def _cashbook_entry(self, entry) -> Document:
        # The tax rate is not asked for in the cash book, so it is left open
        invoice = self.db_controller.get_invoice_header(entry.invoice_id) if entry.invoice_id else None
        information = [entry.entry_type, f"Zahlung zu Rechnung {invoice.invoice_number}" if invoice else ""]
        return Document(
            CASH, self._folder("datev_cash_name"), _day(entry.entry_date), f"Kasse_{entry.receipt_number}",
            [Record(_money(self.db_controller.cashbook_signed_amount(entry)))],
            {
                "invoiceId": clean_invoice_id(entry.receipt_number),
                "bookingText": clean_text(entry.description, 60) or entry.entry_type,
                "information": clean_text(", ".join(filter(None, information)), 120),
            },
            receipt=self._receipt(entry.attachment_path, entry.attachment_hash) if entry.attachment_path else "")

    def _incoming_invoice(self, invoice) -> Document:
        receipt = self._receipt(invoice.file_path, invoice.file_hash)
        day, amount = _day(invoice.date), _money(invoice.amount)
        data = None
        if invoice.einvoice_format:
            try:
                data = read_einvoice(receipt)
            except Exception:
                logger.exception("E-Rechnung %s konnte nicht gelesen werden", receipt)
        records = [Record(amount)]
        # The amount in Schalk is always in euros (the upload asks for it in another currency), so it goes to DATEV
        # as EUR and an e-invoice in another currency is not split: its amounts per tax rate are not in euros.
        if data and data.currency.upper() == "EUR":
            # Not if a deposit was deducted or the amount was corrected: then the split is up to the tax advisor.
            # Credit notes carry positive amounts in the e-invoice, Schalk stores them as negative.
            total = sum(_money(gross) for gross in data.tax_rates.values())
            if total and abs(total) == abs(amount):
                sign = 1 if total == amount else -1
                records = [Record(sign * _money(gross), rate) for rate, gross in data.tax_rates.items()]
        number = clean_invoice_id(invoice.invoice_number)
        original = clean_text(invoice.invoice_number, 60)
        information = ""
        if not number:
            number, information = f"OHNE-NR-{invoice.id}", "Rechnungsnummer in Schalk nicht erfasst"
        elif number != original:
            information = f"Rechnungsnummer im Original: {original}"
        delivered = data.delivery_date if data else None
        return Document(
            PAYABLE, self._folder("datev_payable_folder"), day, f"Eingangsrechnung_{day:%Y%m%d}_{number}", records,
            {
                "invoiceId": number,
                "bookingText": clean_text(invoice.description, 60),
                "information": clean_text(information, 120),
                # Received invoices are paid when they are uploaded to Schalk. DATEV needs a date for it (shown in
                # Belege online, not passed on to the bookkeeping): the date of the invoice.
                "paidAt": day.isoformat(),
                "vatId": valid("vatId", _compact(data.seller_vat_id)) if data else "",
                "iban": valid("iban", _compact(data.iban)) if data else "",
                "dueDate": data.due_date.isoformat() if data and data.due_date and data.due_date > day else "",
                "supplierName": clean_text(invoice.supplier_name or (data.seller_name if data else ""), 50),
                "supplierCity": clean_text(data.seller_city, 30) if data else "",
            },
            receipt=receipt, delivery_date=delivered if delivered and delivered <= day else None)

    def _other(self, invoice) -> Document:
        return Document(RECEIPT_ONLY, "", _day(invoice.date), f"Sonstige_{_day(invoice.date):%Y%m%d}_{invoice.id}",
                        description=clean_text(invoice.description, DESCRIPTION_LENGTH),
                        receipt=self._receipt(invoice.file_path, invoice.file_hash))

    def _bank_statement(self, statement) -> Document:
        return Document(RECEIPT_ONLY, "", _day(statement.end_date), f"Kontoauszug_{_day(statement.end_date):%Y%m%d}_{statement.id}",
                        description=f"Kontoauszug {statement.period}", receipt=self._receipt(statement.file_path, statement.file_hash))
