"""Offline transitions on a private Tk interpreter, without starting the application."""

from pathlib import Path
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText
from types import SimpleNamespace

import pytest

from desktop_ui import BLUE, INK, LINE, MUTED, RAIL, TaskList, Theme
from m3u8_core import DownloadRecord


@pytest.fixture(scope="module")
def isolated_theme():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        if "display" in str(exc).lower():
            pytest.skip("Native UI tests require a display")
        raise
    root.withdraw()
    root.geometry("850x328+-4000+30")
    root.configure(bg="white")
    try:
        yield Theme(root, Path(__file__).resolve().parents[1] / "assets" / "desktop_ui.png")
    finally:
        root.destroy()


@pytest.fixture
def theme(isolated_theme):
    root = isolated_theme.root
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)
    yield isolated_theme
    root.withdraw()
    for child in root.winfo_children():
        child.destroy()
    isolated_theme.set_dark(False)
    root.update_idletasks()
    assert not errors


def contrast(root, fg, bg):
    def luminance(color):
        if not isinstance(color, tuple):
            color = [value / 65535 for value in root.winfo_rgb(str(color))]
        else:
            color = [value / 255 for value in color]
        rgb = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in color]
        return sum(v * weight for v, weight in zip(rgb, (0.2126, 0.7152, 0.0722)))

    low, high = sorted((luminance(fg), luminance(bg)))
    return (high + 0.05) / (low + 0.05)


def test_explicit_colors_nested_widgets_log_and_live_notices(theme):
    root = theme.root
    rail = ttk.Frame(root, style="Rail.TFrame")
    badge = tk.Label(ttk.Button(rail), bg=RAIL, fg=MUTED)
    line = tk.Frame(rail, bg=LINE)
    notice = tk.Label(root, bg="#E9F2FF", fg="#1559A6")
    dialog = tk.Toplevel(root)
    dialog.withdraw()
    error = ttk.Label(dialog, foreground="#B4232A", style="Muted.TLabel")
    search = ttk.Entry(root, style="Search.TEntry", foreground="#98A2B3")
    menu = tk.Menu(search, tearoff=False)
    log = ScrolledText(root, bg="#F7F8FA", fg="#30343B", state="disabled")
    canvas = tk.Canvas(root, bg="white")
    caption = canvas.create_text(2, 20, text="waiting", fill="#77808E")
    pending = canvas.create_rectangle(0, 0, 10, 10, fill="#DDE2EA")
    defaults = [(widget, option, str(widget.cget(option))) for widget, option in (
        (menu, "activebackground"), (log.vbar, "troughcolor"), (log, "insertbackground"),
        (dialog, "background"), (log, "selectbackground"), (log, "foreground"),
    )]
    theme.set_dark(False)
    assert not theme.dark and theme.color("#e9f2ff") == "#e9f2ff"
    theme.set_dark(True)
    c = theme.color
    assert theme.dark and c("white") == c("#FFFFFF") != "white"
    assert c("#123456") == "#123456"
    assert root["bg"] == dialog["bg"] == canvas["bg"] == c("white")
    assert badge["bg"] == ttk.Style(root).lookup("Rail.TFrame", "background") == c(RAIL)
    assert line["bg"] == c(LINE)
    assert str(error["foreground"]) == c("#B4232A") != "#B4232A"
    assert str(search["foreground"]) == c("#98A2B3") != c(INK)
    assert str(menu["background"]) == c("white")
    assert str(log["state"]) == "disabled" and str(log["fg"]) == c("#30343B")
    assert str(log["bg"]) == str(log.vbar["troughcolor"]) == c("#F7F8FA")
    assert contrast(root, log["insertbackground"], log["bg"]) >= 4.5
    assert contrast(root, log["selectforeground"], log["selectbackground"]) >= 4.5
    assert canvas.itemcget(caption, "fill") == c("#77808E")
    assert canvas.itemcget(pending, "fill") == c("#DDE2EA")
    for bg, title, text in (("#E9F2FF", "#1559A6", "#3E628D"), ("#E8F7EF", "#18794E", "#2F6F52"),
                            ("#FFF5D8", "#8A5A00", "#765B25"), ("#FDEBEC", "#B4232A", "#85434A")):
        assert min(contrast(root, c(fg), c(bg)) for fg in (title, text)) >= 4.5
    badge.configure(bg=c("#DFECFF"), fg=c(BLUE))
    notice.configure(bg=c("#FDEBEC"), fg=c("#85434A"))
    theme.set_dark(True)
    theme.set_dark(False)
    assert badge["bg"] == "#DFECFF" and badge["fg"] == BLUE
    assert notice["bg"] == "#FDEBEC" and notice["fg"] == "#85434A"
    assert root["bg"] == "white" and str(error["foreground"]) == "#B4232A"
    assert canvas.itemcget(caption, "fill") == "#77808E"
    assert all(str(widget.cget(option)) == value for widget, option, value in defaults)


