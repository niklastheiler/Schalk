import os
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from sqlalchemy import create_engine, Column, Integer, String, Float, DateTime, ForeignKey, Text, Boolean, Index
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from sqlalchemy.pool import StaticPool
from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

Base = declarative_base()


def _utcnow():
    return datetime.now(timezone.utc)


class Setting(Base):
    __tablename__ = 'settings'
    key = Column(String, primary_key=True)
    value = Column(String, nullable=False)

class Customer(Base):
    __tablename__ = 'customers'
    id = Column(Integer, primary_key=True, autoincrement=True)
    company_name = Column(String)
    first_name = Column(String)
    last_name = Column(String)
    address = Column(String)
    postal_code = Column(String)
    city = Column(String)
    country = Column(String, default="DE")
    email = Column(String)
    phone = Column(String)
    vat_id = Column(String)
    # Käuferreferenz (BT-10), for public authorities the Leitweg-ID
    buyer_reference = Column(String)
    created_at = Column(DateTime, default=_utcnow)

    @property
    def display_name(self) -> str:
        return self.company_name or f"{self.first_name or ''} {self.last_name or ''}".strip()


class VehicleColumns:
    """Vehicle data (workshops) of invoices and quotes; the fields are described in src/utils/vehicle.py."""
    vehicle_plate = Column(String)
    vehicle_model = Column(String)
    vehicle_vin = Column(String)
    vehicle_registration = Column(String)
    vehicle_insurance = Column(String)
    # Only entered in version 1.5 (vehicle.LEGACY_VEHICLE_FIELDS); kept for the invoices sealed with them
    vehicle_year = Column(String)
    vehicle_mileage = Column(String)


class Invoice(VehicleColumns, Base):
    __tablename__ = 'invoices'
    __table_args__ = (Index('ix_invoices_date', 'invoice_date'), Index('ix_invoices_customer', 'customer_id'),
                      # the hash chain is built and checked in this order
                      Index('ix_invoices_finalized', 'finalized_at', 'id'))
    id = Column(Integer, primary_key=True, autoincrement=True)
    invoice_number = Column(String, unique=True, nullable=False)
    customer_id = Column(Integer, ForeignKey('customers.id'), nullable=False)
    invoice_date = Column(DateTime, nullable=False)
    delivery_date = Column(DateTime, nullable=False)
    # Leistungszeitraum: delivery_date is its start, this its end (None = a single day of delivery)
    delivery_end_date = Column(DateTime)
    status = Column(String, nullable=False, default="Entwurf") # Entwurf, Offen, Bezahlt, Überfällig, Storniert
    net_amount = Column(Float, default=0.0)
    tax_amount = Column(Float, default=0.0)
    gross_amount = Column(Float, default=0.0)
    credit_amount = Column(Float, default=0.0)
    credit_desc = Column(String)
    tax_exemption_reason = Column(String) # Required on the invoice if items have 0 % VAT
    hash_chain = Column(String) # GoBD: SHA-256 chain over all finalized invoices
    created_at = Column(DateTime, default=_utcnow)
    archived_at = Column(DateTime)
    reminder_level = Column(Integer, default=0)
    last_reminder_date = Column(DateTime)
    # Sum of all payments (table payments); kept with every payment, checked by the integrity check
    paid_amount = Column(Float)
    # Date of the payment (shown as "Bezahlt am"); None while the invoice is not paid
    paid_at = Column(DateTime)

    # GoBD: set once when the invoice is finalized (leaves "Entwurf"); content is immutable afterwards
    finalized_at = Column(DateTime)
    payment_terms_days = Column(Integer)
    # Snapshots taken at finalization, so later changes of settings or customers don't alter issued invoices
    seller_snapshot = Column(Text) # JSON
    customer_name = Column(String)
    customer_address = Column(String)
    customer_postal_code = Column(String)
    customer_city = Column(String)
    customer_country = Column(String)
    customer_vat_id = Column(String)
    customer_email = Column(String)
    customer_buyer_reference = Column(String)
    # Stornorechnung: references the cancelled invoice
    cancels_invoice_id = Column(Integer)
    # Archived PDF/A-3 (ZUGFeRD) exactly as issued
    pdf_path = Column(String)
    pdf_hash = Column(String)

    # Not loaded for the list cache; DBController.get_invoice() loads them for one document
    customer = relationship("Customer")
    items = relationship("InvoiceItem", back_populates="invoice", cascade="all, delete-orphan", order_by="InvoiceItem.id")

class InvoiceItem(Base):
    __tablename__ = 'invoice_items'
    id = Column(Integer, primary_key=True, autoincrement=True)
    invoice_id = Column(Integer, ForeignKey('invoices.id'), index=True)
    title = Column(String, nullable=False)
    description = Column(Text)
    quantity = Column(Float, nullable=False, default=1.0)
    unit = Column(String, nullable=False, default="Stück")
    unit_price = Column(Float, nullable=False)
    discount_percent = Column(Float, default=0.0)
    tax_percent = Column(Float, default=19.0)
    total_price = Column(Float, nullable=False)

    invoice = relationship("Invoice", back_populates="items")

