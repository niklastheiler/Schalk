"""The tab "DATEV": one ZIP archive with all receipts of a month."""
import logging
import os
from datetime import date
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CheckBox, ComboBox, PrimaryPushButton, SubtitleLabel
from src.controllers.db_controller import DBController
from src.utils import paths
from src.utils.signal_bus import SignalBus
from src.views.common import MONTH_NAMES, fmt_date, notify_error, notify_success, notify_warning, show_message

logger = logging.getLogger(__name__)
MAX_LINES = 12 # of a list in a message
HOW_TO = ("1. Monat wählen und exportieren. Schalk erstellt eine einzige ZIP-Datei für alle Bereiche.\n"
          "2. Die ZIP-Datei im Ordner von „DATEV Belegtransfer“ speichern (nicht entpacken).\n"
          "3. In „DATEV Belegtransfer“ auf „Alle Belege hochladen“ klicken.\n\n"
          "Kommt später noch etwas für den Monat dazu, den Monat einfach noch einmal exportieren: "
          "Die ZIP-Datei enthält dann nur die neuen Belege.")


def _shortened(lines: list) -> str:
    more = [f"… und {len(lines) - MAX_LINES} weitere"] if len(lines) > MAX_LINES else []
    return "• " + "\n• ".join(lines[:MAX_LINES] + more)


