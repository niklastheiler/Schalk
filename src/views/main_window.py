import functools
import weakref
from datetime import datetime
import shiboken6
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox
from qfluentwidgets import FluentIcon as FIF, FluentWindow, InfoBar, InfoBarPosition, MessageBox, Theme, setTheme, setThemeColor
from src.controllers.db_controller import DBController
from src.utils import paths
from src.utils.document_colors import DEFAULT_DOCUMENT_COLOR, document_color
from src.utils.signal_bus import SignalBus
from src.views.analysis_interface import AnalysisInterface
from src.views.auto_backup import AutoBackup
from src.views.bank_statement_interface import BankStatementInterface
from src.views.common import MONTH_NAMES, ask_discard_changes
from src.views.cashbook_interface import CashbookInterface
from src.views.customer_interface import CustomerInterface
from src.views.datev_interface import DatevInterface
from src.views.incoming_invoice_interface import IncomingInvoiceInterface
from src.views.invoice_interface import InvoiceInterface
from src.views.quote_interface import QuoteInterface
from src.views.reminder_interface import ReminderInterface
from src.views.settings_interface import SettingsInterface
from src.views.transitions import SnapshotTransition
from src.views.update_notifier import UpdateNotifier
from src.views.warmup import preload_document_libraries


# Narrowest window (in logical pixels) in which the expanded menu stays beside the pages
NAVIGATION_INLINE_WIDTH = 1100

# The tabs in the order of the menu, which is also the order in which they are built: the first one (the start
# page) right away, the others one by one while Schalk is idle after the start (building all of them took about
# half a second before the window could appear). A tab opened earlier is built at that moment.
# (attribute, object name = route key of the menu, icon, text, constructor)
PAGES = (
    ("invoice_interface", "InvoiceInterface", FIF.DOCUMENT, "Kundenrechnungen",
     lambda c, parent: InvoiceInterface(c, parent)),
    ("supplier_invoice_interface", "IncomingInvoiceInterface_Lieferant", FIF.SHOPPING_CART, "Lieferantenrechnungen",
     lambda c, parent: IncomingInvoiceInterface(c, "Lieferant", parent)),
    ("other_invoice_interface", "IncomingInvoiceInterface_Sonstige", FIF.FOLDER, "Sonstige Rechnungen",
     lambda c, parent: IncomingInvoiceInterface(c, "Sonstige", parent)),
    ("cashbook_interface", "CashbookInterface", FIF.CALENDAR, "Kassenbuch",
     lambda c, parent: CashbookInterface(c, parent)),
    ("quote_interface", "QuoteInterface", FIF.SEND, "Angebote", lambda c, parent: QuoteInterface(c, parent)),
    ("reminder_interface", "ReminderInterface", FIF.MESSAGE, "Mahnungen", lambda c, parent: ReminderInterface(c, parent)),
    ("customer_interface", "CustomerInterface", FIF.PEOPLE, "Kunden", lambda c, parent: CustomerInterface(c, parent)),
    ("analysis_interface", "AnalysisInterface", FIF.PIE_SINGLE, "Auswertung",
     lambda c, parent: AnalysisInterface(c, parent)),
    ("datev_interface", "DatevInterface", FIF.SHARE, "DATEV", lambda c, parent: DatevInterface(c, parent)),
    ("bank_statement_interface", "BankStatementInterface", FIF.LIBRARY, "Kontoauszüge",
     lambda c, parent: BankStatementInterface(c, parent)),
    ("settings_interface", "SettingsInterface", FIF.SETTING, "Einstellungen",
     lambda c, parent: SettingsInterface(c, parent)),
)
# After the first frame: time for the window to settle, then one tab per pause (input in between is handled)
FIRST_BUILD_DELAY_MS = 300
BUILD_PAUSE_MS = 30


