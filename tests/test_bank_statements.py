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
from src.controllers.db_controller import BankOverlapError
from src.utils import paths
from src.utils.bank_statement import find_iban, format_iban, parse_text, read_statement, valid_iban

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


def test_iban_of_other_countries_with_check_digits():
    """Only German IBANs were recognized, and without checking them."""
    assert valid_iban(IBAN) and valid_iban("DE89370400440532013000") and not valid_iban("DE02120300000000202052")
    assert find_iban("Konto BE68 5390 0754 7034 Kontoauszug 3/2026") == "BE68539007547034"
    assert find_iban("IBAN: LT12 1000 0111 0100 1000") == "LT121000011101001000"
    assert find_iban("Kundennummer AT61 1904 3002 3457 3201 1.000,00") == "AT611904300234573201"
    assert find_iban("DE02 1203 0000 0000 2020 52") == "" # misread: wrong check digits
    assert find_iban("Auszug DE12 3456, Seite 1") == ""
    assert format_iban(" de02120300000000202051") == "DE02 1203 0000 0000 2020 51"
    text = CURRENT.replace("DE02 1203 0000 0000 2020 51", "AT61 1904 3002 3457 3201")
    assert parse_text(text).account == "AT611904300234573201"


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


def test_statements_of_several_accounts(controller, tmp_path):
    """The same quarter of another account is no overlap; with an unknown account the user decides."""
    c = controller
    quarter = (datetime(2026, 7, 1), datetime(2026, 9, 30))
    _add(c, _pdf(tmp_path / "q3.pdf", CURRENT))
    second = _add(c, _pdf(tmp_path / "zweites_konto.pdf", CURRENT.replace("DE02 1203 0000 0000 2020 51", "DE89 3704 0044 0532 0130 00")))
    assert c.get_bank_statement(second).account == "DE89370400440532013000"
    with pytest.raises(ValueError, match="desselben Kontos") as error:
        _add(c, _pdf(tmp_path / "nochmal.pdf", CURRENT.replace("Miete", "Miete Büro")))
    assert not isinstance(error.value, BankOverlapError) # nothing to ask: its days would count twice
    # Not read from the PDF, entered in the dialog
    entered = _pdf(tmp_path / "eingetragen.pdf", "Kein Auszug")
    third = c.add_bank_statement(entered, read_statement(entered), *quarter, account="AT611904300234573201")
    assert c.get_bank_statement(third).account == "AT611904300234573201"
    unknown = _pdf(tmp_path / "unbekannt.pdf", "Auch kein Auszug")
    with pytest.raises(BankOverlapError, match="Konto nicht bekannt"):
        _add(c, unknown)
    assert len(c.get_bank_statements()) == 3
    # The user confirmed another account: saved, with a note in the history
    fourth = c.add_bank_statement(unknown, read_statement(unknown), *quarter, other_account=True)
    assert c.get_bank_statement(fourth).account is None
    assert "laut Benutzer ein anderes Konto" in c.get_document_history("BankStatement", fourth)[-1].action


def test_reading_again_keeps_the_account(controller, tmp_path):
    """The account entered at the upload stays when a newer version reads the numbers of the PDF."""
    c = controller
    _add(c, _pdf(tmp_path / "q3.pdf", CURRENT))
    path = _pdf(tmp_path / "anderes_konto.pdf", CURRENT.replace("202051, DE02 1203 0000 0000 2020 51", "4711"))
    data = read_statement(path)
    assert data.bookings and not data.account
    statement_id = c.add_bank_statement(path, parse_text(""), datetime(2026, 7, 1), datetime(2026, 9, 30),
                                        account="DE89370400440532013000")
    c.update_bank_numbers(statement_id, data)
    statement = c.get_bank_statement(statement_id)
    assert statement.has_numbers and statement.account == "DE89370400440532013000"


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


def test_balances_of_several_accounts_without_iban(controller, tmp_path):
    """Two accounts without a recognized IBAN overwrote each other's balance."""
    c = controller
    data = parse_text(CURRENT)
    data.account = ""
    quarter = (datetime(2026, 7, 1), datetime(2026, 9, 30))
    for number in (1, 2):
        path = _pdf(tmp_path / f"{number}.pdf", f"{CURRENT}\nKonto {number}")
        c.add_bank_statement(path, data, *quarter, account="", other_account=number == 2)
    assert c.bank_overview(2026)[2][8] == 4138.4
    # A later statement without IBAN continues one of them, it is not a third account
    later = parse_text("Alter Kontostand 2.069,20\n01.10.2026 Miete -69,20\nNeuer Kontostand 2.000,00")
    assert later.bookings
    c.add_bank_statement(_pdf(tmp_path / "q4.pdf", "Q4"), later, datetime(2026, 10, 1), datetime(2026, 12, 31), account="")
    assert c.bank_overview(2026)[2][8:10] == [4138.4, 2000.0]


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


def test_account_in_the_dialog(window):
    from src.views.bank_statement_interface import BankStatementDialog
    dialog = BankStatementDialog(window, "q3.pdf", parse_text(CURRENT))
    assert dialog.accountEdit.text() == "DE02 1203 0000 0000 2020 51" and dialog.account() == IBAN and dialog.validate()
    dialog.accountEdit.setText("de02 1203 0000 0000 2020 52") # typing error
    assert not dialog.validate() and dialog.accountError.isVisibleTo(dialog)
    dialog.accountEdit.setText("") # not known
    assert not dialog.accountError.isVisibleTo(dialog) and dialog.validate() and dialog.account() == ""


def test_upload_without_account_asks(window, controller, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from src.views import bank_statement_interface
    c = controller
    _add(c, _pdf(tmp_path / "q3.pdf", CURRENT))
    answers, questions, errors = [False, True], [], []
    monkeypatch.setattr(bank_statement_interface, "confirm", lambda parent, title, text: questions.append(text) or answers.pop(0))
    monkeypatch.setattr(bank_statement_interface, "notify_error", lambda parent, title, text: errors.append(text))
    monkeypatch.setattr(bank_statement_interface.BankStatementDialog, "period",
                        lambda self: (datetime(2026, 7, 1), datetime(2026, 9, 30)))
    files = [_pdf(tmp_path / "ohne_iban.pdf", "Kein Auszug")]
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: (files, "")))
    page = window.bank_statement_interface
    page.upload() # "Nein"
    assert len(c.get_bank_statements()) == 1
    page.upload() # "Ja": another account
    assert len(c.get_bank_statements()) == 2 and not errors and not answers
    assert "Konto nicht bekannt" in questions[0] and questions[0].endswith(bank_statement_interface.OTHER_ACCOUNT)
