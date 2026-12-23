import os
import time
import zipfile
from datetime import date, datetime, timedelta
import pytest
from PySide6.QtWidgets import QFileDialog
from qfluentwidgets import MessageBox
from src.controllers.db_controller import DBController
from src.models.database import DatabaseManager
from src.utils import backup, paths
from src.utils.backup import DAYS_KEPT, MONTHS_KEPT, create_daily_backup, daily_backups, restore_backup
from src.views import settings_interface


@pytest.fixture
def target(tmp_path):
    folder = tmp_path / "usb"
    folder.mkdir()
    return folder


def _wait(window, qapp):
    deadline = time.monotonic() + 30
    while window.auto_backup._running and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert not window.auto_backup._running


def _customers(path, tmp_path):
    """The customers in a backup, restored into a new data folder."""
    db = DatabaseManager(str(tmp_path / "neu" / "schalk.enc.db"), str(tmp_path / "neu" / "schalk.key"))
    restore_backup(db, str(path), {})
    c = DBController(DatabaseManager(db.db_path, db.key_path))
    try:
        return [x.company_name for x in c.get_customers()]
    finally:
        c.close()


def test_backup_on_every_close(window, controller, target, tmp_path):
    controller.set_setting("backup_dir", str(target))
    os.makedirs(paths.RECEIPTS_DIR, exist_ok=True)
    with open(os.path.join(paths.RECEIPTS_DIR, "Beleg.pdf"), "wb") as f:
        f.write(b"%PDF-1.4")
    controller.add_customer(company_name="Kurz vor Schluss")
    assert window.close()
    (name,) = os.listdir(target)
    assert name.startswith("Schalk_") and name.endswith(f"_{date.today().isoformat()}.backup")
    with zipfile.ZipFile(target / name) as zipf:
        assert zipf.read("assets/receipts/Beleg.pdf") == b"%PDF-1.4"
    assert _customers(target / name, tmp_path) == ["Kurz vor Schluss"]
    reopened = DBController(DatabaseManager(paths.DB_PATH, paths.KEY_PATH))
    assert reopened.get_setting("last_auto_backup")[:10] == date.today().isoformat()
    reopened.close()


def test_switched_off_by_default(window, controller):
    assert window.close() and controller.db.closed
    assert controller.get_setting("last_auto_backup") == ""


def test_unreachable_folder_on_close(window, controller, target, monkeypatch):
    """USB stick not connected: try again after connecting it, or close without a backup; the data is saved anyway."""
    stick = target / "stick"
    controller.set_setting("backup_dir", str(stick))
    asked = []

    def connect(box):
        assert "nicht erreichbar" in box.contentLabel.text()
        window.close() # closed again meanwhile: Qt ignores it
        assert not controller.db.closed
        asked.append(1)
        if len(asked) == 2:
            stick.mkdir()
        return 1
    monkeypatch.setattr(MessageBox, "exec", connect)
    assert window.close()
    assert len(asked) == 2 and len(os.listdir(stick)) == 1


def test_close_without_backup(window, controller, target, monkeypatch):
    controller.set_setting("backup_dir", str(target / "fehlt"))
    controller.add_customer(company_name="Bleibt")
    monkeypatch.setattr(MessageBox, "exec", lambda self: 0)
    assert window.close()
    reopened = DBController(DatabaseManager(paths.DB_PATH, paths.KEY_PATH))
    assert len(reopened.get_customers()) == 1 and not reopened.get_setting("last_auto_backup")
    reopened.close()


def test_missing_backup_of_today_is_made_up_for(window, controller, qapp, target, monkeypatch):
    asked = []
    monkeypatch.setattr(MessageBox, "exec", lambda self: asked.append(1) or 0)
    yesterday = (datetime.now() - timedelta(days=1)).isoformat()
    controller.set_settings({"backup_dir": str(target), "last_auto_backup": yesterday, "last_backup": ""})
    window.remind_of_backup()
    _wait(window, qapp)
    (name,) = os.listdir(target)
    # Neither asked nor made again on the same day
    os.remove(target / name)
    window.remind_of_backup()
    _wait(window, qapp)
    assert not asked and os.listdir(target) == [] and not window.backup_due()


