import os
import sqlite3
import stat
import zipfile
from datetime import datetime
import pytest
from src.controllers.db_controller import DBController
from src.models import database
from src.models.database import DatabaseManager
from src.utils import backup, paths
from src.utils.archive import archive_file
from src.utils.backup import create_backup, restore_backup


def _folders(root):
    return {"app_data": str(root / "app_data"), "assets": str(root / "assets")}


def test_single_backup_file_with_documents(controller, tmp_path):
    source = tmp_path / "source"
    (source / "app_data" / "archive").mkdir(parents=True)
    (source / "assets").mkdir()
    big = os.urandom(10_000)
    (source / "app_data" / "archive" / "R-1.pdf").write_bytes(big)
    (source / "assets" / "logo.png").write_bytes(b"logo")
    controller.add_customer(company_name="Im Backup")

    path = tmp_path / "Schalk.backup"
    create_backup(controller.db.snapshot(), str(path), _folders(source))
    assert zipfile.is_zipfile(path) and not os.path.exists(f"{path}.tmp")

    target = tmp_path / "target"
    (target / "assets").mkdir(parents=True)
    (target / "assets" / "logo.png").write_bytes(b"vorhanden")
    restore_backup(controller.db, str(path), _folders(target))
    restored = target / "app_data" / "archive" / "R-1.pdf"
    assert restored.read_bytes() == big
    # Restored documents are archived documents again: read-only
    assert not os.stat(restored).st_mode & stat.S_IWRITE
    # Existing (read-only archived) files are never overwritten
    assert (target / "assets" / "logo.png").read_bytes() == b"vorhanden"


def test_damaged_old_or_foreign_files_are_rejected(controller, tmp_path):
    source = tmp_path / "source"
    (source / "app_data").mkdir(parents=True)
    (source / "app_data" / "R-1.pdf").write_bytes(os.urandom(50_000))
    path = tmp_path / "b.backup"
    create_backup(controller.db.snapshot(), str(path), _folders(source))
    data = path.read_bytes()

    # Cut off, or a byte changed inside the stored data: nothing is restored
    middle = len(data) // 2
    for name, damaged in (("truncated", data[:middle]), ("flipped", data[:middle] + bytes([data[middle] ^ 1]) + data[middle + 1:])):
        (tmp_path / f"{name}.backup").write_bytes(damaged)
        with pytest.raises(ValueError, match="beschädigt"):
            restore_backup(controller.db, str(tmp_path / f"{name}.backup"), {})
    assert not controller.db._restored

    (tmp_path / "alt.backup").write_bytes(b"SCHALKB\x02" + os.urandom(100))
    with pytest.raises(ValueError, match="älteren Schalk-Version"):
        restore_backup(controller.db, str(tmp_path / "alt.backup"), {})
    other = tmp_path / "fremd.backup"
    with zipfile.ZipFile(other, "w") as zipf:
        zipf.writestr("schalk.db", b"x")
    with pytest.raises(ValueError, match="kein Schalk-Backup"):
        restore_backup(controller.db, str(other), {})


def test_paths_outside_the_folder_are_ignored(tmp_path):
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zipf:
        zipf.writestr("assets/../../evil.txt", "x")
        zipf.writestr("assets/ok.txt", "ok")
    target = tmp_path / "t" / "assets"
    with zipfile.ZipFile(archive) as zipf:
        backup._extract_missing(zipf, {"assets": str(target)})
    assert (target / "ok.txt").read_text() == "ok" and not (tmp_path / "evil.txt").exists()


def test_documents_dated_before_1980(controller, tmp_path):
    """ZIP cannot store such a time stamp: one old receipt made every backup fail."""
    source = tmp_path / "source"
    (source / "app_data").mkdir(parents=True)
    old = source / "app_data" / "Beleg.pdf"
    old.write_bytes(b"%PDF-1.4 alt")
    stamp = datetime(1975, 6, 1).timestamp()
    os.utime(old, (stamp, stamp))
    path = tmp_path / "Schalk.backup"
    create_backup(controller.db.snapshot(), str(path), _folders(source))
    with zipfile.ZipFile(path) as zipf:
        assert zipf.read("app_data/Beleg.pdf") == b"%PDF-1.4 alt"
    # Archived copies no longer take over the time stamp of the original
    copy, _ = archive_file(str(old), str(tmp_path / "archiv"))
    assert os.path.getmtime(copy) > datetime(1980, 1, 2).timestamp()


