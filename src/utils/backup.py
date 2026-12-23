"""
Portable backups: a single .backup file with the database and all archived documents.

The file is a ZIP archive (database as schalk.db, documents below app_data/ and assets/) with a marker file
that identifies it as a Schalk backup. ZIP stores a CRC-32 checksum for every file, so a damaged or cut-off
backup is detected before anything is restored. Backups are not encrypted: they contain all business data
and belong in a safe place.
"""
import logging
import os
import platform
import re
import shutil
import zipfile
from datetime import datetime
from src.utils.archive import make_read_only

logger = logging.getLogger(__name__)
DB_NAME = "schalk.db"
MARKER = "schalk-backup.txt"
MARKER_TEXT = "Schalk-Backup, Format 3\n"
# Automatic backups: one file per day. Kept are the newest DAYS_KEPT, the last one of each of the past MONTHS_KEPT
# months and the last one of every past year (these are never deleted)
DAYS_KEPT = 30
MONTHS_KEPT = 12


def create_backup(snapshot: bytes, path: str, folders: dict):
    """
    Writes a database snapshot (DatabaseManager.snapshot()) and the given folders ({name in backup: directory})
    into one .backup file. Needs no access to the running database, so it can run on a worker thread.
    """
    temp_path = path + ".tmp"
    try:
        with open(temp_path, "wb") as f:
            # strict_timestamps=False: files dated before 1980 (archived by older versions) are stored as 1980
            with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zipf:
                zipf.writestr(MARKER, MARKER_TEXT)
                zipf.writestr(DB_NAME, snapshot)
                for name, folder in folders.items():
                    for root, _, files in os.walk(folder):
                        for file in files:
                            full = os.path.join(root, file)
                            zipf.write(full, f"{name}/{os.path.relpath(full, folder).replace(os.sep, '/')}")
            f.flush()
            os.fsync(f.fileno())
        # Read once more before it replaces an older backup
        with zipfile.ZipFile(temp_path) as zipf:
            if zipf.testzip():
                raise OSError("Das Backup wurde nicht fehlerfrei geschrieben. Bitte den Datenträger prüfen.")
        os.replace(temp_path, path)
    except BaseException:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise


def daily_backups(directory: str) -> list:
    """Names of the automatic backups in the folder, of this and of other computers."""
    return sorted(name for name in os.listdir(directory) if re.fullmatch(r"Schalk_.+_\d{4}-\d{2}-\d{2}\.backup", name))


def create_daily_backup(snapshot: bytes, directory: str, folders: dict) -> str:
    """
    The automatic backup: Schalk_<computer>_<date>.backup, a later one of the same day replaces it. Afterwards old
    ones of this computer are deleted. Returns the path.
    """
    # Not created: a missing folder usually means that the drive is not connected
    if not os.path.isdir(directory):
        raise OSError(f"Der Backup-Ordner ist nicht erreichbar: {directory}")
    prefix = f"Schalk_{re.sub(r'[^A-Za-z0-9-]', '-', platform.node()) or 'PC'}_"
    path = os.path.join(directory, f"{prefix}{datetime.now():%Y-%m-%d}.backup")
    create_backup(snapshot, path, folders)
    own = [name for name in daily_backups(directory) if re.fullmatch(re.escape(prefix) + r"[\d-]{10}\.backup", name)]
    for name in _outdated(own):
        try:
            os.remove(os.path.join(directory, name))
        except OSError:
            logger.warning("Altes Backup konnte nicht gelöscht werden: %s", name)
    return path


def _outdated(names: list) -> list:
    """names: sorted by date (same computer), "..._2026-12-23.backup"."""
    # The last one of each month and year wins
    last_of_month = {name[:-len("-23.backup")]: name for name in names}
    last_of_year = {name[:-len("-12-23.backup")]: name for name in names}
    # + 1: the current month, its last one is the backup just made
    kept = {*names[-DAYS_KEPT:], *sorted(last_of_month.values())[-(MONTHS_KEPT + 1):], *last_of_year.values()}
    return [name for name in names if name not in kept]


def _extract_missing(zipf: zipfile.ZipFile, folders: dict):
    for info in zipf.infolist():
        name, _, relative = info.filename.partition("/")
        if info.is_dir() or name not in folders or not relative:
            continue
        target = os.path.abspath(folders[name])
        dest = os.path.abspath(os.path.join(target, relative))
        # Archived documents are read-only and must not be overwritten; nothing may land outside the folder
        if os.path.commonpath([target, dest]) != target or os.path.exists(dest):
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        # Written under a temporary name: an interruption (disk full) never leaves a cut-off document behind,
        # which a second attempt would keep because it only adds missing files
        partial = dest + ".part"
        try:
            with zipf.open(info) as src, open(partial, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(partial, dest)
        finally:
            if os.path.exists(partial):
                os.remove(partial)
        # Restored documents are archived documents again (GoBD: read-only)
        make_read_only(dest)


def restore_backup(db, path: str, folders: dict):
    """
    Restores a .backup file: missing documents are added to the folders, then the current database is kept as
    .bak copy and replaced. Raises ValueError before anything is changed if the file is no valid backup.
    The database is replaced last: if anything fails before (disk full, no rights), the current database stays
    in use and nothing is lost; documents added by then are only additions and are skipped by a new attempt.
    The application must be restarted afterwards.
    """
    with open(path, "rb") as f:
        if f.read(7) == b"SCHALKB":
            raise ValueError("Dieses Backup stammt aus einer älteren Schalk-Version (mit Backup-Passwort) "
                             "und wird nicht mehr unterstützt.")
    try:
        zipf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise ValueError("Die Datei ist kein gültiges Schalk-Backup oder sie ist beschädigt.")
    with zipf:
        names = set(zipf.namelist())
        if MARKER not in names or DB_NAME not in names:
            raise ValueError("Die Datei ist kein Schalk-Backup dieser Version.")
        # Checks the CRC of every file: a damaged backup must not replace good data
        try:
            broken = zipf.testzip()
        except Exception: # e.g. zlib.error for damaged compressed data
            broken = "?"
        if broken:
            raise ValueError("Das Backup ist beschädigt oder unvollständig.")
        data = zipf.read(DB_NAME)
        db.check_restorable(data)
        _extract_missing(zipf, folders)
        # The writer is flushed first so the .bak copy is complete
        db.flush()
        if os.path.exists(db.db_path):
            shutil.copy2(db.db_path, f"{db.db_path}.bak.{datetime.now().strftime('%Y%m%d%H%M%S')}")
        db.restore_database(data)