def test_system_defaults_custom_colors_and_late_widgets(theme):
    frame = tk.Frame(theme.root)
    label = tk.Label(frame)
    custom = tk.Label(frame, bg="#2B2D32", fg="white")
    original = tuple(str(value) for value in (frame["bg"], label["bg"], label["fg"]))
    theme.set_dark(True)
    assert str(frame["bg"]) == str(label["bg"]) == theme.color("white")
    assert str(label["fg"]) == theme.color(INK)
    assert str(custom["bg"]) == "#2B2D32" and str(custom["fg"]) == "white"
    late = tk.Label(frame, bg=RAIL, fg=INK)
    theme.set_dark(True)
    assert str(late["bg"]) == theme.color(RAIL) and str(late["fg"]) == theme.color(INK)
    late.destroy()
    theme.set_dark(False)
    assert tuple(str(value) for value in (frame["bg"], label["bg"], label["fg"])) == original


def test_ttk_states_and_dropdown_across_toggles(theme):
    root = theme.root
    style = ttk.Style(root)
    combo = ttk.Combobox(root, values=["one", "two"], state="readonly")
    combo.current(1)
    tree = ttk.Treeview(root)
    tree.insert("", "end", iid="sample", text="sample")
    tree.selection_set("sample")
    entry = ttk.Entry(root)
    entry.insert(0, "synthetic")
    entry.selection_range(0, 3)
    theme.set_dark(True)
    for name, states in (("Empty.TLabel", ()), ("Muted.TLabel", ()), ("TCheckbutton", ("active",)),
                         ("Treeview", ("selected",)), ("TNotebook.Tab", ("selected",)),
                         ("Treeview.Heading", ("active",)), ("Selected.TButton", ())):
        fg = style.lookup(name, "foreground", states)
        bg = style.lookup(name, "background", states)
        assert contrast(root, fg, bg) >= 4.5, name
    for name in ("TEntry", "Search.TEntry", "TCombobox", "TSpinbox"):
        assert contrast(root, style.lookup(name, "insertcolor"), style.lookup(name, "fieldbackground")) >= 4.5
        assert style.lookup(name, "foreground", ["disabled"]) != style.lookup(name, "foreground")
    for name in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        assert style.lookup(name, "background", ["active"]) != style.lookup(name, "background")
        assert style.lookup(name, "troughcolor") == theme.color("white")
    assert contrast(root, style.lookup("Horizontal.TProgressbar", "background"), theme.color(LINE)) >= 3
    if root.tk.call("tk", "windowingsystem") != "aqua":
        popup = str(root.tk.call("ttk::combobox::PopdownWindow", combo)) + ".f.l"
        assert str(root.tk.call(popup, "cget", "-background")) == style.lookup("TCombobox", "fieldbackground")
    theme.set_dark(False)
    assert combo.get() == "two" and combo.instate(["readonly"])
    assert tree.selection() == ("sample",)
    assert entry.get() == "synthetic" and entry.selection_present()
    assert style.lookup("TEntry", "insertcolor") == INK
    assert style.lookup("Treeview", "background", ["selected"]) == "#EAF3FF"
    if root.tk.call("tk", "windowingsystem") != "aqua":
        assert str(root.tk.call(popup, "cget", "-background")) == "white"


