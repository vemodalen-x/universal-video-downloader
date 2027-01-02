"""Import and browse groups inside the desktop task center."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from queue import Empty
from time import localtime, strftime
from tkinter import filedialog, ttk

from batch_intake import Scan, parse_links, saved_batches
from desktop_ui import BLUE, INK, LINE, bind_context, bind_entry_menu, tooltip
from m3u8_core import DownloadPreferences, clean_batch_name, discover_candidates
from task_center import show_plan


def _table(parent, row, columns, *, checks=False):
    area = ttk.Frame(parent)
    area.grid(row=row, column=0, sticky="nsew")
    parent.rowconfigure(row, weight=1)
    area.columnconfigure(0, weight=1)
    area.rowconfigure(0, weight=1)
    tree = ttk.Treeview(area, columns=list(columns), height=2, selectmode="extended" if checks else "browse",
                        show="tree headings" if checks else "headings")
    tree.column("#0", width=52, stretch=False)
    for key, (label, width) in columns.items():
        tree.heading(key, text=label, anchor="w")
        tree.column(key, width=width, minwidth=60, stretch=key == "title")
    bar = ttk.Scrollbar(area, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    tree.grid(row=0, column=0, sticky="nsew")
    bar.grid(row=0, column=1, sticky="ns")
    return tree


class BatchWorkspace(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(24, 18, 24, 12))
        self.app = app
        self.icon = app.theme.icon
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.scan = self.timer = None
        self.links = []
        self.results = {}
        self.checked = set()
        self.selection_mode = "best"
        self.groups = {}
        self.library = False
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self.heading = ttk.Label(head, text="批量下载", style="PageTitle.TLabel")
        self.heading.pack(side="left")
        self.switch = ttk.Button(head, text="批次库", image=self.icon("layers"), style="Compact.TButton",
                                 command=self.toggle)
        self.switch.pack(side="right")
        self.editor = ttk.Frame(self)
        self.saved = ttk.Frame(self)
        for page in (self.editor, self.saved):
            page.columnconfigure(0, weight=1)
        self._build_editor()
        self._build_library()
        self.editor.grid(row=1, column=0, sticky="nsew")
        self._sync()

    def _build_editor(self):
        frame = self.editor
        top = ttk.Frame(frame)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        box = ttk.Frame(top)
        box.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 12))
        self.input = tk.Text(box, height=3, width=1, wrap="none", font=self.app.theme.face(14), padx=10, pady=7,
                             relief="flat", highlightthickness=1, highlightcolor=BLUE, highlightbackground=LINE,
                             bg="white", fg=INK, insertbackground=INK)
        scroll = ttk.Scrollbar(box, command=self.input.yview)
        self.input.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.input.pack(fill="both", expand=True)
        self.input.bind("<<Modified>>", self._edited)
        self.input.bind("<Control-Return>", self.start)
        self.edit_menu = tk.Menu(self.input, tearoff=False)
        for label, action in (("剪切", "Cut"), ("复制", "Copy"), ("粘贴", "Paste"), ("全选", "SelectAll")):
            self.edit_menu.add_command(label=label, command=lambda a=action: self.input.event_generate(f"<<{a}>>"))
        bind_context(self.input, self._menu, self._menu)
        self.paste = ttk.Button(top, text="粘贴链接", image=self.icon("clipboard"), style="Compact.TButton",
                                command=self._paste)
        self.paste.grid(row=0, column=1, sticky="ew")
        self.resolve = ttk.Button(top, text="批量解析", image=self.icon("globe", "white"),
                                  style="Primary.TButton", command=self.start)
        self.resolve.grid(row=1, column=1, sticky="ew", pady=(5, 0))
        self.progress = ttk.Progressbar(frame, length=1)
        self.progress.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        tools = ttk.Frame(frame)
        tools.grid(row=2, column=0, sticky="ew", pady=6)
        tools.columnconfigure(0, weight=1)
        self.summary = ttk.Label(tools, width=1, style="Muted.TLabel")
        self.summary.grid(row=0, column=0, sticky="ew")
        self.retry = ttk.Button(tools, text="重试失败", image=self.icon("rotate-cw", "blue"),
                                command=lambda: self.start(retry=True), style="Link.TButton")
        self.retry.grid(row=0, column=1)
        for col, (label, mode) in enumerate((("推荐", "best"), ("全选", "all"), ("取消选择", "none")), 2):
            ttk.Button(tools, text=label, command=lambda m=mode: self.select(m),
                       style="Link.TButton").grid(row=0, column=col)
        clear = ttk.Button(tools, image=self.icon("trash-2"), command=self.reset, style="Icon.TButton")
        clear.grid(row=0, column=5)
        tooltip(clear, "清空本次导入")
        self.table = _table(frame, 3, {"title": ("媒体", 200), "source": ("来源", 150),
                                      "type": ("格式", 84), "detail": ("清晰度 / 状态", 158)}, checks=True)
        self.table.bind("<Button-1>", self._click)
        self.table.bind("<Double-1>", self._double)
        self.table.bind("<space>", self._space)
        self.row_menu = tk.Menu(self.table, tearoff=False)
        bind_context(self.table, self._menu, self._menu)
        self.name = tk.StringVar(self)
        self.directory = tk.StringVar(self)
        self._default_directory = ""
        self.subtitles = tk.BooleanVar(self)
        footer = ttk.Frame(frame)
        footer.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        footer.columnconfigure(1, weight=1)
        for row, (label, var) in enumerate((("批次名称", self.name), ("保存位置", self.directory))):
            ttk.Label(footer, text=label, style="Muted.TLabel").grid(row=row, column=0, padx=(0, 10))
            entry = ttk.Entry(footer, textvariable=var, width=1)
            entry.grid(row=row, column=1, sticky="ew", pady=3)
            bind_entry_menu(entry)
        ttk.Checkbutton(footer, text="下载字幕", variable=self.subtitles).grid(row=0, column=2, columnspan=2, padx=8)
        choose = ttk.Button(footer, image=self.icon("folder-open"), command=self._choose, style="Icon.TButton")
        choose.grid(row=1, column=2, padx=4)
        tooltip(choose, "选择保存位置")
        self.preview = ttk.Button(footer, text="预览计划", command=lambda: self.submit(preview=True),
                                  style="Compact.TButton")
        self.preview.grid(row=1, column=3, padx=(0, 8))
        self.send = ttk.Button(footer, text="加入队列", image=self.icon("download", "white"),
                               command=self.submit, style="Primary.TButton")
        self.send.grid(row=1, column=4)

    def _build_library(self):
        frame = self.saved
        self.query = tk.StringVar(self)
        self.query.trace_add("write", self.refresh)
        self.search = ttk.Entry(frame, style="Search.TEntry", textvariable=self.query)
        self.search.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        bind_entry_menu(self.search)
        self.search.bind("<Escape>", lambda _: self.query.set(""))
        self.search.bind("<Return>", self.open_group)
        self.groups_table = _table(frame, 1, {"title": ("批次", 200), "done": ("已完成", 100),
                                             "ready": ("可继续", 80), "held": ("已暂停", 80),
                                             "started": ("加入时间", 146)})
        self.groups_table.bind("<<TreeviewSelect>>", self._selection)
        self.groups_table.bind("<Double-1>", self.open_group)
        self.groups_table.bind("<Return>", self.open_group)
        actions = ttk.Frame(frame)
        actions.grid(row=2, column=0, sticky="ew", pady=(12, 4))
        self.count = ttk.Label(actions, style="Muted.TLabel")
        self.count.pack(side="left")
        self.resume = ttk.Button(actions, text="继续未完成", image=self.icon("play", "white"),
                                 command=self.resume_group, style="Primary.TButton")
        self.resume.pack(side="right")
        self.view = ttk.Button(actions, text="查看任务", style="Compact.TButton", command=self.open_group)
        self.view.pack(side="right", padx=10)

    def activate(self):
        if self.library:
            self.refresh()
            self.search.focus_set()
        else:
            if not self.directory.get() or self.directory.get() == self._default_directory:
                self._default_directory = self.app.output_dir_var.get()
                self.directory.set(self._default_directory)
            self.input.focus_set()

    def toggle(self):
        self.library = not self.library
        self.heading.configure(text="批次库" if self.library else "批量下载")
        self.switch.configure(text="导入链接" if self.library else "批次库",
                              image=self.icon("plus" if self.library else "layers"))
        (self.editor if self.library else self.saved).grid_remove()
        (self.saved if self.library else self.editor).grid(row=1, column=0, sticky="nsew")
        self.activate()

    def _choose(self):
        path = filedialog.askdirectory(parent=self.app, initialdir=self.directory.get())
        if path:
            self.directory.set(path)

    def _menu(self, event):
        widget = event.widget
        keyboard = event.keysym in ("F10", "Menu")
        x, y = (widget.winfo_rootx() + 18, widget.winfo_rooty() + 32) if keyboard else (event.x_root, event.y_root)
        widget.focus_set()
        if widget == self.input:
            for i in (0, 2):
                self.edit_menu.entryconfigure(i, state="disabled" if self.scan else "normal")
            self.edit_menu.tk_popup(x, y)
            return "break"
        iid = self.table.focus() if keyboard else self.table.identify_row(event.y)
        if not iid:
            return "break"
        self.table.selection_set(iid)
        self.table.focus(iid)
        menu = self.row_menu
        menu.delete(0, "end")
        if iid.startswith("error"):
            index = int(iid[5:])
            menu.add_command(label="仅重试此来源", command=lambda: self._retry_one(index),
                             state="normal" if not self.scan and self._current() else "disabled")
        else:
            index = int(iid.split(":")[0])
            menu.add_command(label="切换选择", command=lambda: self._toggle_rows([iid]))
        menu.add_command(label="定位来源链接", command=lambda: self._locate(index),
                         state="normal" if self._current() else "disabled")
        menu.tk_popup(x, y)
        return "break"

    def _locate(self, index):
        for line, text in enumerate(self.input.get("1.0", "end-1c").splitlines(), 1):
            if text.strip() == self.links[index]:
                self.input.tag_remove("sel", "1.0", "end")
                self.input.tag_add("sel", f"{line}.0", f"{line}.end")
                self.input.see(f"{line}.0")
                self.input.focus_set()
                break

    def _retry_one(self, index):
        if self.scan or not self._current() or index not in self.results or not self.results[index].error:
            return
        self.table.delete(f"error{index}")
        del self.results[index]
        self._begin([(index, self.links[index])])

    def _paste(self):
        try:
            self.add_text(self.clipboard_get())
        except tk.TclError:
            self.summary.configure(text="剪贴板中没有文本")

    def add_text(self, text):
        if self.library:
            self.toggle()
        if self.scan:
            self.app._show_notice("info", "正在解析", "请结束本次解析后再添加链接。")
            return
        self.input.insert("end", ("\n" if self.input.index("end-1c") != "1.0" else "") + text.strip())
        self.input.see("end")
        self.input.focus_set()

    def _edited(self, _event=None):
        if self.input.edit_modified():
            self.input.edit_modified(False)
            self._sync()

    def close(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
        if self.scan:
            self.scan.cancel()
            self.scan = None

    def reset(self):
        self.close()
        self.input.configure(state="normal")
        self.input.delete("1.0", "end")
        self.name.set("")
        self.results.clear()
        self.links.clear()
        self.checked.clear()
        self.table.delete(*self.table.get_children())
        self._sync()

    def start(self, _event=None, *, retry=False):
        """Start or stop one import. Failed-only retries keep successful rows and their selections."""
        if self.scan:
            self.close()
            self._sync()
            return "break"
        try:
            links = parse_links(self.input.get("1.0", "end-1c"))
        except ValueError as exc:
            self.summary.configure(text=str(exc))
            return "break"
        # Keep only unchanged successful sources, including intentional deselections.
        previous = {self.links[i]: (result, {j for j in range(len(result.items)) if (i, j) in self.checked})
                    for i, result in self.results.items() if retry and result.items}
        self.links = links
        self.results.clear()
        self.checked.clear()
        self.table.delete(*self.table.get_children())
        pending = []
        for i, link in enumerate(links):
            if link in previous and retry:
                result, chosen = previous[link]
                self.results[i] = result
                self.checked.update((i, j) for j in chosen)
            else:
                pending.append((i, link))
        self._render(self.results)
        self._begin(pending)
        return "break"

    def _begin(self, pending):
        self.selection_mode = "best"
        self.remaining = len(pending)
        self.scan = Scan(pending, discover_candidates) if pending else None
        self._sync()
        if self.scan:
            self.timer = self.after(60, self._poll)

    def _poll(self):
        self.timer = None
        changed = []
        for _ in range(100):
            try:
                result = self.scan.results.get_nowait()
            except Empty:
                break
            self.results[result.index] = result
            self._apply_selection(result.index, result)
            changed.append(result.index)
        if changed:
            self.remaining -= len(changed)
            if not self.remaining:
                self.scan = None
            self._render(changed)
            self._sync()
        if self.scan:
            self.timer = self.after(80, self._poll)

    def _sync(self):
        busy = self.scan is not None
        self.input.configure(state="disabled" if busy else "normal")
        self.paste.configure(state="disabled" if busy else "normal")
        self.resolve.configure(text="停止解析" if busy else "批量解析",
                               image=self.icon("square" if busy else "globe", "white"))
        self.progress.configure(maximum=max(1, len(self.links)), value=len(self.results))
        if busy:
            self.progress.grid()
        else:
            self.progress.grid_remove()
        current = self._current()
        failed = sum(bool(r.error) for r in self.results.values())
        if busy or not current or not self.links or (not failed and len(self.results) == len(self.links)):
            self.retry.grid_remove()
        else:
            self.retry.grid()
        text = "公开链接 · 每行一条"
        if self.links:
            text = (f"来源 {len(self.results)}/{len(self.links)}   已选 {len(self.checked)}"
                    + (f"   失败 {failed}" if failed else "")) if current else "链接已修改，请重新解析"
        self.summary.configure(text=text)
        state = "normal" if self.checked and not busy and current else "disabled"
        self.send.configure(state=state)
        self.preview.configure(state=state)

    def _current(self):
        if not self.links or self.scan:
            return True
        try:
            return self.links == parse_links(self.input.get("1.0", "end-1c"))
        except ValueError:
            return False

    def _mark(self, key):
        return self.icon("circle-check", "blue") if key in self.checked else self.icon("square", "muted")

    def _render(self, indices):
        for i in sorted(indices):
            result = self.results[i]
            if not result.items:
                if not self.table.exists(f"error{i}"):
                    self.table.insert("", "end", iid=f"error{i}", image=self.icon("circle-alert", "amber"),
                                      values=(f"第 {i + 1} 条链接", result.host, "", result.error))
                continue
            for j, item in enumerate(result.items):
                iid = f"{i}:{j}"
                if not self.table.exists(iid):
                    self.table.insert("", "end", iid=iid, image=self._mark((i, j)),
                                      values=(item.title, result.host, item.source_type.upper(),
                                              item.resolution or item.container or "自动"))
        if not self.scan:
            self.table.set_children("", *(f"{i}:{j}" if result.items else f"error{i}"
                                          for i, result in sorted(self.results.items())
                                          for j in range(max(1, len(result.items)))))

    def _apply_selection(self, i, result):
        if self.selection_mode == "all":
            self.checked.update((i, j) for j in range(len(result.items)))
        elif result.items and self.selection_mode == "best":
            self.checked.add((i, result.recommended()))

    def select(self, mode):
        self.selection_mode = mode
        self.checked.clear()
        for i, result in self.results.items():
            self._apply_selection(i, result)
            for j in range(len(result.items)):
                self.table.item(f"{i}:{j}", image=self._mark((i, j)))
        self._sync()

    def _toggle_rows(self, ids):
        for iid in ids:
            if ":" in iid:
                key = tuple(map(int, iid.split(":")))
                self.checked.symmetric_difference_update({key})
                self.table.item(iid, image=self._mark(key))
        self._sync()
        return "break"

    def _click(self, event):
        if self.table.identify_column(event.x) == "#0":
            return self._toggle_rows([self.table.identify_row(event.y)])

    def _double(self, event):
        iid = self.table.identify_row(event.y)
        if iid.startswith("error"):
            self._retry_one(int(iid[5:]))
            return "break"
        if self.table.identify_column(event.x) != "#0":
            return self._toggle_rows([iid])
        return "break"

    def _space(self, _event):
        return self._toggle_rows(self.table.selection())

    def submit(self, *, preview=False):
        """Validate the current selection again even when invoked directly from the keyboard."""
        if self.scan or not self.checked or not self._current():
            return
        name = clean_batch_name(self.name.get())
        if self.name.get().strip() and not name:
            self.app._show_notice("warning", "批次名称无效", "请使用简短名称，不要包含链接或路径。")
            return
        try:
            if not self.directory.get().strip():
                raise ValueError
            directory = Path(self.directory.get().strip()).expanduser()
            if not directory.is_absolute():
                raise ValueError
        except (ValueError, RuntimeError):
            self.app._show_notice("warning", "请选择保存位置", "需要完整的目录路径。")
            return
        items = [self.results[i].items[j] for i, j in sorted(self.checked)]
        if preview:
            return show_plan(self.app, self.app._planner(directory=directory), items,
                             list(self.app.history_records), self.app._reserved_ids())
        preferences = DownloadPreferences(subtitle_languages=("all",) if self.subtitles.get() else ())
        if self.app._submit_batch(items, directory, name, preferences):
            remaining = [link for i, link in enumerate(self.links)
                         if i not in self.results or self.results[i].error]
            self.reset()
            self.input.insert("1.0", "\n".join(remaining))

    def refresh(self, *_):
        if not self.library:
            return
        app = self.app
        groups = saved_batches(app.history_records, app._reserved_ids(), self.query.get())
        tree = self.groups_table
        for key in self.groups.keys() - groups.keys():
            tree.delete(key)
        for key, group in groups.items():
            if group == self.groups.get(key):
                continue
            values = (group.name, f"{group.finished} / {len(group.rows)}", len(group.ready), group.held,
                      strftime("%Y-%m-%d %H:%M", localtime(group.started)))
            if tree.exists(key):
                tree.item(key, values=values)
            else:
                tree.insert("", "end", iid=key, values=values)
        if list(groups) != list(self.groups):
            tree.set_children("", *groups)
        self.groups = groups
        if groups and not tree.selection():
            tree.selection_set(next(iter(groups)))
        self.count.configure(text=f"{len(groups)} 个批次" if groups else "没有匹配的批次")
        self._selection()

    def _selected(self):
        selected = self.groups_table.selection()
        return self.groups.get(selected[0]) if selected else None

    def _selection(self, _event=None):
        group = self._selected()
        self.view.configure(state="normal" if group else "disabled")
        enabled = group and group.ready and not self.app.is_downloading and not self.app.is_analyzing
        self.resume.configure(state="normal" if enabled else "disabled")

    def open_group(self, event=None):
        if event and event.num == 1 and not self.groups_table.identify_row(event.y):
            return
        group = self._selected()
        if group:
            self.app._show_tasks(reset=True, batch=tuple(r.record_id for r in group.rows))

    def resume_group(self):
        group = self._selected()
        if group:
            keys = {row.record_id for row in group.ready} - self.app._reserved_ids()
            rows = [row for row in self.app.history_records if row.record_id in keys and not row.manual_hold]
            if rows:
                self.app._start_history_queue(rows)
