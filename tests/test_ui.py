"""Smoke test of the main workflows through the user interface (dialogs are auto-confirmed)."""
from datetime import datetime, timezone
from PySide6.QtCore import Qt
from qfluentwidgets import RoundMenu
from receipts import RECEIPT


def _menu_texts(page, record):
    menu = RoundMenu()
    page.fill_context_menu(menu, record)
    return [a.text() for a in menu.actions()]


def test_invoice_workflow(window, controller, qapp):
    c, ii = controller, window.invoice_interface
    window.switchTo(ii)
    ii.show_editor()
    ed = ii.editor
    for edit, text in ((ed.companyEdit, "Neukunde KG"), (ed.addressEdit, "Allee 5"), (ed.postalCodeEdit, "80331"),
                       (ed.cityEdit, "München")):
        edit.setText(text)
    ed.add_item_row()
    ed.table.cellWidget(0, 0).setText("Leistung")
    ed.table.cellWidget(0, 3).setText("100,00")
    ed.add_item_row()
    ed.table.cellWidget(1, 0).setText("Buch")
    ed.table.cellWidget(1, 3).setText("10,00")
    ed.table.cellWidget(1, 4).setCurrentIndex(1)
    assert "129,70" in ed.grossTotalLabel.text()
    ed.table.cellWidget(1, 4).setCurrentIndex(2)
    assert ed.exemptionEdit.isVisibleTo(ed)
    ed.save() # no exemption reason -> refused, no customer created
    assert c.get_customers() == []
    ed.exemptionEdit.setText("Steuerfreie Leistung gemäß § 4 UStG")
    ed.save()
    qapp.processEvents()
    assert ii.list_page.model.rowCount() == 1

    invoice = c.get_invoices()[0]
    assert "Entwurf löschen" in _menu_texts(ii.list_page, invoice)
    ii.change_status(invoice.id, "Offen")
    qapp.processEvents()
    invoice = c.get_invoice(invoice.id)
    assert c.is_finalized(invoice) and ii.list_page.model.text(0, 1) == invoice.invoice_number
    assert "Stornieren" in _menu_texts(ii.list_page, c.get_invoices()[0])
    ii.save_pdf(invoice.id)
    # E-mail (needed for XRechnung) is maintained in the customer master, not in the invoice form
    c.update_customer(invoice.customer_id, email="rechnung@neukunde.de")
    ii.export_xrechnung(invoice.id)
    ii.print_pdf(invoice.id)
    assert window.opened[-1][1] == "print"
    c.update_customer(invoice.customer_id, address="Umgezogen 9")
    ii.show_editor(invoice.id)
    assert not ed.saveBtn.isVisibleTo(ed)
    assert ed.addressEdit.text() == "Allee 5" # the issued invoice keeps its recipient

    page = ii.list_page
    page.searchEdit.setText("neukunde")
    page.apply_filters()
    assert page.proxy.rowCount() == 1
    page.table.horizontalHeader().setSortIndicator(3, Qt.DescendingOrder)
    assert page.model.rowCount() == 1


def test_reminders_cashbook_customers(window, controller, qapp):
    c = controller
    customer = c.add_customer(company_name="Alt GmbH", address="A 1", postal_code="1", city="B")
    old = datetime(2025, 1, 1, tzinfo=timezone.utc)
    invoice_id = c.create_invoice(customer, old, old, [{"title": "Alt", "quantity": 1, "unit_price": 10, "tax_percent": 19}], status="Offen")
    c.refresh_overdue()
    ri = window.reminder_interface
    window.switchTo(ri)
    qapp.processEvents()
    assert ri.model.rowCount() == 1
    ri.table.selectRow(0)
    ri.remind_selected()
    assert c.get_invoice(invoice_id).reminder_level == 1
    ri.mark_as_paid(invoice_id)
    qapp.processEvents()
    assert ri.model.rowCount() == 0

    cb = window.cashbook_interface
    window.switchTo(cb)
    cb.amountEdit.setText("250,00")
    cb.attachment_path = RECEIPT
    cb.add_entry()
    qapp.processEvents()
    assert cb.model.rowCount() == 1 and "250,00" in cb.balanceLabel.text()
    c.finalize_cashbook()
    cb.storno_entry(cb.model.record(0).id)
    qapp.processEvents()
    assert cb.model.rowCount() == 2

    ci = window.customer_interface
    window.switchTo(ci)
    ci.show_editor()
    ci.editor.edits["company_name"].setText("Behörde")
    ci.editor.edits["buyer_reference"].setText("991-1")
    ci.editor.save_customer()
    qapp.processEvents()
    assert any(x.buyer_reference == "991-1" for x in c.get_customers())

    window.switchTo(window.analysis_interface)
    window.switchTo(window.settings_interface)
    qapp.processEvents()