def test_sprites_are_legible_reversible_and_bounded(theme):
    root = theme.root
    icon = theme.icon("folder")
    button = ttk.Button(root, image=icon, text="Folder", state="disabled")
    button.pack()
    empty = theme.crop(240, 192, 80)
    tile = theme.tile("hls")
    check = theme.crop(424, 192, 24)
    images = (icon, empty, tile, check, theme.crop(4 * 24, 168, 24))

    def pixels():
        return [root.tk.call(image, "data", "-format", "ppm", "-background", "white") for image in images]

    root.update_idletasks()
    geometry = (button.winfo_reqwidth(), button.winfo_reqheight())
    light = pixels()
    theme.set_dark(True)
    root.update_idletasks()
    assert geometry == (button.winfo_reqwidth(), button.winfo_reqheight())
    assert all(a != b for a, b in zip(light, pixels()))
    assert all(image.transparency_get(0, 0) for image in images)
    assert theme.icon("folder") is icon and str(button["image"][0]) == str(icon)
    assert str(button["image"][1]) == "disabled" and button.instate(["disabled"])
    assert max(theme.crop(324, 192, 80).get(20, 20)) < 100
    assert max(check.get(12, 12)) < 100
    assert min(theme.crop(448, 192, 24).get(12, 12)) > 150
    style = ttk.Style(root)
    for name, cells in (("TButton", (4, 5, 6)), ("Primary.TButton", (0, 1, 2)),
                        ("Link.TButton", (16, 11, 10)), ("CompactDanger.TButton", (12, 13)),
                        ("Rail.TButton", (15, 14, 5)), ("Selected.TButton", (10,)), ("TEntry", (8, 9))):
        colors = [theme.crop(i * 24, 168, 24).get(12, 12) for i in cells]
        assert len(set(colors)) == len(colors) or name == "TEntry"
        assert min(contrast(root, style.lookup(name, "foreground"), bg) for bg in colors) >= 4.5, name
    handles = set(root.image_names())
    elements = set(style.element_names())
    for _ in range(10):
        theme.set_dark(False)
        assert tuple(button["image"]) == (str(icon),)
        assert pixels() == light
        theme.set_dark(True)
        assert set(root.image_names()) == handles and set(style.element_names()) == elements
        assert button.instate(["disabled"])


def test_task_rows_repaint_keep_selection_hover_and_live_progress(theme):
    root = theme.root
    rows = TaskList(root, theme, lambda: None, lambda *_: ("pause", "blue"),
                    lambda row: row.status, str, str)
    rows.pack(fill="both", expand=True)
    records = [DownloadRecord(str(i), f"Example {i}", "direct", "", "example.test", "", status)
               for i, status in enumerate(["downloading", "failed", "completed", "paused"] * 25)]
    rows.set_rows(records)
    root.deiconify()
    root.update()
    rows.selection_set("0")
    event = SimpleNamespace(x=rows.winfo_width() - 39, y=41, state=0)
    rows._hover(event)
    rows.show_progress("0", 63)
    root.update_idletasks()

    def fills(index):
        return {rows.itemcget(item, "fill") for item in rows.find_withtag(f"row{index}") if rows.type(item) != "image"}

    assert "#EAF3FF" in fills(0)
    theme.set_dark(True)
    root.update_idletasks()
    assert rows.selection() == ("0",) and rows["cursor"] == "hand2"
    assert rows.itemcget("row0amount", "text") == "63%"
    assert set(map(theme.color, ("#EAF3FF", "#D9E9FD", INK, BLUE, MUTED))) <= fills(0)
    for index, status in enumerate(("#CE3742", "#188254", "#A46008"), start=1):
        assert theme.color(status) in fills(index)
    rows._click(event)
    root.update_idletasks()
    assert theme.color("#BDD9FF") in fills(0)
    rows.scroll("moveto", 0.5)
    root.update_idletasks()
    assert len(rows.painted) <= 6 and theme.color(INK) in fills(50)
    theme.set_dark(False)
    root.update_idletasks()
    assert rows.selection() == ("0",) and INK in fills(50) and rows["bg"] == "white"