class _MouseNavigation(QObject):
    """
    Back and forward buttons of the mouse anywhere in the main window (not in dialogs). The filter sits on the
    window's QWindow, which receives every mouse press of the main window before its widgets do, but not the paint,
    timer and layout events of all widgets (an application-wide filter ran Python for each of those, thousands per
    second while a page was built). Owned by the application: it never refers to a destroyed window (only a weak
    reference, checked before use).
    """
    _instance = None

    @classmethod
    def attach(cls, window):
        if cls._instance is None or not shiboken6.isValid(cls._instance):
            cls._instance = cls(QApplication.instance())
        instance = cls._instance
        instance._window = weakref.ref(window)
        window.winId()  # creates the QWindow if it does not exist yet
        window.windowHandle().installEventFilter(instance)
        return instance

    def __init__(self, parent):
        super().__init__(parent)
        self._window = lambda: None

    def eventFilter(self, watched, event):
        if event.type() != QEvent.MouseButtonPress or event.button() not in (Qt.BackButton, Qt.ForwardButton):
            return False
        window = self._window()
        if window is None or not shiboken6.isValid(window) or QApplication.activeModalWidget() is not None \
                or QApplication.activeWindow() is not window:
            return False
        if event.button() == Qt.BackButton:
            window.go_back()
        else:
            window.go_forward()
        return True


