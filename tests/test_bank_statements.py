"""Account statements: reading the bookings from the PDF, archive, DATEV export and analysis."""
import os
import zipfile
from datetime import date, datetime
from decimal import Decimal
import pytest
from lxml import etree
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from receipts import RECEIPT
from src.utils import paths
from src.utils.bank_statement import parse_text, read_statement

IBAN = "DE02120300000000202051"
# Layout of the Sparkasse since 2021: one date, sign in front of the amount
CURRENT = """Sparkasse Musterstadt
Kontoauszug 9/2026
Geschäftskonto 202051, DE02 1203 0000 0000 2020 51
Kontostand am 30.06.2026, Auszug Nr. 8 1.000,00
Datum Erläuterung Betrag EUR
01.07.2026 Gutschrift Überweisung 2.500,50
Kunde AG RE202606001
15.07.2026 Lastschrift -119,00
Farben Müller GmbH IBAN DE89370400440532013000 Rechnung vom
01.07.2026 Mandat 4711
Seite 1 von 2
Kontostand am 30.06.2026, Auszug Nr. 8 1.000,00
03.08.2026 Überweisung -1.300,00
Miete
30.09.2026 Entgeltabschluss / Wert: 01.10.2026 -12,30
Kontostand am 30.09.2026 um 20:02 Uhr 2.069,20
"""


def _pdf(path, text: str) -> str:
    """Amounts (end of the line) in their own column at the right, as the bank prints them."""
    pdf = canvas.Canvas(str(path))
    y = 280 * mm
    for line in text.splitlines():
        head, _, last = line.rpartition(" ")
        pdf.drawString(20 * mm, y, head if "," in last and head else line)
        if "," in last and head:
            pdf.drawRightString(190 * mm, y, last)
        y -= 6 * mm
    pdf.save()
    return str(path)


def _amounts(statement) -> list:
    return [str(b.amount) for b in statement.bookings]


def test_current_layout():
    s = parse_text(CURRENT)
    assert _amounts(s) == ["2500.50", "-119.00", "-1300.00", "-12.30"]
    assert (s.opening, s.closing) == (Decimal("1000.00"), Decimal("2069.20"))
    assert (s.start, s.end) == (date(2026, 7, 1), date(2026, 9, 30))
    assert s.account == IBAN and "Kunde AG" in s.bookings[0].text


def test_own_account_is_not_the_one_of_a_business_partner():
    text = "DE89 3704 0044 0532 0130 00\n" + CURRENT
    assert parse_text(text).account == "DE89370400440532013000"
    assert parse_text(text, "DE02 1203 0000 0000 2020 51").account == IBAN


@pytest.mark.parametrize("text", [
    # Until 2020: booking and value date, sign behind the amount, partly on the next line
    """Alter Kontostand vom 31.12.2019 100,00+
02.01.2020 02.01.2020 Gutschrift
50,00+
03.01.2020 06.01.2020 Lastschrift 30,00-
Neuer Kontostand vom 31.01.2020 120,00+""",
    # Newest first, balance on its own line, H and S
    """Kontostand am 31.01.2020
120,00 H
03.01.2020 Lastschrift 30,00 S
02.01.2020 Gutschrift 50,00 H
Kontostand am 31.12.2019
100,00 H""",
    # Several statements in one PDF
    """Kontostand am 31.12.2019 100,00 EUR
02.01.2020 Gutschrift 50,00 EUR
Kontostand am 02.01.2020 150,00 EUR
Kontostand am 02.01.2020 150,00 EUR
03.01.2020 Lastschrift \u221230,00 EUR
Kontostand am 31.01.2020 120,00 EUR""",
])
def test_other_layouts(text):
    s = parse_text(text)
    assert _amounts(s) == ["50.00", "-30.00"]
    assert (s.start, s.end, s.opening, s.closing) == (date(2020, 1, 1), date(2020, 1, 31), 100, 120)


@pytest.mark.parametrize("text", [
    CURRENT.replace("-1.300,00", "-1.300,01"), # a misread amount
    CURRENT.replace("15.07.2026 Lastschrift -119,00\n", ""), # a missed booking
    CURRENT.replace("Kontostand am 30.09.2026 um 20:02 Uhr 2.069,20\n", ""), # nothing to check against
    CURRENT + "05.10.2026 Lastschrift -5,00\n", # bookings behind the last balance
    "Kontostand am 30.06.2026 1,00\nKontostand am 30.09.2026 1,00", "Rechnung 119,00", "",
])
def test_no_numbers_instead_of_wrong_ones(text):
    assert parse_text(text).bookings == []


def test_pdf(tmp_path):
    assert _amounts(read_statement(_pdf(tmp_path / "a.pdf", CURRENT))) == ["2500.50", "-119.00", "-1300.00", "-12.30"]
    assert read_statement(RECEIPT).bookings == [] # damaged PDF
    assert read_statement(str(tmp_path / "missing.pdf")).bookings == []


def _add(c, path, start=datetime(2026, 7, 1), end=datetime(2026, 9, 30)) -> int:
    return c.add_bank_statement(path, read_statement(path), start, end)


