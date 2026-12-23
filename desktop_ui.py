"""Native desktop presentation: styles, short transitions and a viewport-sized task list."""

from __future__ import annotations

import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import font, ttk

from m3u8_core import DownloadRecord


BLUE = "#086BD9"
INK = "#1D1D21"
MUTED = "#676D77"
LINE = "#E8E9EC"
RAIL = "#F5F6F8"
ACTIVE = {"queued", "downloading", "preparing", "paused"}
FILTERS = (
    ("全部状态", "全部任务", "layers"),
    ("进行中", "进行中", "circle-arrow-down"),
    ("未完成", "未完成", "clock-3"),
    ("需重试", "需重试", "circle-alert"),
    ("待补字幕", "待补字幕", "captions"),
    ("已完成", "已完成", "circle-check"),
    ("已跳过", "已跳过", "circle-minus"),
)
# Cell order is shared with tools/render_desktop_ui.cjs.
ICONS = (
    "layers circle-arrow-down clock-3 circle-alert captions circle-check circle-minus "
    "scroll-text folder-open settings-2 plus search x trash-2 play pause square rotate-cw "
    "chevron-left clipboard link-2 globe sliders-horizontal download check list-checks folder "
    "file-video chevron-right list-filter"
).split()
TONES = ("ink", "blue", "white", "muted", "red", "green", "amber")


