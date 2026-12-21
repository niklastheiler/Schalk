"""DATEV export: checked against DATEV's own schemas and against the rules the schemas cannot express."""
import os
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal
import pytest
from lxml import etree
from einvoice_cases import CASES, DOMESTIC
from receipts import RECEIPT
from src.utils import paths
from src.utils.datev_generator import CASHBOOK, INCOMING, OTHER, OUTGOING, DatevGenerator
from src.utils.datev_xml import (CASH, DatevError, Document, Package, Record, clean_file_name, clean_invoice_id, clean_text,
                                 ledger_xml)

SCHEMAS = os.path.join(os.path.dirname(__file__), "..", "build", "datev_xsd")
DAY = datetime(2026, 11, 2, tzinfo=timezone.utc)
L = "{http://xml.datev.de/bedi/tps/ledger/v060}"
D = "{http://xml.datev.de/bedi/tps/document/v06.0}"
TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
# The Stornorechnung is never exported
EXPORTED_CASES = [name for name in CASES if name != "Stornorechnung"]


@pytest.fixture(scope="module")
def schemas():
    if not os.path.isdir(SCHEMAS) and not os.environ.get("CI"):
        pytest.skip("DATEV-Schemas fehlen: python tools/datev_schemas.py")
    return {name: etree.XMLSchema(etree.parse(os.path.join(SCHEMAS, f"{name}_v060.xsd")))
            for name in ("Document", "Belegverwaltung_online_ledger_import")}


def read(target) -> list:
    """The documents of the package with their booking data and receipts; checks what must fit together."""
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        assert names[0] == "document.xml" and len({n.lower() for n in names}) == len(names)
        assert all(n.isascii() and "/" not in n for n in names)
        contents = {n: archive.read(n) for n in names}
    documents = []
    used = {"document.xml"}
    for node in etree.fromstring(contents["document.xml"]).iter(D + "document"):
        description = [e.text for e in node if e.tag == D + "description"]
        extensions = [e for e in node if e.tag == D + "extension"]
        if node.get("processID") == "1": # into the Posteingang: only without booking data
            receipts = [e.get("name") for e in extensions]
            assert {e.get(TYPE) for e in extensions} == {"File"}
            used.update(receipts)
            documents.append({"type": None, "description": description, "receipts": receipts})
            continue
        ledger, *receipts = extensions
        properties = {p.get("key"): p.get("value") for p in ledger}
        head = etree.fromstring(contents[ledger.get("datafile")])[0]
        records = [{e.tag.removeprefix(L): e.text for e in record} for record in head]
        assert {r.tag.removeprefix(L) for r in head} == {ledger.get(TYPE)}
        for record in records:
            assert head.get("consolidatedDate") == record["date"] and record["date"][:7] == properties["1"]
            assert head.get("consolidatedCurrencyCode") == record["currencyCode"]
            assert head.get("consolidatedInvoiceId") in (None, record.get("invoiceId"))
            assert head.get("consolidatedDeliveryDate") == record.get("deliveryDate")
        assert Decimal(head.get("consolidatedAmount")) == sum(Decimal(r["amount"]) for r in records)
        receipts = [r.get("name") for r in receipts]
        used.update(receipts, [ledger.get("datafile")])
        documents.append({"type": ledger.get(TYPE), "folder": properties["3"], "records": records, "receipts": receipts,
                          "contents": [contents[r] for r in receipts]})
    assert used == set(names) # every file is referenced and every reference exists
    return documents


def check_schemas(target, schemas):
    with zipfile.ZipFile(target) as archive:
        root = etree.fromstring(archive.read("document.xml"))
        schemas["Document"].assertValid(root)
        for extension in root.iter(D + "extension"):
            if extension.get("datafile"):
                schemas["Belegverwaltung_online_ledger_import"].assertValid(
                    etree.fromstring(archive.read(extension.get("datafile"))))


def paid(c, invoice_id, day=DAY):
    c.record_payment(invoice_id, day)
    return c.get_invoice_header(invoice_id)


