"""Vehicle data (plate, type/model, VIN, registration date, insurance number) on invoices and quotes."""
from datetime import date, datetime, timedelta, timezone
import pytest
from test_invoices import _customer, _pdf_text
from src.utils.vehicle import VEHICLE_FIELDS, clean_vehicle, vehicle_text

DAY = datetime(2026, 11, 2, tzinfo=timezone.utc)
ITEMS = [{"title": "Inspektion", "quantity": 1, "unit_price": 189.0, "tax_percent": 19.0}]
VEHICLE = dict(vehicle_plate="hh-ab 1234", vehicle_model="VW Golf VII 1.6 TDI", vehicle_vin="wvwzzz1kz aw000001",
               vehicle_registration="1.3.2019", vehicle_insurance="VS-123456789")
CLEAN = {"vehicle_plate": "HH-AB 1234", "vehicle_model": "VW Golf VII 1.6 TDI", "vehicle_vin": "WVWZZZ1KZAW000001",
         "vehicle_registration": "01.03.2019", "vehicle_insurance": "VS-123456789"}


def test_fields_and_labels():
    assert [spec.label for spec in VEHICLE_FIELDS.values()] == [
        "Kennzeichen", "Typ/Modell", "Fahrzeug-Ident-Nr.", "Zulassungsdatum", "Versicherungsnummer"]


def test_values_are_cleaned_and_checked():
    assert clean_vehicle(VEHICLE) == CLEAN
    assert clean_vehicle({}) == dict.fromkeys(CLEAN, "")
    tomorrow = f"{date.today() + timedelta(days=1):%d.%m.%Y}"
    for bad in ({"vehicle_vin": "WVW-ZZZ"}, {"vehicle_vin": "W" * 18}, {"vehicle_registration": "2019"},
                {"vehicle_registration": "31.02.2019"}, {"vehicle_registration": tomorrow}):
        with pytest.raises(ValueError):
            clean_vehicle(bad)


def test_invoice_keeps_and_seals_the_vehicle(controller, seller):
    from src.models.database import Invoice
    c = controller
    invoice_id = c.create_invoice(_customer(c), DAY, DAY, ITEMS, **VEHICLE)
    invoice = c.get_invoice(invoice_id)
    assert {field: getattr(invoice, field) for field in CLEAN} == CLEAN
    # Editing a draft changes the vehicle, an empty field is removed
    c.update_invoice(invoice_id, invoice.customer_id, DAY, DAY, ITEMS, **dict(VEHICLE, vehicle_model=""))
    assert c.get_invoice(invoice_id).vehicle_model is None
    c.update_invoice(invoice_id, invoice.customer_id, DAY, DAY, ITEMS, status="Offen", **VEHICLE)
    assert c.verify_integrity(check_files=False) == []
    # The vehicle is part of the sealed invoice
    with c.get_session() as session:
        session.query(Invoice).filter(Invoice.id == invoice_id).update({"vehicle_vin": "WVWZZZ1KZAW000002"})
        session.commit()
    assert any("verändert" in p for p in c.verify_integrity(check_files=False))


def test_hash_payload_holds_only_filled_fields(controller, seller):
    """Invoices without vehicle keep their hash; a vehicle field added later changes no sealed payload."""
    import json
    c = controller
    plain = c.get_invoice(c.create_invoice(_customer(c), DAY, DAY, ITEMS, status="Offen"))
    assert "vehicle" not in json.loads(c._invoice_hash_payload(plain, plain.items))
    with_plate = c.get_invoice(c.create_invoice(_customer(c), DAY, DAY, ITEMS, status="Offen",
                                                vehicle_plate="HH-AB 1234"))
    assert json.loads(c._invoice_hash_payload(with_plate, with_plate.items))["vehicle"] == {"vehicle_plate": "HH-AB 1234"}


def test_invoices_sealed_with_year_and_mileage_stay_valid(controller, seller):
    """Version 1.5 asked for year of manufacture and mileage: invoices sealed with them keep their hash."""
    from src.models.database import Invoice
    c = controller
    invoice_id = c.create_invoice(_customer(c), DAY, DAY, ITEMS, vehicle_plate="HH-AB 1234")
    with c.get_session() as session: # as entered with 1.5, before finalizing
        session.query(Invoice).filter(Invoice.id == invoice_id).update({"vehicle_year": "2019", "vehicle_mileage": "123456"})
        session.commit()
    c.update_invoice_status(invoice_id, "Offen")
    assert c.verify_integrity(check_files=False) == []
    storno = c.get_invoice(c.cancel_invoice(invoice_id))
    assert (storno.vehicle_year, storno.vehicle_mileage) == ("2019", "123456")
    assert c.verify_integrity(check_files=False) == []
    with c.get_session() as session:
        session.query(Invoice).filter(Invoice.id == invoice_id).update({"vehicle_mileage": "99"})
        session.commit()
    assert any("verändert" in p for p in c.verify_integrity(check_files=False))


