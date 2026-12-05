"""
@Project ：Snap7 Server
@File    ：gui.py
@Author  ：XiName

PLC 内存监控 GUI 窗口，基于 tkinter。
"""

import queue
import tkinter as tk
from datetime import datetime
from functools import partial
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from snap7.type import SrvArea

from awl_window import AwlWindow
from config import CONFIG_FILE, load_config
from logger import export_log
from plc_monitor import PLCMonitor
from point_settings import InitialValueSettingsDialog, PointSettingsDialog, PointValueDialog, ResetSettingsDialog


class MonitorGUI:
    """PLC 内存监控 GUI 窗口"""

    COLOR_BG = "#1e1e2e"
    COLOR_FRAME = "#2a2a3e"
    COLOR_TEXT = "#cdd6f4"
    COLOR_ACCENT = "#89b4fa"
    COLOR_CHANGED = "#f9e2af"
    COLOR_CHANGED_BG = "#3a3020"
    COLOR_RESET = "#f38ba8"
    COLOR_GREEN = "#a6e3a1"

    def __init__(self, monitor: PLCMonitor, plc_ip: str, plc_port: int, config_path: Path = CONFIG_FILE):
        self.monitor = monitor
        self.config_path = config_path
        self._running = True
        self._poll_after_id: str | None = None
        self._awl_window: AwlWindow | None = None
        self._log_lines: list[str] = []
        documents = Path.home() / "Documents"
        self._log_export_dir = documents if documents.is_dir() else documents.parent

        self.root = tk.Tk()
        self.root.title(f"Snap7 PLC Monitor - {plc_ip}:{plc_port}")
        self.root.geometry("800x540")
        self.root.configure(bg=self.COLOR_BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()
        self._poll_queue()  # 启动 100ms 定时刷新

    def _build_ui(self):
        # ---- 顶部状态栏 ----
        top_frame = tk.Frame(self.root, bg=self.COLOR_FRAME, height=36)
        top_frame.pack(fill=tk.X, padx=4, pady=(4, 0))
        top_frame.pack_propagate(False)

        self.status_label = tk.Label(
            top_frame, text="运行中", fg=self.COLOR_GREEN, bg=self.COLOR_FRAME,
            font=("Consolas", 11, "bold"))
        self.status_label.pack(side=tk.LEFT, padx=12, pady=6)

        self.var_count_label = tk.Label(
            top_frame, text="", fg=self.COLOR_TEXT, bg=self.COLOR_FRAME,
            font=("Consolas", 10))
        self.var_count_label.pack(side=tk.LEFT, padx=8, pady=6)
        self.var_count_label.config(text=f"监控变量: {len(self.monitor.items)}")

        tk.Button(
            top_frame, text="AWL 仿真", fg=self.COLOR_BG, bg=self.COLOR_ACCENT,
            font=("Consolas", 9, "bold"), relief=tk.FLAT, padx=8, pady=2,
            command=self._open_awl, cursor="hand2"
        ).pack(side=tk.LEFT, padx=6, pady=4)

        self.export_btn = tk.Button(
            top_frame, text="导出日志", fg=self.COLOR_BG, bg=self.COLOR_ACCENT,
            font=("Consolas", 9, "bold"), relief=tk.FLAT, padx=8, pady=2,
            command=self._on_export_log, cursor="hand2")
        self.export_btn.pack(side=tk.RIGHT, padx=12, pady=4)

        settings = (("自动复位", "reset_rules", ResetSettingsDialog),
                    ("启动初值", "init_values", InitialValueSettingsDialog),
                    ("点位设置", "items", PointSettingsDialog))
        for title, key, dialog in settings:
            tk.Button(
                top_frame, text=title, fg=self.COLOR_BG, bg=self.COLOR_ACCENT,
                font=("Consolas", 9, "bold"), relief=tk.FLAT, padx=8, pady=2,
                command=partial(self._open_settings, title, key, dialog), cursor="hand2"
            ).pack(side=tk.RIGHT, padx=(6, 0), pady=4)

        self.edit_value_btn = tk.Button(
            top_frame, text="修改值", fg=self.COLOR_BG, bg=self.COLOR_GREEN,
            font=("Consolas", 9, "bold"), relief=tk.FLAT, padx=8, pady=2, state=tk.DISABLED,
            command=self._on_edit_value, cursor="hand2")
        self.edit_value_btn.pack(side=tk.RIGHT, padx=(6, 0), pady=4)

        # ---- 中间：变量表格 ----
        table_frame = tk.Frame(self.root, bg=self.COLOR_BG)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        columns = ("name", "addr", "db", "type", "value")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings",
                                 height=12, selectmode="browse")
        self.tree.bind("<<TreeviewSelect>>", self._update_edit_value_button)
        self.tree.bind("<Double-1>", self._on_value_double_click)

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview",
                        background=self.COLOR_FRAME,
                        foreground=self.COLOR_TEXT,
                        fieldbackground=self.COLOR_FRAME,
                        rowheight=26,
                        font=("Consolas", 10))
        style.configure("Treeview.Heading",
                        background=self.COLOR_BG,
                        foreground=self.COLOR_ACCENT,
                        font=("Consolas", 10, "bold"))
        style.map("Treeview.Heading", background=[("active", self.COLOR_BG)])

        self.tree.heading("name", text="名称")
        self.tree.heading("addr", text="地址")
        self.tree.heading("db", text="DB 编号")
        self.tree.heading("type", text="类型")
        self.tree.heading("value", text="当前值")
        self.tree.column("name", width=150)
        self.tree.column("addr", width=100)
        self.tree.column("db", width=75)
        self.tree.column("type", width=60)
        self.tree.column("value", width=365)

        scrollbar = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.tag_configure("changed", background=self.COLOR_CHANGED_BG, foreground=self.COLOR_CHANGED)

        # 填充初始数据
        self._changed_tags: dict[str, int] = {}
        for i, it in enumerate(self.monitor.items):
            val_str = self._get_formatted_value(i)
            db = it["index"] if it["area"] == SrvArea.DB else ""
            self.tree.insert("", tk.END, values=(it["name"], it["addr"], db, it["data_type"], val_str),
                             tags=(f"row_{i}",))

        # ---- 底部：日志区域 ----
        bottom_frame = tk.Frame(self.root, bg=self.COLOR_FRAME, height=140)
        bottom_frame.pack(fill=tk.X, padx=4, pady=(0, 4))
        bottom_frame.pack_propagate(False)

        log_label = tk.Label(bottom_frame, text="变化日志", fg=self.COLOR_ACCENT, bg=self.COLOR_FRAME,
                             font=("Consolas", 10, "bold"), anchor=tk.W)
        log_label.pack(fill=tk.X, padx=8, pady=(4, 0))

        self.log_text = scrolledtext.ScrolledText(
            bottom_frame, wrap=tk.WORD, bg=self.COLOR_BG, fg=self.COLOR_TEXT,
            font=("Consolas", 9), state=tk.DISABLED, height=6)
        self.log_text.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        self.log_text.tag_configure("info", foreground=self.COLOR_TEXT)
        self.log_text.tag_configure("change", foreground=self.COLOR_CHANGED)
        self.log_text.tag_configure("reset", foreground=self.COLOR_RESET)

    # ------------------------------------------------------------------
    # 数据更新
    # ------------------------------------------------------------------
    def _get_formatted_value(self, idx: int) -> str:
        val = self.monitor.get_item_value(idx)
        if val is None:
            return "-"
        return self.monitor.items[idx]["dt_info"]["fmt_val"](val)

    def _poll_queue(self):
        """定时从队列读取变化事件 (100ms)"""
        if not self._running:
            return

        try:
            while True:
                event = self.monitor.change_queue.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass

        # 衰减高亮
        expired = [iid for iid, cnt in self._changed_tags.items() if cnt <= 0]
        for iid in expired:
            del self._changed_tags[iid]
            current_tags = list(self.tree.item(iid, "tags"))
            if "changed" in current_tags:
                current_tags.remove("changed")
            self.tree.item(iid, tags=tuple(current_tags))
        for iid in list(self._changed_tags.keys()):
            self._changed_tags[iid] -= 1

        self._poll_after_id = self.root.after(100, self._poll_queue)

    def _handle_event(self, event: dict):
        changes = event.get("changes", [])
        for ch in changes:
            idx = ch["idx"]
            if idx >= 0:
                item_id = self.tree.get_children()[idx]
                self.tree.set(item_id, "value", ch["new_str"])
                self.tree.item(item_id, tags=(f"row_{idx}", "changed"))
                self._changed_tags[item_id] = 20

        self._append_log(event)

    def _append_log(self, event: dict):
        self.log_text.configure(state=tk.NORMAL)
        timestamp = event["timestamp"]
        area = event["area"]
        changes = event.get("changes", [])
        reset_msgs = event.get("reset_msgs", [])

        lines: list[str] = []
        if area == "RESET":
            title = event.get("reset_title", "复位触发!")
            lines.append(f"[{timestamp}] {title}")
            self.log_text.insert(tk.END, f"[{timestamp}] ", "info")
            self.log_text.insert(tk.END, f"{title}\n", "reset")
            for msg in reset_msgs:
                lines.append(f"     {msg}")
                self.log_text.insert(tk.END, f"     {msg}\n", "reset")
        else:
            lines.append(f"[{timestamp}] {area} 变化检测")
            self.log_text.insert(tk.END, f"[{timestamp}] ", "info")
            self.log_text.insert(tk.END, f"{area} 变化\n", "change")
            for ch in changes:
                line = f"  {ch['addr']} ({ch['name']}): {ch['old_str']} -> {ch['new_str']}"
                lines.append(line)
                self.log_text.insert(tk.END, f"  {ch['addr']} ({ch['name']}): ", "info")
                self.log_text.insert(tk.END, f"{ch['old_str']} -> {ch['new_str']}\n", "change")

        self._log_lines.extend(lines)
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _update_edit_value_button(self, event):
        state = tk.NORMAL if self.tree.selection() else tk.DISABLED
        self.edit_value_btn.configure(state=state)

    def _on_value_double_click(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)
            self._on_edit_value()

    def _on_edit_value(self):
        selection = self.tree.selection()
        if selection:
            PointValueDialog(self.root, self.monitor, self.tree.index(selection[0]))

    def _open_awl(self):
        if self._awl_window is None or not self._awl_window.winfo_exists():
            self._awl_window = AwlWindow(self.root, self.monitor)
        else:
            self._awl_window.deiconify()
            self._awl_window.lift()

    def _open_settings(self, title, key, dialog):
        try:
            records = load_config(self.config_path).get(key, [])
        except (OSError, ValueError) as exc:
            messagebox.showerror(f"读取{title}失败", str(exc), parent=self.root)
            return

        if dialog(self.root, self.config_path, records).result:
            messagebox.showinfo(title, "设置已保存。重新启动程序后生效。", parent=self.root)

    def _on_export_log(self):
        if not self._log_lines:
            messagebox.showinfo("导出日志", "当前没有可导出的日志。", parent=self.root)
            return

        selected = filedialog.asksaveasfilename(
            parent=self.root, title="导出日志", initialdir=str(self._log_export_dir),
            initialfile=datetime.now().strftime("%Y%m%d_%H%M%S.log"),
            defaultextension=".log", filetypes=(("日志文件", "*.log"), ("所有文件", "*.*")),
        )
        if not selected:
            return
        filepath = Path(selected)
        try:
            export_log(self._log_lines, filepath)
        except OSError as exc:
            messagebox.showerror("导出日志失败", f"无法保存到 {filepath}\n{exc}", parent=self.root)
            return

        self._log_export_dir = filepath.parent
        ts = datetime.now().strftime("%m-%d %H:%M:%S.%f")[:-3]
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, f"[{ts}] ", "info")
        self.log_text.insert(tk.END, f"日志已导出: {filepath}\n", "change")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def run(self):
        self.root.mainloop()
        self._running = False

    def _on_close(self):
        self._running = False
        if self._poll_after_id is not None:
            self.root.after_cancel(self._poll_after_id)
            self._poll_after_id = None
        if self._awl_window is not None and self._awl_window.winfo_exists():
            self._awl_window.close()
        self.root.destroy()

    def stop(self):
        self._running = False
        try:
            self.root.after(0, self._on_close)
        except Exception:
            pass
