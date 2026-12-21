import logging
import os
import re
from datetime import date, datetime, timedelta
from html import escape
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QFormLayout, QTextBrowser, QVBoxLayout
from qfluentwidgets import BodyLabel, FluentIcon as FIF, LineEdit, MessageBoxBase, RoundMenu, SubtitleLabel
from src.controllers.db_controller import BankOverlapError, DBController
from src.utils import paths
from src.utils.archive import is_pdf
from src.utils.signal_bus import SignalBus
from src.views.common import (COLOR_GREY, COLOR_YELLOW, Column, ListPage, archived_path, confirm, fmt_date, fmt_money,
                              notify_error, notify_success, open_document)
from src.views.date_picker import GermanDatePicker
from src.views.datev_interface import warn_if_exported
from src.views.invoice_interface import add_action
# Document libraries: loaded on first use (PEP 810)
lazy from src.utils.bank_statement import compact_iban, format_iban, read_statement, valid_iban

logger = logging.getLogger(__name__)
NOT_READABLE = ("Die Buchungen konnten nicht sicher ausgelesen werden. Der Kontoauszug wird trotzdem gespeichert und an DATEV "
                "übergeben, in der Auswertung fehlen seine Zahlen.")
OTHER_ACCOUNT = "Gehört der Kontoauszug zu einem anderen Konto? Dann trotzdem speichern."


def _last_quarter() -> tuple:
    today = date.today()
    end = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1) - timedelta(days=1)
    return date(end.year, end.month - 2, 1), end


def _sums(amounts: list) -> tuple:
    """(money received, money spent as a positive number)"""
    return sum(a for a in amounts if a > 0), -sum(a for a in amounts if a < 0)


class BankStatementDialog(MessageBoxBase):
    """Confirms the period and the account of an uploaded statement and shows what was read from it."""

    def __init__(self, parent, name: str, data):
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("Kontoauszug speichern", self))
        self.viewLayout.addWidget(BodyLabel(name, self))
        if data.bookings:
            income, expenses = _sums([b.amount for b in data.bookings])
            text = (f"{len(data.bookings)} Buchungen ausgelesen\n"
                    f"Kontostand am Anfang: {fmt_money(float(data.opening))}\n"
                    f"Eingänge: {fmt_money(float(income))}\n"
                    f"Ausgänge: {fmt_money(float(expenses))}\n"
                    f"Kontostand am Ende: {fmt_money(float(data.closing))} (passt zu den Buchungen)")
        else:
            text = NOT_READABLE
        self.resultLabel = BodyLabel(text, self)
        self.resultLabel.setWordWrap(True)
        if not data.bookings:
            self.resultLabel.setStyleSheet("color: #C42B1C;")
        self.viewLayout.addWidget(self.resultLabel)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        default = _last_quarter()
        self.startPicker = self._picker(form, "Von", data.start or default[0])
        self.endPicker = self._picker(form, "Bis", data.end or default[1])
        # Read from the statement if possible; needed to tell statements of different accounts apart
        self.accountEdit = LineEdit(self)
        self.accountEdit.setPlaceholderText("IBAN des Kontos (nicht erkannt)")
        self.accountEdit.setText(format_iban(data.account))
        form.addRow(BodyLabel("Konto (IBAN)", self), self.accountEdit)
        self.viewLayout.addLayout(form)
        self.accountError = BodyLabel("Die IBAN ist ungültig (Länge oder Prüfziffer). Ist das Konto nicht bekannt, "
                                      "das Feld bitte leer lassen.", self)
        self.accountError.setWordWrap(True)
        self.accountError.setStyleSheet("color: #C42B1C;")
        self.accountError.hide()
        self.viewLayout.addWidget(self.accountError)
        self.accountEdit.textChanged.connect(self._clear_account_error)
        self.yesButton.setText("Speichern")
        self.cancelButton.setText("Abbrechen")
        self.widget.setMinimumWidth(480)

    def _picker(self, form, label: str, day: date) -> GermanDatePicker:
        picker = GermanDatePicker(self)
        picker.setDate(QDate(day.year, day.month, day.day))
        form.addRow(BodyLabel(label, self), picker)
        return picker

    def period(self) -> tuple:
        return tuple(datetime.combine(p.date.toPython(), datetime.min.time()) for p in (self.startPicker, self.endPicker))

    def account(self) -> str:
        """The IBAN without spaces, "" if unknown."""
        return compact_iban(self.accountEdit.text())

    def _clear_account_error(self):
        self.accountEdit.setError(False)
        self.accountError.hide()

    def validate(self) -> bool:
        if self.account() and not valid_iban(self.account()):
            self.accountEdit.setError(True)
            self.accountError.show()
            self.accountEdit.setFocus()
            return False
        return True


