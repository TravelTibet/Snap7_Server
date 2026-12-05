"""Tkinter controls and live watches for the AWL simulator."""

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from awl_cpu import HSC_COUNT
from awl_program import AwlError


WATCH_TABS = (
    ("输入", ("I", "HC")),
    ("输出", ("Q",)),
    ("状态", ("M", "SM", "T")),
    ("V 区", ("V",)),
)
EDITABLE = ("I", "HC", "M", "V")


class PulsePanel(ttk.Frame):
    def __init__(self, parent, runner, command):
        super().__init__(parent, padding=8)
        self.runner = runner
        self.command = command
        self.source_states = {}
        self.route_ids = (None,)
        self.editing_source = None
        self.controls_enabled = False
        self.counters = []

        sources = ttk.LabelFrame(self, text="内部脉冲源", padding=8)
        sources.pack(fill=tk.BOTH, expand=True)
        toolbar = ttk.Frame(sources)
        toolbar.pack(side=tk.BOTTOM, fill=tk.X, pady=(6, 0))
        self.add = ttk.Button(toolbar, text="新增脉冲源", command=lambda: self.command(self.runner.add_pulse_source))
        self.remove = ttk.Button(toolbar, text="删除", width=5, command=self._remove)
        self.add.pack(side=tk.LEFT)
        self.remove.pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(toolbar, text="频率 (Hz)").pack(side=tk.LEFT)
        self.frequency = ttk.Entry(toolbar, width=10)
        self.frequency.pack(side=tk.LEFT, padx=4)
        self.frequency.bind("<Return>", lambda _: self._configure())
        self.apply = ttk.Button(toolbar, text="应用", width=5, command=self._configure)
        self.start = ttk.Button(toolbar, text="开始", width=5, command=lambda: self._configure(running=True))
        self.pause = ttk.Button(toolbar, text="暂停", width=5, command=lambda: self._configure(running=False))
        for button in (self.apply, self.start, self.pause):
            button.pack(side=tk.LEFT, padx=(0, 4))

        self.source_list = ttk.Treeview(sources, columns=("name", "frequency", "state"), show="headings",
                                       height=4, selectmode="browse")
        for column, label, width in (("name", "名称", 140), ("frequency", "当前频率 (Hz)", 140),
                                     ("state", "信号状态", 130)):
            self.source_list.heading(column, text=label)
            self.source_list.column(column, width=width)
        scrollbar = ttk.Scrollbar(sources, orient=tk.VERTICAL, command=self.source_list.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.source_list.configure(yscrollcommand=scrollbar.set)
        self.source_list.pack(fill=tk.BOTH, expand=True)
        self.source_list.bind("<<TreeviewSelect>>", self._refresh_editor)

        counters = ttk.LabelFrame(self, text="高速计数器接线", padding=8)
        counters.pack(fill=tk.X, pady=(8, 0))
        counters.columnconfigure(2, weight=1)
        for column, label in enumerate(("计数器", "接入脉冲源", "当前计数", "程序状态")):
            ttk.Label(counters, text=label).grid(row=0, column=column, sticky=tk.W, padx=5)
        for number in range(HSC_COUNT):
            row = number + 1
            ttk.Label(counters, text=f"HC{number}").grid(row=row, column=0, sticky=tk.W, padx=5)
            route = ttk.Combobox(counters, values=("未连接",), state="readonly", width=12)
            route.grid(row=row, column=1, sticky=tk.W, padx=5, pady=2)
            route.bind("<<ComboboxSelected>>", lambda _, n=number: self._connect(n))
            count, enabled = ttk.Label(counters), ttk.Label(counters)
            count.grid(row=row, column=2, sticky=tk.W, padx=5)
            enabled.grid(row=row, column=3, sticky=tk.W, padx=5)
            self.counters.append((route, count, enabled))

        ttk.Label(self, text="多个 HC 选同一个源即可接收同一批脉冲。频率按仿真扫描时间计算。",
                  padding=(0, 8, 0, 0)).pack(anchor=tk.W)

    def _selected_source(self):
        selected = self.source_list.selection()
        return int(selected[0]) if selected else None

    def _configure(self, running=None):
        number = self._selected_source()
        if number is not None and self.controls_enabled:
            frequency = self.frequency.get() if running is not False else None
            self.command(lambda: self.runner.set_pulse_source(number, frequency=frequency, running=running))

    def _remove(self):
        number = self._selected_source()
        if number is not None:
            self.command(lambda: self.runner.remove_pulse_source(number))

    def _connect(self, number):
        selected = self.counters[number][0].current()
        if selected >= 0:
            self.command(lambda: self.runner.set_counter_source(number, self.route_ids[selected]))

    @staticmethod
    def _format_frequency(source):
        return f"{source.frequency_millihz / 1000:.3f}".rstrip("0").rstrip(".")

    def _refresh_editor(self, _event=None):
        number = self._selected_source()
        source = self.source_states.get(number)
        if number != self.editing_source:
            self.frequency.state(["!disabled"])
            self.frequency.delete(0, tk.END)
            if source:
                self.frequency.insert(0, self._format_frequency(source))
            self.editing_source = number
        selected = self.controls_enabled and source is not None
        running = source is not None and source.running
        for widget, enabled in ((self.add, self.controls_enabled), (self.remove, selected),
                                (self.frequency, selected), (self.apply, selected),
                                (self.start, selected and not running), (self.pause, selected and running)):
            widget.state(["!disabled"] if enabled else ["disabled"])

    def refresh(self, snapshot, new_program):
        self.controls_enabled = snapshot.program is not None and not snapshot.error
        self.source_states = snapshot.pulse_sources
        source_list = self.source_list
        if new_program:
            source_list.delete(*source_list.get_children())
            self.editing_source = None
        for iid in source_list.get_children():
            if int(iid) not in self.source_states:
                source_list.delete(iid)
        added = []
        for number, source in self.source_states.items():
            iid = str(number)
            status = "已暂停" if not source.running else "运行中" if snapshot.running else "等待扫描"
            values = (f"脉冲源 {number + 1}", self._format_frequency(source), status)
            if source_list.exists(iid):
                if tuple(map(str, source_list.item(iid, "values"))) != values:
                    source_list.item(iid, values=values)
            else:
                source_list.insert("", tk.END, iid=iid, values=values)
                added.append(iid)
        if added:
            selected = added[0] if new_program else added[-1]
            source_list.selection_set(selected)
            source_list.see(selected)
        elif not source_list.selection() and self.source_states:
            source_list.selection_set(source_list.get_children()[0])
        self._refresh_editor()

        route_ids = (None, *self.source_states)
        if route_ids != self.route_ids:
            self.route_ids = route_ids
            labels = ("未连接", *(f"脉冲源 {number + 1}" for number in self.source_states))
            for route, _, _ in self.counters:
                route.configure(values=labels)
        for number, (route, count, enabled) in enumerate(self.counters):
            counter = snapshot.counters[number] if snapshot.counters else None
            route.configure(state="readonly" if self.controls_enabled else "disabled")
            if counter:
                selected = self.route_ids.index(counter.source)
                if route.current() != selected:
                    route.current(selected)
            count.configure(text=counter.value if counter else "—")
            enabled.configure(text=("已启用" if counter.enabled else "未启用") if counter else "—")


class AwlWindow(tk.Toplevel):
    def __init__(self, parent, monitor):
        super().__init__(parent)
        self.title("S7-200 AWL 仿真")
        self.geometry("710x500")
        self.minsize(620, 420)
        self.monitor = monitor
        self.runner = monitor.awl
        self.program = None
        self.rows = {}
        self.after_id = None
        self.protocol("WM_DELETE_WINDOW", self.close)

        bar = ttk.Frame(self, padding=(10, 10, 10, 2))
        bar.pack(fill=tk.X)
        ttk.Button(bar, text="导入 AWL", command=self._load).pack(side=tk.LEFT)
        self.controls = {}
        for title, action in (("运行", self.runner.run), ("暂停", self.runner.pause), ("单次扫描", self.runner.step)):
            button = ttk.Button(bar, text=title, command=lambda action=action: self._command(action))
            button.pack(side=tk.LEFT, padx=(6, 0))
            self.controls[title] = button
        self.edit = ttk.Button(bar, text="修改值", command=self._edit)
        self.edit.pack(side=tk.RIGHT)

        self.status = tk.StringVar(self)
        self.error = tk.StringVar(self)
        ttk.Label(self, textvariable=self.status, padding=(10, 7, 10, 4)).pack(fill=tk.X)
        ttk.Label(self, textvariable=self.error, foreground="#a82c25", wraplength=590,
                  padding=(10, 0, 10, 0)).pack(fill=tk.X)

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=(5, 4))
        self.notebook.bind("<<NotebookTabChanged>>", self._update_edit)
        self.tables = {}
        self.selection = {}
        for label, areas in WATCH_TABS:
            page = ttk.Frame(self.notebook)
            self.notebook.add(page, text=label)
            output = areas == ("Q",)
            columns = ("address", "value", "pulses") if output else ("address", "value")
            table = ttk.Treeview(page, columns=columns, show="headings", selectmode="browse")
            table.heading("address", text="地址")
            table.heading("value", text="当前值" if label != "状态" else "当前值（T 区为完成位 / 当前计数）")
            table.column("address", width=140, stretch=False)
            table.column("value", width=240)
            if output:
                table.heading("pulses", text="置位次数（扫描结束时）")
                table.column("pulses", width=180)
            scroll = ttk.Scrollbar(page, orient=tk.VERTICAL, command=table.yview)
            table.configure(yscrollcommand=scroll.set)
            scroll.pack(side=tk.RIGHT, fill=tk.Y)
            table.pack(fill=tk.BOTH, expand=True)
            table.tag_configure("on", foreground="#68a880")
            table.bind("<<TreeviewSelect>>", self._update_edit)
            table.bind("<Double-1>", self._edit)
            self.selection[str(page)] = table
            self.tables.update({area: table for area in areas})

        self.pulse_panel = PulsePanel(self.notebook, self.runner, self._command)
        self.notebook.insert(1, self.pulse_panel, text="高速计数器")
        ttk.Label(self, text="可修改 I、M、V 点位，也可在输入页手动设定 HC 当前值。",
                  padding=(10, 2, 10, 8)).pack(fill=tk.X)
        self._refresh()

    def _load(self):
        path = filedialog.askopenfilename(parent=self, title="导入 Micro/WIN AWL",
                                          filetypes=(("STEP 7 AWL", "*.awl"), ("所有文件", "*.*")))
        if path:
            self._command(lambda: self.monitor.load_awl(Path(path)))

    def _command(self, action):
        try:
            action()
        except (OSError, AwlError) as exc:
            messagebox.showerror("AWL 仿真", str(exc), parent=self)
        self._refresh()

    def _selection(self):
        table = self.selection.get(self.notebook.select())
        selected = table.selection() if table else ()
        return self.rows.get(selected[0]) if selected else None

    def _update_edit(self, _event=None):
        address = self._selection()
        self.edit.state(["!disabled"] if address and address.area in EDITABLE and not self.error.get()
                        else ["disabled"])

    def _edit(self, event=None):
        if event is not None:
            row = event.widget.identify_row(event.y)
            if not row:
                return
            event.widget.selection_set(row)
        address = self._selection()
        if address is None or address.area not in EDITABLE or self.error.get():
            return
        table = self.tables[address.area]
        current = table.set(address.label, "value").split(" → ")[-1]
        value = simpledialog.askstring("修改点位", f"{address.label} 的新值（十进制或 0x 十六进制）",
                                       initialvalue=current, parent=self)
        if value is None:
            return
        try:
            value = value.strip()
            number = int(value, 16 if value.lower().startswith("0x") else 10)
        except ValueError:
            messagebox.showerror("修改点位", "请输入整数。", parent=self)
            return
        self._command(lambda: self.runner.set_watch(address, number))

    def _refresh(self):
        if self.after_id is not None:
            self.after_cancel(self.after_id)
        snapshot = self.runner.snapshot()
        new_program = snapshot.program is not self.program
        if new_program:
            for table in set(self.tables.values()):
                table.delete(*table.get_children())
            self.rows.clear()
            for address in snapshot.program.watches:
                table = self.tables[address.area]
                table.insert("", tk.END, iid=address.label)
                self.rows[address.label] = address
            self.program = snapshot.program

        state = "故障" if snapshot.error else "运行中" if snapshot.running else "已暂停"
        if self.program is None:
            self.status.set("请选择 STEP 7 Micro/WIN 导出的 .awl 文件")
        else:
            self.status.set(f"{self.program.name}   |   {state}   |   扫描 {snapshot.scans} 次"
                            f"   |   OB1 末尾逻辑结果 {int(snapshot.rlo)}")
        self.error.set(snapshot.error)
        self.controls["暂停"].state(["!disabled"] if snapshot.running else ["disabled"])
        can_run = self.program is not None and not snapshot.running and not snapshot.error
        for title in ("运行", "单次扫描"):
            self.controls[title].state(["!disabled"] if can_run else ["disabled"])
        self._update_edit()
        for address, value in snapshot.values.items():
            table = self.tables[address.area]
            row = (address.label, value)
            if address.area == "Q":
                row += (snapshot.pulses.get(address, ""),)
            table.item(address.label, values=row, tags=("on",) if address.size == 0 and value == "1" else ())
        self.pulse_panel.refresh(snapshot, new_program)
        self.after_id = self.after(100, self._refresh)

    def close(self):
        if self.after_id is not None:
            self.after_cancel(self.after_id)
        self.destroy()