class MainWindow(FluentWindow):
    integrityChecked = Signal(list)
    # invoice_interface, cashbook_interface, ...: the tabs, built on first use (see PAGES)
    for _attribute, *_ in PAGES:
        locals()[_attribute] = property(functools.partial(lambda self, attribute: self._page(attribute),
                                                          attribute=_attribute))
    del _attribute

    def __init__(self, db_controller: DBController):
        super().__init__()
        self.db_controller = db_controller
        self.init_window()

        self._pages = {}
        attribute, _, icon, text, create = PAGES[0]
        start_page = self._pages[attribute] = create(db_controller, self)
        self.addSubInterface(start_page, icon, text)
        for attribute, route_key, icon, text, create in PAGES[1:]:
            # Only the menu entry for now; the tab itself is built later (see _page)
            self.navigationInterface.addItem(routeKey=route_key, icon=icon, text=text, tooltip=text,
                                             onClick=functools.partial(self._open_page, attribute))
        self.navigationInterface.setCurrentItem(start_page.objectName())
        self._settled = False  # all tabs built and the document libraries loaded (see _build_next_page)
        self._build_timer = QTimer(self, singleShot=True)
        self._build_timer.timeout.connect(self._build_next_page)
        self._guard_tab_changes()
        # Tabs visited, for the back and forward buttons of the mouse
        self._history = [self.stackedWidget.currentWidget()]
        self._history_pos = 0
        self._navigating = False
        self.stackedWidget.currentChanged.connect(self._remember_tab)
        # A separate filter object: it may still be called while the window is being destroyed; it touches the
        # window only for the two mouse buttons
        self._mouse_navigation = _MouseNavigation.attach(self)

        self.updates = UpdateNotifier(self)
        self.auto_backup = AutoBackup(self)
        SignalBus.get().saveFailed.connect(self._on_save_failed)
        # Overdue invoices are re-evaluated hourly so a long running session stays correct
        self._overdue_timer = QTimer(self, interval=60 * 60 * 1000)
        self._overdue_timer.timeout.connect(db_controller.refresh_overdue)
        self._overdue_timer.start()

    def apply_color(self):
        name = self.db_controller.get_setting("document_color", DEFAULT_DOCUMENT_COLOR)
        if name != getattr(self, "_applied_color", None):
            self._applied_color = name
            setThemeColor(document_color(name))

    def init_window(self):
        # The interface is enlarged (see main.UI_SCALE) and Windows may scale as well: the window never asks for
        # more than the screen has
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1280, screen.width()), min(820, screen.height()))
        self.setMinimumWidth(min(900, screen.width()))
        self.setWindowTitle('Schalk')
        setTheme(Theme.LIGHT)
        # The colour chosen in the settings is the accent of the program as well as of the documents
        self.apply_color()
        SignalBus.get().settingsChanged.connect(self.apply_color)
        self.navigationInterface.setExpandWidth(240)
        # Below this width the menu stays collapsed to icons and opens over the content, so the pages keep room
        self.navigationInterface.setMinimumExpandWidth(NAVIGATION_INLINE_WIDTH)
        self.move(screen.center().x() - self.width() // 2, screen.center().y() - self.height() // 2)

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_navigation_expanded", False):
            # Expanded on start; afterwards the menu button collapses and expands it as usual
            self._navigation_expanded = True
            # The other tabs and the document libraries, once the window is on screen
            self._build_timer.start(FIRST_BUILD_DELAY_MS)
            if self.width() >= NAVIGATION_INLINE_WIDTH:
                QTimer.singleShot(0, self, lambda: self.navigationInterface.expand(useAni=False))

    # --- Tabs built on demand ---
    def _page(self, attribute: str):
        """The tab, built now if it does not exist yet."""
        page = self._pages.get(attribute)
        if page is None:
            spec = next(spec for spec in PAGES if spec[0] == attribute)
            page = self._pages[attribute] = spec[4](self.db_controller, self)
            assert page.objectName() == spec[1], "the route key of the menu must be the object name of the tab"
            page.setProperty("isStackedTransparent", False)
            self.stackedWidget.addWidget(page)
            if attribute == "settings_interface":
                page.updateCheckRequested.connect(self.updates.check_now)
                page.autoBackupRequested.connect(self.auto_backup.run_now)
        return page

    def _open_page(self, attribute: str, *_checked):
        # The menu passes the "checked" state of its button along
        self.switchTo(self._page(attribute))

    def _build_next_page(self):
        """Builds the next tab not built yet (order of the menu); afterwards the document libraries are loaded."""
        missing = [spec[0] for spec in PAGES if spec[0] not in self._pages]
        if missing:
            self._page(missing[0])
        if len(missing) > 1:
            self._build_timer.start(BUILD_PAUSE_MS)
        else:
            preload_document_libraries(when_done=self._on_settled)

    def _on_settled(self):
        self._settled = True

    def _guard_tab_changes(self):
        """
        Before leaving a tab with unsaved input the user decides: discard (the input is reset and the new tab
        opens) or stay (nothing changes, the menu keeps the current tab selected). Installed on the stacked
        widget itself, so the menu, the back arrow and programmatic switches are all covered.
        """
        stacked = self.stackedWidget
        switch = stacked.setCurrentWidget
        # The library's animation moved the real page and repainted all of it in every frame; the snapshot
        # transition moves a picture of it instead (see transitions.py), the switch itself is instant
        stacked.setAnimationEnabled(False)
        self._transition = SnapshotTransition(stacked.view)

        def guarded(widget, popOut=True):
            current = stacked.currentWidget()
            if widget is not current and current is not None and not self.leave_allowed(current):
                self.navigationInterface.setCurrentItem(current.objectName())
                return
            changing = widget is not current and current is not None
            outgoing = self._transition.snapshot(current) if changing and popOut and stacked.isVisible() else None
            switch(widget, popOut)
            if changing and stacked.currentWidget() is widget:
                self._transition.start(widget, outgoing)
        stacked.setCurrentWidget = guarded

    # --- Back and forward buttons of the mouse ---
    def _remember_tab(self, _index=None):
        current = self.stackedWidget.currentWidget()
        if self._navigating or current is self._history[self._history_pos]:
            return
        del self._history[self._history_pos + 1:]
        self._history.append(current)
        self._history_pos = len(self._history) - 1

    def go_back(self):
        """Back: closes an open editor (asking about unsaved input), otherwise the previously visited tab."""
        view = self.stackedWidget.currentWidget()
        editor = getattr(view, "editor", None)
        if editor is not None and view.stackedWidget.currentWidget() is editor:
            view.leave_editor()
            return
        self._go_to(self._history_pos - 1)

    def go_forward(self):
        self._go_to(self._history_pos + 1)

    def _go_to(self, position: int):
        if not 0 <= position < len(self._history):
            return
        self._navigating = True
        try:
            if self.switchTo(self._history[position]):
                self._history_pos = position
        finally:
            self._navigating = False

    def switchTo(self, interface) -> bool:
        """Switches the tab; False if the user stayed because of unsaved input."""
        super().switchTo(interface)
        return self.stackedWidget.currentWidget() is interface

    def leave_allowed(self, view) -> bool:
        if not getattr(view, "has_unsaved_changes", None) or not view.has_unsaved_changes():
            return True
        if not ask_discard_changes(self):
            return False
        view.discard_changes()
        return True

    def open_invoice(self, invoice_id: int):
        # First the tab (which may ask about unsaved input), then the invoice: an open draft in the invoice
        # editor is not replaced without asking either
        if not self.switchTo(self.invoice_interface) or not self.leave_allowed(self.invoice_interface):
            return
        self.invoice_interface.show_editor(invoice_id)

    def backup_due(self) -> bool:
        """True if no backup was made in the current month yet."""
        last = self.db_controller.get_setting("last_backup")
        try:
            last = datetime.fromisoformat(last) if last else None
        except ValueError:
            last = None
        now = datetime.now()
        return last is None or (last.year, last.month) != (now.year, now.month)

    def remind_of_backup_when_ready(self, attempts: int = 40):
        """
        The reminder appears only once the window is really on screen and done with the work after the start
        (building the tabs, loading the document libraries): right after an update the first start is slow
        (Windows checks the new program files), and a dialog opened before the window was painted, or while it was
        busy, showed its grey mask long before the dialog itself.
        """
        handle = self.windowHandle()
        ready = self.isVisible() and handle is not None and handle.isExposed() and not self.isMinimized() \
            and self._settled
        if not ready and attempts > 0:
            QTimer.singleShot(500, self, lambda: self.remind_of_backup_when_ready(attempts - 1))
            return
        if ready:
            # One more round of the event loop, so the maximized window is laid out and painted first
            QTimer.singleShot(300, self, self.remind_of_backup)

    def remind_of_backup(self):
        """
        At the start of every month (and on each start until it is done): ask for a backup. With automatic backups
        nothing is asked, only a missing one of today is made up for.
        """
        if self.auto_backup.enabled():
            self.auto_backup.run_if_due()
            return
        if not self.backup_due():
            return
        month = f"{MONTH_NAMES[datetime.now().month - 1]} {datetime.now().year}"
        box = MessageBox("Monatliches Backup",
                         f"Für {month} wurde noch kein Backup erstellt. Ein Backup sichert alle Daten und Dokumente in einer "
                         "Datei, z. B. auf einem USB-Stick, und schützt sie bei einem Defekt oder PC-Wechsel.\n\n"
                         "Tipp: Unter Einstellungen > Sicherheit & GoBD lässt sich ein Ordner für automatische Backups wählen.",
                         self)
        box.yesButton.setText("Backup jetzt erstellen")
        box.cancelButton.setText("Später")
        if box.exec():
            self.switchTo(self.settings_interface)
            self.settings_interface.export_backup()

    def check_integrity_on_startup(self):
        """GoBD: warn if booked data was altered outside the app. Runs in the background."""
        self.integrityChecked.connect(self._on_integrity_checked)
        self.db_controller.verify_integrity_async(self.integrityChecked.emit, check_files=False)

    def _on_integrity_checked(self, problems: list):
        if problems:
            InfoBar.error(
                title="GoBD-Integritätsprüfung",
                content=f"{len(problems)} Abweichung(en) gefunden. Details unter Einstellungen > Sicherheit & GoBD.",
                isClosable=True, position=InfoBarPosition.TOP, duration=-1, parent=self)

    def _on_save_failed(self, message: str):
        InfoBar.error(title="Speichern fehlgeschlagen",
                      content=f"Die Daten konnten nicht auf die Festplatte geschrieben werden: {message}\nDetails: {paths.LOG_PATH}",
                      isClosable=True, position=InfoBarPosition.TOP, duration=-1, parent=self)

    def closeEvent(self, event):
        # Unsaved input in any tab: discard or stay (the window stays open)
        for view in [self.stackedWidget.currentWidget()] + [self.stackedWidget.widget(i) for i in range(self.stackedWidget.count())]:
            if not self.leave_allowed(view):
                self.switchTo(view)
                event.ignore()
                return
        try:
            # Wait for the background writer so no change is lost
            if self.auto_backup.enabled():
                # Saved first: the backup takes a moment and Windows may not wait for it when it shuts down
                self.db_controller.db.save()
                self.db_controller.db.flush()
                self.auto_backup.run_on_close()
            self.db_controller.close()
        except Exception as e:
            QMessageBox.critical(self, "Schalk", f"Die letzten Änderungen konnten nicht gespeichert werden:\n{e}\n\n"
                                                 "Bitte freien Speicherplatz und Zugriffsrechte prüfen und erneut schließen.")
            event.ignore()
            return
        # Only after everything is saved: a downloaded update replaces the program files once Schalk has exited
        self.updates.install_on_exit()
        super().closeEvent(event)
