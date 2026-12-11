"""
Loads the document libraries (PDF, ZUGFeRD/XRechnung, receipt recognition) while Schalk is idle after the start, so
the first PDF or e-invoice does not wait for them (about a second). They are imported lazily (PEP 810), so the
start does not pay for them either.

The heavy pure Python imports run on a worker thread: the interpreter lock changes hands every few milliseconds,
the window stays responsive. The modules that load Saxon follow on the main thread (Saxon must not be used outside
of it); by then everything they need is loaded and they take a few milliseconds.
"""
import importlib
import logging
import threading
from PySide6.QtCore import QObject, QTimer, Signal

logger = logging.getLogger(__name__)

# On the worker thread, cheapest first; each brings its dependencies
THREAD_MODULES = (
    "stdnum.iban", "stdnum.bic", "stdnum.eu.vat", "stdnum.de.stnr",
    "lxml.etree",
    "src.utils.einvoice_parser",
    "src.utils.pdf_text_guess",   # pypdf
    "src.utils.pdfa",             # PIL, pypdf
    "src.utils.pdf_generator",    # reportlab
    "src.utils.zugferd_generator",  # drafthorse
    "facturx",
)
# Afterwards on the main thread (they import saxonche)
MAIN_THREAD_MODULES = (
    "src.utils.einvoice_validation",
    "src.utils.invoice_documents",
    "src.utils.receipt_recognition",
)


def _import_all(names):
    for name in names:
        try:
            importlib.import_module(name)
        except Exception:  # only a head start: the action that needs the module imports it again and reports
            logger.warning("Vorladen von %s fehlgeschlagen", name, exc_info=True)


class _Warmup(QObject):
    threadDone = Signal()  # emitted on the worker thread, delivered on the main thread

    def __init__(self):
        super().__init__()
        self.done = False
        self._callbacks = []
        self.threadDone.connect(self._continue_on_main_thread)

    def when_done(self, callback):
        if self.done:
            callback()
        else:
            self._callbacks.append(callback)

    def start(self):
        threading.Thread(target=self._run_thread, name="schalk-warmup", daemon=True).start()

    def _run_thread(self):
        _import_all(THREAD_MODULES)
        self.threadDone.emit()

    def _continue_on_main_thread(self):
        # One module per pass of the event loop
        remaining = list(MAIN_THREAD_MODULES)

        def step():
            _import_all(remaining[:1])
            del remaining[:1]
            if remaining:
                QTimer.singleShot(0, step)
            else:
                self.done = True
                for callback in self._callbacks:
                    callback()
                self._callbacks.clear()
        step()


_warmup = None


def preload_document_libraries(when_done=None):
    """
    Starts loading once per process (a second window finds the modules loaded); when_done is called on the main
    thread once everything is loaded.
    """
    global _warmup
    if _warmup is None:
        _warmup = _Warmup()
        _warmup.start()
    if when_done is not None:
        _warmup.when_done(when_done)
