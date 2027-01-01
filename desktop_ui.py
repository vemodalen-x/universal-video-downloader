"""Native desktop presentation: styles, short transitions and a viewport-sized task list."""

from __future__ import annotations

import struct
import sys
import time
import tkinter as tk
import zlib
from pathlib import Path
from tkinter import font, ttk
from weakref import WeakKeyDictionary

from m3u8_core import DownloadRecord


BLUE = "#086BD9"
INK = "#1D1D21"
MUTED = "#676D77"
LINE = "#E8E9EC"
RAIL = "#F5F6F8"
ACTIVE = {"queued", "downloading", "preparing", "paused"}
FILTERS = (
    ("全部状态", "全部任务", "layers"),
    ("进行中", "下载队列", "circle-arrow-down"),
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

# Keep distinct reverse keys: badges and notices can change meaning while dark.
_GRAPHITE = {
    "white": "#1E1E20", INK: "#F5F5F7", MUTED: "#BCBCC4", BLUE: "#80C1FF",
    LINE: "#3D3D42", RAIL: "#262628", "#E0E3E8": "#424246", "#393E48": "#E6E6EB",
    "#DFECFF": "#2B415B", "#E7F1FF": "#2A405A", "#F7F8FA": "#29292C",
    "#30343B": "#E1E1E6", "#17191C": "#F4F4F6", "#98A2B3": "#AAAAB2",
    "#8A919B": "#93939B", "#9298A2": "#92929A", "#C5333E": "#FF9297",
    "#CBD0D8": "#67676E", "#A9B0BA": "#909098", "#0877EF": "#4CA2FF",
    # Activity, task rows, and action targets.
    "#77808E": "#B5B5BC", "#DDE2EA": "#49494F", "#EAF3FF": "#293E56",
    "#F7F9FC": "#29292D", "#BDD9FF": "#3B516D", "#D9E9FD": "#304963",
    "#F0F3F7": "#38383D", "#E4E8ED": "#494950", "#95A7BA": "#ABBBCB",
    "#188254": "#68DF9A", "#CE3742": "#FF858A", "#A46008": "#FFC46B",
    # Success, warning, error and informational notices.
    "#E8F7EF": "#1C392E", "#18794E": "#7FE1AC", "#2F6F52": "#B1DDC8",
    "#FFF5D8": "#40331E", "#8A5A00": "#FFD17D", "#765B25": "#EAD3AA",
    "#FDEBEC": "#42272D", "#B4232A": "#FF9499", "#85434A": "#F2BFC3",
    "#E9F2FF": "#20354C", "#1559A6": "#91CAFF", "#3E628D": "#BDD9F6",
}
_LIGHT = {dark: light for light, dark in _GRAPHITE.items()}

# Sprite order and two-tone source ramps follow tools/render_desktop_ui.cjs.
_ICON_COLORS = ("#DEDEE4", _GRAPHITE[BLUE], "#FFFFFF", _GRAPHITE[MUTED],
                _GRAPHITE["#CE3742"], _GRAPHITE["#188254"], _GRAPHITE["#A46008"])
_FACES = (
    "#1669CB", "#1972D6", "#1258AD", "#344863", "#39393E", "#46464C", "#515158",
    "#2C2C30", _GRAPHITE["#F7F8FA"], _GRAPHITE["#F7F8FA"], _GRAPHITE["#DFECFF"],
    "#273950", "#42282D", "#553037", "#343439", _GRAPHITE[RAIL], _GRAPHITE["white"],
)
_RAMPS = {
    # (sprite x, y): (original fill, original detail, dark fill, dark detail)
    (192, 168): ("#FFFFFF", "#DDE1E7", _FACES[8], "#606067"),
    (216, 168): ("#FFFFFF", "#2684FF", _FACES[9], "#58A9FF"),
    (0, 192): ("#E7F1FF", "#2578E5", "#233950", "#7EBBFF"),
    (48, 192): ("#F0EAFE", "#795BCB", "#38304D", "#BCA4FF"),
    (96, 192): ("#E1F7F2", "#128571", "#203E3B", "#68DDC2"),
    (144, 192): ("#E9EFF7", "#57708E", "#303942", "#B4CDE7"),
    (192, 192): ("#FFEBED", "#EA414B", "#48292F", "#FF858B"),
    (240, 192): ("#E9F3FF", "#1478ED", "#24384F", "#79B9FF"),
    (324, 192): ("#F1F3F6", "#778292", "#333338", "#BDBDC6"),
    (424, 192): ("#FFFFFF", "#BFC6D0", "#333338", "#888890"),
    (448, 192): ("#0877EF", "#FFFFFF", _FACES[0], "#FFFFFF"),
    (472, 192): ("#F2F4F7", "#BFC6D0", "#29292C", "#55555D"),
    (496, 192): ("#ABC8EA", "#FFFFFF", _FACES[3], "#ABBBD0"),
}


def _tint(sheet, x, y, size, fill, ramp=None):
    """Return one RGBA PNG using Tk's rasterizer, without a runtime imaging dependency. @codex-comment"""
    def rgb(background):
        ppm = sheet.tk.call(sheet, "data", "-format", "ppm", "-background", background,
                            "-from", x, y, x + size, y + size)
        return ppm[-size * size * 3:]

    # The difference between white and black composites is 255 - alpha.
    black, white = rgb("black"), rgb("white")
    base = bytes.fromhex(fill[1:])
    if ramp:
        start, end, detail = (bytes.fromhex(color[1:]) for color in ramp)
        channel = max(range(3), key=lambda i: abs(end[i] - start[i]))
        span = end[channel] - start[channel]
        shades = [bytes(round(a + (b - a) * k / 255) for a, b in zip(base, detail)) for k in range(256)]
    pixels = bytearray()
    for i in range(0, len(black), 3):
        if i % (size * 3) == 0:
            pixels.append(0)  # Unfiltered PNG scanline.
        alpha = 255 - white[i] + black[i]
        if ramp and alpha:
            value = black[i + channel] * 255 / alpha
            weight = round(255 * (value - start[channel]) / span)
            pixels.extend(shades[min(255, max(0, weight))])
        else:
            pixels.extend(base)
        pixels.append(alpha)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")


class Theme:
    """Keep the sprite slices alive for this Tcl interpreter. No runtime SVG library. @codex-comment"""

    def __init__(self, root, sprite: Path):
        self.root = root
        self.sheet = tk.PhotoImage(master=root, file=str(sprite))
        self.images = {}
        self.dark = False
        self._tints = {}
        self._disabled = {}
        self._originals = WeakKeyDictionary()
        self.family = {"win32": "Microsoft YaHei UI", "darwin": "PingFang SC"}.get(sys.platform, "Noto Sans CJK SC")
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self._defaults = {name: self.style.map(name) for name in (".", "TCombobox", "TSpinbox", "TNotebook.Tab")}
        self._base = self.style.configure(".")
        self._buttons = {}
        self._elements()
        self._styles()

    def color(self, value: str) -> str:
        """Translate a desktop light color; leave custom colors and light mode alone. @codex-comment"""
        if not self.dark:
            return value
        key = value.upper()
        if key in ("WHITE", "#FFF", "#FFFFFF"):
            key = "white"
        elif key in ("BLACK", "#000", "#000000"):
            key = INK
        return _GRAPHITE.get(key, value)

    def set_dark(self, enabled: bool) -> None:
        """Refresh this interpreter's existing images, styles and explicit Tk colors. @codex-comment"""
        if not enabled and not self.dark:
            return
        if self.dark != enabled:
            self.dark = enabled
            for key, image in self.images.items():
                self._render(key, image)
            self._styles()
        self._restyle(self.root)

    def _render(self, key, image):
        """Replace pixels in place so existing widgets and ttk elements retain their handles. @codex-comment"""
        x, y, size = key
        if self.dark and key not in self._tints:
            if (x, y) in _RAMPS:
                start, end, fill, detail = _RAMPS[x, y]
                self._tints[key] = _tint(self.sheet, *key, fill, (start, end, detail))
            elif size == 24 and y == 168 and x // 24 < len(_FACES):
                self._tints[key] = _tint(self.sheet, *key, _FACES[x // 24])
            elif size == 24 and y < 168:
                self._tints[key] = _tint(self.sheet, *key, _ICON_COLORS[y // 24])
        if self.dark and key in self._tints:
            image.configure(data=self._tints[key], format="png")
        else:
            self.root.tk.call(image, "copy", self.sheet, "-from", x, y, x + size, y + size,
                              "-compositingrule", "set")

    def crop(self, x, y, size):
        key = (x, y, size)
        if key not in self.images:
            icon = tk.PhotoImage(master=self.root, width=size, height=size)
            self._render(key, icon)
            self.images[key] = icon
        return self.images[key]

    def icon(self, name, color="ink"):
        return self.crop(ICONS.index(name) * 24, TONES.index(color) * 24, 24)

    def tile(self, kind):
        column = {"hls": 0, "ytdlp": 1, "pikpak": 2, "baidupan": 2, "youtube": 4}.get(kind, 3)
        return self.crop(column * 48, 192, 44)

    def face(self, size=14, bold=False):
        return (self.family, -size, "bold" if bold else "normal")

    def _restyle(self, widget):
        """Include unmapped pages, hidden dialogs and Tk children nested in ttk widgets. @codex-comment"""
        if isinstance(widget, ttk.Button):
            self._button_icon(widget)
        if isinstance(widget, ttk.Combobox):
            # Tcl creates the dropdown outside tkinter's child registry.
            popup = f"{widget}.popdown.f.l"
            if self.root.tk.call("winfo", "exists", popup):
                for option, value in self._dropdown.items():
                    self.root.tk.call(popup, "configure", "-" + option.lower(), value)
        if not isinstance(widget, ttk.Widget) or isinstance(widget, (ttk.Label, ttk.Entry)):
            self._explicit_colors(widget)
        if isinstance(widget, TaskList):
            widget.invalidate()
        elif isinstance(widget, tk.Canvas):
            for item in widget.find_all():
                if widget.type(item) in ("text", "rectangle"):
                    fill = widget.itemcget(item, "fill")
                    target = self.color(fill) if self.dark else _LIGHT.get(fill, fill)
                    if target != fill:
                        widget.itemconfigure(item, fill=target)
        for child in widget.winfo_children():
            self._restyle(child)

    def _button_icon(self, widget):
        images = tuple(map(str, self.root.tk.splitlist(widget.cget("image"))))
        if not images:
            return
        name = images[0]
        if self.dark and len(images) == 1:
            if name not in self._disabled:
                key = next((key for key, image in self.images.items() if str(image) == name), None)
                if key is None or key[1] >= 168:
                    return
                tint = "#ADBDD0" if key[1] == 48 else _GRAPHITE["#8A919B"]
                self._disabled[name] = tk.PhotoImage(master=self.root, data=_tint(self.sheet, *key, tint), format="png")
            widget.configure(image=(name, "disabled", self._disabled[name]))
        elif not self.dark and name in self._disabled and images == (name, "disabled", str(self._disabled[name])):
            widget.configure(image=name)

    def _explicit_colors(self, widget):
        # Record only options we override; a live badge or notice can have changed since.
        original = self._originals.pop(widget, {})
        classic = not isinstance(widget, ttk.Widget)
        overrides = dict(background="white", foreground=INK)
        if classic:
            overrides.update(activebackground="#365A80", activeforeground=INK, disabledforeground="#8A919B",
                             highlightbackground="white", highlightcolor=BLUE, selectcolor=BLUE,
                             insertbackground=INK, selectbackground="#365A80", selectforeground=INK,
                             inactiveselectbackground="#3B495C")
        if isinstance(widget, tk.Scrollbar):
            overrides.update(background="#CBD0D8", activebackground="#A9B0BA", troughcolor="#F7F8FA",
                             highlightbackground="#F7F8FA")
        changes = {}
        for option in overrides.keys() & set(widget.keys()):
            current = str(widget.cget(option))
            light, previous = original.get(option, (None, None))
            if previous != current:
                light = _LIGHT.get(current, current)
            target = light
            if self.dark:
                target = self.color(overrides[option])
                if option in ("background", "foreground") and (not classic or light != str(widget.configure(option)[-2])):
                    target = self.color(light)
                if option == "foreground" and light.lower() in ("white", "#fff", "#ffffff"):
                    target = light
                if target != light:
                    self._originals.setdefault(widget, {})[option] = (light, target)
            if target != current:
                changes[option] = target
        if changes:
            widget.configure(**changes)

    def _elements(self):
        """Create the clam image elements exactly once per Theme, never on a toggle. @codex-comment"""
        s = self.style
        s.element_create("Choice.indicator", "image", self.crop(424, 192, 24),
                         ("disabled selected", self.crop(496, 192, 24)), ("disabled", self.crop(472, 192, 24)),
                         ("selected", self.crop(448, 192, 24)))
        s.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
            ("Choice.indicator", {"side": "left"}),
            ("Checkbutton.focus", {"side": "left", "children": [("Checkbutton.label", {"side": "left"})]})
        ]})])

        def patch(name, base, *states):
            spec = [(state, self.crop(i * 24, 168, 24)) for state, i in states]
            s.element_create(name, "image", self.crop(base * 24, 168, 24), *spec, border=9, padding=0, sticky="nswe")

        patch("Input.field", 8, ("disabled", 7), ("focus", 9))
        patch("Search.field", 4, ("disabled", 7), ("focus", 9))
        s.element_create("Search.symbol", "image", self.icon("search", "muted"))
        for name in ("TEntry", "Search.TEntry"):
            element = "Input.field" if name == "TEntry" else "Search.field"
            children = [("Search.symbol", {"side": "left"})] if name == "Search.TEntry" else []
            children.append(("Entry.textarea", {"sticky": "nswe"}))
            s.layout(name, [(element, {"sticky": "nswe", "children": [
                ("Entry.padding", {"sticky": "nswe", "children": children})
            ]})])
            s.configure(name, padding=(11, 8))
        s.configure("Search.TEntry", padding=(7, 6, 10, 6))

        def button(name, cells, fg=INK, pad=(12, 6), anchor="center", size=14):
            base, hover, pressed, disabled = cells
            element = name + ".face"
            patch(element, base, ("disabled", disabled), ("pressed", pressed), ("active", hover), ("focus", 9 if base != 0 else 1))
            s.layout(name, [(element, {"sticky": "nswe", "children": [
                ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})
            ]})])
            s.configure(name, anchor=anchor, padding=pad, font=self.face(size, base == 0),
                        width=0, compound="left", space=5, relief="flat")
            self._buttons[name] = (fg, RAIL if base in (15, 10) else "white")

        button("TButton", (4, 5, 6, 7))
        button("Primary.TButton", (0, 1, 2, 3), "white", (14, 7))
        button("Link.TButton", (16, 11, 10, 16), BLUE, (7, 5), size=13)
        button("Icon.TButton", (16, 4, 5, 16), pad=(5, 5))
        button("Compact.TButton", (4, 5, 6, 7), pad=(9, 5), size=13)
        button("CompactDanger.TButton", (12, 13, 13, 7), "#C5333E", (10, 5), size=13)
        button("Rail.TButton", (15, 14, 5, 15), "#393E48", (11, 8), "w")
        button("Selected.TButton", (10, 10, 10, 10), BLUE, (11, 8), "w")
        s.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        s.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": True, "sticky": "nswe"})
        ]})])
        s.layout("Horizontal.TProgressbar", [("Horizontal.Progressbar.trough", {"sticky": "ew", "children": [
            ("Horizontal.Progressbar.pbar", {"side": "left", "sticky": "ns"})
        ]})])

    def _styles(self):
        """Change only paint settings; keep all layouts and state bindings intact. @codex-comment"""
        s, c = self.style, self.color
        bg, ink, muted, blue, line = map(c, ("white", INK, MUTED, BLUE, LINE))
        field = _FACES[8] if self.dark else bg
        disabled = c("#8A919B")
        selection = "#365A80" if self.dark else self._base["selectbackground"]
        selection_text = ink if self.dark else self._base["selectforeground"]
        s.configure(".", font=self.face(), foreground=ink, background=bg, focuscolor=blue,
                    selectbackground=selection, selectforeground=selection_text,
                    bordercolor=line if self.dark else self._base["bordercolor"],
                    lightcolor=line if self.dark else self._base["lightcolor"],
                    darkcolor=line if self.dark else self._base["darkcolor"])
        if self.dark:
            s.map(".", background=[("disabled", bg), ("active", bg)], foreground=[("disabled", disabled)],
                  selectbackground=[("!focus", "#3B495C")], selectforeground=[("!focus", ink)])
        else:
            s.map(".", **self._defaults["."])
        for key in ("App", "Surface"):
            s.configure(key + ".TFrame", background=bg)
        s.configure("Rail.TFrame", background=c(RAIL))
        for key, size, color, bold in (
            ("PageTitle", 25, ink, True), ("Section", 16, ink, True), ("Body", 14, ink, False),
            ("Muted", 13, muted, False), ("Count", 13, muted, False), ("Empty", 20, ink, True),
        ):
            s.configure(key + ".TLabel", background=bg, foreground=color, font=self.face(size, bold))
        s.configure("TCheckbutton", background=bg, foreground=ink, font=self.face(13))
        s.map("TCheckbutton", background=[("active", bg)], foreground=[("disabled", c("#9298A2"))])
        for name, (fg, surface) in self._buttons.items():
            surface = c(surface)
            off = ("#ADBDD0" if self.dark else "white") if fg == "white" else disabled
            s.configure(name, foreground="white" if fg == "white" else c(fg), background=surface)
            s.map(name, background=[("disabled", surface), ("active", surface)], foreground=[("disabled", off)])

        for name in ("TEntry", "Search.TEntry", "TCombobox", "TSpinbox"):
            s.configure(name, fieldbackground=field, foreground=ink, insertcolor=ink)
            s.map(name, foreground=[("disabled", muted)])
        for name in ("TEntry", "Search.TEntry"):
            s.map(name, background=[("disabled", bg), ("readonly", bg)])
        for name in ("TCombobox", "TSpinbox"):
            defaults = self._defaults[name]
            s.configure(name, padding=(9, 6), arrowsize=13, arrowcolor=muted, bordercolor=line,
                        background=c("#F7F8FA"), lightcolor=field, darkcolor=field)
            s.map(name, fieldbackground=[("disabled", c("#F7F8FA")), ("readonly", field)],
                  background=[("active", _FACES[5])] if self.dark else defaults.get("background", []),
                  arrowcolor=[("disabled", disabled)] if self.dark else defaults.get("arrowcolor", []),
                  bordercolor=[("focus", blue)])
        self._dropdown = dict(background=field, foreground=ink, selectBackground=selection,
                              selectForeground=selection_text)
        for option, value in self._dropdown.items():
            self.root.option_add("*TCombobox*Listbox." + option, value)

        s.configure("TNotebook", background=bg, borderwidth=0)
        s.configure("TNotebook.Tab", padding=(16, 6), background=c(RAIL), foreground=muted, borderwidth=0)
        s.map("TNotebook.Tab", background=[("selected", c("#E7F1FF"))], foreground=[("selected", blue)],
              lightcolor=[("selected", line), ("!selected", bg)] if self.dark
              else self._defaults["TNotebook.Tab"].get("lightcolor", []))
        s.configure("Treeview", rowheight=36, background=bg, fieldbackground=bg, foreground=ink, borderwidth=0)
        s.configure("Treeview.Heading", font=self.face(12, True), background=c("#F7F8FA"), foreground=muted,
                    padding=(2, 6), relief="flat")
        s.map("Treeview", background=[("selected", c("#EAF3FF"))],
              foreground=[("disabled", disabled), ("selected", ink)])
        s.configure("TScrollbar", troughcolor=bg if self.dark else self._base["troughcolor"],
                    background=c("#CBD0D8") if self.dark else bg, arrowcolor=ink)
        s.map("TScrollbar", background=[("disabled", bg), ("active", c("#A9B0BA"))] if self.dark else [])
        s.map("Vertical.TScrollbar", background=[("disabled", bg), ("active", c("#A9B0BA"))])
        s.configure("Vertical.TScrollbar", arrowsize=9, gripcount=0, troughcolor=bg, background=c("#CBD0D8"),
                    bordercolor=bg, darkcolor=bg, lightcolor=bg)
        bar = c("#0877EF")
        s.configure("Horizontal.TProgressbar", thickness=6, arrowsize=6, borderwidth=0, background=bar,
                    troughcolor=line, bordercolor=line, lightcolor=bar, darkcolor=bar)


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
        super().__init__(parent, bg=theme.color("white"), bd=0, highlightthickness=0, takefocus=True,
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
        self.activity = {}
        self.drag = None
        self.timer = None
        self.bind("<Configure>", self._resize)
        self.bind("<Motion>", self._hover)
        tooltip(self, self._hint)
        self.bind("<Leave>", lambda _: self._hover(None))
        self.bind("<Button-1>", self._click)
        self.bind("<B1-Motion>", self._drag)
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
        self.drag = None
        self.delete("drop")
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
                    "layers": "转到所属项目", "clock-3": "优先下载",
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
        self.drag = None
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
            if self.action("draggable", key):
                self.drag = (key, event.y)

    def _drag(self, event):
        if not self.drag:
            self._hover(event)
            return
        self.delete("drop")
        key = self._at(event)
        if (key and key != self.drag[0] and self.action("draggable", key)
                and abs(event.y - self.drag[1]) > 5):
            index = int(self.canvasy(event.y) // self.ROW)
            y = self.ROW * (index + (self.canvasy(event.y) % self.ROW >= self.ROW / 2))
            self.create_line(24, y, self.winfo_width() - 22, y, width=3, fill=self.theme.color(BLUE), tags="drop")
            self.configure(cursor="hand2")

    def _release(self, event):
        drag, self.drag = self.drag, None
        if drag and self.find_withtag("drop"):
            self.delete("drop")
            self.configure(cursor="")
            target = self._at(event)
            if target and 0 <= event.y < self.winfo_height():
                self.action("move", (drag[0], target, self.canvasy(event.y) % self.ROW >= self.ROW / 2))
            return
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
            state = (w, record, selected, key == self.hover, focused and key == self.cursor_id,
                     action, self.theme.color(button_bg), self.activity.get(key))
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

    def _draw(self, index, w, row, selected, hovered, focused, action, button_bg, activity):
        c = self.theme.color
        y = self.ROW * index
        tag = f"row{index}"
        bg = "#EAF3FF" if selected else "#F7F9FC" if hovered else "white"
        self.create_rectangle(0, y, w, y + self.ROW, fill=c(bg), outline="", tags=tag)
        if focused:
            self.create_rectangle(0, y + 3, 3, y + self.ROW - 3, fill=c(BLUE), outline="", tags=tag)
        self.create_line(24, y + self.ROW - 1, w - 22, y + self.ROW - 1, fill=c(LINE), tags=tag)
        self.create_image(48, y + 41, image=self.theme.tile(row.source_type), tags=tag)
        x = max(265, int(w * 0.55))
        right = w - 90
        title = row.title
        if title.casefold() in {"video", "video.mp4", "video.ts"} and row.output_path:
            title = Path(row.output_path).name
        meta = [self.type_label(row.source_type), row.source_host, self.size_label(row.bytes_done) if row.bytes_done else ""]
        subtitle = "  ·  ".join(item for item in meta if item)
        if activity and activity[2]:
            subtitle = activity[2]
        self.create_text(84, y + 29, text=ellipsis(title, self.title_font, x - 110), font=self.title_font,
                         anchor="w", fill=c(INK), tags=tag)
        self.create_text(84, y + 53, text=ellipsis(subtitle, self.small_font, x - 110), font=self.small_font,
                         anchor="w", fill=c(MUTED), tags=tag)
        color = {
            "completed": "#188254", "failed": "#CE3742", "paused": "#A46008", "subtitle_pending": "#A46008",
            "downloading": BLUE, "preparing": BLUE,
        }.get(row.status, MUTED)
        status = activity[0] if activity else self.status_label(row)
        status = ellipsis(status, self.small_font, max(35, right - x - 46))
        self.create_text(x, y + 30, text=status, font=self.small_font, fill=c(color), anchor="w", tags=tag)
        terminal = row.status in {"completed", "skipped"}
        if terminal:
            self.create_text(x, y + 53, text=time.strftime("%Y-%m-%d  %H:%M", time.localtime(row.updated_at)),
                             font=self.small_font, fill=c(MUTED), anchor="w", tags=tag)
        else:
            active = row.status == "downloading" and self.live[0] == row.record_id
            percent = self.live[1] if active else min(100, max(0, row.progress))
            if activity:
                percent = activity[1]
            self.create_text(right, y + 30, text=f"{percent:.0f}%", font=self.small_font, anchor="e",
                             fill=c(MUTED), tags=(tag, tag + "amount"))
            self.create_line(x + 2, y + 54, right, y + 54, width=5, fill=c("#E4E8ED"), capstyle="round", tags=tag)
            self.create_line(x + 2, y + 54, x + 2 + (right - x - 2) * percent / 100, y + 54,
                             width=5, fill=c(color if color != MUTED else "#95A7BA"), capstyle="round",
                             tags=(tag, tag + "fill"))
        icon, tone = action
        self.create_oval(w - 56, y + 24, w - 22, y + 58, fill=button_bg, outline="", tags=tag)
        self.create_image(w - 39, y + 41, image=self.theme.icon(icon, tone), tags=tag)

    def destroy(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
        super().destroy()
