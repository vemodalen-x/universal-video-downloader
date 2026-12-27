"""Offline preferences, GitHub release boundaries and native dialog interactions."""

from dataclasses import FrozenInstanceError, asdict
import io
import json
from pathlib import Path
import queue
import sys
import threading
import time
from tkinter import ttk
from unittest.mock import Mock

import pytest

import desktop_preferences as prefs
from desktop_preferences import DesktopPreferences, load_preferences, save_preferences, show_preferences


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    connection = Mock()
    browser = Mock(return_value=True)
    monkeypatch.setattr(prefs, "HTTPSConnection", connection)
    monkeypatch.setattr(prefs.webbrowser, "open", browser)
    return connection, browser


def test_defaults_and_atomic_round_trip(tmp_path):
    path = tmp_path / "new" / "settings.json"
    assert load_preferences(path) == DesktopPreferences(0, "source", "none", False, False, True)
    assert not path.exists()
    settings = DesktopPreferences(1024, "shortest", "date", True, True, False)
    with pytest.raises(FrozenInstanceError):
        settings.dark = False
    save_preferences(path, DesktopPreferences())
    save_preferences(path, settings)
    assert json.loads(path.read_text(encoding="utf-8")) == asdict(settings)
    assert load_preferences(path) == settings
    assert list(path.parent.iterdir()) == [path]


def test_failed_replace_preserves_previous_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    save_preferences(path, DesktopPreferences(dark=True))
    monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError))
    with pytest.raises(PermissionError):
        save_preferences(path, DesktopPreferences())
    assert load_preferences(path).dark
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("data", [b"{", b"[]", b"null", b"\xff", b" " * 8192 + b'{"dark":true}'])
def test_unreadable_preferences_use_defaults(tmp_path, data):
    path = tmp_path / "settings.json"
    path.write_bytes(data)
    assert load_preferences(path) == DesktopPreferences()
    assert path.read_bytes() == data


@pytest.mark.parametrize("rate", [True, -1, 1_000_000_000, 1.5, "1234", None, []])
def test_allowlist_applies_to_load_and_save(tmp_path, rate):
    path = tmp_path / "settings.json"
    unsafe = DesktopPreferences(rate, "https://invalid.test/", "C:/synthetic", "1234", True, 0)
    data = dict(asdict(unsafe), url="https://invalid.test", code="1234", delay=60)
    path.write_text(json.dumps(data), encoding="utf-8")
    expected = DesktopPreferences(reduce_motion=True)
    assert load_preferences(path) == expected
    save_preferences(path, unsafe)
    assert load_preferences(path) == expected
    assert json.loads(path.read_text(encoding="utf-8")).items() <= asdict(expected).items()


def test_manifest_paths_and_unknown_version(tmp_path, monkeypatch):
    source = tmp_path / "repo"
    bundle = tmp_path / "dist"
    monkeypatch.setattr(prefs, "__file__", str(source / "desktop_preferences.py"))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert prefs._current_version() is None
    for directory, version in (
        (source / "browser_extension", "1.1.1"),
        (bundle / "_internal" / "browser-extension", "1.1.2"),
        (bundle / "browser-extension", "1.1.3"),
    ):
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    assert prefs._current_version() == "1.1.1"
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle / "_internal"), raising=False)
    assert prefs._current_version() == "1.1.2"
    monkeypatch.setattr(sys, "frozen", True)
    monkeypatch.setattr(sys, "executable", str(bundle / "app.exe"))
    assert prefs._current_version() == "1.1.3"
    monkeypatch.setattr(prefs, "__file__", str(bundle / "desktop_preferences.py"))
    for directory in (bundle, bundle / "_internal"):
        (directory / "browser-extension" / "manifest.json").write_bytes(b'{"version":"1.2.3-beta"}')
    assert prefs._current_version() is None


def release(connection, *, status=200, body=None, **overrides):
    payload = dict(tag_name="v1.10.0", draft=False, prerelease=False, html_url="https://invalid.test/")
    response = io.BytesIO(json.dumps(payload | overrides).encode() if body is None else body)
    response.status = status
    connection.return_value.getresponse.return_value = response
    return response


def check(current):
    results = queue.SimpleQueue()
    prefs._check_update(current, results)
    return results.get_nowait()


