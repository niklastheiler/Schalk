import logging
import threading
from datetime import datetime
from PySide6.QtCore import QEventLoop, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication
from qfluentwidgets import MessageBox, StateToolTip
from src.utils import paths
from src.utils.backup import create_daily_backup
from src.views.common import notify_error, notify_success

logger = logging.getLogger(__name__)
CHECK_INTERVAL_MS = 60 * 60 * 1000


class AutoBackup(QObject):
    """
    Automatic backup into the folder of the settings ("backup_dir", empty = switched off): every time Schalk is
    closed, and in the background if there is none of today yet. The latter covers a computer that was switched off
    before the backup was complete (made up for on the next start) and a Schalk that stays open for days.
    """

    finished = Signal(str, str) # path, error message ("" = success)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.controller = window.db_controller
        self._running = False
        self._announce = False
        self._loop = None # set while Schalk is closing and waits for the backup
        self._error = ""
        self.finished.connect(self._on_finished)
        self._timer = QTimer(self, interval=CHECK_INTERVAL_MS)
        self._timer.timeout.connect(self.run_if_due)
        self._timer.start()

    def enabled(self) -> bool:
        db = self.controller.db
        return bool(self.controller.get_setting("backup_dir")) and not db.restored and not db.closed

    def run_if_due(self):
        last = self.controller.get_setting("last_auto_backup")
        if self.enabled() and last[:10] != datetime.now().date().isoformat():
            self._start()

    def run_now(self):
        """After the folder was chosen: shows right away that it works."""
        self._announce = True
        self._start()

    def _start(self):
        if self._running or not self.enabled():
            return
        self._running = True
        # The state of this moment; packing all documents runs in the background
        snapshot, directory = self.controller.db.snapshot(), self.controller.get_setting("backup_dir")
        folders = paths.backup_folders()

        def run():
            path = error = ""
            try:
                path = create_daily_backup(snapshot, directory, folders)
            except Exception as e:
                logger.exception("Automatisches Backup fehlgeschlagen")
                error = str(e) or type(e).__name__
            try:
                self.finished.emit(path, error)
            except RuntimeError:
                pass # window already gone

        threading.Thread(target=run, name="schalk-auto-backup").start()

    def _on_finished(self, path: str, error: str):
        self._running = False
        self._error = error
        announce, self._announce = self._announce, False
        if not error:
            now = datetime.now().isoformat(timespec="seconds")
            self.controller.set_settings({"last_auto_backup": now, "last_backup": now})
            logger.info("Automatisches Backup: %s", path)
        if self._loop is not None:
            self._loop.quit()
        elif error:
            notify_error(self.window, "Automatisches Backup fehlgeschlagen",
                         f"{error}\nOrdner: Einstellungen > Sicherheit & GoBD", duration=-1)
        elif announce:
            notify_success(self.window, "Backup erstellt", path, duration=5000)

    def _wait(self):
        while self._running:
            self._loop = QEventLoop()
            # Nothing may be changed any more while the backup is written
            self._loop.exec(QEventLoop.ExcludeUserInputEvents)
            self._loop = None

    def run_on_close(self):
        """Backs up the final state and waits for it. If it fails, the user decides: try again or close without."""
        if not self.enabled():
            return
        tip = StateToolTip("Backup wird erstellt", "Schalk schließt sich danach von selbst.", self.window)
        tip.closeButton.hide()
        tip.move(tip.getSuitablePos())
        tip.show()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self._wait() # one started earlier has an older state
            while True:
                self._start()
                self._wait()
                # Windows is shutting down: no time for questions, the next start makes up for it
                if not self._error or QApplication.instance().isSavingSession():
                    return
                QApplication.restoreOverrideCursor()
                try:
                    again = self._ask_again(self._error)
                finally:
                    QApplication.setOverrideCursor(Qt.WaitCursor)
                if not again:
                    return
        finally:
            QApplication.restoreOverrideCursor()
            tip.close()

    def _ask_again(self, error: str) -> bool:
        box = MessageBox("Backup nicht erstellt",
                         f"{error}\n\nDeine Daten sind auf diesem Computer gespeichert, aber das Backup fehlt. "
                         "Ist z. B. der USB-Stick eingesteckt?", self.window)
        box.yesButton.setText("Erneut versuchen")
        box.cancelButton.setText("Ohne Backup schließen")
        return bool(box.exec())
