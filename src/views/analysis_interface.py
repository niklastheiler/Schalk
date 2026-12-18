import math
from datetime import datetime
from PySide6.QtCharts import QCategoryAxis, QChart, QChartView, QLineSeries
from PySide6.QtCore import QMargins, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import CardWidget, ComboBox, SubtitleLabel
from src.utils.signal_bus import SignalBus

MONTH_NAMES = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]


def _nice_step(value_range: float) -> float:
    if value_range <= 0:
        return 100
    magnitude = 10 ** math.floor(math.log10(value_range / 5))
    for factor in (1, 2, 5, 10):
        if value_range / (factor * magnitude) <= 10:
            return factor * magnitude
    return 10 * magnitude


class ChartCard(CardWidget):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self._shown = None  # the numbers on display, see setup_chart()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.addWidget(SubtitleLabel(title, self))
        self.chart = QChart()
        self.chart.setBackgroundVisible(False)
        self.chart.layout().setContentsMargins(0, 0, 0, 0)
        # Room on the right: the label of the last month ("Dez") is centred on the edge of the plot
        self.chart.setMargins(QMargins(0, 0, 24, 0))
        self.chartView = QChartView(self.chart, self)
        self.chartView.setRenderHint(QPainter.Antialiasing)
        self.chartView.setStyleSheet("background: transparent;")
        # Both charts share the height of the page, so everything fits without scrolling
        self.chartView.setMinimumHeight(160)
        layout.addWidget(self.chartView)

    def setup_chart(self, series_data: dict, colors: dict):
        # Same numbers as shown: rebuilding series and axes would only cost time (every change of the data
        # refreshes the page)
        key = tuple((name, tuple(data), colors.get(name)) for name, data in series_data.items())
        if key == self._shown:
            return
        self._shown = key
        self.chart.removeAllSeries()
        for axis in self.chart.axes():
            self.chart.removeAxis(axis)

        axis_x = QCategoryAxis()
        axis_x.setLabelsPosition(QCategoryAxis.AxisLabelsPositionOnValue)
        for i, name in enumerate(MONTH_NAMES):
            axis_x.append(name, i + 1)
        axis_x.setRange(1, 12)

        values = [v for data in series_data.values() for v in data if v is not None] or [0]
        min_val, max_val = min(0, min(values)), max(values)
        for name, data in series_data.items():
            series = QLineSeries()
            series.setName(name)
            pen = QPen(QColor(colors.get(name, "#000000")))
            pen.setWidth(3)
            series.setPen(pen)
            for month, value in enumerate(data, 1):
                if value is not None:
                    series.append(month, value)
            # A single month is no line
            series.setPointsVisible(None in data)
            self.chart.addSeries(series)

        step = _nice_step(max_val - min_val)
        low = math.floor(min_val / step) * step
        high = max(math.ceil(max_val / step) * step, low + step)
        axis_y = QCategoryAxis()
        axis_y.setLabelsPosition(QCategoryAxis.AxisLabelsPositionOnValue)
        axis_y.setRange(low, high)
        for i in range(int(round((high - low) / step)) + 1):
            value = low + i * step
            axis_y.append(f"{value:,.0f} €".replace(",", "."), value)

        self.chart.addAxis(axis_x, Qt.AlignBottom)
        self.chart.addAxis(axis_y, Qt.AlignLeft)
        for series in self.chart.series():
            series.attachAxis(axis_x)
            series.attachAxis(axis_y)


class AnalysisInterface(QWidget):
    def __init__(self, db_controller, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("AnalysisInterface")
        self.db_controller = db_controller
        self._dirty = True
        bus = SignalBus.get()
        for signal in (bus.invoicesChanged, bus.cashbookChanged, bus.incomingInvoicesChanged, bus.bankStatementsChanged):
            signal.connect(self._mark_dirty)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        header = QHBoxLayout()
        header.addWidget(SubtitleLabel("Auswertung", self))
        header.addStretch(1)
        self.yearCombo = ComboBox(self)
        self.yearCombo.setFixedWidth(150)
        self.yearCombo.currentTextChanged.connect(self.load_data)
        header.addWidget(self.yearCombo)
        layout.addLayout(header)

        self.invoiceCard = ChartCard("Rechnungsübersicht (brutto)", self)
        self.cashbookCard = ChartCard("Kassenbestand (Monatsende)", self)
        layout.addWidget(self.invoiceCard, 1)
        # A chart of its own, not added to the invoices: a paid invoice is on the statement as well
        self.bankCard = ChartCard("Geschäftskonto (Kontoauszüge)", self)
        # Side by side: three charts below each other need more height than a small screen has
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(self.bankCard, 1)
        row.addWidget(self.cashbookCard, 1)
        layout.addLayout(row, 1)

    def _mark_dirty(self):
        self._dirty = True
        if self.isVisible():
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if self._dirty:
            self.refresh()

    def refresh(self):
        self._dirty = False
        c = self.db_controller
        years = {datetime.now().year}
        years.update(i.invoice_date.year for i in c.get_invoices())
        years.update(i.date.year for i in c.get_incoming_invoices())
        years.update(e.entry_date.year for e in c.get_cashbook_entries())
        statements = [s for s in c.get_bank_statements(include_cancelled=False) if s.has_numbers]
        years.update(year for s in statements for year in range(s.start_date.year, s.end_date.year + 1))
        self.bankCard.setVisible(bool(statements))
        current = self.yearCombo.currentText()
        self.yearCombo.blockSignals(True)
        self.yearCombo.clear()
        self.yearCombo.addItems([str(y) for y in sorted(years, reverse=True)])
        self.yearCombo.setCurrentText(current if current in [str(y) for y in years] else str(datetime.now().year))
        self.yearCombo.blockSignals(False)
        self.load_data()

    def load_data(self):
        if not self.yearCombo.currentText():
            return
        year = int(self.yearCombo.currentText())
        c = self.db_controller

        # Payments received, by the month they came in (Zufluss); returned payments are negative
        paid = [0.0] * 12
        for payment in c.payments_in_year(year):
            paid[payment.payment_date.month - 1] += payment.amount
        supplier, other = [0.0] * 12, [0.0] * 12
        for invoice in c.get_incoming_invoices(include_cancelled=False):
            if invoice.date.year == year:
                (supplier if invoice.invoice_type == "Lieferant" else other)[invoice.date.month - 1] += invoice.amount

        # Running cash balance at the end of each month
        start_balance = 0.0
        changes = [0.0] * 12
        for entry in c.get_cashbook_entries():
            signed = c.cashbook_signed_amount(entry)
            if entry.entry_date.year < year:
                start_balance += signed
            elif entry.entry_date.year == year:
                changes[entry.entry_date.month - 1] += signed
        balance, running = [], start_balance
        for change in changes:
            running += change
            balance.append(running)

        self.invoiceCard.setup_chart(
            {"Zahlungseingänge Kundenrechnungen": paid, "Lieferantenrechnungen": supplier, "Sonstige Rechnungen": other},
            {"Zahlungseingänge Kundenrechnungen": "#009688", "Lieferantenrechnungen": "#F44336", "Sonstige Rechnungen": "#FF9800"})
        self.cashbookCard.setup_chart({"Kassenbestand": balance}, {"Kassenbestand": "#2196F3"})
        income, expenses, account = c.bank_overview(year)
        self.bankCard.setup_chart(
            {"Eingänge": income, "Ausgänge": expenses, "Kontostand (Monatsende)": account},
            {"Eingänge": "#009688", "Ausgänge": "#F44336", "Kontostand (Monatsende)": "#2196F3"})