# --- Invoices ---
@pytest.mark.parametrize("name", EXPORTED_CASES)
def test_invoices_of_every_tax_case(controller, seller, tmp_path, schemas, name):
    c = controller
    invoice = paid(c, CASES[name](c))
    target = str(tmp_path / "datev.zip")
    result = DatevGenerator(c).export({OUTGOING: [invoice]}, target)
    assert [i.id for i in result.exported[OUTGOING]] == [invoice.id] and not result.skipped
    check_schemas(target, schemas)
    (document,) = read(target)
    assert document["type"] == "accountsReceivableLedger" and document["folder"] == "Ausgangsrechnungen"
    assert sum(Decimal(r["amount"]) for r in document["records"]) == Decimal(str(invoice.gross_amount))
    assert document["contents"][0].startswith(b"%PDF")
    rates = [r["tax"] for r in document["records"]]
    assert len(set(rates)) == len(rates)
    for record in document["records"]:
        assert record["invoiceId"] == invoice.invoice_number and record["paidAt"] == "2026-11-02"
        assert record["partyId"] == str(invoice.customer_id)
        assert "accountNo" not in record # the chart of accounts is up to the tax advisor
        if record["tax"] == "0.00":
            assert record["information"] # the reason for 0 %


def test_invoice_fields(controller, seller, tmp_path):
    c = controller
    generator = DatevGenerator(c)
    target = str(tmp_path / "datev.zip")
    invoices = [paid(c, CASES[name](c)) for name in (
        "Standard_19_7_Rabatt_Gutschrift", "Innergemeinschaftliche_Lieferung", "Leistungszeitraum")]
    generator.export({OUTGOING: invoices}, target)
    standard, community, period = read(target)
    assert [r["tax"] for r in standard["records"]] == ["7.00", "19.00"]
    assert [r["bookingText"] for r in standard["records"]] == ["Fachbuch", "Beratung"]
    record = standard["records"][0]
    assert (record["customerName"], record["customerCity"], record["dueDate"]) == ("Kunde AG", "Hamburg", "2026-10-15")
    assert "ownVatId" not in record and "vatId" not in record and record["deliveryDate"] == "2026-10-01"
    assert community["records"][0]["vatId"] == "NL004495445B01" and community["records"][0]["ownVatId"] == "DE100000008"
    assert "innergemeinschaftliche" in community["records"][0]["information"]
    # A delivery after the invoice date would be ignored by DATEV; the period goes to the advisor as text
    assert "deliveryDate" not in period["records"][0]
    assert period["records"][0]["information"] == "Leistung 01.10.2026-14.10.2026"


def test_invoice_over_zero_euros_is_reported_and_the_rest_exported(controller, seller, tmp_path):
    c = controller
    customer_id = c.add_customer(**DOMESTIC)
    item = {"title": "Kulanz", "quantity": 1, "unit_price": 0.0, "tax_percent": 19.0}
    free = c.create_invoice(customer_id, DAY, DAY, [item], status="Offen")
    other = c.create_invoice(customer_id, DAY, DAY, [dict(item, unit_price=10.0)], status="Offen")
    target = str(tmp_path / "datev.zip")
    generator = DatevGenerator(c)
    result = generator.export({OUTGOING: [c.get_invoice_header(free), c.get_invoice_header(other)]}, target)
    assert [i.id for i in result.exported[OUTGOING]] == [other]
    assert result.skipped == [f"{c.get_invoice_header(free).invoice_number}: Betrag 0,00"]
    assert len(read(target)) == 1
    os.remove(target)
    assert not generator.export({OUTGOING: [c.get_invoice_header(free)]}, target).exported
    assert not os.path.exists(target) # no empty file


# --- Cash book ---
def test_cashbook(controller, seller, tmp_path, schemas):
    c = controller
    invoice_id = CASES["Standard_19_7_Rabatt_Gutschrift"](c)
    gross = c.get_invoice_header(invoice_id).gross_amount
    c.set_settings({"datev_cash_name": "Kasse Büro"})
    c.add_cashbook_entry(datetime(2026, 11, 2), gross, "Barzahlung", "A", "Einnahme", 19, invoice_id=invoice_id)
    c.add_cashbook_entry(datetime(2026, 11, 5), 20.0, "Kraftstoff „Super“", "A", "Barentnahme Firma", 19, attachment_source=RECEIPT)
    c.add_cashbook_entry(datetime(2026, 11, 4), 5.5, "Privat", "A", "Barentnahme Privat", 19)
    c.finalize_cashbook()
    target = str(tmp_path / "kasse.zip")
    generator = DatevGenerator(c)
    assert generator.export({CASHBOOK: generator.candidates(CASHBOOK)}, target).count == 3
    check_schemas(target, schemas)
    income, private, company = read(target) # by date
    assert {d["type"] for d in (income, private, company)} == {"cashLedger"} and income["folder"] == "Kasse Büro"
    assert [d["records"][0]["amount"] for d in (income, private, company)] == [f"{gross:.2f}", "-5.50", "-20.00"]
    assert not private["receipts"] and len(company["receipts"]) == len(income["receipts"]) == 1
    number = c.get_invoice_header(invoice_id).invoice_number
    assert income["records"][0]["information"] == f"Einnahme, Zahlung zu Rechnung {number}"
    assert company["records"][0]["bookingText"] == 'Kraftstoff "Super"'
    # Schalk stores 19 % for every entry without asking: that must not reach the tax advisor
    assert all("tax" not in d["records"][0] for d in (income, private, company))