def test_german_thousands_separator_in_prices(window, qapp):
    # "1.500" is one thousand five hundred in German, not 1,50 €
    ii = window.invoice_interface
    window.switchTo(ii)
    ii.show_editor()
    ed = ii.editor
    ed.add_item_row()
    ed.table.cellWidget(0, 0).setText("Maschine")
    ed.table.cellWidget(0, 3).setText("1.500")
    assert ed.collect_items()[0]["unit_price"] == 1500.0 and "1.785,00" in ed.grossTotalLabel.text()
    ed.table.cellWidget(0, 3).setText("12,5")
    assert ed.collect_items()[0]["unit_price"] == 12.5


def test_documents_open_safely(window, tmp_path, monkeypatch):
    import os
    from src.views.common import open_document
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    script = tmp_path / "rechnung.bat"
    script.write_bytes(b"%PDF-1.4\r\ncalc")
    assert not open_document(window, str(script)) and not open_document(window, str(tmp_path / "fehlt.pdf"))
    assert window.opened == []

    # Microsoft Edge as PDF viewer has no "print" command: the PDF is opened for printing instead
    calls = []

    def startfile(path, operation=None):
        calls.append(operation)
        if operation == "print":
            raise OSError(1155, "Keine Anwendung zugeordnet")
    monkeypatch.setattr(os, "startfile", startfile, raising=False)
    assert open_document(window, str(pdf), print_document=True) and calls == ["print", None]

    def no_viewer(path, operation=None):
        raise OSError(1155, "Keine Anwendung zugeordnet")
    monkeypatch.setattr(os, "startfile", no_viewer, raising=False)
    assert not open_document(window, str(pdf)) # reported to the user, no crash


def test_customer_data_is_checked(window, controller, qapp):
    ci = window.customer_interface
    window.switchTo(ci)
    ci.show_editor()
    ed = ci.editor
    ed.edits["company_name"].setText("Client SARL")
    ed.edits["vat_id"].setText("FR 123")
    ed.save_customer()
    assert controller.get_customers() == []
    ed.edits["vat_id"].setText("fr40303265045")
    ed.edits["email"].setText("keine-adresse")
    ed.save_customer()
    assert controller.get_customers() == []
    ed.edits["email"].setText("compta@client.fr")
    ed.save_customer()
    assert [(c.vat_id, c.email) for c in controller.get_customers()] == [("FR40303265045", "compta@client.fr")]


def test_backup_is_created_in_the_background(window, controller, qapp, data_dir):
    import time
    si = window.settings_interface
    window.switchTo(si)
    si.export_backup()
    # Packing runs on a worker thread and reports back
    deadline = time.monotonic() + 30
    while not si.exportBtn.isEnabled() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    target = next(data_dir.glob("Schalk_Backup_*.backup"), None)
    assert si.exportBtn.isEnabled() and target is not None and target.stat().st_size > 0


def test_invoice_editor_service_period(window, controller, qapp):
    from PySide6.QtCore import QDate
    ii = window.invoice_interface
    window.switchTo(ii)
    ii.show_editor()
    ed = ii.editor
    assert not ed.deliveryEndDate.isVisibleTo(ed)
    ed.companyEdit.setText("Privat")
    ed.add_item_row()
    ed.table.cellWidget(0, 0).setText("Gartenpflege")
    ed.table.cellWidget(0, 3).setText("100,00")
    ed.deliveryDate.setDate(QDate(2026, 10, 1))
    ed.periodCheck.setChecked(True)
    assert ed.deliveryEndDate.isVisibleTo(ed) and ed.deliveryLabel.text() == "Leistung von"
    ed.deliveryEndDate.setDate(QDate(2026, 10, 31))
    ed.save()
    qapp.processEvents()
    invoice = controller.get_invoice(controller.get_invoices()[0].id)
    assert invoice.delivery_end_date.day == 31
    ii.show_editor(invoice.id)
    assert ed.periodCheck.isChecked()


