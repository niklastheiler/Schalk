"""The document libraries are loaded on first use, not at start (they took about half a second to import)."""
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
HEAVY = ("reportlab", "facturx", "saxonche", "lxml", "pypdf", "PIL", "drafthorse", "requests", "stdnum")


def test_main_window_imports_no_document_libraries(tmp_path):
    # A fresh interpreter: the other tests have long imported these libraries in this one
    code = ("import sys, src.main, src.views.main_window; "
            f"print('LOADED:' + ' '.join(m for m in {HEAVY!r} if m in sys.modules))")
    env = dict(os.environ, SCHALK_DATA_DIR=str(tmp_path), QT_QPA_PLATFORM="offscreen")
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    # The UI library prints an advertisement of its own, so only our line counts
    assert [line for line in result.stdout.splitlines() if line.startswith("LOADED:")] == ["LOADED:"]