@pytest.mark.parametrize("current, expected", [
    ("1.9.9", "发现新版本 v1.10.0"), ("1.10.0", "已是最新版本"),
    ("2.1.0", "当前版本高于已发布版本"), (None, "最新正式版 v1.10.0"),
])
def test_explicit_fixed_endpoint_and_numeric_comparison(offline, current, expected):
    connection, browser = offline
    release(connection, assets=[{"browser_download_url": "file:///synthetic"}])
    assert check(current) == expected
    connection.assert_called_once_with("api.github.com", timeout=5)
    request = connection.return_value.request
    request.assert_called_once()
    assert request.call_args.args == ("GET", "/repos/vemodalen-x/universal-video-downloader/releases/latest")
    assert set(request.call_args.kwargs["headers"]) == {"Accept", "User-Agent"}
    connection.return_value.close.assert_called_once()
    browser.assert_not_called()


@pytest.mark.parametrize("invalid", [
    {"status": 302}, {"status": 403}, {"draft": True}, {"prerelease": True}, {"prerelease": 0},
    {"body": b'{"tag_name":"v1.2.3"}'}, {"body": b"[]"}, {"body": b"<html>"}, {"body": b"\xff"},
    {"body": b" " * (256 * 1024 + 1)}, {"tag_name": None}, {"tag_name": "1.10.0"}, {"tag_name": "v01.10.0"},
    {"tag_name": "v1.10"}, {"tag_name": "v1.10.0-rc1"}, {"tag_name": "v1.10.0+dev"}, {"tag_name": "v１.10.0"},
    {"tag_name": "v1.10.0\n"}, {"tag_name": "v1.10.0;synthetic"},
])
def test_untrusted_release_metadata_and_redirects_fail_closed(offline, invalid):
    connection, browser = offline
    response = release(connection, **invalid)
    assert check("1.0.0") == "检查失败，请稍后重试"
    assert response.closed
    connection.assert_called_once()
    connection.return_value.request.assert_called_once()
    browser.assert_not_called()


@pytest.mark.parametrize("error, expected", [(TimeoutError, "检查超时，请重试"), (OSError, "检查失败，请稍后重试")])
def test_offline_check_does_not_expose_errors(offline, error, expected):
    connection, browser = offline
    connection.return_value.request.side_effect = error("synthetic private details")
    assert check("1.0.0") == expected
    connection.return_value.close.assert_called_once()
    browser.assert_not_called()


def children(widget):
    for child in widget.winfo_children():
        yield child
        yield from children(child)


def action(sheet, text):
    return next(widget for widget in children(sheet)
                if isinstance(widget, (ttk.Button, ttk.Checkbutton)) and widget.cget("text") == text)


def wait_for_result(sheet):
    deadline = time.monotonic() + 2
    while sheet.check_button.instate(["disabled"]) and time.monotonic() < deadline:
        sheet.update()
        time.sleep(0.01)
    assert sheet.check_button.instate(["!disabled"])
    return sheet.status.get()


@pytest.fixture
def open_sheet(desktop_ui, monkeypatch):
    app = desktop_ui
    monkeypatch.setattr(prefs, "_current_version", lambda: "1.9.9")
    app.geometry("1040x720+-4000+30")
    app.deiconify()
    app.update()
    sheets = []

    def open_dialog(callback, settings=DesktopPreferences(), *, busy=False):
        sheet = show_preferences(app, settings, callback, busy=busy)
        sheets.append(sheet)
        app.update()
        assert sheet.grab_current() == sheet
        assert sheet.winfo_width() <= 1040 and sheet.winfo_height() <= 720
        for widget in children(sheet):
            assert widget.winfo_ismapped()
            assert widget.winfo_x() + widget.winfo_width() <= widget.master.winfo_width()
            assert widget.winfo_y() + widget.winfo_height() <= widget.master.winfo_height()
        return sheet

    try:
        yield open_dialog
    finally:
        for sheet in sheets:
            if sheet.winfo_exists():
                sheet.destroy()
        app.withdraw()