def test_monthly_backup_reminder(window, controller, qapp, data_dir, monkeypatch):
    import time
    from datetime import datetime, timedelta
    from qfluentwidgets import MessageBox
    asked = []
    monkeypatch.setattr(MessageBox, "exec", lambda self: asked.append(self) or 0) # "Später"
    controller.set_setting("last_backup", (datetime.now() - timedelta(days=40)).isoformat())
    assert window.backup_due()
    window.remind_of_backup()
    assert len(asked) == 1 and window.backup_due() # postponed: asked again on the next start

    # "Backup jetzt erstellen": choose the location, then it counts for this month
    monkeypatch.setattr(MessageBox, "exec", lambda self: 1)
    window.remind_of_backup()
    si = window.settings_interface
    deadline = time.monotonic() + 30
    while not si.exportBtn.isEnabled() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    qapp.processEvents()
    assert not window.backup_due() and next(data_dir.glob("Schalk_Backup_*.backup"), None)
    asked.clear()
    window.remind_of_backup()
    assert asked == []


def test_settings_fields_and_layout(window, controller, qapp):
    si = window.settings_interface
    window.switchTo(si)
    qapp.processEvents()
    si.paymentTermsEdit.setText("30")
    si.save_settings()
    assert controller.get_payment_terms() == 30
    si.paymentTermsEdit.setText("")
    si.save_settings()
    assert controller.get_payment_terms() == 14
    assert si.edits["iban"].width() == si.edits["company_name"].width() < 400
    assert window.invoice_interface.list_page.titleLabel.text() == "Kundenrechnungen"
    # The longest month name fits into the date picker
    from PySide6.QtGui import QFontMetrics
    picker = window.cashbook_interface.datePicker
    button = picker.columns[picker.monthIndex]
    assert button.width() >= QFontMetrics(button.font()).boundingRect("September").width() + 40


def test_item_table_leaves_the_mouse_to_its_fields(window, qapp):
    from PySide6.QtWidgets import QAbstractItemView
    editor = window.invoice_interface.editor
    editor.add_item_row()
    table = editor.table
    # No hover highlight, no own editor and no scrolling under the input fields of a row
    assert table.editTriggers() == QAbstractItemView.NoEditTriggers
    assert not table.hasAutoScroll() and table.focusPolicy() == Qt.NoFocus
    table.entered.emit(table.model().index(0, 0))
    assert table.delegate.hoverRow == -1


def test_form_labels_use_the_fluent_label(window):
    # Plain labels were drawn pale on the window background (e.g. "Rechnungsdatum")
    from PySide6.QtWidgets import QFormLayout, QLabel
    from qfluentwidgets import BodyLabel
    for page in (window.invoice_interface.editor, window.quote_interface.editor, window.customer_interface):
        for form in page.findChildren(QFormLayout):
            for row in range(form.rowCount()):
                item = form.itemAt(row, QFormLayout.LabelRole)
                if item and isinstance(item.widget(), QLabel) and item.widget().text():
                    assert isinstance(item.widget(), BodyLabel), item.widget().text()


def test_contact_data_is_validated(window, controller, qapp):
    from src.views.customer_interface import customer_problems
    assert any("PLZ" in p for p in customer_problems({"postal_code": "123", "country": "DE"}))
    assert customer_problems({"postal_code": "1010", "country": "AT"}) == []
    assert any("Telefonnummer" in p for p in customer_problems({"phone": "abc"}))
    assert any("E-Mail" in p for p in customer_problems({"email": "info@firma"}))
    # Typing: German postal codes take at most 5 digits
    editor = window.customer_interface.editor
    editor.clear_form()
    edit = editor.edits["postal_code"]
    edit.setFocus()
    from PySide6.QtTest import QTest
    QTest.keyClicks(edit, "12a3456")
    assert edit.text() == "12345"
    editor.edits["country"].setText("PL")
    edit.clear()
    QTest.keyClicks(edit, "90-001")
    assert edit.text() == "90-001"
    # Settings: own postal code, phone, e-mail and tax number
    si = window.settings_interface
    si.load_settings()
    for key, value in (("email", "info@test"), ("tax_id", "12345")):
        si.load_settings()
        si.edits[key].setText(value)
        assert any(p for p in si._validate({k: e.text().strip() for k, e in si.edits.items()}))
    si.load_settings()
    assert si._validate({k: e.text().strip() for k, e in si.edits.items()}) == []
    # Invoice editor: postal code of the customer
    inv = window.invoice_interface.editor
    inv.clear_form()
    inv.companyEdit.setText("Kunde")
    inv.postalCodeEdit.setText("123")
    assert "PLZ" in (inv.validate([{"title": "x", "tax_percent": 19.0}]) or "")


