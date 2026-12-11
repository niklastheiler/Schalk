"""
Building blocks shared by all pages: virtual table model (no widgets per row, so tens of
thousands of records stay fluid), filter proxy, list page base class and message helpers.
"""
import logging
import math
import operator
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, List, Optional
from PySide6.QtCore import QAbstractTableModel, QEvent, QItemSelection, QItemSelectionModel, QModelIndex, QPersistentModelIndex, QPointF, QRectF, QSortFilterProxyModel, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QFontMetricsF, QImage, QPainter, QPen, QTransform
from PySide6.QtWidgets import QAbstractItemView, QAbstractScrollArea, QApplication, QFrame, QHBoxLayout, QHeaderView, QScrollArea, QStyle, QVBoxLayout, QWidget
from qfluentwidgets import (ComboBox, InfoBar, InfoBarPosition, MessageBox, PrimaryPushButton, PushButton,
                            RoundMenu, SearchLineEdit, SubtitleLabel, TableView)
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets.components.widgets.table_view import TableItemDelegate
from PySide6.QtWidgets import QStyledItemDelegate
from PySide6.QtCore import QByteArray
from PySide6.QtSvg import QSvgRenderer
from qfluentwidgets import isDarkTheme, themeColor
from qfluentwidgets.common.color import autoFallbackThemeColor
from qfluentwidgets.common.font import getFont
from src.utils import text as _text

logger = logging.getLogger(__name__)

RECORD_ROLE = Qt.UserRole + 1
# Roles as plain ints for RecordTableModel.data
_DISPLAY_ROLE = int(Qt.ItemDataRole.DisplayRole.value)
_TOOLTIP_ROLE = int(Qt.ItemDataRole.ToolTipRole.value)
_ALIGNMENT_ROLE = int(Qt.ItemDataRole.TextAlignmentRole.value)
_BACKGROUND_ROLE = int(Qt.ItemDataRole.BackgroundRole.value)
_RECORD_ROLE = int(RECORD_ROLE)
_CELL_FLAGS = Qt.ItemIsSelectable | Qt.ItemIsEnabled | Qt.ItemNeverHasChildren
_EDITABLE_FLAGS = _CELL_FLAGS | Qt.ItemIsEditable
# Only documents are handed to Windows: a disguised program (e.g. a .bat file) would be run instead of shown
OPENABLE_EXTENSIONS = (".pdf", ".xml")

COLOR_GREEN = QColor("#D3EBCD")
COLOR_RED = QColor("#FFD6D6")
COLOR_YELLOW = QColor("#FFF5C2")
COLOR_GREY = QColor("#E6E6E6")

MONTHS = ["Alle Monate"] + [f"{m:02d}" for m in range(1, 13)]

fmt_money = _text.fmt_money


def fmt_date(value: Optional[datetime]) -> str:
    # Noticeably faster than strftime when formatting tens of thousands of rows
    return f"{value.day:02d}.{value.month:02d}.{value.year}" if value else ""


# --- Messages ---
def notify_success(parent, title: str, text: str = "", duration: int = 3000):
    InfoBar.success(title, text, orient=Qt.Horizontal, isClosable=True, position=InfoBarPosition.TOP,
                    duration=duration, parent=parent.window())


def notify_error(parent, title: str, text: str = "", duration: int = 6000):
    InfoBar.error(title, text, orient=Qt.Horizontal, isClosable=True, position=InfoBarPosition.TOP,
                  duration=duration, parent=parent.window())


def notify_warning(parent, title: str, text: str = "", duration: int = 5000):
    InfoBar.warning(title, text, orient=Qt.Horizontal, isClosable=True, position=InfoBarPosition.TOP,
                    duration=duration, parent=parent.window())


# Classic, always visible scroll bars. The Fluent overlay bars are a faint 3 px line until hovered.
SCROLLBAR_STYLE = """
QScrollBar:vertical { background: #EDEDED; width: 12px; margin: 0; border-radius: 6px; }
QScrollBar:horizontal { background: #EDEDED; height: 12px; margin: 0; border-radius: 6px; }
QScrollBar::handle:vertical { background: #A0A0A0; min-height: 36px; border-radius: 5px; margin: 1px; }
QScrollBar::handle:horizontal { background: #A0A0A0; min-width: 36px; border-radius: 5px; margin: 1px; }
QScrollBar::handle:hover { background: #707070; }
QScrollBar::handle:pressed { background: #505050; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
"""


def style_scrollbars(area: QAbstractScrollArea):
    area.verticalScrollBar().setStyleSheet(SCROLLBAR_STYLE)
    area.horizontalScrollBar().setStyleSheet(SCROLLBAR_STYLE)


# Lines between table cells: fine, but clearly visible on the light background
GRID_COLOR = "#E1E4E8"          # between rows
GRID_COLUMN_COLOR = "#EDEFF2"   # between columns, lighter
GRID_FRAME_COLOR = "#D3D7DC"    # around the rows
GRID_SURFACE_COLOR = "#FFFFFF"


# Padding of the cells in the table style sheet of the UI library ("QTableView::item { padding-left/right: 16px }")
CELL_PADDING = 16


