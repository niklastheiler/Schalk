"""Shared editor for documents with line items (invoices and quotes)."""
from typing import Optional
from PySide6.QtCore import QLocale, QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QDoubleValidator
from PySide6.QtWidgets import QAbstractItemView, QCompleter, QFormLayout, QHBoxLayout, QHeaderView, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets.components.widgets.line_edit import CompleterMenu, LineEditButton
from qfluentwidgets import (BodyLabel, ComboBox, EditableComboBox, LineEdit, PrimaryPushButton, PushButton,
                            SearchLineEdit, SubtitleLabel, TableWidget, VerticalSeparator)
from src.controllers.db_controller import DBController, GoBDError, NO_ITEMS_MESSAGE
from src.utils.calculations import calculate_totals, item_total
from src.utils.signal_bus import SignalBus
from src.utils.vehicle import MAX_LENGTH, VEHICLE_FIELDS, clean_vehicle, vehicle_of
from src.utils.validation import (contact_problems, date_text_validator, german_postal_code_validator,
                                  postal_code_validator, vin_validator)
from src.utils.tax import (TAX_RATE_OPTIONS, EXEMPTION_REASON_PRESETS, EXEMPTION_REQUIRED_MESSAGE, format_rate,
                           has_zero_rate)
from src.views.common import UnsavedChanges, fmt_money, make_scrollable, notify_error, use_classic_scrollbars

SMALL_BUSINESS_REASON = EXEMPTION_REASON_PRESETS[0]

COL_TITLE, COL_QTY, COL_UNIT, COL_PRICE, COL_TAX, COL_DELETE = range(6)
ITEM_WIDGET_HEIGHT = 33
# Item rows built ahead while Schalk is idle: building the six Fluent fields of a row (each with its own style
# sheet) took 7 ms, so opening a document with 8 items stalled the window for about 100 ms
SPARE_ROWS = 12
SPARE_FIRST_DELAY_MS = 1500
SPARE_REFILL_DELAY_MS = 400


def _german_number(value: float) -> str:
    return f"{value:.2f}".replace('.', ',')


_GERMAN = QLocale(QLocale.German, QLocale.Germany)


def _parse_number(text: str, default: float) -> float:
    """German input as the validator accepts it: '1.500' is one thousand five hundred, '1,5' one and a half."""
    text = text.strip()
    value, ok = _GERMAN.toDouble(text)
    if ok:
        return value
    try:
        return float(text) # a decimal point typed out of habit, e.g. '12.5'
    except ValueError:
        return default


def _number_validator() -> QDoubleValidator:
    validator = QDoubleValidator(0.0, 100_000_000.0, 2)
    validator.setNotation(QDoubleValidator.StandardNotation)
    validator.setLocale(_GERMAN)
    return validator