class Quote(VehicleColumns, Base):
    __tablename__ = 'quotes'
    id = Column(Integer, primary_key=True, autoincrement=True)
    quote_number = Column(String, unique=True, nullable=False)
    customer_id = Column(Integer, ForeignKey('customers.id'), nullable=False, index=True)
    quote_date = Column(DateTime, nullable=False)
    status = Column(String, nullable=False, default="Entwurf") # Entwurf, Versendet, Angenommen, Abgelehnt, Abgelaufen
    net_amount = Column(Float, default=0.0)
    tax_amount = Column(Float, default=0.0)
    gross_amount = Column(Float, default=0.0)
    tax_exemption_reason = Column(String)
    created_at = Column(DateTime, default=_utcnow)
    archived_at = Column(DateTime)

    customer = relationship("Customer")
    items = relationship("QuoteItem", back_populates="quote", cascade="all, delete-orphan", order_by="QuoteItem.id")

class QuoteItem(Base):
    __tablename__ = 'quote_items'
    id = Column(Integer, primary_key=True, autoincrement=True)
    quote_id = Column(Integer, ForeignKey('quotes.id'), index=True)
    title = Column(String, nullable=False)
    description = Column(Text)
    quantity = Column(Float, nullable=False, default=1.0)
    unit = Column(String, nullable=False, default="Stück")
    unit_price = Column(Float, nullable=False)
    discount_percent = Column(Float, default=0.0)
    tax_percent = Column(Float, default=19.0)
    total_price = Column(Float, nullable=False)

    quote = relationship("Quote", back_populates="items")

class CashbookEntry(Base):
    __tablename__ = 'cashbook_entries'
    id = Column(Integer, primary_key=True, autoincrement=True)
    entry_date = Column(DateTime, nullable=False, index=True)
    amount = Column(Float, nullable=False)
    receipt_number = Column(String, unique=True) # assigned when the cashbook is finalized
    description = Column(String, nullable=False)
    category = Column(String)
    entry_type = Column(String, nullable=False) # Einnahme, Barentnahme Privat, Barentnahme Firma
    tax_percent = Column(Float, default=0.0)
    is_storno = Column(Boolean, default=False)
    hash_chain = Column(String) # GoBD
    created_at = Column(DateTime, default=_utcnow)
    attachment_path = Column(String)
    attachment_hash = Column(String)
    storno_of_id = Column(Integer)
    finalized_at = Column(DateTime, index=True) # None = draft, still editable
    # Cash received for an own invoice: becomes a payment of that invoice when the entry is finalized
    invoice_id = Column(Integer)

class IncomingInvoice(Base):
    __tablename__ = 'incoming_invoices'
    id = Column(Integer, primary_key=True, autoincrement=True)
    invoice_type = Column(String, nullable=False, index=True) # "Lieferant" or "Sonstige"
    date = Column(DateTime, nullable=False)
    amount = Column(Float, nullable=False)
    description = Column(String, nullable=False)
    file_path = Column(String, nullable=False)
    created_at = Column(DateTime, default=_utcnow)
    file_hash = Column(String)
    # E-Rechnung: format of the received document (None = no structured data)
    einvoice_format = Column(String)
    invoice_number = Column(String)
    supplier_name = Column(String)
    # GoBD: incoming invoices are never deleted, only cancelled
    cancelled_at = Column(DateTime)


class BankStatement(Base):
    """An account statement as received from the bank. Never deleted, only cancelled."""
    __tablename__ = 'bank_statements'
    id = Column(Integer, primary_key=True, autoincrement=True)
    account = Column(String) # IBAN
    start_date = Column(DateTime, nullable=False)
    end_date = Column(DateTime, nullable=False)
    # Read from the PDF; None if the numbers could not be read reliably
    opening_balance = Column(Float)
    closing_balance = Column(Float)
    file_path = Column(String, nullable=False)
    file_hash = Column(String)
    created_at = Column(DateTime, default=_utcnow)
    cancelled_at = Column(DateTime)
    transactions = relationship("BankTransaction", order_by="BankTransaction.id", lazy="selectin", cascade="all, delete-orphan")

    @property
    def has_numbers(self) -> bool:
        return self.opening_balance is not None

    @property
    def period(self) -> str:
        return f"{self.start_date:%d.%m.%Y} - {self.end_date:%d.%m.%Y}"