class Theme:
    """Keep the sprite slices alive for this Tcl interpreter. No runtime SVG library. @codex-comment"""

    def __init__(self, root, sprite: Path):
        self.root = root
        self.sheet = tk.PhotoImage(master=root, file=str(sprite))
        self.images = {}
        self.family = {"win32": "Microsoft YaHei UI", "darwin": "PingFang SC"}.get(sys.platform, "Noto Sans CJK SC")
        self._styles()

    def crop(self, x, y, size):
        key = (x, y, size)
        if key not in self.images:
            icon = tk.PhotoImage(master=self.root, width=size, height=size)
            self.root.tk.call(icon, "copy", self.sheet, "-from", x, y, x + size, y + size)
            self.images[key] = icon
        return self.images[key]

    def icon(self, name, color="ink"):
        return self.crop(ICONS.index(name) * 24, TONES.index(color) * 24, 24)

    def tile(self, kind):
        column = {"hls": 0, "ytdlp": 1, "pikpak": 2, "baidupan": 2, "youtube": 4}.get(kind, 3)
        return self.crop(column * 48, 192, 44)

    def face(self, size=14, bold=False):
        return (self.family, -size, "bold" if bold else "normal")

    def _styles(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", font=self.face(), foreground=INK, background="white", focuscolor=BLUE)
        for key in ("App", "Surface"):
            s.configure(key + ".TFrame", background="white")
        s.configure("Rail.TFrame", background=RAIL)
        for key, size, color, bold in (
            ("PageTitle", 25, INK, True), ("Section", 16, INK, True), ("Body", 14, INK, False),
            ("Muted", 13, MUTED, False), ("Count", 13, MUTED, False), ("Empty", 20, INK, True),
        ):
            s.configure(key + ".TLabel", background="white", foreground=color, font=self.face(size, bold))
        s.element_create("Choice.indicator", "image", self.crop(424, 192, 24),
                         ("disabled selected", self.crop(496, 192, 24)), ("disabled", self.crop(472, 192, 24)),
                         ("selected", self.crop(448, 192, 24)))
        s.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
            ("Choice.indicator", {"side": "left"}),
            ("Checkbutton.focus", {"side": "left", "children": [("Checkbutton.label", {"side": "left"})]})
        ]})])
        s.configure("TCheckbutton", background="white", foreground=INK, font=self.face(13))
        s.map("TCheckbutton", background=[("active", "white")], foreground=[("disabled", "#9298A2")])

        def patch(name, base, *states):
            spec = [(state, self.crop(i * 24, 168, 24)) for state, i in states]
            s.element_create(name, "image", self.crop(base * 24, 168, 24), *spec, border=9, padding=0, sticky="nswe")

        patch("Input.field", 8, ("focus", 9), ("disabled", 7))
        patch("Search.field", 4, ("focus", 9))
        s.element_create("Search.symbol", "image", self.icon("search", "muted"))
        for name in ("TEntry", "Search.TEntry"):
            element = "Input.field" if name == "TEntry" else "Search.field"
            children = [("Search.symbol", {"side": "left"})] if name == "Search.TEntry" else []
            children.append(("Entry.textarea", {"sticky": "nswe"}))
            s.layout(name, [(element, {"sticky": "nswe", "children": [
                ("Entry.padding", {"sticky": "nswe", "children": children})
            ]})])
            s.configure(name, padding=(11, 8), fieldbackground="white", insertcolor=INK)
            s.map(name, background=[("disabled", "white"), ("readonly", "white")], foreground=[("disabled", MUTED)])
        s.configure("Search.TEntry", padding=(7, 6, 10, 6))
        for name in ("TCombobox", "TSpinbox"):
            s.configure(name, padding=(9, 6), arrowsize=13, arrowcolor=MUTED, bordercolor=LINE,
                        fieldbackground="white", background="#F7F8FA", lightcolor="white", darkcolor="white")
            s.map(name, fieldbackground=[("readonly", "white"), ("disabled", "#F7F8FA")],
                  foreground=[("disabled", MUTED)], bordercolor=[("focus", BLUE)])

        def button(name, cells, fg=INK, pad=(12, 6), anchor="center", size=14):
            base, hover, pressed, disabled = cells
            element = name + ".face"
            patch(element, base, ("disabled", disabled), ("pressed", pressed), ("active", hover), ("focus", 9 if base != 0 else 1))
            s.layout(name, [(element, {"sticky": "nswe", "children": [
                ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})
            ]})])
            s.configure(name, anchor=anchor, padding=pad, foreground=fg, font=self.face(size, base == 0),
                        width=0, compound="left", space=5, relief="flat")
            surface = RAIL if base in (15, 10) else "white"
            s.configure(name, background=surface)
            s.map(name, background=[("disabled", surface), ("active", surface)],
                  foreground=[("disabled", "white" if base == 0 else "#8A919B")])

        button("TButton", (4, 5, 6, 7))
        button("Primary.TButton", (0, 1, 2, 3), "white", (14, 7))
        button("Link.TButton", (16, 11, 10, 16), BLUE, (7, 5), size=13)
        button("Icon.TButton", (16, 4, 5, 16), pad=(5, 5))
        button("Compact.TButton", (4, 5, 6, 7), pad=(9, 5), size=13)
        button("CompactDanger.TButton", (12, 13, 13, 7), "#C5333E", (10, 5), size=13)
        button("Rail.TButton", (15, 14, 5, 15), "#393E48", (11, 8), "w")
        button("Selected.TButton", (10, 10, 10, 10), BLUE, (11, 8), "w")
        s.configure("TNotebook", background="white", borderwidth=0)
        s.configure("TNotebook.Tab", padding=(16, 6), background="#F5F6F8", foreground=MUTED, borderwidth=0)
        s.map("TNotebook.Tab", background=[("selected", "#E7F1FF")], foreground=[("selected", BLUE)])
        s.configure("Treeview", rowheight=36, background="white", fieldbackground="white", borderwidth=0)
        s.configure("Treeview.Heading", font=self.face(12, True), background="#F7F8FA", foreground=MUTED,
                    padding=(2, 6), relief="flat")
        s.map("Treeview", background=[("selected", "#EAF3FF")], foreground=[("selected", INK)])
        s.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        s.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": True, "sticky": "nswe"})
        ]})])
        s.map("Vertical.TScrollbar", background=[("disabled", "white"), ("active", "#A9B0BA")])
        s.configure("Vertical.TScrollbar", arrowsize=9, gripcount=0, troughcolor="white", background="#CBD0D8",
                    bordercolor="white", darkcolor="white", lightcolor="white")
        s.layout("Horizontal.TProgressbar", [("Horizontal.Progressbar.trough", {"sticky": "ew", "children": [
            ("Horizontal.Progressbar.pbar", {"side": "left", "sticky": "ns"})
        ]})])
        s.configure("Horizontal.TProgressbar", thickness=6, arrowsize=6, borderwidth=0, background="#0877EF", troughcolor=LINE,
                    bordercolor=LINE, lightcolor="#0877EF", darkcolor="#0877EF")