class DatevInterface(QWidget):
    def __init__(self, db_controller: DBController, parent=None):
        super().__init__(parent)
        from src.utils.datev_generator import AREAS, DatevGenerator
        self.setObjectName("DatevInterface")
        self.db_controller = db_controller
        self.generator = DatevGenerator(db_controller)
        self._records = {} # {(year, month): {area: records}}
        self._exported = set()
        self._dirty = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 36, 36, 36)
        layout.setSpacing(16)
        layout.addWidget(SubtitleLabel("DATEV", self))
        row = QHBoxLayout()
        self.monthCombo = ComboBox(self)
        self.monthCombo.setMinimumWidth(320)
        self.monthCombo.currentIndexChanged.connect(self._update)
        self.exportButton = PrimaryPushButton("Monat exportieren", self)
        self.exportButton.clicked.connect(self.export)
        row.addWidget(self.monthCombo)
        row.addWidget(self.exportButton)
        row.addStretch(1)
        layout.addLayout(row)
        self.areaLabels = {area: BodyLabel(self) for area in AREAS}
        for label in self.areaLabels.values():
            layout.addWidget(label)
        self.againCheck = CheckBox(self)
        self.againCheck.toggled.connect(self._update)
        layout.addWidget(self.againCheck)
        self.hintLabel = BodyLabel(self)
        self.hintLabel.setWordWrap(True)
        layout.addWidget(self.hintLabel)
        text = BodyLabel(HOW_TO, self)
        text.setWordWrap(True)
        layout.addSpacing(16)
        layout.addWidget(text)
        layout.addStretch(1)

        bus = SignalBus.get()
        for signal in (bus.invoicesChanged, bus.incomingInvoicesChanged, bus.cashbookChanged, bus.bankStatementsChanged):
            signal.connect(self.mark_dirty)

    # --- Refresh ---
    def mark_dirty(self):
        self._dirty = True
        if self.isVisible():
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if self._dirty:
            self.refresh()

    def refresh(self):
        self._dirty = False
        chosen = self.month()
        self._exported = self.db_controller.datev_exported()
        self._records = {}
        for area in self.areaLabels:
            for record in self.generator.candidates(area):
                day = self.generator.day_of(area, record)
                self._records.setdefault((day.year, day.month), {}).setdefault(area, []).append(record)
        months = sorted(self._records, reverse=True)
        new = {month: sum(map(len, self._selection(month).values())) for month in months}
        self.monthCombo.blockSignals(True)
        self.monthCombo.clear()
        for year, month in months:
            count = new[year, month]
            self.monthCombo.addItem(f"{MONTH_NAMES[month - 1]} {year} ({f'{count} neu' if count else 'exportiert'})",
                                    userData=(year, month))
        if months:
            # The last month that is over and has something new; the current one usually is not complete yet
            today = date.today()
            pending = [m for m in months if new[m]]
            default = next((m for m in pending if m < (today.year, today.month)), (pending or months)[0])
            self.monthCombo.setCurrentIndex(months.index(chosen if chosen in months else default))
        self.monthCombo.setEnabled(bool(months))
        self.monthCombo.blockSignals(False)
        self._update()

    def month(self):
        """(year, month) or None without any data."""
        return self.monthCombo.currentData()

    def _selection(self, month, again: bool = False) -> dict:
        """{area: records} to export; what was exported before only if the user asks for it."""
        chosen = {area: [r for r in records if again or (area.document_type, r.id) not in self._exported]
                  for area, records in self._records.get(month, {}).items()}
        return {area: records for area, records in chosen.items() if records}

    def selection(self) -> dict:
        return self._selection(self.month(), self.againCheck.isChecked())

    def _update(self, *_):
        month = self.month()
        selection = self.selection()
        for area, label in self.areaLabels.items():
            label.setText(f"{area.title}: {len(selection.get(area, []))}")
        everything, new = (sum(map(len, self._selection(month, again).values())) for again in (True, False))
        self.againCheck.setVisible(everything > new)
        self.againCheck.setText(f"Auch die {everything - new} schon exportierten (nur wenn der Upload nicht geklappt hat, "
                                "sonst sind sie in DATEV doppelt)")
        drafts = [e for e in self.db_controller.get_cashbook_entries()
                  if not e.finalized_at and (e.entry_date.year, e.entry_date.month) == month]
        self.hintLabel.setText(f"Noch nicht festgeschrieben und deshalb nicht dabei: {len(drafts)} Kassenbuchung(en).")
        self.hintLabel.setVisible(bool(drafts))
        self.exportButton.setEnabled(bool(selection))
        self.exportButton.setToolTip("" if selection else "Für diesen Monat ist nichts Neues zu exportieren")

    # --- Export ---
    def _suggested_path(self, month) -> str:
        # The folder of DATEV Belegtransfer stays the same, so it is suggested again
        name = f"DATEV_{month[0]}_{month[1]:02d}"
        folder = self.db_controller.get_setting("datev_export_dir")
        in_folder = (lambda f: os.path.join(folder, f)) if folder and os.path.isdir(folder) else paths.desktop_path
        path, number = in_folder(f"{name}.zip"), 1
        while os.path.exists(path): # the first export of the month may not be uploaded yet
            number += 1
            path = in_folder(f"{name}_{number}.zip")
        return path

    def export(self):
        from src.utils.datev_xml import DatevError
        month, selection = self.month(), self.selection()
        if not selection:
            return
        drafts = self.generator.draft_invoices(*month)
        if drafts:
            lines = [f"{fmt_date(i.invoice_date)}: {self.db_controller.customer_display_name(i)}" for i in drafts]
            show_message(self, "Export nicht möglich",
                         f"Im {MONTH_NAMES[month[1] - 1]} {month[0]} gibt es Kundenrechnungen, die noch nicht festgeschrieben "
                         f"sind. Bitte zuerst festschreiben oder löschen:\n\n{_shortened(lines)}")
            return
        target, _ = QFileDialog.getSaveFileName(self, "DATEV-Export speichern", self._suggested_path(month), "ZIP (*.zip)")
        if not target:
            return
        try:
            result = self.generator.export(selection, target)
        except DatevError as e:
            notify_error(self, "Kein DATEV Export", str(e))
            return
        except Exception:
            logger.exception("DATEV-Export fehlgeschlagen")
            notify_error(self, "Fehler beim DATEV Export",
                         f"Die Export-Datei konnte nicht erstellt werden. Details: {paths.LOG_PATH}")
            return
        if result.exported:
            # Only what is really in the file
            for area, records in result.exported.items():
                self.db_controller.log_actions(area.document_type, [r.id for r in records], "DATEV Export")
            self.db_controller.set_setting("datev_export_dir", os.path.dirname(target))
            notify_success(self, "DATEV Export erfolgreich",
                           f"{result.count} Beleg(e) exportiert:\n{target}\n"
                           "Jetzt in „DATEV Belegtransfer“ auf „Alle Belege hochladen“ klicken.", duration=8000)
        if result.skipped:
            show_message(self, "Nicht exportiert",
                         f"Diese Belege sind nicht in der Export-Datei enthalten:\n\n{_shortened(result.skipped)}")
        self.againCheck.setChecked(False)
        self.refresh()


def warn_if_exported(page, controller, document_type: str, record, name: str):
    """After a cancellation: the tax advisor may already have booked the document."""
    if (document_type, record.id) in controller.datev_exported():
        notify_warning(page, "Storno eines exportierten Belegs",
                       f"{name} wurde schon für DATEV exportiert. Bitte dem Steuerberater mitteilen.", duration=-1)