class TransactionsDialog(QDialog):
    """What Schalk read from the statement, to compare it with the PDF."""

    def __init__(self, statement, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Buchungen {statement.period}")
        self.resize(860, 700)
        rows = "".join(f"<tr><td>{fmt_date(t.booking_date)}</td><td>{escape(t.description or '')}</td>"
                       f"<td align='right'>{fmt_money(t.amount)}</td></tr>" for t in statement.transactions)
        browser = QTextBrowser(self)
        browser.setHtml("<table width='100%' cellpadding='4'><tr><th align='left'>Datum</th><th align='left'>Text</th>"
                        f"<th align='right'>Betrag</th></tr>{rows}</table>")
        QVBoxLayout(self).addWidget(browser)


class BankStatementInterface(ListPage):
    def __init__(self, db_controller: DBController, parent=None):
        self.db_controller = db_controller
        columns = [
            Column("Bis", lambda s: fmt_date(s.end_date), sort=lambda s: (s.end_date, s.id), width=105, descending=True),
            Column("Von", lambda s: fmt_date(s.start_date), sort=lambda s: s.start_date, width=105, descending=True),
            Column("Konto", lambda s: " ".join(re.findall(".{1,4}", s.account or "")) + (" (storniert)" if s.cancelled_at else "")),
            Column("Eingänge", lambda s: self._money(s, 0), sort=lambda s: self._sum(s, 0), width=130, descending=True),
            Column("Ausgänge", lambda s: self._money(s, 1), sort=lambda s: self._sum(s, 1), width=130, descending=True),
            Column("Kontostand", lambda s: fmt_money(s.closing_balance) if s.has_numbers else "",
                   sort=lambda s: s.closing_balance, width=130, descending=True),
            Column("Zahlen", lambda s: f"{len(s.transactions)} Buchungen" if s.has_numbers else "nicht auslesbar", width=130),
        ]
        super().__init__("Kontoauszüge", columns, (SignalBus.get().bankStatementsChanged,), date_of=lambda s: s.end_date,
                         row_color=self._row_color, parent=parent)
        self.setObjectName("BankStatementInterface")
        self.add_header_button("Kontoauszüge hochladen", self.upload, primary=True)

    @staticmethod
    def _sum(statement, index: int):
        return _sums([t.amount for t in statement.transactions])[index] if statement.has_numbers else None

    def _money(self, statement, index: int) -> str:
        return fmt_money(self._sum(statement, index)) if statement.has_numbers else ""

    @staticmethod
    def _row_color(statement):
        return COLOR_GREY if statement.cancelled_at else None if statement.has_numbers else COLOR_YELLOW

    def records(self) -> list:
        return self.db_controller.get_bank_statements()

    def on_activated(self, statement):
        path = archived_path(self, statement.file_path)
        if path:
            from src.views.document_viewer import PdfViewer
            PdfViewer(path, f"Kontoauszug {statement.period}", f"Kontoauszug_{statement.end_date:%Y-%m-%d}.pdf", self.window()).exec()

    def fill_context_menu(self, menu: RoundMenu, statement):
        add_action(menu, FIF.VIEW, "Anzeigen", lambda: self.on_activated(statement))
        if statement.has_numbers:
            add_action(menu, FIF.MENU, "Ausgelesene Buchungen", lambda: TransactionsDialog(statement, self.window()).exec())
        add_action(menu, FIF.DOCUMENT, "Mit PDF-Programm öffnen", lambda: self.open_file(statement))
        if not statement.cancelled_at:
            add_action(menu, FIF.SYNC, "Neu auslesen", lambda: self.read_again(statement))
            add_action(menu, FIF.CANCEL, "Stornieren", lambda: self.cancel(statement))

    def open_file(self, statement):
        path = archived_path(self, statement.file_path)
        if path:
            open_document(self, path)

    def _read(self, path: str):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            return read_statement(path, self.db_controller.get_setting("iban") or "")
        finally:
            QApplication.restoreOverrideCursor()

    def upload(self):
        filepaths, _ = QFileDialog.getOpenFileNames(self, "Kontoauszüge auswählen", paths.downloads_dir(), "Kontoauszüge (*.pdf)")
        stored = 0
        for filepath in filepaths:
            name = os.path.basename(filepath)
            try:
                if not is_pdf(filepath):
                    notify_error(self, "Kein PDF", f"{name} ist kein PDF.")
                    continue
                data = self._read(filepath)
                dialog = BankStatementDialog(self.window(), name, data)
                if not dialog.exec():
                    continue
                account, period = dialog.account(), dialog.period()
                if self._confirmed(name, lambda other: self.db_controller.add_bank_statement(
                        filepath, data, *period, account=account, other_account=other)):
                    stored += 1
            except (OSError, ValueError) as e:
                logger.warning("Kontoauszug %s nicht gespeichert: %s", filepath, e)
                notify_error(self, "Nicht gespeichert", f"{name}: {e}")
        if stored:
            notify_success(self, "Erfolg", f"{stored} Kontoauszug/Kontoauszüge gespeichert.")

    def read_again(self, statement):
        path = archived_path(self, statement.file_path)
        if not path:
            return
        data = self._read(path)
        if not data.bookings:
            notify_error(self, "Nicht auslesbar", "Die Buchungen konnten nicht sicher ausgelesen werden. Es wurde nichts geändert.")
            return
        try:
            if not self._confirmed(f"Kontoauszug {statement.period}", lambda other: self.db_controller.update_bank_numbers(
                    statement.id, data, other_account=other)):
                return
        except ValueError as e:
            notify_error(self, "Nicht übernommen", str(e))
            return
        notify_success(self, "Ausgelesen", f"{len(data.bookings)} Buchungen ausgelesen, der Kontostand stimmt.")

    def _confirmed(self, name: str, save) -> bool:
        """
        save(other_account). Overlapping with a statement whose account is not known, it may be another account or
        the same one (its days would count twice): the user decides. False if not saved.
        """
        try:
            save(False)
        except BankOverlapError as e:
            if not confirm(self, "Zeitraum überschneidet sich", f"{name}: {e}\n\n{OTHER_ACCOUNT}"):
                return False
            save(True)
        return True

    def cancel(self, statement):
        if confirm(self, "Kontoauszug stornieren",
                   "Der Kontoauszug wird als storniert markiert, nicht mehr exportiert und nicht mehr ausgewertet. "
                   "Die Datei bleibt aufbewahrt.\n\nFortfahren?") and self.db_controller.cancel_bank_statement(statement.id):
            notify_success(self, "Storniert", "Kontoauszug storniert.")
            warn_if_exported(self, self.db_controller, "BankStatement", statement, f"Kontoauszug {statement.period}")