class PageStack(ttk.Frame):
    """Move the new view a few pixels into place, canceling any interrupted transition. @codex-comment"""

    def __init__(self, parent, motion, changed):
        super().__init__(parent)
        self.motion = motion
        self.changed = changed
        self.current = None
        self.timer = None

    def settle(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
        if self.current:
            self.current.place_configure(x=0)

    def select(self, page=None):
        if page is None or page == self.current:
            return self.current
        self.settle()
        previous, self.current = self.current, page
        if previous:
            previous.place_forget()
        page.place(x=0, y=0, relwidth=1, relheight=1)
        self.changed(page)
        if previous and not self.motion.get() and self.winfo_ismapped():
            start = time.monotonic()

            def step():
                self.timer = None
                remaining = max(0, 1 - (time.monotonic() - start) / 0.16)
                offset = round(14 * remaining ** 3)
                page.place_configure(x=offset)
                if offset:
                    self.timer = self.after(16, step)

            step()
        return page


def bind_context(widget, pointer, keyboard):
    widget.bind("<Button-3>", pointer)
    widget.bind("<Shift-F10>", keyboard)
    if sys.platform == "darwin":
        widget.bind("<Button-2>", pointer)
        widget.bind("<Control-Button-1>", pointer)


def bind_entry_menu(entry):
    """Use native editing events so selection replacement and validation follow Tk."""
    menu = tk.Menu(entry, tearoff=False)

    def show(event, keyboard=False):
        if entry.instate(["disabled"]):
            return "break"
        entry.focus_set()
        selected = entry.selection_present()
        if keyboard:
            x, y = entry.winfo_rootx() + 12, entry.winfo_rooty() + entry.winfo_height()
        else:
            x, y = event.x_root, event.y_root
            if not selected:
                entry.icursor(f"@{event.x}")
        menu.delete(0, tk.END)
        editable = not entry.instate(["readonly"])
        if not entry.cget("show"):
            if editable:
                menu.add_command(label="剪切", command=lambda: entry.event_generate("<<Cut>>"),
                                 state=tk.NORMAL if selected else tk.DISABLED)
            menu.add_command(label="复制", command=lambda: entry.event_generate("<<Copy>>"),
                             state=tk.NORMAL if selected else tk.DISABLED)
        if editable:
            menu.add_command(label="粘贴", command=lambda: entry.event_generate("<<Paste>>"))
        menu.add_separator()
        menu.add_command(label="全选", command=lambda: entry.selection_range(0, tk.END),
                         state=tk.NORMAL if entry.index(tk.END) else tk.DISABLED)
        menu.tk_popup(x, y)
        return "break"

    bind_context(entry, show, lambda event: show(event, keyboard=True))


def tooltip(widget, label):
    """Show an icon's name on hover without changing window focus. @codex-comment"""
    timer = tip = None
    current = None

    def hide(_event=None):
        nonlocal timer, tip, current
        current = None
        if timer:
            widget.after_cancel(timer)
            timer = None
        if tip:
            tip.destroy()
            tip = None

    def show():
        nonlocal tip, timer
        timer = None
        tip = tk.Toplevel(widget)
        tip.overrideredirect(True)
        tk.Label(tip, text=current, bg="#2B2D32", fg="white", padx=8, pady=4).pack()
        tip.update_idletasks()
        if callable(label):
            x, y = widget.winfo_pointerxy()
            y += 18
        else:
            x, y = widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height() + 4
        x = min(x, widget.winfo_screenwidth() - tip.winfo_reqwidth() - 8)
        tip.geometry(f"+{max(0, x)}+{y}")

    def enter(event):
        nonlocal timer, current
        text = label(event) if callable(label) else label
        if text == current:
            return
        hide()
        if text:
            current = text
            timer = widget.after(520, show)

    widget.bind("<Motion>" if callable(label) else "<Enter>", enter, add="+")
    for event in ("<Leave>", "<ButtonPress>", "<Unmap>", "<Destroy>"):
        widget.bind(event, hide, add="+")


def ellipsis(text, face, width):
    """Clip by measured glyph width rather than character count. @codex-comment"""
    if face.measure(text) <= width:
        return text
    lo, hi = 0, len(text)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if face.measure(text[:mid] + "…") <= width:
            lo = mid
        else:
            hi = mid
    return text[:lo] + "…"


class TaskList(tk.Canvas):
    """Paint visible rows only; stable record IDs survive resorting and live updates. @codex-comment"""

    ROW = 82

    def __init__(self, parent, theme, changed, action, status_label, type_label, size_label):
        super().__init__(parent, bg="white", bd=0, highlightthickness=0, takefocus=True,
                         width=1, height=1, yscrollincrement=1)
        self.theme = theme
        self.changed = changed
        self.action = action
        self.status_label = status_label
        self.type_label = type_label
        self.size_label = size_label
        self.title_font = font.Font(self, font=theme.face(15, True))
        self.small_font = font.Font(self, font=theme.face(13))
        self.rows: dict[str, DownloadRecord] = {}
        self.ids = []
        self.selected = set()
        self.anchor = self.cursor_id = self.hover = None
        self.hover_icon = self.pressed = self.last_body = None
        self.painted = {}
        self.live = (None, 0)
        self.timer = None
        self.bind("<Configure>", self._resize)
        self.bind("<Motion>", self._hover)
        tooltip(self, self._hint)
        self.bind("<Leave>", lambda _: self._hover(None))
        self.bind("<Button-1>", self._click)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Double-1>", self._double)
        bind_context(self, self._context, self._keyboard_context)
        self.bind("<Delete>", lambda _: self.action("delete"))
        self.bind("<MouseWheel>", self._wheel)
        for number in (4, 5):
            self.bind(f"<Button-{number}>", self._wheel)
        for key in ("Up", "Down", "Home", "End", "Prior", "Next"):
            self.bind("<" + key + ">", self._move)
        self.bind("<Control-a>", self._all)
        if sys.platform == "darwin":
            self.bind("<Command-a>", self._all)
            self.bind("<BackSpace>", lambda _: self.action("delete"))
        self.bind("<Escape>", lambda _: self.selection_set())
        self.bind("<Return>", lambda _: self.action("open"))
        self.bind("<space>", lambda _: self.action("primary"))
        for event in ("<FocusIn>", "<FocusOut>"):
            self.bind(event, lambda _: self.invalidate())

    def selection(self):
        return tuple(key for key in self.ids if key in self.selected)

    def selection_set(self, *keys):
        self.selected = set(keys).intersection(self.rows)
        self.cursor_id = self.anchor = keys[-1] if keys and keys[-1] in self.selected else None
        self._selection_changed()

    def _selection_changed(self):
        self.pressed = self.last_body = None
        self.invalidate()
        self.changed()

    def set_rows(self, records):
        """Remove hidden selections and reconcile only changed viewport items. @codex-comment"""
        self.rows = {row.record_id: row for row in records}
        keys = list(self.rows)
        if keys != self.ids:
            self.ids = keys
            self.selected.intersection_update(keys)
            if self.anchor not in self.rows:
                self.anchor = None
            if self.cursor_id not in self.rows:
                self.cursor_id = None
            self._reset_pointer()
            self._resize()
        self.invalidate()

    def _resize(self, _event=None):
        self.configure(scrollregion=(0, 0, self.winfo_width(), max(self.winfo_height(), self.ROW * len(self.ids))))
        # Opening the inspector or transfer dock can shrink the viewport after initial selection.
        if _event is not None and self.cursor_id:
            self.see(self.cursor_id)
        self.invalidate()

    def scroll(self, *args):
        self.yview(*args)
        self._reset_pointer()
        self.invalidate()

    def _reset_pointer(self):
        self.hover = self.hover_icon = self.pressed = self.last_body = None
        self.configure(cursor="")

    def _wheel(self, event):
        if event.num in (4, 5):
            amount = -54 if event.num == 4 else 54
        else:
            amount = -event.delta * 6 if sys.platform == "darwin" else -round(event.delta * 0.55)
        self.scroll("scroll", amount, "units")
        return "break"

    def _at(self, event):
        if event is None:
            return None
        index = int(self.canvasy(event.y) // self.ROW)
        return self.ids[index] if 0 <= index < len(self.ids) else None

    def _modified(self, event):
        return event.state & (0x0D if sys.platform == "darwin" else 0x05)

    def _on_icon(self, event):
        if self._modified(event) or self.winfo_width() < 300:
            return False
        dx = event.x - (self.winfo_width() - 39)
        dy = self.canvasy(event.y) % self.ROW - self.ROW // 2
        return dx * dx + dy * dy <= 20 ** 2

    def _hint(self, event):
        key = self._at(event)
        if key and self._on_icon(event):
            icon = self.action("icon", self.rows[key])[0]
            return {"rotate-cw": "重试", "pause": "暂停", "play": "继续下载",
                    "captions": "补下载字幕", "folder-open": "打开文件夹"}.get(icon)
        return None

    def _hover(self, event):
        key = self._at(event)
        icon = key if key and self._on_icon(event) else None
        if self.pressed and self.pressed[0] != icon:
            self.pressed = None
        if (key, icon) != (self.hover, self.hover_icon):
            self.hover, self.hover_icon = key, icon
            self.configure(cursor="hand2" if icon else "")
            self.invalidate()

    def _target(self, key):
        row = self.rows[key]
        return key, row.status, row.output_path, self.action("icon", row)

    def _click(self, event):
        self.focus_set()
        key = self._at(event)
        if not key:
            self.selection_set()
        elif event.state & 1:
            self.anchor = self.anchor or key
            self._range(key)
        elif event.state & 4 or (sys.platform == "darwin" and event.state & 8):
            self.selected.symmetric_difference_update({key})
            self.cursor_id = self.anchor = key
            self._selection_changed()
        elif self._on_icon(event):
            # Selecting now would resize the inspector and scroll the bottom row away.
            self.last_body = None
            self.pressed = self._target(key)
            self.invalidate()
        else:
            self.selection_set(key)
            self.last_body = self._target(key)

    def _release(self, event):
        pressed, self.pressed = self.pressed, None
        if not pressed:
            return
        self.invalidate()
        key = self._at(event)
        if (key and 0 <= event.y < self.winfo_height()
                and self._on_icon(event) and self._target(key) == pressed):
            self.selection_set(key)
            self.action("primary")

    def _double(self, event):
        key = self._at(event)
        if self._modified(event) or not key:
            self._click(event)
        elif self._on_icon(event):
            self.pressed = None
        elif self.last_body == self._target(key) and self.selected == {key}:
            self.last_body = None
            self.action("open")
        else:
            self.selection_set(key)

    def _context(self, event):
        self.pressed = self.last_body = None
        key = self._at(event)
        if key:
            self.focus_set()
            if key not in self.selected:
                self.selection_set(key)
            self.action("menu", (event.x_root, event.y_root))
        return "break"

    def _keyboard_context(self, _event):
        if self.selected:
            key = self.cursor_id if self.cursor_id in self.selected else self.selection()[0]
            self.see(key)
            y = self.ids.index(key) * self.ROW - int(self.canvasy(0)) + self.ROW // 2
            self.action("menu", (self.winfo_rootx() + 40, self.winfo_rooty() + y))
        return "break"

    def _all(self, _event):
        self.selection_set(*self.ids)
        return "break"

    def _range(self, key):
        left, right = sorted((self.ids.index(self.anchor), self.ids.index(key)))
        self.selected = set(self.ids[left:right + 1])
        self.cursor_id = key
        self._selection_changed()

    def _move(self, event):
        if not self.ids:
            return "break"
        here = self.ids.index(self.cursor_id) if self.cursor_id in self.rows else -1
        size = max(1, self.winfo_height() // self.ROW)
        index = {"Home": 0, "End": len(self.ids) - 1, "Up": here - 1, "Down": here + 1,
                 "Prior": here - size, "Next": here + size}[event.keysym]
        index = max(0, min(len(self.ids) - 1, index))
        if event.state & 1 and self.anchor:
            self._range(self.ids[index])
        else:
            self.selection_set(self.ids[index])
        self.see(self.ids[index])
        return "break"

    def see(self, key):
        if key not in self.rows:
            return
        top = self.ids.index(key) * self.ROW
        current = self.canvasy(0)
        origin = min(top, max(current, top + self.ROW - self.winfo_height()))
        if origin != current:
            self.scroll("moveto", origin / (len(self.ids) * self.ROW))

    def invalidate(self):
        if self.timer is None:
            self.timer = self.after_idle(self.paint)

    def paint(self):
        self.timer = None
        w = self.winfo_width()
        start = max(0, int(self.canvasy(0) // self.ROW))
        visible = range(start, min(len(self.ids), start + self.winfo_height() // self.ROW + 2))
        for index in set(self.painted).difference(visible):
            self.delete(f"row{index}")
            del self.painted[index]
        if w < 300:
            return
        focused = self.tk.call("focus") == str(self)
        for index in visible:
            key = self.ids[index]
            record = self.rows[key]
            selected = key in self.selected
            action = self.action("icon", record)
            pressed = self.pressed and self.pressed[0] == key
            button_bg = "#BDD9FF" if pressed else "#D9E9FD" if key == self.hover_icon else "#F0F3F7"
            state = (w, record, selected, key == self.hover, focused and key == self.cursor_id, action, button_bg)
            if self.painted.get(index) != state:
                self.delete(f"row{index}")
                self._draw(index, *state)
                self.painted[index] = state

    def show_progress(self, key, percent):
        """Animate just the current row's bar and label, without repainting text or scrolling. @codex-comment"""
        self.live = (key, percent)
        for index, (width, row, *_) in self.painted.items():
            if row.record_id != key or row.status != "downloading":
                continue
            tag = f"row{index}"
            x = max(265, int(width * 0.55)) + 2
            y = self.ROW * index + 54
            self.coords(tag + "fill", x, y, x + (width - 90 - x) * percent / 100, y)
            self.itemconfigure(tag + "amount", text=f"{percent:.0f}%")
            return

    def _draw(self, index, w, row, selected, hovered, focused, action, button_bg):
        y = self.ROW * index
        tag = f"row{index}"
        bg = "#EAF3FF" if selected else "#F7F9FC" if hovered else "white"
        self.create_rectangle(0, y, w, y + self.ROW, fill=bg, outline="", tags=tag)
        if focused:
            self.create_rectangle(0, y + 3, 3, y + self.ROW - 3, fill=BLUE, outline="", tags=tag)
        self.create_line(24, y + self.ROW - 1, w - 22, y + self.ROW - 1, fill=LINE, tags=tag)
        self.create_image(48, y + 41, image=self.theme.tile(row.source_type), tags=tag)
        x = max(265, int(w * 0.55))
        right = w - 90
        title = row.title
        if title.casefold() in {"video", "video.mp4", "video.ts"} and row.output_path:
            title = Path(row.output_path).name
        meta = [self.type_label(row.source_type), row.source_host, self.size_label(row.bytes_done) if row.bytes_done else ""]
        subtitle = "  ·  ".join(item for item in meta if item)
        self.create_text(84, y + 29, text=ellipsis(title, self.title_font, x - 110), font=self.title_font,
                         anchor="w", fill=INK, tags=tag)
        self.create_text(84, y + 53, text=ellipsis(subtitle, self.small_font, x - 110), font=self.small_font,
                         anchor="w", fill=MUTED, tags=tag)
        color = {
            "completed": "#188254", "failed": "#CE3742", "paused": "#A46008", "subtitle_pending": "#A46008",
            "downloading": BLUE, "preparing": BLUE,
        }.get(row.status, MUTED)
        status = self.status_label(row.status)
        self.create_text(x, y + 30, text=status, font=self.small_font, fill=color, anchor="w", tags=tag)
        terminal = row.status in {"completed", "skipped"}
        if terminal:
            self.create_text(x, y + 53, text=time.strftime("%Y-%m-%d  %H:%M", time.localtime(row.updated_at)),
                             font=self.small_font, fill=MUTED, anchor="w", tags=tag)
        else:
            active = row.status == "downloading" and self.live[0] == row.record_id
            percent = self.live[1] if active else min(100, max(0, row.progress))
            self.create_text(right, y + 30, text=f"{percent:.0f}%", font=self.small_font, anchor="e",
                             fill=MUTED, tags=(tag, tag + "amount"))
            self.create_line(x + 2, y + 54, right, y + 54, width=5, fill="#E4E8ED", capstyle="round", tags=tag)
            self.create_line(x + 2, y + 54, x + 2 + (right - x - 2) * percent / 100, y + 54,
                             width=5, fill=color if color != MUTED else "#95A7BA", capstyle="round",
                             tags=(tag, tag + "fill"))
        icon, tone = action
        self.create_oval(w - 56, y + 24, w - 22, y + 58, fill=button_bg, outline="", tags=tag)
        self.create_image(w - 39, y + 41, image=self.theme.icon(icon, tone), tags=tag)

    def destroy(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
        super().destroy()