def test_sheet_input_validation_apply_and_retry(open_sheet, offline):
    applied = Mock(side_effect=[PermissionError("synthetic"), None])
    sheet = open_sheet(applied)
    for rate in ("", "-1", "1.5", "1000000000", "1e6"):
        sheet.rate.set(rate)
        action(sheet, "应用").invoke()
        assert sheet.error.get() and sheet.winfo_exists()
        applied.assert_not_called()
    sheet.rate.set("1024")
    sheet.order.current(2)
    sheet.archive.current(1)
    for text in ("深色模式", "减少动效", "下载完成提醒"):
        action(sheet, text).invoke()
    action(sheet, "应用").invoke()
    assert "无法保存" in sheet.error.get() and sheet.winfo_exists()
    applied.assert_called_once_with(DesktopPreferences(1024, "shortest", "host", True, True, False))
    action(sheet, "应用").invoke()
    assert not sheet.winfo_exists() and applied.call_count == 2
    offline[0].assert_not_called()
    offline[1].assert_not_called()


def test_sheet_busy_locks_policy_only_and_cancel_discards(open_sheet, desktop_ui):
    applied = Mock()
    settings = DesktopPreferences(128, "title", "date", dark=True)
    was_dark = desktop_ui.theme.dark
    try:
        desktop_ui.theme.set_dark(True)
        sheet = open_sheet(applied, settings, busy=True)
        assert all(control.instate(["disabled"]) for control in (sheet.rate, sheet.order, sheet.archive))
        action(sheet, "减少动效").invoke()
        action(sheet, "取消").invoke()
        applied.assert_not_called()
        assert not sheet.winfo_exists()
        sheet = open_sheet(applied, settings, busy=True)
        action(sheet, "下载完成提醒").invoke()
        action(sheet, "应用").invoke()
        applied.assert_called_once_with(DesktopPreferences(128, "title", "date", True, False, False))
    finally:
        desktop_ui.theme.set_dark(was_dark)


@pytest.mark.parametrize("close_early", [False, True])
def test_sheet_check_is_explicit_async_and_safe_to_close(offline, open_sheet, close_early):
    connection, browser = offline
    release(connection)
    started, resume, finished = threading.Event(), threading.Event(), threading.Event()

    def hold_response(*args, **kwargs):
        started.set()
        resume.wait(2)

    connection.return_value.request.side_effect = hold_response
    connection.return_value.close.side_effect = finished.set
    applied = Mock()
    sheet = open_sheet(applied)
    connection.assert_not_called()
    try:
        action(sheet, "检查更新").invoke()
        assert started.wait(2) and not finished.is_set()
        assert sheet.check_button.instate(["disabled"])
        sheet.check_button.invoke()
        connection.assert_called_once()
        if close_early:
            timer = sheet._timer
            action(sheet, "取消").invoke()
            assert timer and timer not in sheet.tk.call("after", "info")
    finally:
        resume.set()
        assert finished.wait(2)
    browser.assert_not_called()
    applied.assert_not_called()
    if not close_early:
        assert wait_for_result(sheet) == "发现新版本 v1.10.0"
        browser.assert_not_called()
        action(sheet, "GitHub 发布页").invoke()
        browser.assert_called_once_with("https://github.com/vemodalen-x/universal-video-downloader/releases")


def test_sheet_timeout_retry_ignores_late_result(offline, open_sheet, monkeypatch):
    sheet = open_sheet(Mock())
    pending = queue.SimpleQueue()
    with monkeypatch.context() as patch:
        patch.setattr(prefs, "_TIMEOUT", 0)
        patch.setattr(prefs, "_check_update", lambda current, results: pending.put(results))
        sheet.check_button.invoke()
        assert wait_for_result(sheet) == "检查超时，请重试"
        previous = pending.get(timeout=2)
    connection, browser = offline
    release(connection, tag_name="v1.9.9")
    sheet.check_button.invoke()
    previous.put("late result")
    assert wait_for_result(sheet) == "已是最新版本"
    browser.assert_not_called()
    browser.return_value = False
    action(sheet, "GitHub 发布页").invoke()
    assert sheet.status.get() == "无法打开浏览器"


def test_sheet_releases_tcl_variables_synchronously(open_sheet):
    sheet = open_sheet(Mock())
    names = tuple(str(v) for v in (sheet.dark, sheet.notify, sheet.reduce_motion, sheet.status, sheet.error))
    assert all(sheet.tk.call("info", "exists", name) for name in names)
    sheet.destroy()
    assert not any(sheet.tk.call("info", "exists", name) for name in names)