class BankTransaction(Base):
    """One booking of an account statement, read from its PDF."""
    __tablename__ = 'bank_transactions'
    id = Column(Integer, primary_key=True, autoincrement=True)
    statement_id = Column(Integer, ForeignKey('bank_statements.id'), nullable=False, index=True)
    booking_date = Column(DateTime, nullable=False)
    amount = Column(Float, nullable=False) # negative: money going out
    description = Column(String)


class Payment(Base):
    """A payment received for an invoice. Never changed or deleted; a returned payment is a negative entry."""
    __tablename__ = 'payments'
    id = Column(Integer, primary_key=True, autoincrement=True)
    invoice_id = Column(Integer, ForeignKey('invoices.id'), nullable=False, index=True)
    payment_date = Column(DateTime, nullable=False)
    amount = Column(Float, nullable=False)
    note = Column(String)
    user = Column(String, nullable=False)
    created_at = Column(DateTime, default=_utcnow)


class DocumentHistory(Base):
    __tablename__ = 'document_history'
    __table_args__ = (Index('ix_history_document', 'document_type', 'document_id'),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    document_type = Column(String, nullable=False) # Invoice, Quote, Cashbook, IncomingInvoice, BankStatement
    document_id = Column(Integer, nullable=False)
    user = Column(String, nullable=False)
    action = Column(String, nullable=False)
    timestamp = Column(DateTime, default=_utcnow)
    # GoBD: SHA-256 chain over all history entries, so entries removed or changed later are detected
    hash_chain = Column(String)


class WrongPasswordError(Exception):
    pass


class KeyMissingError(Exception):
    pass


# Database file: MAGIC | Fernet token (key protected by Windows DPAPI, see key_store)
FILE_MAGIC = b"SCHALK2\x00"


REPLACE_ATTEMPTS = 5


def _write_atomic(path: str, payload: bytes):
    # Atomic replace: a crash while writing never leaves a half-written file behind
    temp_path = path + ".tmp"
    with open(temp_path, "wb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(temp_path, path)
            return
        except PermissionError:
            # Windows: a virus scanner or backup program may hold the file open for a moment
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.2 * (attempt + 1))


class _BackgroundWriter:
    """
    Encrypts and writes database snapshots on a worker thread. Snapshots that arrive while a
    write is running are coalesced, so bursts of changes cost a single write.
    """

    def __init__(self, path: str, fernet: Fernet, on_error=None):
        self._path = path
        self._fernet = fernet
        self._on_error = on_error
        self._pending = None
        self._busy = False
        self._closed = False
        self._cond = threading.Condition()
        self.last_error = None
        self._thread = threading.Thread(target=self._run, name="schalk-db-writer", daemon=True)
        self._thread.start()

    def submit(self, snapshot: bytes):
        with self._cond:
            if self._closed:
                raise RuntimeError("Die Datenbank ist bereits geschlossen.")
            self._pending = snapshot
            self._cond.notify_all()

    def _run(self):
        while True:
            with self._cond:
                while self._pending is None and not self._closed:
                    self._cond.wait()
                if self._pending is None:
                    return
                snapshot, self._pending = self._pending, None
                self._busy = True
            try:
                _write_atomic(self._path, FILE_MAGIC + self._fernet.encrypt(snapshot))
                self.last_error = None
            except Exception as e:
                logger.exception("Speichern der Datenbank fehlgeschlagen")
                self.last_error = e
                if self._on_error:
                    self._on_error(e)
            finally:
                with self._cond:
                    self._busy = False
                    self._cond.notify_all()

    def flush(self):
        with self._cond:
            while self._pending is not None or self._busy:
                self._cond.wait()
        if self.last_error:
            raise self.last_error

    def close(self):
        try:
            self.flush()
        finally:
            with self._cond:
                self._closed = True
                self._cond.notify_all()
            self._thread.join(timeout=30)


class DatabaseManager:
    """
    Holds the SQLite database in memory only. On disk it exists solely as an encrypted file;
    the plaintext database is never written to disk.
    The random encryption key is stored protected by Windows DPAPI (bound to the Windows user
    account), so no password prompt is needed at startup.
    """

    def __init__(self, db_path: str, key_path: str, key_store=None, on_save_error=None):
        if key_store is None:
            from src.utils import key_store
        self.db_path = db_path
        self.key_path = key_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)

        data = b""
        if os.path.exists(self.db_path):
            with open(self.db_path, "rb") as f:
                data = f.read()
        if data and not data.startswith(FILE_MAGIC):
            raise WrongPasswordError(f"Die Datei {self.db_path} ist keine Schalk-Datenbank.")

        if os.path.exists(self.key_path):
            try:
                self.fernet = Fernet(key_store.load_key(self.key_path))
            except Exception as e:
                # DPAPI refuses keys of another Windows account or of a reset user profile
                logger.exception("Datenbankschlüssel konnte nicht gelesen werden")
                raise KeyMissingError(
                    f"Der Schlüssel zur Datenbank ({self.key_path}) kann von diesem Windows-Benutzer nicht gelesen werden. "
                    "Er gehört zu einem anderen Benutzerkonto oder das Benutzerprofil wurde zurückgesetzt. "
                    "Bitte die Daten über ein Backup wiederherstellen.") from e
        elif data:
            raise KeyMissingError(
                f"Der Schlüssel zur Datenbank fehlt ({self.key_path}) oder gehört zu einem anderen Windows-Benutzer. "
                "Bitte die Daten über ein Backup wiederherstellen."
            )
        else:
            key = Fernet.generate_key()
            key_store.save_key(self.key_path, key)
            self.fernet = Fernet(key)

        plaintext = None
        if data:
            try:
                plaintext = self.fernet.decrypt(data[len(FILE_MAGIC):])
            except InvalidToken:
                raise WrongPasswordError("Die Datenbank passt nicht zum gespeicherten Schlüssel.")

        self._connect(plaintext)
        self._restored = False
        self._closed = False
        self._on_save_error = on_save_error
        self._writer = _BackgroundWriter(self.db_path, self.fernet, on_save_error)

    def _connect(self, plaintext=None):
        self.memory_conn = sqlite3.connect(':memory:', check_same_thread=False)
        if plaintext:
            # Load straight from memory; no decrypted copy ever touches the disk
            self.memory_conn.deserialize(plaintext)
        self.memory_conn.execute("PRAGMA foreign_keys = ON")

        self.engine = create_engine(
            "sqlite://",
            creator=lambda: self.memory_conn,
            poolclass=StaticPool,
            connect_args={'check_same_thread': False}
        )
        Base.metadata.create_all(self.engine)
        self._add_missing_columns()
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def _add_missing_columns(self):
        """
        Schema update for databases of older versions: create_all only creates missing tables, so columns
        added to a model later are added here. New columns must therefore be nullable.
        """
        with self.engine.begin() as conn:
            for table in Base.metadata.sorted_tables:
                existing = {row[1] for row in conn.exec_driver_sql(f'PRAGMA table_info("{table.name}")')}
                for column in table.columns:
                    if column.name not in existing:
                        column_type = column.type.compile(dialect=self.engine.dialect)
                        conn.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {column_type}')
                        logger.info("Datenbank: Spalte %s.%s ergänzt", table.name, column.name)
                # Indexes added to a model later (create_all only creates them together with a new table)
                for index in table.indexes:
                    index.create(conn, checkfirst=True)

    def save(self):
        """Persists the current state; encryption and disk I/O run in the background."""
        if self._restored:
            return # a restored backup must not be overwritten until the restart
        self._writer.submit(self.memory_conn.serialize())

    def flush(self):
        """Blocks until all pending changes are on disk. Raises if the last write failed."""
        if not self._restored:
            self._writer.flush()

    def close(self):
        """Writes the final state and stops the writer. Raises (and stays usable) if writing fails."""
        if self._restored or self._closed:
            return
        self.save()
        self._writer.flush()
        self._writer.close()
        self._closed = True

    # --- Backups (see src/utils/backup.py; portable single file) ---
    @property
    def restored(self) -> bool:
        """True once a backup replaced the database file: nothing is saved any more, the application must restart."""
        return self._restored

    @property
    def closed(self) -> bool:
        return self._closed

    def snapshot(self) -> bytes:
        return self.memory_conn.serialize()

    @staticmethod
    def check_restorable(plaintext: bytes):
        """Raises ValueError unless plaintext is a healthy Schalk database."""
        # Make sure it really is a SQLite database before replacing anything
        check = sqlite3.connect(':memory:')
        try:
            check.deserialize(plaintext)
            # A damaged database file (inner pages) passes the first query; integrity_check reads every page
            healthy = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        except sqlite3.DatabaseError:
            raise ValueError("Das Backup enthält keine gültige Datenbank.")
        finally:
            check.close()
        if not healthy:
            raise ValueError("Die Datenbank im Backup ist beschädigt.")
        if not {"invoices", "settings", "document_history"} <= tables:
            raise ValueError("Das Backup enthält keine Schalk-Datenbank.")

    def restore_database(self, plaintext: bytes):
        """
        Replaces the database file with a backup, re-encrypted with this computer's key.
        The application must be restarted afterwards. If writing fails, the file on disk is unchanged
        and the current state keeps being saved as before.
        """
        self.check_restorable(plaintext)
        try:
            # No further background writes may overwrite the restored file
            self._writer.close()
            _write_atomic(self.db_path, FILE_MAGIC + self.fernet.encrypt(plaintext))
        except BaseException:
            # Atomic replace: the old file is untouched, so the running instance goes on saving into it
            self._writer = _BackgroundWriter(self.db_path, self.fernet, self._on_save_error)
            raise
        self._restored = True