# --- Received invoices ---
def _receive(c, source, amount, **kwargs):
    incoming_id = c.add_incoming_invoice("Lieferant", datetime(2026, 11, 5), amount, kwargs.pop("description", "Material"),
                                         source, **kwargs)
    return c.get_incoming_invoice(incoming_id)


def test_received_pdf(controller, seller, tmp_path, schemas):
    c = controller
    records = [_receive(c, RECEIPT, 119.0, invoice_number="2026.10 / 5_Ä", supplier_name="Łukasz Dvořák – Farben"),
               _receive(c, RECEIPT, -11.9, description="Gutschrift")]
    target = str(tmp_path / "eingang.zip")
    assert DatevGenerator(c).export({INCOMING: records}, target).count == 2
    check_schemas(target, schemas)
    (invoice,), (credit,) = (d["records"] for d in read(target))
    assert invoice["invoiceId"] == "2026-10/5-Ae" and invoice["amount"] == "119.00" and "tax" not in invoice
    assert invoice["information"] == "Rechnungsnummer im Original: 2026.10 / 5_Ä"
    assert invoice["paidAt"] == credit["paidAt"] == "2026-11-05" # everything handed over counts as paid
    assert invoice["supplierName"] == "Lukasz Dvorák - Farben"
    assert credit["invoiceId"] == f"OHNE-NR-{records[1].id}" and credit["amount"] == "-11.90"


def test_received_einvoice_is_split_by_tax_rate(controller, seller, tmp_path, schemas):
    from src.utils.einvoice_parser import read_einvoice
    from src.utils.invoice_documents import build_invoice_pdf, export_xrechnung
    c = controller
    invoice = c.get_invoice(CASES["Standard_19_7_Rabatt_Gutschrift"](c))
    xrechnung = str(tmp_path / "rechnung.xml")
    export_xrechnung(c, invoice, xrechnung)
    storno = c.get_invoice(CASES["Stornorechnung"](c))
    pdf = build_invoice_pdf(c, storno)
    data = read_einvoice(xrechnung)
    assert data.seller_city == "Berlin" and data.delivery_date.isoformat() == "2026-10-01"
    common = {"invoice_number": "R-1", "supplier_name": "Test & Söhne GmbH"}
    records = [
        _receive(c, xrechnung, invoice.gross_amount, einvoice_format=data.format, **common),
        _receive(c, pdf, storno.gross_amount, einvoice_format="ZUGFeRD / Factur-X", **common), # credit note
        _receive(c, xrechnung, 50.0, einvoice_format=data.format, **common), # amount corrected by the user
    ]
    target = str(tmp_path / "eingang.zip")
    assert DatevGenerator(c).export({INCOMING: records}, target).count == 3
    check_schemas(target, schemas)
    documents = read(target)
    full, credit, corrected = (d["records"] for d in documents)
    assert documents[0]["type"] == "accountsPayableLedger" and documents[0]["folder"] == "Eingangsrechnungen"
    assert documents[0]["receipts"][0].endswith(".xml") and documents[1]["receipts"][0].endswith(".pdf")
    assert {r["tax"] for r in full} == {"19.00", "7.00"} and full[0]["iban"] == seller["iban"]
    assert full[0]["vatId"] == "DE100000008" and full[0]["supplierCity"] == "Berlin"
    assert {r["tax"]: r["amount"] for r in credit} == {r["tax"]: f"-{r['amount']}" for r in full}
    assert [r["amount"] for r in corrected] == ["50.00"] and "tax" not in corrected[0]


