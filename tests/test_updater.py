import hashlib
import json
import io
import os
import pytest
from src.utils import updater

PAYLOAD = b"MZ fake setup"
SHA = hashlib.sha256(PAYLOAD).hexdigest()


def _release_json(version="1.2", **asset):
    data = {"name": f"Schalk-Setup-v{version}.exe", "browser_download_url": f"{updater.DOWNLOAD_PREFIX}v{version}/Schalk-Setup-v{version}.exe",
            "size": len(PAYLOAD), "digest": f"sha256:{SHA}"}
    data.update(asset)
    return {"tag_name": f"v{version}", "body": "Neu: Updates", "draft": False, "prerelease": False,
            "assets": [{"name": "Quellcode.zip"}, data]}


@pytest.fixture
def update_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "UPDATE_DIR", str(tmp_path / "updates"))
    monkeypatch.setattr(updater, "APP_VERSION", "1.1.1")
    return tmp_path / "updates"


def _serve(monkeypatch, payload: bytes):
    monkeypatch.setattr(updater, "_request", lambda url, accept=None: io.BytesIO(payload))


def test_versions_are_compared_numerically():
    assert updater.version_key("1.10") > updater.version_key("1.9")
    assert updater.version_key("1.1") == updater.version_key("1.1.0")
    assert updater.is_newer("1.2", "1.1.1") and not updater.is_newer("1.1.1", "1.1.1") and not updater.is_newer("1.0", "1.1")


def test_setup_asset_is_found_with_digest():
    release = updater.parse_release(_release_json())
    assert (release.version, release.sha256, release.notes) == ("1.2", SHA, "Neu: Updates")
    assert updater.parse_release(dict(_release_json(), draft=True)) is None
    assert updater.parse_release({"assets": [{"name": "Schalk-v1.2-windows-x64.zip"}]}) is None
    # A setup offered from anywhere else is ignored
    for url in ("https://example.org/Schalk-Setup-v1.2.exe", "file:///C:/Schalk-Setup-v1.2.exe",
                "http://github.com/niklastheiler/Schalk/releases/download/v1.2/Schalk-Setup-v1.2.exe"):
        assert updater.parse_release(_release_json(browser_download_url=url)) is None


def test_only_newer_releases_are_offered(update_dir, monkeypatch):
    for version, offered in (("1.2", True), ("1.1.1", False), ("1.0", False)):
        _serve(monkeypatch, json.dumps(_release_json(version)).encode())
        assert (updater.find_update() is not None) == offered


def test_download_is_verified_and_staged(update_dir, monkeypatch):
    _serve(monkeypatch, PAYLOAD)
    path = updater.download(updater.parse_release(_release_json()))
    assert path == updater.staged_setup("1.2") and open(path, "rb").read() == PAYLOAD
    assert updater.staged_version() == "1.2"
    assert [p.name for p in update_dir.iterdir()] == ["Schalk-Setup-v1.2.exe"] # no partial download left


def test_damaged_or_unverifiable_downloads_are_rejected(update_dir, monkeypatch):
    _serve(monkeypatch, b"manipuliert")
    with pytest.raises(ValueError, match="Prüfsumme stimmt nicht"):
        updater.download(updater.parse_release(_release_json()))
    _serve(monkeypatch, PAYLOAD)
    with pytest.raises(ValueError, match="keine Prüfsumme"):
        updater.download(updater.parse_release(_release_json(digest=None)))
    assert updater.staged_version() is None and list(update_dir.iterdir()) == []


def test_installed_versions_are_cleaned_up(update_dir):
    update_dir.mkdir()
    for version in ("1.1", "1.1.1", "1.3"):
        (update_dir / f"Schalk-Setup-v{version}.exe").write_bytes(b"x")
    assert updater.staged_version() == "1.3"
    updater.remove_installed_updates()
    assert [p.name for p in update_dir.iterdir()] == ["Schalk-Setup-v1.3.exe"]


def test_setup_arguments():
    assert updater.setup_arguments(True).startswith("/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /STARTAPP=1")
    assert "/STARTAPP=0" in updater.setup_arguments(False) and "/LOG=" in updater.setup_arguments(False)


def test_database_is_backed_up_before_update(tmp_path, monkeypatch):
    db, key = tmp_path / "schalk.enc.db", tmp_path / "schalk.key"
    db.write_bytes(b"db"); key.write_bytes(b"key")
    monkeypatch.setattr(updater.paths, "DB_PATH", str(db))
    monkeypatch.setattr(updater.paths, "KEY_PATH", str(key))
    monkeypatch.setattr(updater, "BACKUP_DIR", str(tmp_path / "backups"))
    for i in range(7):
        (tmp_path / "backups" / f"vor-update-1.0-2020010{i}-000000").mkdir(parents=True)
    target = updater.backup_database("1.3")
    assert sorted(os.listdir(target)) == ["schalk.enc.db", "schalk.key"]
    assert open(os.path.join(target, "schalk.enc.db"), "rb").read() == b"db"
    assert len(os.listdir(tmp_path / "backups")) == updater.BACKUPS_KEPT and os.path.isdir(target)


