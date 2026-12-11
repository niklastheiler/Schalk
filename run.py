import multiprocessing
import sys

# The process that checks e-invoices (src/utils/validation_service.py) is this EXE started again: it must run its
# task and nothing else
multiprocessing.freeze_support()

if sys.version_info < (3, 15):
    sys.exit("Schalk benötigt Python 3.15.")
if sys.platform != "win32":
    sys.exit("Schalk läuft ausschließlich unter Windows.")
# Windows 11 24H2 (build 26100) or later
if sys.getwindowsversion().build < 26100:
    import ctypes
    message = "Schalk benötigt Windows 11 in der Version 24H2 oder neuer."
    ctypes.windll.user32.MessageBoxW(None, message, "Schalk", 0x10) # MB_ICONERROR
    sys.exit(message)

if __name__ == '__main__' and "--selbsttest" in sys.argv:
    # Check of the built EXE in a temporary data folder (set before src.utils.paths is imported)
    import os
    import tempfile
    os.environ["SCHALK_DATA_DIR"] = tempfile.mkdtemp(prefix="schalk_selbsttest_")
    try:
        from src.selftest import run
    except BaseException:
        # A missing module of the build: reported in the file, the windowed EXE would show a dialog nobody closes
        import traceback
        with open(os.path.join(tempfile.gettempdir(), "schalk_selbsttest.log"), "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())
        sys.exit(1)
    sys.exit(run())

if __name__ == '__main__':
    from src.main import main
    sys.exit(main())