def test_ubl_tax_breakdown():
    from src.utils.einvoice_parser import parse_einvoice_xml
    subtotal = ("<cac:TaxSubtotal><cbc:TaxableAmount>{}</cbc:TaxableAmount><cbc:TaxAmount>{}</cbc:TaxAmount>"
                "<cac:TaxCategory><cbc:Percent>{}</cbc:Percent></cac:TaxCategory></cac:TaxSubtotal>")
    data = parse_einvoice_xml((
        '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
        'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
        'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"><cbc:ID>1</cbc:ID>'
        "<cac:Delivery><cbc:ActualDeliveryDate>2026-11-01</cbc:ActualDeliveryDate></cac:Delivery><cac:TaxTotal>"
        + subtotal.format("100.00", "19.00", "19") + subtotal.format("10.00", "0.70", "7") + "</cac:TaxTotal></Invoice>").encode())
    assert data.tax_rates == {19.0: 119.0, 7.0: 10.7} and data.delivery_date.isoformat() == "2026-11-01"


def test_missing_receipt_is_not_exported(controller, seller, tmp_path):
    c = controller
    invoice = _receive(c, RECEIPT, 10.0)
    path = paths.resolve(invoice.file_path)
    os.chmod(path, 0o600)
    with open(path, "ab") as f:
        f.write(b"x")
    target = str(tmp_path / "eingang.zip")
    generator = DatevGenerator(c)
    assert generator.export({INCOMING: [invoice]}, target).skipped == ["Material: Der Beleg im Archiv wurde verändert"]
    os.remove(path)
    assert generator.export({INCOMING: [invoice]}, target).skipped == ["Material: Der Beleg fehlt im Archiv"]
    assert not os.path.exists(target)


def test_received_einvoice_in_another_currency(controller, seller, tmp_path, schemas):
    """The amount in Schalk is in euros: it went to DATEV as dollars, split by the dollar amounts of the e-invoice."""
    from src.utils.einvoice_parser import read_einvoice
    from src.utils.invoice_documents import export_xrechnung
    c = controller
    invoice = c.get_invoice(CASES["Standard_19_7_Rabatt_Gutschrift"](c))
    xrechnung = tmp_path / "rechnung.xml"
    export_xrechnung(c, invoice, str(xrechnung))
    xml = xrechnung.read_bytes()
    xrechnung.write_bytes(xml.replace(b">EUR<", b">USD<").replace(b'currencyID="EUR"', b'currencyID="USD"'))
    data = read_einvoice(str(xrechnung))
    assert data.currency == "USD" and len(data.tax_rates) == 2
    # Same number as the e-invoice, as in euros it would be split by tax rate
    record = _receive(c, str(xrechnung), invoice.gross_amount, einvoice_format=data.format)
    target = str(tmp_path / "eingang.zip")
    assert DatevGenerator(c).export({INCOMING: [record]}, target).count == 1
    check_schemas(target, schemas)
    ((only,),) = (d["records"] for d in read(target))
    assert only["currencyCode"] == "EUR" and only["amount"] == f"{invoice.gross_amount:.2f}" and "tax" not in only


def test_receipt_dated_before_1980(controller, seller, tmp_path):
    """ZIP cannot store such a time stamp; older versions archived receipts with the one of the original file."""
    c = controller
    invoice = _receive(c, RECEIPT, 10.0)
    path = paths.resolve(invoice.file_path)
    os.chmod(path, 0o600)
    stamp = datetime(1975, 6, 1).timestamp()
    os.utime(path, (stamp, stamp))
    target = str(tmp_path / "eingang.zip")
    assert DatevGenerator(c).export({INCOMING: [invoice]}, target).count == 1
    assert len(read(target)) == 1


# --- Format ---
def test_text_rules():
    assert clean_text("„Dvořák“ – Œuvre…\nZeile\t2 😀", 60) == '"Dvorák" - OEuvre... Zeile 2'
    assert clean_text("Müller § 13 € ´ ° é", 60) == "Müller § 13 € ´ ° é"
    assert clean_text("a" * 70, 60) == "a" * 60 and clean_text(None, 5) == ""
    assert clean_invoice_id("RE 2026.001") == "RE-2026-001" and clean_invoice_id(" _ ") == ""
    assert clean_invoice_id("4711/AB-1") == "4711/AB-1" and len(clean_invoice_id("9" * 50)) == 36
    assert clean_file_name("Straße 5/ü.PDF") == "Strasse_5_ue.pdf" and clean_file_name("日本.pdf") == "Beleg.pdf"