@pytest.mark.parametrize("versions, new", [(["1.5", "1.6", "1.7", "1.8", "1.9"], "1.10"),
                                           (["1.8.0.5", "1.8.0.6", "1.8.0.7", "1.8.0.8", "1.8.0.9"], "1.8.0.10")])
def test_newest_backup_is_kept_when_the_version_gets_longer(tmp_path, monkeypatch, versions, new):
    """Sorted as text, 1.10 came before 1.9: the copy made right before the update was deleted at once."""
    monkeypatch.setattr(updater.paths, "DB_PATH", str(tmp_path / "schalk.enc.db"))
    monkeypatch.setattr(updater.paths, "KEY_PATH", str(tmp_path / "schalk.key"))
    monkeypatch.setattr(updater, "BACKUP_DIR", str(tmp_path / "backups"))
    old = [f"vor-update-{version}-2020010{i + 1}-120000" for i, version in enumerate(versions)]
    for name in old:
        (tmp_path / "backups" / name).mkdir(parents=True)
    target = updater.backup_database(new)
    assert os.path.isdir(target)
    # BACKUPS_KEPT (5) copies: the oldest goes, the new one stays
    assert sorted(os.listdir(tmp_path / "backups")) == sorted(old[1:] + [os.path.basename(target)])


def test_source_checkout_never_updates(window):
    assert not updater.is_installed()
    window.updates.start()
    assert window.updates.pending_version is None


def test_notifier_downloads_and_installs_on_exit(window, qapp, monkeypatch):
    from qfluentwidgets import MessageBox
    notifier = window.updates
    release = updater.parse_release(_release_json())
    applied = []
    monkeypatch.setattr(updater, "find_update", lambda: release)
    monkeypatch.setattr(updater, "download", lambda r: updater.staged_setup(r.version))
    monkeypatch.setattr(updater, "apply_on_exit", lambda version, restart: applied.append((version, restart)))
    monkeypatch.setattr(MessageBox, "exec", lambda self: 0) # "Später"
    notifier._check_and_download() # what the background thread runs
    qapp.processEvents()
    assert notifier.pending_version == "1.2" and not notifier.restart
    notifier.install_on_exit()
    assert applied == [("1.2", False)]


def test_restart_now_saves_and_installs_with_restart(window, qapp, monkeypatch):
    from qfluentwidgets import MessageBox
    applied = []
    monkeypatch.setattr(updater, "apply_on_exit", lambda version, restart: applied.append((version, restart)))
    monkeypatch.setattr(MessageBox, "exec", lambda self: 1) # "Jetzt neu starten"
    window.updates.ready.emit("1.2")
    qapp.processEvents()
    assert applied == [("1.2", True)] and window.db_controller.db._closed


def test_manual_check_reports_up_to_date(window, qapp, monkeypatch):
    from qfluentwidgets import InfoBar
    shown = []
    monkeypatch.setattr(updater, "is_installed", lambda: True)
    monkeypatch.setattr(updater, "find_update", lambda: None)
    monkeypatch.setattr(InfoBar, "info", lambda **kw: shown.append(kw["content"]))
    monkeypatch.setattr(window.updates, "_start_check", lambda manual: window.updates._check_and_download(manual))
    window.settings_interface.updateBtn.click()
    qapp.processEvents()
    assert shown and "ist aktuell" in shown[0] and not window.updates.checking


def test_manual_check_reports_errors(window, qapp, monkeypatch):
    from qfluentwidgets import InfoBar
    shown = []
    def offline():
        raise OSError("keine Verbindung")
    monkeypatch.setattr(updater, "is_installed", lambda: True)
    monkeypatch.setattr(updater, "find_update", offline)
    monkeypatch.setattr(InfoBar, "info", lambda **kw: shown.append(kw["content"]))
    window.updates._check_and_download(manual=True)
    qapp.processEvents()
    assert shown == ["Update-Prüfung fehlgeschlagen: keine Verbindung"]


def test_update_downloaded_earlier_is_offered_only_once_the_program_runs(window, qapp, monkeypatch):
    """1.4.1: answered during the start, "Jetzt neu starten" left a process without a window behind."""
    from qfluentwidgets import MessageBox
    asked = []
    monkeypatch.setattr(updater, "is_installed", lambda: True)
    monkeypatch.setattr(updater, "remove_installed_updates", lambda: None)
    monkeypatch.setattr(updater, "staged_version", lambda: "9.9")
    monkeypatch.setattr(updater, "apply_on_exit", lambda version, restart: None)
    monkeypatch.setattr(MessageBox, "exec", lambda self: asked.append(self) or 0) # "Später"
    window.updates.start()
    assert asked == [] # not during the start
    qapp.processEvents()
    assert len(asked) == 1 and window.updates.pending_version == "9.9"