def test_narrow_window_keeps_header_and_columns_readable(window, controller, qapp):
    controller.add_customer(company_name="Eine Firma mit langem Namen")
    window.resize(window.minimumWidth(), 700)
    window.show()
    for page in (window.supplier_invoice_interface, window.invoice_interface, window.customer_interface):
        window.switchTo(page)
        for _ in range(5):
            qapp.processEvents()
        lp = getattr(page, "list_page", page)
        widgets = [lp.headerLayout.itemAt(i).widget() for i in range(lp.headerLayout.count())
                   if lp.headerLayout.itemAt(i).widget() and lp.headerLayout.itemAt(i).widget().isVisible()]
        for left, right in zip(widgets, widgets[1:]):
            assert left.geometry().right() <= right.geometry().left(), (left, right)
    customers = window.customer_interface.list_page
    assert customers.table.columnWidth(0) >= customers.STRETCH_MIN_WIDTH
    # Wide window: filters back next to the title, the name column takes the free space
    window.resize(1700, 900)
    for _ in range(5):
        qapp.processEvents()
    assert customers.table.columnWidth(0) > customers.STRETCH_MIN_WIDTH
    window.switchTo(window.invoice_interface)
    for _ in range(5):
        qapp.processEvents()
    assert not window.invoice_interface.list_page._filters_in_own_row


def test_editor_separator_and_program_color(window, controller, qapp):
    from qfluentwidgets import themeColor
    from src.utils.document_colors import DOCUMENT_COLORS
    for editor in (window.invoice_interface.editor, window.quote_interface.editor):
        assert editor.formSeparator is not None
    controller.set_settings({"document_color": "Bordeaux"})
    qapp.processEvents()
    assert themeColor().name().lower() == DOCUMENT_COLORS["Bordeaux"].lower()


def test_tax_number_is_formatted_while_typing(window, qapp):
    from PySide6.QtTest import QTest
    edit = window.settings_interface.edits["tax_id"]
    edit.clear()
    edit.setFocus()
    QTest.keyClicks(edit, "12")
    assert edit.text() == "12/"
    # A slash typed by the user is ignored
    QTest.keyClicks(edit, "/345/67890")
    assert edit.text() == "12/345/67890"
    # 11 digits: grouped 3/3/5
    QTest.keyClicks(edit, "1")
    assert edit.text() == "123/456/78901"
    QTest.keyClick(edit, Qt.Key_Backspace)
    assert edit.text() == "12/345/67890"
    # Backspace behind an inserted slash removes the digit in front of it
    edit.clear()
    QTest.keyClicks(edit, "12")
    QTest.keyClick(edit, Qt.Key_Backspace)
    assert edit.text() == "1"


def test_backup_reminder_waits_until_the_window_is_on_screen(window, qapp, monkeypatch):
    import time
    shown = []
    monkeypatch.setattr(window, "remind_of_backup", lambda: shown.append(True))
    # Not while the tabs are still being built and the document libraries loaded
    window._settled = False
    window._build_timer.stop()
    window.remind_of_backup_when_ready(attempts=0)  # no retry, so the steps below stay apart
    qapp.processEvents()
    assert shown == []
    window._build_next_page()
    end = time.monotonic() + 10
    while not window._settled and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)
    assert window._settled
    window.hide()
    window.remind_of_backup_when_ready(attempts=1)
    qapp.processEvents()
    assert shown == [] # hidden window: not now (retried later)
    window.show()
    qapp.processEvents()
    from PySide6.QtTest import QTest
    window.remind_of_backup_when_ready()
    QTest.qWait(400)
    assert shown == [True]