def _entry(**kwargs) -> Document:
    return Document(CASH, "Kasse", DAY.date(), "Kasse_1", [Record(Decimal("1.00"))],
                    {"bookingText": "Test", **kwargs.pop("fields", {})}, **kwargs)


def test_records_datev_would_refuse():
    with pytest.raises(DatevError, match="Rechnungsnummer"):
        ledger_xml(_entry(fields={"invoiceId": "a b"}), "Firma")
    with pytest.raises(DatevError, match="Belegtext fehlt"):
        ledger_xml(_entry(fields={"bookingText": ""}), "Firma")


def test_package_limits(tmp_path, monkeypatch):
    from src.utils import datev_xml
    package = Package("Firma")
    package.add(_entry(receipt=RECEIPT))
    package.add(_entry(receipt=RECEIPT)) # the same name twice
    target = tmp_path / "x.zip"
    package.write(str(target))
    assert [d["receipts"] for d in read(target)] == [["Kasse_1.pdf"], ["Kasse_1_2.pdf"]]
    target.unlink()
    monkeypatch.setattr(datev_xml, "MAX_PACKAGE_SIZE", 10)
    with pytest.raises(DatevError, match="465 MB"):
        package.write(str(target))
    assert not list(tmp_path.iterdir()) # nothing incomplete is left behind
    monkeypatch.setattr(datev_xml, "MAX_FILE_SIZE", 10)
    with pytest.raises(DatevError, match="20 MB"):
        package.add(_entry(receipt=RECEIPT))


# --- Other receipts ---
def _other(c, **kwargs):
    incoming_id = c.add_incoming_invoice("Sonstige", datetime(2026, 11, 6), 42.0, "Kfz-Steuer Transporter", RECEIPT, **kwargs)
    return c.get_incoming_invoice(incoming_id)


def test_other_receipts(controller, seller, tmp_path, schemas):
    """They are no received invoices: the receipt goes to the Posteingang, without booking data."""
    c = controller
    record = _other(c)
    generator = DatevGenerator(c)
    assert generator.candidates(OTHER) == [record] and not generator.candidates(INCOMING)
    target = str(tmp_path / "sonstige.zip")
    generator.export({OTHER: [record]}, target)
    check_schemas(target, schemas)
    assert read(target) == [{"type": None, "description": ["Kfz-Steuer Transporter"], "receipts": [f"Sonstige_20261106_{record.id}.pdf"]}]


# --- User interface ---
def _everything(c):
    """One receipt of every area, all of November 2026."""
    customer_id = c.add_customer(**DOMESTIC)
    item = {"title": "Arbeit", "quantity": 1, "unit_price": 10.0, "tax_percent": 19.0}
    invoice = paid(c, c.create_invoice(customer_id, DAY, DAY, [item], status="Offen"))
    _receive(c, RECEIPT, 119.0, invoice_number="R1", supplier_name="Farben AG")
    _other(c)
    c.add_cashbook_entry(datetime(2026, 11, 2), 50.0, "Einlage", "A", "Einnahme", 0, attachment_source=RECEIPT)
    c.add_cashbook_entry(datetime(2026, 11, 3), 5.0, "Privat", "A", "Barentnahme Privat", 0)
    c.finalize_cashbook()
    return customer_id, item, invoice


def test_one_export_for_all_areas(window, controller, data_dir, monkeypatch, schemas):
    from src.views import datev_interface, invoice_interface
    c = controller
    customer_id, item, invoice = _everything(c)
    messages = []
    monkeypatch.setattr(datev_interface, "notify_warning", lambda parent, title, text, **k: messages.append(text))
    monkeypatch.setattr(datev_interface, "show_message", lambda parent, title, text: messages.append(text))
    page = window.datev_interface
    window.switchTo(page)
    target = data_dir / "DATEV_2026_11.zip"
    page.export()
    check_schemas(target, schemas)
    assert [d["type"] for d in read(target)] == [
        "accountsPayableLedger", "accountsReceivableLedger", "cashLedger", "cashLedger", None]
    assert len(c.datev_exported()) == 5 and not messages
    assert os.path.normpath(c.get_setting("datev_export_dir")) == str(data_dir) # the folder of Belegtransfer
    assert not page.exportButton.isEnabled() and page.monthCombo.currentText() == "November 2026 (exportiert)"
    # Something was added to the month: only that is exported, next to the first file
    second = c.create_invoice(customer_id, DAY, DAY, [item], status="Offen")
    page.refresh()
    assert page.exportButton.isEnabled() and page.monthCombo.currentText() == "November 2026 (1 neu)"
    page.export()
    (document,) = read(data_dir / "DATEV_2026_11_2.zip")
    assert document["records"][0]["invoiceId"] == c.get_invoice_header(second).invoice_number
    # Everything once more, if the upload failed
    page.againCheck.setChecked(True)
    page.export()
    assert len(read(data_dir / "DATEV_2026_11_3.zip")) == 6 and not page.againCheck.isChecked()
    # Cancelling an invoice the tax advisor already has
    monkeypatch.setattr(invoice_interface, "confirm", lambda *a: True)
    window.invoice_interface.change_status(invoice.id, "Storniert")
    assert len(messages) == 1 and invoice.invoice_number in messages[0]