def test_storno_and_quote_carry_the_vehicle(controller, seller):
    c = controller
    customer_id = _customer(c)
    original = c.create_invoice(customer_id, DAY, DAY, ITEMS, status="Offen", **VEHICLE)
    storno = c.get_invoice(c.cancel_invoice(original))
    assert {field: getattr(storno, field) for field in CLEAN} == CLEAN
    assert c.verify_integrity(check_files=False) == []

    quote_id = c.create_quote(customer_id, DAY, ITEMS, **VEHICLE)
    assert c.get_quote(quote_id).vehicle_model == "VW Golf VII 1.6 TDI"
    c.update_quote(quote_id, customer_id, DAY, ITEMS, **dict(VEHICLE, vehicle_insurance="VS-999"))
    assert c.get_quote(quote_id).vehicle_insurance == "VS-999"
    invoice = c.get_invoice(c.create_invoice_from_quote(quote_id))
    assert (invoice.vehicle_vin, invoice.vehicle_insurance) == ("WVWZZZ1KZAW000001", "VS-999")


def test_pdfs_show_the_vehicle(controller, seller, tmp_path):
    from src.utils.invoice_documents import build_invoice_pdf
    from src.utils.pdf_generator import PDFGenerator
    c = controller
    customer_id = _customer(c)
    invoice = c.get_invoice(c.create_invoice(customer_id, DAY, DAY, ITEMS, status="Offen", **VEHICLE))
    text = _pdf_text(build_invoice_pdf(c, invoice))
    for value in ("Kennzeichen", "HH-AB 1234", "Typ/Modell", "VW Golf VII 1.6 TDI", "Fahrzeug-Ident-Nr.",
                  "WVWZZZ1KZAW000001", "Zulassungsdatum", "01.03.2019", "Versicherungsnummer", "VS-123456789"):
        assert value in text, value
    quote_path = tmp_path / "angebot.pdf"
    PDFGenerator(c).generate_quote_pdf(c.get_quote(c.create_quote(customer_id, DAY, ITEMS, **VEHICLE)), str(quote_path))
    assert "WVWZZZ1KZAW000001" in _pdf_text(quote_path)
    # Without vehicle data no empty box (a draft preview is enough)
    plain = c.get_invoice(c.create_invoice(customer_id, DAY, DAY, ITEMS))
    assert "Kennzeichen" not in _pdf_text(build_invoice_pdf(c, plain))


def test_einvoice_carries_the_vehicle_as_note(controller, seller):
    """The official rules check the note in the compliance case Werkstatt_Fahrzeugdaten (einvoice_cases.py)."""
    from src.utils.zugferd_generator import build_cii_xml
    c = controller
    invoice = c.get_invoice(c.create_invoice(_customer(c), DAY, DAY, ITEMS, status="Offen", **VEHICLE))
    assert vehicle_text(invoice) == (
        "Fahrzeug: Kennzeichen HH-AB 1234, Typ/Modell VW Golf VII 1.6 TDI, Fahrzeug-Ident-Nr. WVWZZZ1KZAW000001, "
        "Zulassungsdatum 01.03.2019, Versicherungsnummer VS-123456789")
    for profile in ("en16931", "xrechnung"):
        assert vehicle_text(invoice).encode() in build_cii_xml(invoice, c, profile)


def test_editor_row_saves_loads_and_locks(window, controller, qapp):
    c = controller
    invoices = window.invoice_interface
    window.switchTo(invoices)
    editor = invoices.editor
    invoices.show_editor()
    assert list(editor.vehicleEdits) == list(CLEAN)
    editor.companyEdit.setText("Autohaus Kunde")
    editor.addressEdit.setText("Weg 2")
    editor.postalCodeEdit.setText("20095")
    editor.cityEdit.setText("Hamburg")
    editor.add_item_row()
    editor.table.cellWidget(0, 0).setText("Inspektion")
    editor.table.cellWidget(0, 3).setText("189,00")
    for field, value in VEHICLE.items():
        editor.vehicleEdits[field].setText(value)
    assert editor.has_unsaved_changes()
    editor.vehicleEdits["vehicle_registration"].setText("31.02.2019")
    assert "Zulassungsdatum" in editor.validate(editor.collect_items())
    editor.vehicleEdits["vehicle_registration"].setText("1.3.2019")
    editor.save()
    invoice = c.get_invoice(editor.current_id)
    assert {field: getattr(invoice, field) for field in CLEAN} == CLEAN
    # Loaded again as stored; locked once the invoice is finalized
    invoices.show_editor(invoice.id)
    assert editor.vehicleEdits["vehicle_registration"].text() == "01.03.2019"
    assert c.update_invoice_status(invoice.id, "Offen")[0]
    invoices.show_editor(invoice.id)
    assert not editor.vehicleEdits["vehicle_vin"].isEnabled()
    # A new document starts empty
    invoices.show_editor()
    assert all(edit.text() == "" for edit in editor.vehicleEdits.values())


def test_quote_editor_has_the_row(window, controller, qapp):
    quotes = window.quote_interface
    window.switchTo(quotes)
    quote_id = controller.create_quote(_customer(controller), DAY, ITEMS, **VEHICLE)
    quotes.show_editor(quote_id)
    assert quotes.editor.vehicleEdits["vehicle_insurance"].text() == "VS-123456789"