class _IconImages:
    """
    The icons of the cells (drop-down arrow, PDF, rocket) rendered once per icon, size, screen scaling and
    sub-pixel position and then copied pixel for pixel: rendering the SVG anew in every cell of every frame cost
    40-90 µs per icon.
    """

    def __init__(self):
        self._images = {}

    def draw(self, painter: QPainter, key, renderer: Callable[[], QSvgRenderer], rect: QRectF, device: QTransform,
             inverse: QTransform):
        sx, sy = device.m11(), device.m22()
        corner = device.map(rect.topLeft())
        x, y = math.floor(corner.x()), math.floor(corner.y())
        fx, fy = round(corner.x() - x, 3), round(corner.y() - y, 3)
        image_key = (key, rect.width(), rect.height(), sx, sy, fx, fy)
        image = self._images.get(image_key)
        if image is None:
            if len(self._images) > 512:  # e.g. after many accent colour changes
                self._images.clear()
            image = QImage(math.ceil(fx + rect.width() * sx) + 1, math.ceil(fy + rect.height() * sy) + 1,
                           QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            image_painter = QPainter(image)
            image_painter.setTransform(QTransform(sx, 0, 0, sy, fx, fy))
            renderer().render(image_painter, QRectF(0, 0, rect.width(), rect.height()))
            image_painter.end()
            self._images[image_key] = image
        # Device pixels 1:1: the world transform cancels the scaling of the screen
        painter.setWorldTransform(QTransform.fromTranslate(x, y) * inverse)
        painter.drawImage(QPointF(0, 0), image)
        painter.setWorldTransform(QTransform())


_ARROW_RENDERERS = {}


def _arrow_renderer() -> QSvgRenderer:
    path = FIF.ARROW_DOWN.path()
    renderer = _ARROW_RENDERERS.get(path)
    if renderer is None:
        renderer = _ARROW_RENDERERS[path] = QSvgRenderer(path)
    return renderer


class GridTableView(TableView):
    """
    Table on a white surface with fine lines: clear lines between the rows, lighter ones between the columns and
    a thin frame around the rows. Drawn by the table itself: a style sheet or style of its own would interfere
    with the one of the UI library.

    The cells of a RecordTableModel are painted here too, in one pass per frame: through the item delegates every
    cell cost some 40 calls between Qt and Python (paint, initStyleOption and a dozen data() calls, each mapped
    through the filter proxy) and a full repaint of a list took 50-70 ms, longer than three frames of a page
    transition. The result is pixel for pixel what TableItemDelegate (flat cells, see _flat_cells) with the
    table style sheet draws; the delegates stay for the drop-down editor, tooltips and size hints.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        _flat_cells(self.delegate)
        # Width 0: cosmetic pens, exactly one screen pixel at every display scaling (125 % would give 1 or 2)
        self._row_pen = QPen(QColor(GRID_COLOR), 0)
        self._column_pen = QPen(QColor(GRID_COLUMN_COLOR), 0)
        self._frame_pen = QPen(QColor(GRID_FRAME_COLOR), 0)
        self._surface = QColor(GRID_SURFACE_COLOR)
        self._shades = {}  # (dark, alpha) -> colour of the hover/selection shade
        self._text_key = None
        self._texts = {}  # (text, width) -> (elided text, offset of the centred text)
        self._icons = _IconImages()
        # One even fill: the lines separate the rows, stripes are not needed (colours mark state and selection)
        self.setAlternatingRowColors(False)

    def setItemDelegateForColumn(self, column: int, delegate):
        _flat_cells(delegate)
        super().setItemDelegateForColumn(column, delegate)

    def showGrid(self) -> bool:
        return True

    def _body(self):
        """(rows, columns, right edge, bottom edge) of the rows in viewport coordinates; None without rows."""
        model = self.model()
        rows = model.rowCount() if model else 0
        columns = model.columnCount() if model else 0
        if not rows or not columns:
            return None
        header = self.horizontalHeader()
        right = min(self.viewport().width() - 1,
                    header.sectionViewportPosition(columns - 1) + header.sectionSize(columns - 1) - 1)
        bottom = min(self.viewport().height() - 1, self.rowViewportPosition(rows - 1) + self.rowHeight(rows - 1) - 1)
        return rows, columns, right, bottom

    # --- Hover, press and selection repaint only the rows that change ---
    # (the UI library repainted the whole table for every cell the mouse entered)
    def _update_rows(self, rows):
        viewport = self.viewport()
        width, height = viewport.width(), viewport.height()
        for row in rows:
            if row is not None and row >= 0:
                y, h = self.rowViewportPosition(row), self.rowHeight(row)
                if y + h > 0 and y < height:
                    viewport.update(0, y, width, h)

    def _setHoverRow(self, row: int):
        old = self.delegate.hoverRow
        if row != old:
            self.delegate.setHoverRow(row)
            self._update_rows((old, row))

    def _setPressedRow(self, row: int):
        if self.selectionMode() == QAbstractItemView.NoSelection:
            return
        old = self.delegate.pressedRow
        self.delegate.setPressedRow(row)
        if row != old:
            self._update_rows((old, row))

    def _setSelectedRows(self, indexes):
        if self.selectionMode() == QAbstractItemView.NoSelection:
            return
        delegate = self.delegate
        before, pressed = set(delegate.selectedRows), delegate.pressedRow
        delegate.setSelectedRows(indexes)
        changed = before ^ delegate.selectedRows
        if delegate.pressedRow != pressed:
            changed.add(pressed)
        if len(changed) > 64:
            self.viewport().update()
        else:
            self._update_rows(changed)

    # --- Painting ---
    def paintEvent(self, event):
        body = self._body()
        if not body:
            super().paintEvent(event)
            return
        rows, columns, right, bottom = body
        proxy = self.model()
        source = proxy.sourceModel() if isinstance(proxy, QSortFilterProxyModel) else None
        painter = QPainter(self.viewport())
        # White surface under the rows; hover, selection and row colours are drawn on top of it
        painter.fillRect(0, 0, right + 1, bottom + 1, self._surface)
        if isinstance(source, RecordTableModel):
            self._paint_records(painter, event, proxy, source, rows, columns, bottom)
        else:
            painter.end()
            super().paintEvent(event)  # other models: the delegates paint the cells
            painter = QPainter(self.viewport())
        self._paint_grid(painter, rows, columns, right, bottom)
        painter.end()

    def _paint_grid(self, painter: QPainter, rows: int, columns: int, right: int, bottom: int):
        painter.setRenderHint(QPainter.Antialiasing, False)
        header = self.horizontalHeader()
        painter.setPen(self._column_pen)
        for column in range(columns - 1):
            if self.isColumnHidden(column):
                continue
            x = header.sectionViewportPosition(column) + header.sectionSize(column) - 1
            if 0 <= x < right:
                painter.drawLine(x, 0, x, bottom)
        # Only the visible rows: looping over all of them cost ~3 ms per frame with 3000 invoices
        painter.setPen(self._row_pen)
        first, last = self.rowAt(0), self.rowAt(bottom)
        for row in range(max(first, 0), min(last if last >= 0 else rows - 1, rows - 2) + 1):
            y = self.rowViewportPosition(row) + self.rowHeight(row) - 1
            if 0 <= y < bottom:
                painter.drawLine(0, y, right, y)
        # Frame: left, right and bottom (the header closes it at the top)
        painter.setPen(self._frame_pen)
        painter.drawLine(0, 0, 0, bottom)
        painter.drawLine(right, 0, right, bottom)
        painter.drawLine(0, bottom, right, bottom)

    def _shade(self, dark: bool, alpha: int) -> QColor:
        color = self._shades.get((dark, alpha))
        if color is None:
            value = 255 if dark else 0
            color = self._shades[(dark, alpha)] = QColor(value, value, value, alpha)
        return color

    def _paint_records(self, painter: QPainter, event, proxy, source: "RecordTableModel", rows: int, columns: int,
                       bottom: int):
        """
        The visible cells as TableItemDelegate (flat) + QStyledItemDelegate + the table style sheet draw them:
        row background (row colour, otherwise the shade of hover/press/selection), selection indicator, text in
        the font of the delegate, aligned and elided like QCommonStyle does it, and the icons of the drop-down
        and action columns.
        """
        header = self.horizontalHeader()
        cells = [(column, header.sectionViewportPosition(column), header.sectionSize(column))
                 for column in range(columns) if not header.isSectionHidden(column)]
        if not cells:
            return
        left = min(x for _, x, _ in cells)
        width = max(x + w for _, x, w in cells) - left
        # Rows touched by the dirty region, each painted once (the shades are translucent)
        dirty_rows = set()
        for rect in event.region():
            first = self.rowAt(rect.top())
            if first < 0 or rect.top() > bottom:
                continue
            last = self.rowAt(min(rect.bottom(), bottom))
            dirty_rows.update(range(first, (last if last >= 0 else rows - 1) + 1))
        if not dirty_rows:
            return

        state = self.delegate
        selected_rows, hover_row, pressed_row = state.selectedRows, state.hoverRow, state.pressedRow
        dark = isDarkTheme()
        indicator = None
        if selected_rows and self.horizontalScrollBar().value() == 0 and not header.isSectionHidden(0):
            indicator = autoFallbackThemeColor(state.lightCheckedColor, state.darkCheckedColor)
        font = getFont(13)  # what TableItemDelegate.initStyleOption gives every cell (the model has no FontRole)
        margin = CELL_PADDING + QApplication.style().pixelMetric(QStyle.PM_FocusFrameHMargin) + 1
        if (font.key(), margin) != self._text_key:
            self._text_key, self._texts = (font.key(), margin), {}
        texts = self._texts
        metrics, metrics_f = QFontMetrics(font), QFontMetricsF(font)
        ascent = metrics_f.ascent()
        line_height = math.ceil(metrics_f.ascent() + metrics_f.descent())
        text_color = QColor(Qt.white if dark else Qt.black)
        painter.setFont(font)
        painter.setPen(text_color)
        device = painter.deviceTransform()
        inverse = device.inverted()[0]
        columns_of = source.columns
        delegates = {column: self.itemDelegateForColumn(column) for column, _, _ in cells}
        icons = []
        for row in sorted(dirty_rows):
            y, h = self.rowViewportPosition(row), self.rowHeight(row)
            record = source._rows[proxy.mapToSource(proxy.index(row, 0)).row()]
            row_texts = source._record_texts(record)
            color = source.row_color(record) if source.row_color else None
            selected = row in selected_rows
            if color is not None:
                painter.fillRect(left, y, width, h, color)
            else:
                if selected:
                    alpha = (15 if dark else 9) if row == pressed_row else 25 if row == hover_row else 17
                else:
                    alpha = (9 if dark else 6) if row == pressed_row else 12 if row == hover_row else 0
                if alpha:
                    painter.fillRect(left, y, width, h, self._shade(dark, alpha))
            if selected and indicator is not None:
                inset = round(0.35 * h if row == pressed_row else 0.257 * h)
                painter.setPen(Qt.NoPen)
                painter.setBrush(indicator)
                painter.drawRoundedRect(4, inset + y, 3, h - 2 * inset, 1.5, 1.5)
                painter.setPen(text_color)
            # QStyle.alignedRect: height / 2 - text height / 2, both rounded down
            baseline = y + h // 2 - line_height // 2 + ascent
            for column, x, w in cells:
                spec = columns_of[column]
                hidden = False
                if spec.choices:
                    editing = getattr(delegates[column], "_editing", None)
                    hidden = editing is not None and editing.isValid() and editing.row() == row and editing.column() == column
                    if not hidden and spec.choices(record):
                        center_y = y + (h - 1) // 2  # QRect.center()
                        icons.append((FIF.ARROW_DOWN.path(), _arrow_renderer, QRectF(x + w - 21, center_y - 4, 9, 9)))
                elif spec.icon_svg:
                    enabled = spec.is_enabled(record)
                    delegate = delegates[column]
                    half = ACTION_ICON_SIZE / 2
                    icons.append(((column, themeColor().name() if enabled else DISABLED_ICON_COLOR),
                                  lambda delegate=delegate, enabled=enabled: delegate._renderer(enabled),
                                  QRectF(x + w / 2 - half, y + h / 2 - half, ACTION_ICON_SIZE, ACTION_ICON_SIZE)))
                text = row_texts[column]
                available = w - 2 * margin
                if not text or hidden or available <= 0:
                    continue
                layout = texts.get((text, available, spec.align))
                if layout is None:
                    if len(texts) > 20000:
                        texts.clear()
                    elided = metrics.elidedText(text, Qt.ElideRight, available)
                    # QTextLayout alignment in 1/64 px, like QTextEngine.alignLine
                    free = available * 64 - round(metrics_f.horizontalAdvance(elided.rstrip()) * 64)
                    if spec.align & Qt.AlignRight:
                        offset = free / 64
                    elif spec.align & Qt.AlignHCenter:
                        offset = (abs(free) // 2) * (1 if free >= 0 else -1) / 64
                    else:
                        offset = 0.0
                    layout = texts[(text, available, spec.align)] = (elided, offset)
                painter.drawText(QPointF(x + margin + layout[1], baseline), layout[0])
        for key, renderer, rect in icons:
            self._icons.draw(painter, key, renderer, rect, device, inverse)


def _flat_cells(delegate):
    """
    Row backgrounds (hover, selection, colours) fill the whole cell up to the grid lines, instead of the
    rounded, inset rows of the UI library that looked uneven next to the lines.
    """
    if not hasattr(delegate, "_drawBackground"):
        return
    delegate.margin = 0

    def draw_background(painter, option, index):
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.drawRect(option.rect)
    delegate._drawBackground = draw_background


def use_classic_scrollbars(view):
    """Replaces the Fluent overlay bars of a Fluent table with the classic bars (smooth wheel scrolling stays)."""
    view.scrollDelagate.vScrollBar.setForceHidden(True)
    view.scrollDelagate.hScrollBar.setForceHidden(True)
    # The Fluent delegate overrides the policy setters, so call the Qt implementation directly
    QAbstractScrollArea.setVerticalScrollBarPolicy(view, Qt.ScrollBarAsNeeded)
    QAbstractScrollArea.setHorizontalScrollBarPolicy(view, Qt.ScrollBarAsNeeded)
    style_scrollbars(view)


def make_scrollable(content: QWidget) -> QScrollArea:
    """Page content that scrolls when the window is smaller than the content (e.g. on laptops)."""
    area = QScrollArea()
    area.setWidget(content)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    # Let the window background shine through instead of the default grey fill
    area.viewport().setAutoFillBackground(False)
    content.setAutoFillBackground(False)
    style_scrollbars(area)
    return area


def archived_path(parent, stored_path: str):
    """
    Current path of an archived document (receipt, received invoice); None with a message if the file is
    missing in the archive.
    """
    from src.utils import paths
    path = paths.resolve(stored_path)
    if path and os.path.isfile(path):
        return path
    logger.error("Archivierter Beleg fehlt: %s", stored_path)
    notify_error(parent, "Beleg fehlt im Archiv",
                 "Die archivierte Datei ist nicht mehr vorhanden. Bitte unter Einstellungen → Sicherheit & GoBD "
                 "ein Backup einspielen: Fehlende Belege werden daraus wiederhergestellt.")
    return None


def open_document(parent, path: str, print_document: bool = False) -> bool:
    """Opens (or prints) a PDF or XML file with the program Windows has for it. Returns True on success."""
    if not path or not os.path.isfile(path):
        notify_error(parent, "Datei nicht gefunden", path or "")
        return False
    extension = os.path.splitext(path)[1].lower()
    if extension not in OPENABLE_EXTENSIONS:
        notify_error(parent, "Nicht geöffnet", "Aus Sicherheitsgründen öffnet Schalk nur PDF- und XML-Dateien.")
        return False
    if print_document:
        try:
            os.startfile(path, "print")
            return True
        except OSError:
            # e.g. Microsoft Edge as PDF viewer offers no "print" command: open the PDF for printing instead
            logger.info("Direktdruck von %s nicht möglich", path, exc_info=True)
            notify_warning(parent, "Direktdruck nicht möglich", "Das PDF wird geöffnet, bitte dort drucken (Strg+P).")
    try:
        os.startfile(path)
        return True
    except OSError as e:
        logger.warning("%s konnte nicht geöffnet werden: %s", path, e)
        notify_error(parent, "Datei kann nicht geöffnet werden",
                     f"Für {extension}-Dateien ist kein Programm eingerichtet ({e}).")
        return False


# --- Unsaved changes ---
def form_state(widgets) -> dict:
    """
    Values of all input fields among widgets and their children (text fields, check boxes, drop-downs, date
    pickers), keyed by the field itself. Two states compare equal when nothing was typed or chosen in between.
    Keyed instead of listed in order: clicking a field can move it within its parent's children (raise()), which
    changed the order of a list and made untouched forms look changed now and then.
    """
    from PySide6.QtWidgets import QAbstractSpinBox, QCheckBox, QLineEdit, QPlainTextEdit, QRadioButton, QTextEdit
    from qfluentwidgets import DatePicker
    import shiboken6
    values = {}
    for root in widgets:
        for widget in [root] + root.findChildren(QWidget):
            # Fields built ahead or on their way out (item rows of the editors) are no input of the form
            if not shiboken6.isValid(widget) or getattr(widget, "not_a_form_field", False):
                continue
            if isinstance(widget, QLineEdit):
                value = widget.text()
            elif isinstance(widget, (QCheckBox, QRadioButton)):
                value = widget.isChecked()
            elif isinstance(widget, DatePicker):
                value = widget.date.toString(Qt.ISODate)
            elif isinstance(widget, ComboBox):
                value = widget.currentText()
            elif isinstance(widget, QAbstractSpinBox):
                value = widget.text()
            elif isinstance(widget, (QTextEdit, QPlainTextEdit)):
                value = widget.toPlainText()
            else:
                continue
            values[shiboken6.getCppPointer(widget)[0]] = value
    return values


class UnsavedChanges:
    """
    Mixin for views with input fields: mark_clean() remembers the state after loading or saving,
    has_unsaved_changes() tells whether something was typed since. The main window asks before switching tabs.
    """
    _clean_state = None

    def unsaved_fields(self) -> list:
        """Widgets whose input fields count (default: the whole view)."""
        return [self]

    def extra_state(self) -> tuple:
        """Values outside the input fields, e.g. an attached file."""
        return ()

    def _current_state(self) -> tuple:
        return form_state(self.unsaved_fields()), tuple(self.extra_state())

    def mark_clean(self):
        self._clean_state = self._current_state()

    def has_unsaved_changes(self) -> bool:
        return self._clean_state is not None and self._current_state() != self._clean_state


def ask_discard_changes(parent) -> bool:
    """True if the user discards the unsaved changes, False to stay."""
    box = MessageBox("Ungespeicherte Änderungen",
                     "Hier gibt es Änderungen, die noch nicht gespeichert sind.\n\nMöchten Sie sie verwerfen?", parent.window())
    box.yesButton.setText("Verwerfen")
    box.cancelButton.setText("Bleiben")
    return bool(box.exec())


def confirm(parent, title: str, text: str) -> bool:
    box = MessageBox(title, text, parent.window())
    box.yesButton.setText("Ja")
    box.cancelButton.setText("Nein")
    return bool(box.exec())


def show_message(parent, title: str, text: str):
    box = MessageBox(title, text, parent.window())
    box.cancelButton.hide()
    box.exec()


# --- Table model ---
@dataclass
class Column:
    title: str
    text: Callable[[Any], str]
    sort: Optional[Callable[[Any], Any]] = None # sort key; default: natural order of the displayed text
    width: Optional[int] = None # None = stretch
    align: Qt.AlignmentFlag = Qt.AlignCenter # all list tables show their cells centered
    descending: bool = False # direction of the first click on the column header (newest/largest first)
    # Drop-down in the cell: choices(record) lists the selectable values, on_choice(record, value) applies one
    choices: Optional[Callable[[Any], list]] = None
    on_choice: Optional[Callable[[Any, str], None]] = None
    # Clickable icon instead of text: icon_svg is drawn in the theme color, on_click(record) runs on a click
    icon_svg: Optional[str] = None
    on_click: Optional[Callable[[Any], None]] = None
    tooltip: Optional[str] = None
    # Icon columns: enabled(record) False draws the icon greyed out and ignores clicks (disabled_tooltip explains why)
    enabled: Optional[Callable[[Any], bool]] = None
    disabled_tooltip: Optional[str] = None

    def is_enabled(self, record) -> bool:
        return self.enabled is None or record is None or bool(self.enabled(record))


_NUMBER_RE = re.compile(r"(\d+)")


def natural_key(text: str) -> tuple:
    """Case- and umlaut-insensitive with numbers compared by value: 'K2026-9' < 'K2026-10', 'ä' sorts like 'a'."""
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold()
    return tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in _NUMBER_RE.split(plain) if part)


class RecordTableModel(QAbstractTableModel):
    """Read-only model over a list of records; texts are computed lazily for visible cells only."""

    def __init__(self, columns: List[Column], row_color: Callable[[Any], Optional[QColor]] = None, parent=None):
        super().__init__(parent)
        self.columns = columns
        self.row_color = row_color
        self._rows: list = []
        self._texts: dict = {}
        self._search: dict = {}
        self._sort_column = None
        self._sort_order = Qt.AscendingOrder

    def set_rows(self, rows: list):
        self.beginResetModel()
        self._rows = self._sorted(rows)
        # Texts are cached per record object: changed records arrive as new objects from the
        # controller, unchanged ones keep their cached texts across refreshes and re-sorting
        self._texts = {r: self._texts[r] for r in self._rows if r in self._texts}
        self._search = {r: self._search[r] for r in self._rows if r in self._search}
        self.endResetModel()

    def sort(self, column: int, order=Qt.AscendingOrder):
        # Sorting in Python with a key function is a single C-level pass; sorting through
        # QSortFilterProxyModel would call back into Python for every comparison
        self._sort_column, self._sort_order = column, order
        self.set_rows(self._rows)

    @property
    def sort_state(self):
        return self._sort_column, self._sort_order

    def _sorted(self, rows) -> list:
        if self._sort_column is None:
            return list(rows)
        column = self.columns[self._sort_column]
        if column.sort:
            keyed = [(column.sort(r), r) for r in rows]
        else:
            keyed = [(natural_key(column.text(r) or ""), r) for r in rows]
        # Empty values always go to the end, whatever the direction
        filled = [(k, r) for k, r in keyed if k not in (None, "", ())]
        empty = [r for k, r in keyed if k in (None, "", ())]
        filled.sort(key=lambda kr: kr[0], reverse=self._sort_order == Qt.DescendingOrder)
        return [r for _, r in filled] + empty

    def record(self, row: int):
        return self._rows[row]

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section].title
        return None

    def _record_texts(self, record) -> list:
        texts = self._texts.get(record)
        if texts is None:
            texts = self._texts[record] = [column.text(record) or "" for column in self.columns]
        return texts

    def text(self, row: int, col: int) -> str:
        return self._record_texts(self._rows[row])[col]

    def search_text(self, row: int) -> str:
        record = self._rows[row]
        text = self._search.get(record)
        if text is None:
            text = self._search[record] = " ".join(self._record_texts(record)).lower()
        return text

    def flags(self, index):
        row = index.row()
        if row < 0:
            return Qt.ItemIsDropEnabled  # what QAbstractTableModel.flags gives an invalid index
        choices = self.columns[index.column()].choices
        if choices and choices(self._rows[row]):
            return _EDITABLE_FLAGS
        return _CELL_FLAGS

    def data(self, index, role=_DISPLAY_ROLE):
        # Asked for every cell and role: plain int roles (an enum comparison costs more than the lookup) and the
        # display text first; an invalid index has row -1
        if role == _DISPLAY_ROLE:
            row = index.row()
            if row < 0:
                return None
            return self._record_texts(self._rows[row])[index.column()]
        if role == _ALIGNMENT_ROLE:
            return int(self.columns[index.column()].align) if index.row() >= 0 else None
        if role == _BACKGROUND_ROLE:
            row = index.row()
            if row < 0 or not self.row_color:
                return None
            color = self.row_color(self._rows[row])
            return QBrush(color) if color else None
        if role == _RECORD_ROLE:
            row = index.row()
            return self._rows[row] if row >= 0 else None
        if role == _TOOLTIP_ROLE:
            row = index.row()
            if row < 0:
                return None
            column = self.columns[index.column()]
            return column.tooltip if column.is_enabled(self._rows[row]) else (column.disabled_tooltip or column.tooltip)
        return None


class ChoiceDelegate(TableItemDelegate):
    """
    Drop-down for one column. Only the clicked cell gets a real combo box (no widget per row),
    the other cells just show an arrow, so long lists stay fast.
    """

    def __init__(self, column: Column, table):
        super().__init__(table)
        self.column = column
        self._row_state = table.delegate # tracks hover/selection for the whole row
        self._editing = None # cell whose combo box is open; its text must not shine through

    def _choices(self, index) -> list:
        record = index.data(RECORD_ROLE)
        return self.column.choices(record) if record is not None else []

    def paint(self, painter, option, index):
        state = self._row_state
        self.hoverRow, self.pressedRow, self.selectedRows = state.hoverRow, state.pressedRow, state.selectedRows
        super().paint(painter, option, index)
        if not self._is_editing(index) and self._choices(index):
            rect = option.rect
            FIF.ARROW_DOWN.render(painter, QRectF(rect.right() - 20, rect.center().y() - 4, 9, 9))

    def _is_editing(self, index) -> bool:
        return self._editing is not None and self._editing.isValid() and self._editing == QPersistentModelIndex(index)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if self._is_editing(index):
            option.text = ""

    def destroyEditor(self, editor, index):
        self._editing = None
        super().destroyEditor(editor, index)

    def createEditor(self, parent, option, index):
        choices = self._choices(index)
        if not choices:
            return None
        record = index.data(RECORD_ROLE)
        combo = ComboBox(parent)
        combo.addItems([self.column.text(record)] + choices)
        combo.setCurrentIndex(0)

        def chosen(position):
            if position <= 0:
                return
            value = combo.itemText(position)
            self.closeEditor.emit(combo, QStyledItemDelegate.NoHint)
            # Applied after the editor is gone: the change refreshes (and resets) the table
            QTimer.singleShot(0, self, lambda: self.column.on_choice(record, value))
        combo.currentIndexChanged.connect(chosen)
        self._editing = QPersistentModelIndex(index)
        QTimer.singleShot(0, combo, combo._showComboMenu)
        return combo

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect.adjusted(2, 2, -2, -2))

    def setEditorData(self, editor, index):
        pass

    def setModelData(self, editor, model, index):
        pass # the value is applied through on_choice


# Rocket from the Lucide icon set (ISC license), {color} is filled in when drawing
ROCKET_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/>'
    '<path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/>'
    '<path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/>'
    '<path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/></svg>')
# Document with a "PDF" label (outline after Lucide "file", ISC license), {color} is filled in when drawing
PDF_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M15 2H8a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M15 2v7h7"/>'
    '<rect x="1" y="11" width="16" height="8" rx="1.5" fill="{color}" stroke="none"/>'
    '<text x="9" y="17.4" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="6.8" '
    'font-weight="bold" fill="#FFFFFF" stroke="none">PDF</text></svg>')
ACTION_ICON_SIZE = 20
# Icon of an action that is not possible for this record (e.g. the PDF of an invoice draft)
DISABLED_ICON_COLOR = "#B4B4B4"


class ActionDelegate(TableItemDelegate):
    """Draws a clickable icon in every cell of one column; ListPage handles the click."""

    def __init__(self, column, table):
        super().__init__(table)
        self._column = column
        self._svg = column.icon_svg
        self._row_state = table.delegate # tracks hover/selection for the whole row
        self._renderers = {} # color -> QSvgRenderer

    def _renderer(self, enabled: bool = True) -> QSvgRenderer:
        color = themeColor().name() if enabled else DISABLED_ICON_COLOR
        renderer = self._renderers.get(color)
        if renderer is None:
            renderer = self._renderers[color] = QSvgRenderer(QByteArray(self._svg.format(color=color).encode()))
        return renderer

    def paint(self, painter, option, index):
        state = self._row_state
        self.hoverRow, self.pressedRow, self.selectedRows = state.hoverRow, state.pressedRow, state.selectedRows
        super().paint(painter, option, index)
        center = QRectF(option.rect).center()
        half = ACTION_ICON_SIZE / 2
        enabled = self._column.is_enabled(index.data(RECORD_ROLE))
        self._renderer(enabled).render(painter, QRectF(center.x() - half, center.y() - half, ACTION_ICON_SIZE, ACTION_ICON_SIZE))


class RecordFilterProxy(QSortFilterProxyModel):
    def __init__(self, date_of: Callable[[Any], Optional[datetime]] = None, parent=None):
        super().__init__(parent)
        self.date_of = date_of
        self.year = None
        self.month = None
        self.search = ""
        self.predicate: Optional[Callable[[Any], bool]] = None

    def set_filters(self, year=None, month=None, search=""):
        if (year, month, search.lower().strip()) == (self.year, self.month, self.search):
            # Unchanged: a model reset filters again by itself, a second pass over all rows is not needed
            return
        self.beginFilterChange()
        self.year, self.month, self.search = year, month, search.lower().strip()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, source_row, source_parent):
        model: RecordTableModel = self.sourceModel()
        record = model.record(source_row)
        if self.predicate and not self.predicate(record):
            return False
        if self.date_of and (self.year or self.month):
            value = self.date_of(record)
            if not value or (self.year and value.year != self.year) or (self.month and value.month != self.month):
                return False
        return not self.search or self.search in model.search_text(source_row)


# --- List page ---
class ListPage(QWidget):
    """
    Header (title, year/month filter, search, buttons) and a virtual table.
    Subclasses implement records() and optionally fill_context_menu() / on_activated().
    The table is refreshed lazily: changes while the page is hidden only mark it dirty.
    """

    def __init__(self, title: str, columns: List[Column], change_signals=(), date_of=None, row_color=None, parent=None):
        super().__init__(parent)
        self._dirty = True
        self._refresh_scheduled = False
        self.date_of = date_of

        self.vBoxLayout = QVBoxLayout(self)
        self.vBoxLayout.setContentsMargins(24, 24, 24, 24)

        self.headerLayout = QHBoxLayout()
        self.titleLabel = SubtitleLabel(title, self)
        self.headerLayout.addWidget(self.titleLabel)
        self.headerLayout.addStretch(1)
        # Filters and search sit next to the title; in a narrow window they move to a row of their own,
        # otherwise the buttons would be pushed over the search field
        self.filterBox = QWidget(self)
        self.filterLayout = QHBoxLayout(self.filterBox)
        self.filterLayout.setContentsMargins(0, 0, 0, 0)
        self.headerLayout.addWidget(self.filterBox)
        self.filterRow = QHBoxLayout()
        self._filters_in_own_row = False

        if date_of:
            self.yearCombo = ComboBox(self)
            self.yearCombo.addItem("Alle Jahre")
            self.yearCombo.setFixedWidth(130)
            self.yearCombo.currentTextChanged.connect(self.apply_filters)
            self.monthCombo = ComboBox(self)
            self.monthCombo.addItems(MONTHS)
            self.monthCombo.setFixedWidth(130)
            self.monthCombo.currentTextChanged.connect(self.apply_filters)
            self.filterLayout.addWidget(self.yearCombo)
            self.filterLayout.addWidget(self.monthCombo)

        self.searchEdit = SearchLineEdit(self)
        self.searchEdit.setPlaceholderText("Suchen...")
        self.searchEdit.setFixedWidth(220)
        self._search_timer = QTimer(self, singleShot=True, interval=200)
        self._search_timer.timeout.connect(self.apply_filters)
        self.searchEdit.textChanged.connect(lambda: self._search_timer.start())
        self.filterLayout.addWidget(self.searchEdit)
        self.vBoxLayout.addLayout(self.headerLayout)
        self.vBoxLayout.addLayout(self.filterRow)

        self.model = RecordTableModel(columns, row_color, self)
        self.proxy = RecordFilterProxy(date_of, self)
        self.proxy.setSourceModel(self.model)

        self.table = GridTableView(self)
        use_classic_scrollbars(self.table)
        self.table.setModel(self.proxy)
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self._on_header_clicked)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.verticalHeader().setDefaultSectionSize(38)
        # Columns without a width share the remaining space, but never get narrower than STRETCH_MIN_WIDTH:
        # in a small window the table scrolls sideways instead of cutting off e.g. "Firma"
        self._stretch_columns = [i for i, column in enumerate(columns) if not column.width]
        for i, column in enumerate(columns):
            header.setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, column.width or self.STRETCH_MIN_WIDTH)
        self.table.viewport().installEventFilter(self)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        for i, column in enumerate(columns):
            if column.choices:
                self.table.setItemDelegateForColumn(i, ChoiceDelegate(column, self.table))
            elif column.icon_svg:
                self.table.setItemDelegateForColumn(i, ActionDelegate(column, self.table))
        self.table.clicked.connect(self._on_cell_clicked)
        self.table.doubleClicked.connect(self._on_cell_double_clicked)
        self.vBoxLayout.addWidget(self.table)

        for signal in change_signals:
            signal.connect(self.mark_dirty)

        # Initial order: first column in its natural direction (lists with a date: newest first)
        self._set_sort(0, Qt.DescendingOrder if columns[0].descending else Qt.AscendingOrder)

    def _on_cell_clicked(self, index):
        column = self.model.columns[index.column()]
        if column.choices:
            self.table.edit(index) # opens the drop-down
        elif column.on_click and column.is_enabled(index.data(RECORD_ROLE)):
            column.on_click(index.data(RECORD_ROLE))

    def _on_cell_double_clicked(self, index):
        column = self.model.columns[index.column()]
        if not column.choices and not column.on_click:
            self.on_activated(index.data(RECORD_ROLE))

    # --- Layout ---
    STRETCH_MIN_WIDTH = 180

    def eventFilter(self, watched, event):
        if watched is self.table.viewport() and event.type() == QEvent.Resize:
            self._fit_columns()
        return super().eventFilter(watched, event)

    def _fit_columns(self):
        if not self._stretch_columns:
            return
        fixed = sum(self.table.columnWidth(i) for i in range(self.model.columnCount())
                    if i not in self._stretch_columns)
        free = self.table.viewport().width() - fixed
        width = max(self.STRETCH_MIN_WIDTH, free // len(self._stretch_columns))
        for i in self._stretch_columns:
            self.table.setColumnWidth(i, width)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange_header()

    def _arrange_header(self):
        """Filters next to the title when everything fits, otherwise in a row below the title."""
        margins = self.vBoxLayout.contentsMargins()
        available = self.width() - margins.left() - margins.right()
        spacing = self.headerLayout.spacing()
        needed = sum(self.headerLayout.itemAt(i).widget().sizeHint().width() + spacing
                     for i in range(self.headerLayout.count())
                     if self.headerLayout.itemAt(i).widget() and self.headerLayout.itemAt(i).widget() is not self.filterBox)
        own_row = needed + self.filterBox.sizeHint().width() + spacing > available
        if own_row == self._filters_in_own_row:
            return
        self._filters_in_own_row = own_row
        if own_row:
            self.headerLayout.removeWidget(self.filterBox)
            self.filterRow.addWidget(self.filterBox)
            self.filterRow.addStretch(1)
        else:
            self.filterRow.removeWidget(self.filterBox)
            while self.filterRow.count():
                self.filterRow.takeAt(0)
            self.headerLayout.insertWidget(2, self.filterBox)

    # --- Sorting ---
    def _on_header_clicked(self, column: int):
        current_column, current_order = self.model.sort_state
        if column == current_column:
            order = Qt.AscendingOrder if current_order == Qt.DescendingOrder else Qt.DescendingOrder
        else:
            order = Qt.DescendingOrder if self.model.columns[column].descending else Qt.AscendingOrder
        self._set_sort(column, order)

    def _set_sort(self, column: int, order):
        self.table.horizontalHeader().setSortIndicator(column, order)
        self.model.sort(column, order)

    # --- To implement ---
    def records(self) -> list:
        raise NotImplementedError

    def fill_context_menu(self, menu: RoundMenu, record):
        pass

    def on_activated(self, record):
        pass

    # --- Helpers for subclasses ---
    def set_export_enabled(self, button, enabled: bool, reason: str):
        """Greys out an export button with nothing to export; the tooltip says why."""
        button.setEnabled(enabled)
        button.setToolTip("" if enabled else reason)

    def add_header_button(self, text: str, slot, primary: bool = False):
        button = (PrimaryPushButton if primary else PushButton)(text, self)
        button.clicked.connect(slot)
        self.headerLayout.addWidget(button)
        return button

    def selected_records(self) -> list:
        return [index.data(RECORD_ROLE) for index in self.table.selectionModel().selectedRows()]

    def selected_record(self):
        records = self.selected_records()
        return records[0] if records else None

    def visible_records(self) -> list:
        return [self.proxy.index(r, 0).data(RECORD_ROLE) for r in range(self.proxy.rowCount())]

    # --- Refresh ---
    def mark_dirty(self):
        self._dirty = True
        if self.isVisible() and not self._refresh_scheduled:
            # Coalesce bursts of change signals into one refresh
            self._refresh_scheduled = True
            # Bound to self: a page deleted in the meantime is not refreshed anymore
            QTimer.singleShot(0, self, self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        if self._dirty:
            self.refresh()

    def refresh(self):
        self._refresh_scheduled = False
        self._dirty = False
        records = self.records()
        previous = getattr(self, "_shown_records", None)
        self._shown_records = list(records)
        if previous is not None and len(previous) == len(records) and all(map(operator.is_, previous, records)):
            # The very same record objects (changed records arrive as new objects from the controller): no model
            # reset, sorting and filtering; only states shown outside the texts (e.g. row colours) are repainted
            self.table.viewport().update()
            self.on_refreshed(records)
            return
        selected_ids = {getattr(r, "id", None) for r in self.selected_records()}
        self.model.set_rows(records)
        if self.date_of:
            self._update_years(records)
        self.apply_filters()
        if selected_ids:
            self._reselect(selected_ids)
        self.on_refreshed(records)

    def on_refreshed(self, records: list):
        pass

    def _update_years(self, records):
        years = sorted({d.year for d in (self.date_of(r) for r in records) if d}, reverse=True)
        current = self.yearCombo.currentText()
        self.yearCombo.blockSignals(True)
        self.yearCombo.clear()
        self.yearCombo.addItem("Alle Jahre")
        self.yearCombo.addItems([str(y) for y in years])
        self.yearCombo.setCurrentText(current if current in [str(y) for y in years] else "Alle Jahre")
        self.yearCombo.blockSignals(False)

    def apply_filters(self):
        year = month = None
        if self.date_of:
            year_text, month_text = self.yearCombo.currentText(), self.monthCombo.currentText()
            year = int(year_text) if year_text.isdigit() else None
            month = int(month_text) if month_text.isdigit() else None
        self.proxy.set_filters(year, month, self.searchEdit.text())

    def _reselect(self, ids: set):
        selection = QItemSelection()
        last_column = self.proxy.columnCount() - 1
        for r in range(self.proxy.rowCount()):
            if getattr(self.proxy.index(r, 0).data(RECORD_ROLE), "id", None) in ids:
                selection.select(self.proxy.index(r, 0), self.proxy.index(r, last_column))
        self.table.selectionModel().select(selection, QItemSelectionModel.ClearAndSelect)

    def _show_context_menu(self, pos):
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        if not self.table.selectionModel().isRowSelected(index.row(), index.parent()):
            self.table.selectRow(index.row())
        menu = RoundMenu(parent=self.table)
        self.fill_context_menu(menu, index.data(RECORD_ROLE))
        if menu.actions():
            menu.exec(self.table.viewport().mapToGlobal(pos))
