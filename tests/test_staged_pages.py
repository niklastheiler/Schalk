"""The start page is built with the window, the other tabs one by one in the order of the menu while Schalk is idle."""
import time


def _wait(qapp, condition, seconds=5.0):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)
    return condition()


def test_only_the_start_page_is_built_with_the_window(controller, seller, qapp):
    from src.views.main_window import MainWindow, PAGES
    window = MainWindow(controller)
    try:
        assert list(window._pages) == ["invoice_interface"]
        assert window.stackedWidget.currentWidget() is window.invoice_interface
        # Every tab has its menu entry from the start
        for _, route_key, *_ in PAGES:
            assert window.navigationInterface.widget(route_key) is not None
    finally:
        window.deleteLater()


def test_the_other_tabs_follow_in_the_order_of_the_menu(controller, seller, qapp):
    from src.views.main_window import MainWindow, PAGES
    window = MainWindow(controller)
    window.resize(1400, 900)
    window.show()
    try:
        assert _wait(qapp, lambda: len(window._pages) == len(PAGES))
        assert list(window._pages) == [attribute for attribute, *_ in PAGES]
        assert window.stackedWidget.currentWidget() is window.invoice_interface  # nothing switched by itself
    finally:
        window.hide()
        window.deleteLater()


def test_a_tab_opened_early_is_built_at_once(controller, seller, qapp):
    from src.views.main_window import MainWindow
    window = MainWindow(controller)
    window.resize(1400, 900)
    window.show()
    try:
        # Clicked in the menu before its turn came
        window.navigationInterface.widget("SettingsInterface").clicked.emit(False)
        settings = window._pages.get("settings_interface")
        assert settings is not None and window.stackedWidget.currentWidget() is settings
        # Built once: the idle building skips it
        assert window.settings_interface is settings
    finally:
        window.hide()
        window.deleteLater()