class DocumentEditor(UnsavedChanges, QWidget):
    saved = Signal(int)
    canceled = Signal()

    NEW_TITLE = ""
    SAVE_TEXT = "Speichern"

    def __init__(self, db_controller: DBController, parent=None):
        super().__init__(parent=parent)
        self.db_controller = db_controller
        self.current_id: Optional[int] = None
        self.customer_id: Optional[int] = None
        self._read_only = False
        self._customer_entries = {}
        self._postal_code_validators = {}
        self._spare_rows = []
        self._spare_timer = QTimer(self, singleShot=True)
        self._spare_timer.timeout.connect(self._build_spare_row)
        self.init_ui()
        SignalBus.get().customersChanged.connect(self._reload_customer_completer)
        self._reload_customer_completer()
        self._spare_timer.start(SPARE_FIRST_DELAY_MS)

    # --- UI ---
    def init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)

        headerLayout = QHBoxLayout()
        self.backBtn = PushButton("Zurück")
        self.backBtn.clicked.connect(self.canceled.emit)
        self.titleLabel = SubtitleLabel(self.NEW_TITLE)
        self.saveBtn = PrimaryPushButton(self.SAVE_TEXT)
        self.saveBtn.clicked.connect(self.save)
        headerLayout.addWidget(self.backBtn)
        headerLayout.addStretch(1)
        headerLayout.addWidget(self.titleLabel)
        headerLayout.addStretch(1)
        headerLayout.addWidget(self.saveBtn)
        outer.addLayout(headerLayout)

        # The header stays fixed; customer data, items and totals scroll on small screens
        content = QWidget()
        self.vBoxLayout = QVBoxLayout(content)
        self.vBoxLayout.setContentsMargins(0, 8, 12, 0)
        outer.addWidget(make_scrollable(content))

        formLayout = QHBoxLayout()
        customerForm = QFormLayout()
        customerForm.setSpacing(10)
        self.customerSearch = SearchLineEdit()
        self.customerSearch.setPlaceholderText("Bestehenden Kunden suchen (leer = neuer Kunde)...")
        self._completer_model = QStringListModel(self)
        self._completer = QCompleter(self._completer_model, self)
        self._completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchContains)
        self._completer.setMaxVisibleItems(12)
        self._completer.activated.connect(self._on_customer_chosen)
        self.customerSearch.setCompleter(self._completer)
        self.customerSearch.textEdited.connect(self._on_customer_search_edited)
        # Arrow on the right opens the complete customer list like a drop-down; typing still filters
        self.customerDropdownBtn = LineEditButton(FIF.ARROW_DOWN, self.customerSearch)
        self.customerDropdownBtn.setToolTip("Alle Kunden anzeigen")
        self.customerDropdownBtn.clicked.connect(self.show_all_customers)
        self.customerSearch.hBoxLayout.addWidget(self.customerDropdownBtn, 0, Qt.AlignRight)
        self.customerSearch.setTextMargins(0, 0, 90, 0)
        customerForm.addRow(BodyLabel("Kunde"), self.customerSearch)
        self.customerHint = BodyLabel("")
        customerForm.addRow("", self.customerHint)

        self.companyEdit = self._line_edit("Firma", customerForm)
        self.nameEdit = self._line_edit("Vor- und Nachname", customerForm)
        self.addressEdit = self._line_edit("Straße und Hausnummer", customerForm)
        self.postalCodeEdit = self._line_edit("PLZ", customerForm)
        self.cityEdit = self._line_edit("Ort", customerForm)
        for edit in (self.companyEdit, self.nameEdit):
            edit.textChanged.connect(self._update_customer_hint)

        self.documentForm = QFormLayout()
        self.documentForm.setSpacing(10)
        self.add_document_fields(self.documentForm)
        self.exemptionLabel = BodyLabel("Befreiungsgrund")
        self.exemptionEdit = EditableComboBox()
        self.exemptionEdit.addItems(EXEMPTION_REASON_PRESETS)
        self.exemptionEdit.setPlaceholderText("Pflicht bei 0 % MwSt., z. B. § 19 UStG")
        self.exemptionEdit.setText("")
        self.documentForm.addRow(self.exemptionLabel, self.exemptionEdit)
        self.exemptionLabel.hide()
        self.exemptionEdit.hide()

        formLayout.addLayout(customerForm, 1)
        # Visual separation of the customer data and the document data (dates etc.)
        formLayout.addSpacing(12)
        self.formSeparator = VerticalSeparator()
        formLayout.addWidget(self.formSeparator)
        formLayout.addSpacing(12)
        formLayout.addLayout(self.documentForm, 1)
        self.vBoxLayout.addLayout(formLayout)

        self.vBoxLayout.addSpacing(16)
        self._add_vehicle_row()

        self.vBoxLayout.addSpacing(16)
        tableHeaderLayout = QHBoxLayout()
        tableHeaderLayout.addWidget(SubtitleLabel("Positionen"))
        tableHeaderLayout.addStretch(1)
        self.addItemBtn = PushButton("Position hinzufügen")
        self.addItemBtn.clicked.connect(lambda: self.add_item_row())
        tableHeaderLayout.addWidget(self.addItemBtn)
        self.vBoxLayout.addLayout(tableHeaderLayout)

        self.table = TableWidget(self)
        use_classic_scrollbars(self.table)
        self.table.setMinimumHeight(240)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        # The cells hold input fields: the table itself must not react to the mouse. Its hover highlight
        # repainted the row under the fields on every mouse move, a click between the fields opened the
        # table's own editor on top of them, and it scrolled to the hovered cell.
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setMouseTracking(False)
        self.table.entered.disconnect()
        self.table.setAutoScroll(False)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(['Bezeichnung', 'Menge', 'Einheit', 'Einzelpreis (€)', 'MwSt.', ''])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COL_TITLE, QHeaderView.Stretch)
        for col, width in ((COL_QTY, 110), (COL_UNIT, 100), (COL_PRICE, 140), (COL_TAX, 110), (COL_DELETE, 56)):
            self.table.setColumnWidth(col, width)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.verticalHeader().setDefaultSectionSize(45)
        self.vBoxLayout.addWidget(self.table)

        self.netTotalLabel = self._total_label()
        self.creditTotalLabel = self._total_label()
        self.taxLabel = self._total_label()
        self.grossTotalLabel = self._total_label()

    def _add_vehicle_row(self):
        """Vehicle data in one row above the items (all optional), see src/utils/vehicle.py."""
        self.vBoxLayout.addWidget(SubtitleLabel("Fahrzeug"))
        self.vBoxLayout.addSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.vehicleEdits = {}
        for field, spec in VEHICLE_FIELDS.items():
            column = QVBoxLayout()
            column.setSpacing(4)
            column.addWidget(BodyLabel(spec.label))
            edit = LineEdit()
            edit.setPlaceholderText(spec.placeholder)
            edit.setMaxLength(MAX_LENGTH)
            column.addWidget(edit)
            row.addLayout(column, spec.width)
            self.vehicleEdits[field] = edit
        self.vehicleEdits["vehicle_vin"].setValidator(vin_validator(self))
        self.vehicleEdits["vehicle_registration"].setValidator(date_text_validator(self))
        self.vBoxLayout.addLayout(row)

    def vehicle_values(self) -> dict:
        return {field: edit.text() for field, edit in self.vehicleEdits.items()}

    def _show_vehicle(self, document):
        values = vehicle_of(document)
        for field, edit in self.vehicleEdits.items():
            edit.setText(values[field])

    def _line_edit(self, placeholder: str, form: QFormLayout) -> LineEdit:
        edit = LineEdit()
        edit.setPlaceholderText(placeholder)
        form.addRow("", edit)
        return edit

    def _total_label(self) -> SubtitleLabel:
        label = SubtitleLabel("")
        label.setAlignment(Qt.AlignRight)
        self.vBoxLayout.addWidget(label)
        return label

    # --- Hooks for subclasses ---
    def add_document_fields(self, form: QFormLayout):
        pass

    def clear_document_fields(self):
        pass

    def credit_amount(self) -> float:
        return 0.0

    def persist(self, customer_id: int, items: list, exemption_reason: str, vehicle: dict) -> int:
        raise NotImplementedError

    def set_document_fields_enabled(self, enabled: bool):
        pass

    # --- Customer selection ---
    def _reload_customer_completer(self):
        self._customer_entries = {}
        for customer in self.db_controller.get_customers():
            label = f"{customer.display_name} – {customer.city or ''} (#{customer.id})"
            self._customer_entries[label] = customer.id
        self._completer_model.setStringList(list(self._customer_entries))

    def show_all_customers(self):
        if not self._customer_entries:
            return
        if not self.customerSearch._completerMenu:
            self.customerSearch.setCompleterMenu(CompleterMenu(self.customerSearch))
        menu = self.customerSearch._completerMenu
        self._completer.setCompletionPrefix("")
        menu.setCompletion(self._completer.completionModel())
        menu.setMaxVisibleItems(self._completer.maxVisibleItems())
        menu.popup()

    def _on_customer_chosen(self, label: str):
        customer = self.db_controller.get_customer(self._customer_entries.get(label))
        if customer:
            self._fill_customer(customer)

    def _on_customer_search_edited(self, text: str):
        # Typing (instead of picking a suggestion) means no existing customer is selected
        self.customer_id = None
        self._update_customer_hint()

    def _selected_customer(self):
        """The chosen existing customer, as long as its name was not overwritten in the form."""
        customer = self.db_controller.get_customer(self.customer_id) if self.customer_id else None
        if not customer:
            return None
        person = f"{customer.first_name or ''} {customer.last_name or ''}".strip()
        if self.companyEdit.text().strip() != (customer.company_name or "") or self.nameEdit.text().strip() != person:
            return None # a different name is a different customer, never a rename
        return customer

    def _update_customer_hint(self):
        if self._read_only:
            self.customerHint.setText("")
            return
        customer = self._selected_customer()
        if customer:
            self.customerHint.setText(f"Bestehender Kunde: {customer.display_name} – Adressänderungen werden übernommen")
        else:
            self.customerHint.setText("Neuer Kunde wird beim Speichern angelegt")

    def _fill_customer(self, customer):
        self.customer_id = customer.id
        self.customerSearch.setText(customer.display_name)
        self.companyEdit.setText(customer.company_name or "")
        self.nameEdit.setText(f"{customer.first_name or ''} {customer.last_name or ''}".strip())
        self.addressEdit.setText(customer.address or "")
        self.postalCodeEdit.setText(customer.postal_code or "")
        self.cityEdit.setText(customer.city or "")
        self._update_customer_hint()
        self._update_postal_code_validator()

    def _save_customer(self) -> int:
        names = self.nameEdit.text().strip().split(" ", 1)
        fields = dict(
            company_name=self.companyEdit.text().strip(),
            first_name=names[0] if names else "",
            last_name=names[1] if len(names) > 1 else "",
            address=self.addressEdit.text().strip(),
            postal_code=self.postalCodeEdit.text().strip(),
            city=self.cityEdit.text().strip(),
        )
        customer = self._selected_customer()
        if customer:
            self.db_controller.update_customer(customer.id, **fields)
        else:
            self.customer_id = self.db_controller.add_customer(**fields)
        return self.customer_id

    # --- Form state ---
    def clear_form(self):
        self.current_id = None
        self.customer_id = None
        self.set_read_only(False)
        self.titleLabel.setText(self.NEW_TITLE)
        for edit in (self.customerSearch, self.companyEdit, self.nameEdit, self.addressEdit, self.postalCodeEdit,
                     self.cityEdit, *self.vehicleEdits.values()):
            edit.clear()
        self.exemptionEdit.setText(SMALL_BUSINESS_REASON if self.db_controller.is_small_business() else "")
        self._release_rows()
        self.clear_document_fields()
        self._update_postal_code_validator()
        self.update_totals()

    def load_items(self, document):
        customer = self.db_controller.get_customer(document.customer_id)
        if customer:
            self._fill_customer(customer)
        self.exemptionEdit.setText(document.tax_exemption_reason or "")
        self._show_vehicle(document)
        # All rows in one go: no repaint and no totals per row (that made loading quadratic)
        self.table.setUpdatesEnabled(False)
        try:
            self._release_rows()
            for item in document.items:
                self.add_item_row(item, update=False)
        finally:
            self.table.setUpdatesEnabled(True)
        self.update_totals()

    def set_read_only(self, read_only: bool):
        self._read_only = read_only
        self._update_customer_hint()
        self.saveBtn.setVisible(not read_only)
        self.addItemBtn.setVisible(not read_only)
        for edit in (self.customerSearch, self.companyEdit, self.nameEdit, self.addressEdit, self.postalCodeEdit,
                     self.cityEdit, self.exemptionEdit, *self.vehicleEdits.values()):
            edit.setEnabled(not read_only)
        self.set_document_fields_enabled(not read_only)
        for row in range(self.table.rowCount()):
            for col in range(COL_DELETE):
                self.table.cellWidget(row, col).setEnabled(not read_only)
            self.table.cellWidget(row, COL_DELETE).setEnabled(not read_only)
        # The table shows its cell widgets again on every layout, so hiding the buttons alone does not last
        self.table.setColumnHidden(COL_DELETE, read_only)

    # --- Items ---
    def _new_row_widgets(self) -> tuple:
        """The fields of one item row: title, quantity, unit, price, tax rate and the delete button."""
        # Created with the table as parent: a parentless widget would briefly pop up as its own window
        parent = self.table.viewport()
        title_edit = LineEdit(parent)
        qty_edit = LineEdit(parent)
        qty_edit.setValidator(_number_validator())
        unit_edit = LineEdit(parent)
        price_edit = LineEdit(parent)
        price_edit.setValidator(_number_validator())
        # Short values centered like the cells of the lists; the item name stays left-aligned for typing
        for edit in (qty_edit, unit_edit, price_edit):
            edit.setAlignment(Qt.AlignCenter)
        tax_combo = ComboBox(parent)
        for rate in TAX_RATE_OPTIONS:
            tax_combo.addItem(format_rate(rate), userData=rate)
        delete_btn = PushButton("X", parent)
        delete_btn.setFixedWidth(40)
        delete_btn.clicked.connect(lambda: self._delete_row(title_edit))
        widgets = (title_edit, qty_edit, unit_edit, price_edit, tax_combo, delete_btn)
        # All fields of a row share the same height
        for widget in widgets:
            widget.setFixedHeight(ITEM_WIDGET_HEIGHT)
        return widgets

    def _build_spare_row(self):
        """Builds one row ahead (hidden, already styled) and comes back for the next one while there is time."""
        if len(self._spare_rows) >= SPARE_ROWS:
            return
        widgets = self._new_row_widgets()
        for widget in widgets:
            widget.hide()
            widget.ensurePolished()
            # Not an input of the document while it waits (see form_state)
            widget.not_a_form_field = True
        self._spare_rows.append(widgets)
        if len(self._spare_rows) < SPARE_ROWS:
            self._spare_timer.start(0)

    def _take_row_widgets(self) -> tuple:
        if not self._spare_rows:
            widgets = self._new_row_widgets()
        else:
            widgets = self._spare_rows.pop()
            for widget in widgets:
                widget.not_a_form_field = False
        if not self._spare_timer.isActive():
            self._spare_timer.start(SPARE_REFILL_DELAY_MS)
        return widgets

    def _release_rows(self):
        """
        Removes all item rows. Their fields are only deleted when Schalk is back in its event loop: until then they
        must not count as input (a document opened right afterwards would look changed although nothing was typed).
        """
        for row in range(self.table.rowCount()):
            for col in range(COL_DELETE + 1):
                widget = self.table.cellWidget(row, col)
                if widget is not None:
                    widget.not_a_form_field = True
        self.table.setRowCount(0)

    def add_item_row(self, item=None, update: bool = True):
        row = self.table.rowCount()
        self.table.insertRow(row)
        title_edit, qty_edit, unit_edit, price_edit, tax_combo, delete_btn = self._take_row_widgets()

        if item is not None:
            title_edit.setText(item.title)
            qty_edit.setText(_german_number(item.quantity))
            unit_edit.setText(item.unit)
            price_edit.setText(_german_number(item.unit_price))
            rate = item.tax_percent
            # Fields without an input column are carried along so saving doesn't drop them
            title_edit.item_description = item.description
            title_edit.item_discount = item.discount_percent or 0.0
        else:
            qty_edit.setText("1,00")
            unit_edit.setText("Stück")
            price_edit.setText("0,00")
            rate = 0.0 if self.db_controller.is_small_business() else TAX_RATE_OPTIONS[0]
        tax_combo.setCurrentIndex(tax_combo.findData(rate))

        for col, widget in ((COL_TITLE, title_edit), (COL_QTY, qty_edit), (COL_UNIT, unit_edit), (COL_PRICE, price_edit), (COL_TAX, tax_combo)):
            widget.setEnabled(not self._read_only)
            self.table.setCellWidget(row, col, widget)
        delete_btn.setEnabled(not self._read_only)
        self.table.setCellWidget(row, COL_DELETE, delete_btn)

        # Connected only now: the totals read all cells of the row
        for edit in (title_edit, qty_edit, price_edit):
            edit.textChanged.connect(self.update_totals)
        tax_combo.currentIndexChanged.connect(self.update_totals)
        if update:
            self.update_totals()

    def _delete_row(self, title_edit):
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, COL_TITLE) is title_edit:
                self.table.removeRow(row)
                break
        self.update_totals()

    def collect_items(self) -> list:
        items = []
        for row in range(self.table.rowCount()):
            title_widget = self.table.cellWidget(row, COL_TITLE)
            title = title_widget.text().strip()
            if not title:
                continue
            quantity = _parse_number(self.table.cellWidget(row, COL_QTY).text(), 1.0)
            price = _parse_number(self.table.cellWidget(row, COL_PRICE).text(), 0.0)
            discount = getattr(title_widget, 'item_discount', 0.0)
            items.append({
                "title": title,
                "description": getattr(title_widget, 'item_description', None),
                "quantity": quantity,
                "unit": self.table.cellWidget(row, COL_UNIT).text().strip() or "Stück",
                "unit_price": price,
                "discount_percent": discount,
                "tax_percent": self.table.cellWidget(row, COL_TAX).currentData(),
                "total_price": item_total(quantity, price, discount),
            })
        return items

    def update_totals(self):
        if not hasattr(self, "grossTotalLabel"):
            return # still building the UI
        items = self.collect_items()
        credit = self.credit_amount()
        totals = calculate_totals(items, credit)
        self.netTotalLabel.setText(f"Nettobetrag: {fmt_money(totals['net_amount'])}")
        self.creditTotalLabel.setText(f"abzgl. Gutschrift: {fmt_money(credit)}")
        self.creditTotalLabel.setVisible(credit > 0)
        self.taxLabel.setText(f"zzgl. MwSt.: {fmt_money(totals['tax_amount'])}")
        self.grossTotalLabel.setText(f"Gesamtbetrag: {fmt_money(totals['gross_amount'])}")
        # The exemption reason is only needed (and printed) with 0 % items
        zero = has_zero_rate(items) or any(self.table.cellWidget(r, COL_TAX).currentData() == 0.0 for r in range(self.table.rowCount()))
        self.exemptionLabel.setVisible(zero)
        self.exemptionEdit.setVisible(zero)
        # A document without items cannot be saved
        self.saveBtn.setEnabled(bool(items))
        self.saveBtn.setToolTip("" if items else NO_ITEMS_MESSAGE)

    # --- Saving ---
    def validate(self, items: list) -> Optional[str]:
        if not self.companyEdit.text().strip() and not self.nameEdit.text().strip():
            return "Bitte geben Sie entweder eine Firma oder den Vor- und Nachnamen an."
        if not items:
            return NO_ITEMS_MESSAGE
        if has_zero_rate(items) and not self.exemptionEdit.text().strip():
            return EXEMPTION_REQUIRED_MESSAGE
        problems = contact_problems({"postal_code": self.postalCodeEdit.text()}, "des Kunden", self._customer_country())
        if problems:
            return problems[0]
        try:
            clean_vehicle(self.vehicle_values())
        except ValueError as e:
            return str(e)
        return None

    def _customer_country(self) -> str:
        customer = self._selected_customer()
        return (customer.country if customer else None) or "DE"

    def _update_postal_code_validator(self):
        german = self._customer_country().upper() == "DE"
        # Created once: a new validator on every opened document piled up as children of the editor
        validator = self._postal_code_validators.get(german)
        if validator is None:
            validator = self._postal_code_validators[german] = \
                german_postal_code_validator(self) if german else postal_code_validator(self)
        self.postalCodeEdit.setValidator(validator)

    def save(self):
        items = self.collect_items()
        # Validate before touching customer data, so a failed save leaves no half-created customer
        problem = self.validate(items)
        if problem:
            notify_error(self, "Bitte prüfen", problem)
            return
        exemption = self.exemptionEdit.text().strip() if has_zero_rate(items) else ""
        try:
            customer_id = self._save_customer()
            saved_id = self.persist(customer_id, items, exemption, self.vehicle_values())
        except (GoBDError, ValueError) as e:
            notify_error(self, "Nicht gespeichert", str(e))
            return
        self.current_id = saved_id
        self.saved.emit(saved_id)