def test_stored_and_checked(controller, tmp_path):
    c = controller
    path = _pdf(tmp_path / "q3.pdf", CURRENT)
    statement = c.get_bank_statement(_add(c, path))
    assert statement.has_numbers and len(statement.transactions) == 4 and statement.closing_balance == 2069.2
    assert os.path.dirname(statement.file_path) == paths.BANK_STATEMENTS_DIR and c.verify_integrity() == []
    with pytest.raises(ValueError, match="schon gespeichert"):
        _add(c, path, datetime(2027, 1, 1), datetime(2027, 3, 31))
    # The same days twice would count twice
    other = _pdf(tmp_path / "other.pdf", "Kein Auszug")
    with pytest.raises(ValueError, match="überschneidet"):
        _add(c, other, datetime(2026, 9, 1), datetime(2026, 10, 31))
    assert c.cancel_bank_statement(statement.id) and not c.cancel_bank_statement(statement.id)
    unread = c.get_bank_statement(_add(c, other))
    assert not unread.has_numbers and c.get_bank_statements(include_cancelled=False) == [unread]
    os.chmod(unread.file_path, 0o666)
    with open(unread.file_path, "ab") as f:
        f.write(b"x")
    assert len(c.verify_integrity()) == 1


def test_survives_a_restart(controller, tmp_path):
    from src.controllers.db_controller import DBController
    from src.models.database import DatabaseManager
    _add(controller, _pdf(tmp_path / "q3.pdf", CURRENT))
    controller.db.flush()
    again = DBController(DatabaseManager(paths.DB_PATH, paths.KEY_PATH))
    try:
        (statement,) = again.get_bank_statements()
        assert [t.amount for t in statement.transactions] == [2500.5, -119.0, -1300.0, -12.3]
    finally:
        again.close()


def test_overview_per_month(controller, tmp_path):
    c = controller
    _add(c, _pdf(tmp_path / "q3.pdf", CURRENT))
    income, expenses, balance = c.bank_overview(2026)
    assert income == [None] * 6 + [2500.5, 0.0, 0.0] + [None] * 3
    assert expenses == [None] * 6 + [119.0, 1300.0, 12.3] + [None] * 3
    assert balance == [None] * 6 + [3381.5, 2081.5, 2069.2] + [None] * 3
    assert c.bank_overview(2025) == ([None] * 12,) * 3


def test_datev_export_as_other_receipt(controller, seller, tmp_path):
    from src.utils.datev_generator import BANK, DatevGenerator
    c = controller
    _add(c, _pdf(tmp_path / "q3.pdf", CURRENT))
    generator = DatevGenerator(c)
    (statement,) = generator.candidates(BANK)
    assert generator.day_of(BANK, statement) == date(2026, 9, 30) # exported with the last month of the quarter
    target = str(tmp_path / "x.zip")
    assert generator.export({BANK: [statement]}, target).count == 1
    with zipfile.ZipFile(target) as archive:
        assert archive.namelist() == ["document.xml", f"Kontoauszug_20260930_{statement.id}.pdf"]
        node = next(etree.fromstring(archive.read("document.xml")).iter("{*}document"))
    assert node.get("processID") == "1" and node.get("type") is None
    assert node.findtext("{*}description") == "Kontoauszug 01.07.2026 - 30.09.2026"
    c.cancel_bank_statement(statement.id)
    assert generator.candidates(BANK) == []


def test_upload_and_analysis(window, controller, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from src.views import bank_statement_interface
    from src.views.main_window import PAGES
    c = controller
    assert [text for _, _, _, text, _ in PAGES][-3:] == ["DATEV", "Kontoauszüge", "Einstellungen"]
    analysis = window.analysis_interface
    analysis.refresh()
    assert not analysis.bankCard.isVisibleTo(analysis) # nothing to show
    errors = []
    monkeypatch.setattr(bank_statement_interface, "notify_error", lambda parent, title, text: errors.append(text))
    files = [_pdf(tmp_path / "q3.pdf", CURRENT)]
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: (files, "")))
    page = window.bank_statement_interface
    page.upload()
    page.refresh()
    (statement,) = c.get_bank_statements()
    assert statement.period == "01.07.2026 - 30.09.2026" and not errors
    texts = [page.proxy.index(0, i).data() for i in range(page.proxy.columnCount())]
    assert texts[0] == "30.09.2026" and texts[2].replace(" ", "") == IBAN and texts[6] == "4 Buchungen" and "2.500,50" in texts[3]
    page.upload() # the same file again
    assert len(c.get_bank_statements()) == 1 and "schon gespeichert" in errors[0]
    analysis.refresh()
    analysis.yearCombo.setCurrentText("2026")
    assert analysis.bankCard.isVisibleTo(analysis)
    assert [s.count() for s in analysis.bankCard.chart.series()] == [3, 3, 3]
    # Only the PDF was kept; a newer version reads it
    c.cancel_bank_statement(statement.id)
    monkeypatch.setattr(bank_statement_interface, "read_statement", lambda path, iban: parse_text(""))
    page.upload()
    (unread,) = c.get_bank_statements(include_cancelled=False)
    assert not unread.has_numbers
    page.read_again(unread)
    assert len(errors) == 2 and not c.get_bank_statement(unread.id).has_numbers
    monkeypatch.setattr(bank_statement_interface, "read_statement", read_statement)
    page.read_again(unread)
    unread = c.get_bank_statement(unread.id)
    assert unread.has_numbers and unread.period == statement.period
    assert bank_statement_interface.TransactionsDialog(unread, window).windowTitle().startswith("Buchungen")