def test_unpaid_invoice_is_paid_on_the_day_of_the_export(controller, seller, tmp_path):
    c = controller
    item = {"title": "Arbeit", "quantity": 1, "unit_price": 10.0, "tax_percent": 19.0}
    invoice_id = c.create_invoice(c.add_customer(**DOMESTIC), DAY, DAY, [item], status="Offen")
    generator = DatevGenerator(c)
    target = str(tmp_path / "x.zip")
    generator.export({OUTGOING: generator.candidates(OUTGOING)}, target)
    (document,) = read(target)
    assert document["records"][0]["paidAt"] == date.today().isoformat()
    assert c.get_invoice_header(invoice_id).status != "Bezahlt" # only in DATEV, not in Schalk


def test_draft_invoice_blocks_the_whole_month(window, controller, data_dir, monkeypatch):
    from src.views import datev_interface
    c = controller
    customer_id, item, _ = _everything(c)
    c.add_incoming_invoice("Lieferant", datetime(2026, 10, 5), 5.0, "Oktober", RECEIPT)
    draft = c.create_invoice(customer_id, DAY, DAY, [item])
    messages = []
    monkeypatch.setattr(datev_interface, "show_message", lambda parent, title, text: messages.append(text))
    page = window.datev_interface
    page.refresh()
    page.monthCombo.setCurrentIndex(page.monthCombo.findData((2026, 11)))
    page.export()
    assert not (data_dir / "DATEV_2026_11.zip").exists() and not c.datev_exported()
    assert len(messages) == 1 and "02.11.2026" in messages[0]
    # Other months are not affected
    page.monthCombo.setCurrentIndex(page.monthCombo.findData((2026, 10)))
    page.export()
    assert (data_dir / "DATEV_2026_10.zip").exists()
    # Finalized: the month is complete
    c.update_invoice_status(draft, "Offen")
    page.refresh()
    page.monthCombo.setCurrentIndex(page.monthCombo.findData((2026, 11)))
    page.export()
    assert len(read(data_dir / "DATEV_2026_11.zip")) == 6 and len(messages) == 1


def test_datev_tab(window, controller):
    """Counts per area; greyed out without anything to export."""
    c = controller
    page = window.datev_interface
    page.refresh()
    assert page.month() is None and not page.exportButton.isEnabled()
    _everything(c)
    c.add_cashbook_entry(datetime(2026, 11, 4), 5.0, "Entwurf", "A", "Barentnahme Privat", 0)
    page.refresh()
    assert page.month() == (2026, 11) and page.exportButton.isEnabled()
    assert [label.text() for label in page.areaLabels.values()] == [
        "Eingangsrechnungen: 1", "Ausgangsrechnungen: 1", "Kasse: 2", "Sonstige: 1", "Kontoauszüge (als Sonstige): 0"]
    assert not page.againCheck.isVisibleTo(page)
    assert page.hintLabel.isVisibleTo(page) and "1 Kassenbuchung" in page.hintLabel.text()


def test_folder_names_in_the_settings(window, controller):
    settings = window.settings_interface
    settings.load_settings()
    assert settings.edits["datev_payable_folder"].placeholderText() == "Eingangsrechnungen"
    settings.edits["datev_payable_folder"].setText("Wareneingang")
    settings.save_settings()
    generator = DatevGenerator(controller)
    assert generator._folder("datev_payable_folder") == "Wareneingang"
    assert generator._folder("datev_receivable_folder") == "Ausgangsrechnungen"
