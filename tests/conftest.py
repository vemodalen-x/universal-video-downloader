"""Use one Tcl interpreter per pytest session and isolate each test's local task journal."""

import faulthandler
import os
import sys
import tkinter as tk

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item):
    """An unattended native modal can block Tcl indefinitely, even through Python timers."""
    watchdog = sys.platform == "darwin" and os.getenv("GITHUB_ACTIONS") == "true"
    if watchdog:
        faulthandler.dump_traceback_later(60, exit=True, file=sys.__stderr__)
    try:
        yield
    finally:
        if watchdog:
            faulthandler.cancel_dump_traceback_later()


@pytest.fixture(scope="session")
def _desktop_window(tmp_path_factory):
    import m3u8_desktop_app

    try:
        app = m3u8_desktop_app.UniversalVideoDownloaderApp(data_dir=tmp_path_factory.mktemp("desktop-ui"))
    except tk.TclError as exc:
        if "display" in str(exc).lower():
            pytest.skip("Native UI tests require a display")
        raise
    app.withdraw()
    app.browser_inbox = None
    yield app
    app.destroy()


@pytest.fixture
def desktop_ui(_desktop_window, tmp_path, monkeypatch):
    import m3u8_desktop_app

    def unexpected_menu(*args, **kwargs):
        raise AssertionError("Native context menus must be intercepted by the test")

    monkeypatch.setattr(tk.Menu, "tk_popup", unexpected_menu)

    app = _desktop_window
    app.inspector.close()
    app._clear_schedule()
    app.preferences_path = tmp_path / "desktop_preferences.json"
    app.settings = m3u8_desktop_app.DesktopPreferences(notify=False)
    app.dispatcher = m3u8_desktop_app.TaskScheduler(app.settings.simultaneous)
    app.limit_selector.set(str(app.settings.simultaneous))
    app._transfers = {}
    app._foreground = None
    app._submit_to = None
    app._submit_token = None
    app._group_count = 0
    app._refresh_activity()
    if app.theme.dark:
        app.theme.set_dark(False)
    app.is_downloading = False
    app.is_analyzing = False
    app.current_candidate = None
    app.current_job = None
    app.current_record_id = ""
    app.partial_export_job = None
    app._queue_entries = []
    app._batch_view = ()
    app._recent_batch_ids = ()
    app._running_history_ids = set()
    app._queue_index = 0
    app._defer_request = None
    app._ready_job = None
    app._queue_source = ""
    app._progress_paused = False
    app.reduce_motion_var.set(False)
    app._set_progress_value(0, animate=False)
    app.queue_stop_event.clear()
    app.history_records = []
    app._recovering = False
    app.history_filter_var.set("全部状态")
    app.history_store = m3u8_desktop_app.TaskStore(tmp_path / "history.json")
    app.history_search.delete(0, tk.END)
    app._restore_history_placeholder()
    app.main_notebook.select(app.history_tab)
    app.main_notebook.settle()
    app._refresh_history()
    app.pending_history_retry = None
    app._analysis_url = ""
    app.url_var.set("")
    app._clear_candidates()
    app._sync_input_controls()
    app._set_advanced_visible(False)
    app.access_code_var.set("")
    app.remember_share_code_var.set(True)
    app.share_code_store = m3u8_desktop_app.ShareCodeStore(tmp_path / "share_codes")
    app.referer_var.set("")
    app.concurrency_var.set("8")
    app.advanced_error_var.set("")
    app.event_buffer.drain()
    app._hide_notice()
    app._sync_dock()
    app.download_thread = None
    app.keep_cache_var.set(True)
    callback_errors = []
    app.report_callback_exception = lambda *args: callback_errors.append(args)
    app.output_dir_var.set(str(tmp_path / "output"))
    yield app
    app.update()
    assert not callback_errors