def test_failed_restore_keeps_the_database(controller, tmp_path, monkeypatch):
    """
    The database was replaced before the documents were added: a full disk then lost everything entered since
    the backup, and the cut-off document was kept by the next attempt (it only adds missing files).
    """
    c = controller
    source = tmp_path / "source"
    (source / "app_data" / "archive").mkdir(parents=True)
    document = os.urandom(10_000)
    (source / "app_data" / "archive" / "R-1.pdf").write_bytes(document)
    c.add_customer(company_name="Im Backup")
    path = tmp_path / "Schalk.backup"
    create_backup(c.db.snapshot(), str(path), _folders(source))
    c.add_customer(company_name="Nach dem Backup")
    target = tmp_path / "target"

    def disk_full(src, dst, *args, **kwargs):
        dst.write(src.read(100))
        raise OSError(28, "Nicht genügend Speicherplatz")

    with monkeypatch.context() as m:
        m.setattr(backup.shutil, "copyfileobj", disk_full)
        with pytest.raises(OSError):
            restore_backup(c.db, str(path), _folders(target))
    assert not c.db.restored
    assert list((target / "app_data" / "archive").iterdir()) == [] # neither a cut-off document nor a .part file

    def no_rights(*args):
        raise PermissionError("Zugriff verweigert")

    c.db.flush() # "Nach dem Backup" is on disk before writing fails
    with monkeypatch.context() as m:
        m.setattr(database, "_write_atomic", no_rights)
        with pytest.raises(PermissionError):
            restore_backup(c.db, str(path), _folders(target))
    assert not c.db.restored
    assert (target / "app_data" / "archive" / "R-1.pdf").read_bytes() == document

    # The program goes on saving as before: nothing entered before or after the attempts is lost
    c.add_customer(company_name="Danach")
    c.close()
    reopened = DBController(DatabaseManager(paths.DB_PATH, paths.KEY_PATH))
    try:
        names = [x.company_name for x in reopened.get_customers()]
    finally:
        reopened.close()
    assert sorted(names) == ["Danach", "Im Backup", "Nach dem Backup"]


def test_foreign_database_is_rejected_before_documents_are_added(controller, tmp_path):
    source = tmp_path / "source"
    (source / "app_data").mkdir(parents=True)
    (source / "app_data" / "R-1.pdf").write_bytes(b"%PDF-1.4")
    foreign = sqlite3.connect(":memory:")
    foreign.execute("CREATE TABLE t (x)")
    path = tmp_path / "fremd.backup"
    create_backup(foreign.serialize(), str(path), _folders(source))
    target = tmp_path / "target"
    with pytest.raises(ValueError, match="keine Schalk-Datenbank"):
        restore_backup(controller.db, str(path), _folders(target))
    assert not target.exists() and not controller.db.restored


def test_import_in_the_settings(window, monkeypatch):
    """A failed import goes on with the current data; once the database was replaced, Schalk must restart."""
    from PySide6.QtCore import QProcess
    from PySide6.QtWidgets import QApplication, QFileDialog
    from src.views import settings_interface
    errors, shown, restarts = [], [], []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("Schalk.backup", "")))
    monkeypatch.setattr(settings_interface, "notify_error", lambda parent, title, text="", duration=0: errors.append(text))
    monkeypatch.setattr(settings_interface, "show_message", lambda parent, title, text: shown.append(title))
    monkeypatch.setattr(QProcess, "startDetached", staticmethod(lambda *a: restarts.append("start")))
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: restarts.append("quit")))

    def disk_full(db, path, folders):
        raise OSError(28, "Nicht genügend Speicherplatz")

    monkeypatch.setattr(settings_interface, "restore_backup", disk_full)
    window.settings_interface.import_backup()
    assert len(errors) == 1 and errors[0].endswith("Die bisherigen Daten sind unverändert.") and not restarts

    def replaced_then_failed(db, path, folders):
        db._writer.close()
        db._restored = True
        raise OSError("Zugriff verweigert")

    monkeypatch.setattr(settings_interface, "restore_backup", replaced_then_failed)
    window.settings_interface.import_backup()
    assert shown == ["Backup eingespielt, aber nicht vollständig"] and restarts == ["start", "quit"] and len(errors) == 1