def test_restored_data_is_not_overwritten(window, controller, target):
    """After a backup was restored, the program closes with its old state: that must not become today's backup."""
    controller.set_setting("backup_dir", str(target))
    controller.db.restore_database(controller.db.snapshot())
    assert window.close() and os.listdir(target) == []


def test_old_backups_are_deleted(tmp_path, target, controller, monkeypatch):
    monkeypatch.setattr(backup.platform, "node", lambda: "Büro PC")
    start = date.today() - timedelta(days=1500)
    for i in range(1500):
        (target / f"Schalk_B-ro-PC_{start + timedelta(days=i)}.backup").write_bytes(b"x")
    others = ["Schalk_Laptop_2020-01-01.backup", "Schalk_Backup_20200101_120000.backup", "Foto.jpg"]
    for name in others:
        (target / name).write_bytes(b"x")
    path = create_daily_backup(controller.db.snapshot(), str(target), {})
    names = os.listdir(target)
    assert set(others) <= set(names) # only its own automatic backups
    own = sorted(name for name in names if name.startswith("Schalk_B-ro-PC_"))
    assert own[-1] == os.path.basename(path)
    days = [date.fromisoformat(name[-17:-7]) for name in own]
    assert days[-DAYS_KEPT:] == [date.today() - timedelta(days=i) for i in range(DAYS_KEPT - 1, -1, -1)]
    # Older ones: the last of each of the past 12 months and of each past year
    today = date.today()
    months, first = set(), today.replace(day=1)
    for _ in range(MONTHS_KEPT):
        months.add(first - timedelta(days=1))
        first = (first - timedelta(days=1)).replace(day=1)
    years = {date(year, 12, 31) for year in range(start.year, today.year)}
    assert set(days[:-DAYS_KEPT]) == (months | years) - set(days[-DAYS_KEPT:])


def test_failed_backup_keeps_the_one_before(controller, target, monkeypatch):
    path = create_daily_backup(controller.db.snapshot(), str(target), {})
    before = open(path, "rb").read()
    monkeypatch.setattr(zipfile.ZipFile, "testzip", lambda self: "schalk.db")
    with pytest.raises(OSError, match="Datenträger"):
        create_daily_backup(controller.db.snapshot(), str(target), {})
    assert open(path, "rb").read() == before and os.listdir(target) == [os.path.basename(path)]


def test_choose_folder_in_the_settings(window, controller, qapp, target, monkeypatch):
    shown, questions, answer = [], [], [False]
    chosen = [paths.DATA_DIR]
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: chosen[0]))
    monkeypatch.setattr(settings_interface, "show_message", lambda parent, title, text: shown.append(title))
    monkeypatch.setattr(settings_interface, "confirm", lambda parent, title, text: questions.append(title) or answer[0])
    monkeypatch.setattr(paths, "DATA_DIR", str(target.parent / "daten"))
    page = window.settings_interface
    chosen[0] = str(target.parent / "daten" / "app_data")
    page.choose_backup_dir()
    assert shown == ["Anderer Ordner nötig"]
    # Backups of the old computer, nothing entered yet: today's backup must not be replaced by an empty one
    chosen[0] = str(target)
    (target / "Schalk_Alt_2026-12-23.backup").write_bytes(b"x")
    page.choose_backup_dir()
    assert shown[-1] == "Zuerst das Backup einspielen" and daily_backups(str(target)) == ["Schalk_Alt_2026-12-23.backup"]
    controller.add_customer(company_name="Kunde")
    monkeypatch.setenv("OneDrive", "")
    page.choose_backup_dir() # same drive: "Nein"
    assert questions == ["Gleiches Laufwerk"] and not controller.get_setting("backup_dir")
    answer[0] = True
    page.choose_backup_dir()
    _wait(window, qapp)
    assert controller.get_setting("backup_dir") == str(target) and len(daily_backups(str(target))) == 2
    assert str(target) in page.autoBackupLabel.text() and "Letztes Backup" in page.autoBackupLabel.text()
    assert not page.has_unsaved_changes()
    page.switch_off_auto_backup()
    assert not window.auto_backup.enabled() and "Ausgeschaltet" in page.autoBackupLabel.text()
    monkeypatch.setenv("OneDrive", str(target.parent)) # also stored online
    questions.clear()
    page.choose_backup_dir()
    _wait(window, qapp)
    assert questions == [] and window.auto_backup.enabled()
