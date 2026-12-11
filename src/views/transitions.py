"""
Page transitions whose cost per frame does not depend on the page.

The animation of the UI library moved the real page: every frame repainted all of it (a list with its table took
longer than three frames, so a 300 ms transition showed only a handful of jerky steps). Here the page is rendered
once into a pixmap and a light overlay moves that picture; the real page is current, laid out and receives input
from the start, it is only kept out of the paint path (setUpdatesEnabled(False)) until the overlay is gone. The
last frame of the animation and the revealed page are the same pixels, so the swap is invisible.

Look as before: the new page slides up from +76 px in 300 ms (OutQuad); the pop-out variant (back arrow of the
menu) lets the old page drop down by 76 px (InQuad) and shows the new one right away.
"""
import math
import shiboken6
from PySide6.QtCore import QAbstractAnimation, QCoreApplication, QEasingCurve, QEvent, QObject, QPoint, QPointF, \
    QSize, Qt, QVariantAnimation
from PySide6.QtGui import QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QWidget

DURATION = 300
OFFSET = 76


def _device_fraction(widget: QWidget) -> QPointF:
    """
    Fractional part (in device pixels) of the widget's position in its window. At 125 % a page at x=241 starts at
    device pixel 301.25, and everything it paints is rasterised on that sub-pixel grid.
    """
    dpr = widget.devicePixelRatioF()
    pos = widget.mapTo(widget.window(), QPoint(0, 0))
    x, y = pos.x() * dpr, pos.y() * dpr
    return QPointF(x - math.floor(x), y - math.floor(y))


def render_snapshot(page: QWidget):
    """
    The page as it paints itself on screen: its content and children without a window background (grab() would
    fill one) and on the same sub-pixel grid as on screen, otherwise lines and text land one device pixel off and
    the swap to the real page flickers. Returns (pixmap in device pixels, fraction to subtract when drawing).
    """
    dpr = page.devicePixelRatioF()
    fraction = _device_fraction(page)
    size = page.size()
    pixmap = QPixmap(QSize(math.ceil(size.width() * dpr) + 1, math.ceil(size.height() * dpr) + 1))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.translate(fraction.x() / dpr, fraction.y() / dpr)
    page.render(painter, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    painter.end()
    # Drawn 1:1 in device pixels: a plain blend instead of a scaled one
    pixmap.setDevicePixelRatio(1.0)
    return pixmap, fraction


class _Overlay(QWidget):
    """Shows the snapshot; transparent for the mouse, never takes the focus, paints nothing but the picture."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.pixmap = None
        self.fraction = QPointF()
        self.dy = 0.0  # logical pixels
        self.hide()

    def set_snapshot(self, snapshot):
        self.pixmap, self.fraction = snapshot if snapshot else (None, QPointF())

    def paintEvent(self, event):
        if self.pixmap is None:
            return
        painter = QPainter(self)
        dpr = self.devicePixelRatioF()
        # Device pixels: the whole transform is a translation by whole pixels
        painter.scale(1 / dpr, 1 / dpr)
        painter.drawPixmap(QPointF(-self.fraction.x(), round(self.dy * dpr) - self.fraction.y()), self.pixmap)


# The snapshot is taken right before the first frame of the transition: on this posted event or, if the window
# paints earlier, when its UpdateRequest arrives, whichever comes first. Code that runs right after the switch
# (e.g. opening an invoice in the editor of the new tab) is then part of the picture.
_BEGIN = QEvent.Type(QEvent.registerEventType())


class SnapshotTransition(QObject):
    """
    Transition of one stacked widget (host: its area is the animated one). start(page) right after page became the
    current page; start(page, outgoing) for the pop-out variant, outgoing = snapshot(old page) before the switch.
    """

    def __init__(self, host: QWidget, duration: int = DURATION, offset: int = OFFSET):
        super().__init__(host)
        self.host = host
        self.offset = offset
        self.enabled = True
        self.overlay = _Overlay(host.parentWidget())
        self.animation = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=duration)
        self.animation.valueChanged.connect(self._on_progress)
        self.animation.finished.connect(self.finish)
        self._page = None
        self._pop_out = False
        self._begin_pending = False
        self._window = None
        host.installEventFilter(self)

    def is_running(self) -> bool:
        return self._page is not None

    def snapshot(self, page: QWidget):
        """Picture of a page before it is left (pop-out variant)."""
        self.finish()
        return render_snapshot(page)

    def start(self, page: QWidget, outgoing=None):
        self.finish()
        window = self.host.window()
        # No animation while the window is hidden or minimised: nobody would see it
        if not self.enabled or not self.host.isVisible() or window.isMinimized():
            return
        self._page = page
        self._pop_out = outgoing is not None
        # From now on the window skips the real page when it repaints (it stays visible and current)
        page.setUpdatesEnabled(False)
        if self._pop_out:
            self._show_overlay(outgoing)
            self.animation.setEasingCurve(QEasingCurve.InQuad)
            self.animation.start()
        else:
            self._begin_pending = True
            self._window = window
            window.installEventFilter(self)
            QCoreApplication.postEvent(self, QEvent(_BEGIN))

    def finish(self):
        """Ends the transition at once and reveals the real page (also when a new switch interrupts it)."""
        if self._begin_pending:
            self._begin_pending = False
            if shiboken6.isValid(self._window):
                self._window.removeEventFilter(self)
        if self.animation.state() == QAbstractAnimation.Running:
            self.animation.stop()
        page, self._page = self._page, None
        self.overlay.hide()
        self.overlay.set_snapshot(None)
        if page is not None and shiboken6.isValid(page):
            page.setUpdatesEnabled(True)

    # --- Internals ---
    def _begin(self):
        if not self._begin_pending or self._page is None:
            return
        self._begin_pending = False
        self._window.removeEventFilter(self)
        page = self._page
        # Pending layout passes first, e.g. of an editor opened right after the switch
        QApplication.sendPostedEvents(None, QEvent.LayoutRequest)
        page.setUpdatesEnabled(True)  # render() skips children whose updates are disabled
        snapshot = render_snapshot(page)
        page.setUpdatesEnabled(False)
        self._show_overlay(snapshot)
        self.animation.setEasingCurve(QEasingCurve.OutQuad)
        self.animation.start()

    def _show_overlay(self, snapshot):
        overlay = self.overlay
        overlay.set_snapshot(snapshot)
        overlay.setGeometry(self.host.geometry())
        self._apply(0.0)
        overlay.show()
        overlay.raise_()

    def _apply(self, progress: float):
        self.overlay.dy = self.offset * (progress if self._pop_out else 1.0 - progress)

    def _on_progress(self, value):
        if self._page is None or self.overlay.pixmap is None:
            return
        self._apply(float(value))
        self.overlay.update()

    def event(self, event):
        if event.type() == _BEGIN:
            self._begin()
            return True
        return super().event(event)

    def eventFilter(self, watched, event):
        if self._begin_pending and watched is self._window and event.type() == QEvent.UpdateRequest:
            self._begin()  # before this frame is painted
        elif watched is self.host and event.type() in (QEvent.Resize, QEvent.Hide) and self.is_running():
            # A resized or hidden area makes the picture wrong: the real page at once
            self.finish()
        return False
