"""
The Schematron checks of the e-invoices in a process of their own.

Saxon holds the Python interpreter lock while it compiles or runs a stylesheet: in the program process the window
froze for the compilation of the rules (about two seconds on the first check after the start) and for every check.
The service process starts with Schalk, compiles the rule sets right away and then answers check requests over a
pipe, so the rules are ready when the first invoice is sealed and the window keeps painting meanwhile.

If the process cannot be started or stops working, the checks run in the program process as before
(einvoice_validation decides); nothing is lost but the head start.
"""
import logging
import multiprocessing
import threading
from typing import List, Optional

logger = logging.getLogger(__name__)

# The first answer may have to wait for the compilation (a few seconds, longer right after an update)
ANSWER_TIMEOUT_S = 120


class ServiceUnavailable(Exception):
    """The service process is gone or did not answer: the caller checks in its own process."""


class CheckFailed(Exception):
    """The check raised an error in the service process: repeated in the program process, which reports it."""


def _serve(connection):
    """Entry of the service process: compile all rule sets, then answer requests until the pipe closes."""
    from src.utils import einvoice_validation as validation
    for stylesheet in validation.STYLESHEETS:
        try:
            validation._executable(stylesheet)
        except Exception:  # reported with the first request that needs it
            pass
    while True:
        try:
            request = connection.recv()
        except (EOFError, OSError):  # Schalk has ended
            return
        if request is None:
            return
        stylesheet, xml = request
        try:
            connection.send(("ok", validation.run_schematron_here(stylesheet, xml)))
        except Exception as e:
            try:
                connection.send(("error", f"{type(e).__name__}: {e}"))
            except (EOFError, OSError):
                return


class ValidationService:
    def __init__(self):
        context = multiprocessing.get_context("spawn")
        self._connection, child_connection = context.Pipe()
        self._process = context.Process(target=_serve, args=(child_connection,), name="schalk-pruefregeln",
                                        daemon=True)
        self._process.start()
        child_connection.close()
        self._lock = threading.Lock()

    def run(self, stylesheet: str, xml: bytes) -> List[str]:
        with self._lock:
            if not self._process.is_alive():
                raise ServiceUnavailable("Prüfprozess beendet")
            try:
                self._connection.send((stylesheet, xml))
                if not self._connection.poll(ANSWER_TIMEOUT_S):
                    raise ServiceUnavailable("Prüfprozess antwortet nicht")
                status, result = self._connection.recv()
            except (EOFError, OSError) as e:
                self._process.join(1)
                raise ServiceUnavailable(f"{e!r}, Exitcode {self._process.exitcode}") from e
        if status != "ok":
            raise CheckFailed(result)
        return result

    def stop(self):
        try:
            self._connection.send(None)
        except (EOFError, OSError):
            pass
        self._process.join(2)
        if self._process.is_alive():
            self._process.kill()
        self._connection.close()


_service: Optional[ValidationService] = None


def start():
    """Starts the service once per program run (a failure only costs the head start)."""
    global _service
    if _service is not None:
        return _service
    try:
        _service = ValidationService()
    except Exception:
        logger.warning("Prüfprozess für E-Rechnungen konnte nicht gestartet werden", exc_info=True)
        _service = None
    return _service


def stop():
    global _service
    if _service is not None:
        _service.stop()
        _service = None


def run(stylesheet: str, xml: bytes) -> Optional[List[str]]:
    """The violated rules from the service process; None if there is none (then the caller checks itself)."""
    global _service
    if _service is None:
        return None
    try:
        return _service.run(stylesheet, xml)
    except CheckFailed:
        return None
    except ServiceUnavailable as e:
        logger.warning("Prüfprozess nicht verfügbar (%s), Prüfung läuft im Programm", e)
        try:
            _service.stop()
        except Exception:
            pass
        _service = None
        return None
