"""
@Project ：Snap7 Server
@File    ：gui.py
@Author  ：XiName

PLC 内存监控 GUI 窗口，基于 tkinter。
"""

import queue
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import ttk, scrolledtext

from logger import export_log
from plc_monitor import PLCMonitor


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

    def __init__(self, monitor: PLCMonitor, plc_ip: str, plc_port: int):
        self.monitor = monitor
        self._running = True
        self._log_lines: list[str] = []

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

        self.export_btn = tk.Button(
            top_frame, text="导出日志", fg=self.COLOR_BG, bg=self.COLOR_ACCENT,
            font=("Consolas", 9, "bold"), relief=tk.FLAT, padx=8, pady=2,
            command=self._on_export_log, cursor="hand2")
        self.export_btn.pack(side=tk.RIGHT, padx=12, pady=4)

        # ---- 中间：变量表格 ----
        table_frame = tk.Frame(self.root, bg=self.COLOR_BG)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        columns = ("name", "addr", "type", "value")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings",
                                 height=12, selectmode="none")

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
        self.tree.heading("type", text="类型")
        self.tree.heading("value", text="当前值")
        self.tree.column("name", width=150)
        self.tree.column("addr", width=100)
        self.tree.column("type", width=60)
        self.tree.column("value", width=440)

        scrollbar = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.tag_configure("changed", background=self.COLOR_CHANGED_BG, foreground=self.COLOR_CHANGED)

        # 填充初始数据
        self._changed_tags: dict[str, int] = {}
        for i, it in enumerate(self.monitor.items):
            val_str = self._get_formatted_value(i)
            item_id = self.tree.insert("", tk.END, values=(it["name"], it["addr"], it["data_type"], val_str),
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

        self.root.after(100, self._poll_queue)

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
            lines.append(f"[{timestamp}] 复位触发!")
            self.log_text.insert(tk.END, f"[{timestamp}] ", "info")
            self.log_text.insert(tk.END, f"复位触发!\n", "reset")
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

    def _on_export_log(self):
        """点击导出按钮"""
        log_dir = Path(__file__).parent / "log"
        filepath = export_log(self._log_lines, log_dir)
        if filepath:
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
        self.root.destroy()

    def stop(self):
        self._running = False
        try:
            self.root.after(0, self.root.destroy)
        except Exception:
            pass
