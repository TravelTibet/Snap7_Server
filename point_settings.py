"""监控点位、启动初值和自动复位设置窗口。"""

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from snap7.type import SrvArea

from config import (
    DATA_TYPE_INFO,
    is_trigger_clear,
    monitor_item_from_address,
    normalize_reset_rule,
    other_reset_targets,
    parse_plc_value,
    parse_siemens_address,
    save_initial_values,
    save_monitor_items,
    save_reset_rules,
    siemens_addr,
    validate_self_reset_delay,
)
from plc_monitor import PLCMonitor


def _item_address(item: dict) -> str:
    return siemens_addr(item["area"].upper(), item.get("db_number", 0),
                        item["byte_offset"], item.get("bit_offset", 0), item["data_type"].upper())


def _address_with_db(item: dict) -> str:
    address = _item_address(item)
    if item["area"].upper() == "V":
        return f"{address} (DB {item['db_number']})"
    return address


def _merge_address(original: dict, edited: dict) -> dict:
    result = original.copy()
    result.pop("db_number", None)
    result.pop("bit_offset", None)
    return result | edited


def _dialog_buttons(dialog, confirm_text: str, hint: str = ""):
    footer = ttk.Frame(dialog, padding=(8, 0, 8, 8))
    footer.pack(fill=tk.X)
    if hint:
        ttk.Label(footer, text=hint).pack(side=tk.LEFT)
    ttk.Button(footer, text="取消", command=dialog.cancel).pack(side=tk.RIGHT)
    ttk.Button(footer, text=confirm_text, command=dialog.ok).pack(side=tk.RIGHT, padx=6)
    dialog.bind("<Escape>", dialog.cancel)


class _EditableRows(ttk.Frame):
    """列表编辑器，改动保留在窗口中，直到上层窗口确认。"""

    def __init__(self, master, records, columns, row_values, edit_row, height=10):
        super().__init__(master)
        self.records = records.copy()
        self.row_values = row_values
        self.edit_row = edit_row

        table = ttk.Frame(self)
        table.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(table, columns=tuple(column[0] for column in columns),
                                 show="headings", selectmode="browse", height=height)
        for column, title, width in columns:
            self.tree.heading(column, text=title)
            self.tree.column(column, width=width)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(table, orient=tk.VERTICAL, command=self.tree.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.configure(yscrollcommand=scrollbar.set)

        actions = ttk.Frame(self)
        actions.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(actions, text="新增", command=self._add).pack(side=tk.LEFT)
        self.edit_button = ttk.Button(actions, text="编辑", command=self._edit)
        self.edit_button.pack(side=tk.LEFT, padx=6)
        self.remove_button = ttk.Button(actions, text="删除", command=self._remove)
        self.remove_button.pack(side=tk.LEFT)

        self.tree.bind("<<TreeviewSelect>>", self._update_buttons)
        self.tree.bind("<Double-1>", self._on_double_click)
        self._refresh()

    def _refresh(self, selected=None):
        self.tree.delete(*self.tree.get_children())
        for index, record in enumerate(self.records):
            self.tree.insert("", tk.END, iid=str(index), values=self.row_values(record))
        if selected is not None:
            row = str(selected)
            self.tree.selection_set(row)
            self.tree.focus(row)
            self.tree.see(row)
        self._update_buttons()

    def _update_buttons(self, event=None):
        state = tk.NORMAL if self.tree.selection() else tk.DISABLED
        self.edit_button.configure(state=state)
        self.remove_button.configure(state=state)

    def _open_editor(self, record):
        parent = self.winfo_toplevel()
        result = self.edit_row(parent, record)
        parent.grab_set()
        return result

    def _add(self):
        record = self._open_editor(None)
        if record is not None:
            self.records.append(record)
            self._refresh(len(self.records) - 1)

    def _on_double_click(self, event):
        if self.tree.identify_row(event.y):
            self._edit()

    def _edit(self):
        selection = self.tree.selection()
        if selection:
            index = int(selection[0])
            record = self._open_editor(self.records[index])
            if record is not None:
                self.records[index] = record
                self._refresh(index)

    def _remove(self):
        selection = self.tree.selection()
        if selection:
            index = int(selection[0])
            del self.records[index]
            self._refresh(min(index, len(self.records) - 1) if self.records else None)


class _ConfigListDialog(simpledialog.Dialog):
    def __init__(self, parent: tk.Misc, path: Path, records: list[dict]):
        self.path = path
        self.original_records = records
        super().__init__(parent, title=self.dialog_title)

    def body(self, master):
        self.resizable(False, False)
        self.rows = _EditableRows(master, self.original_records, self.columns, self.row_values, self.edit_row)
        self.rows.pack(fill=tk.BOTH, expand=True)
        return self.rows.tree

    def buttonbox(self):
        _dialog_buttons(self, "保存", "保存后，重新启动程序生效。")

    def validate(self):
        if self.rows.records == self.original_records:
            return True
        try:
            self.save_records(self.path, self.rows.records, self.original_records)
        except (OSError, ValueError) as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return False
        self.result = True
        return True


class PointSettingsDialog(_ConfigListDialog):
    dialog_title = "监控点位设置"
    columns = (("name", "名称", 240), ("address", "西门子地址", 140), ("db", "DB 编号", 90))
    save_records = staticmethod(save_monitor_items)

    @staticmethod
    def row_values(item):
        db = item["db_number"] if item["area"].upper() == "V" else ""
        return item["name"], _item_address(item), db

    @staticmethod
    def edit_row(parent, item):
        return _PointDialog(parent, item).result


class PointValueDialog(simpledialog.Dialog):
    """写入运行中的模拟 PLC 点位。"""

    def __init__(self, parent: tk.Misc, monitor: PLCMonitor, index: int):
        self.monitor = monitor
        self.index = index
        super().__init__(parent, title="修改当前值")

    def body(self, master):
        self.resizable(False, False)
        item = self.monitor.items[self.index]
        address = item["addr"]
        if item["area"] == SrvArea.DB:
            address += f" (DB {item['index']})"
        ttk.Label(master, text=f"{item['name']} · {address} · {item['data_type']}",
                  wraplength=320).grid(row=0, column=0, columnspan=2, sticky=tk.W, padx=4, pady=4)

        current = self.monitor.get_item_value(self.index)
        self.value = tk.StringVar(self, value="" if current is None else str(int(current)))
        entry = _AddressFields.add_entry(master, 1, "新值", self.value)
        entry.selection_range(0, tk.END)
        ttk.Label(master, text="数值支持十进制和 0x 开头的十六进制。",
                  wraplength=320).grid(row=2, column=0, columnspan=2, sticky=tk.W, padx=4, pady=4)
        return entry

    def buttonbox(self):
        _dialog_buttons(self, "写入")
        self.bind("<Return>", self.ok)

    def validate(self):
        try:
            self.monitor.set_item_value(self.index, self.value.get())
        except (ValueError, RuntimeError) as exc:
            messagebox.showerror("写入失败", str(exc), parent=self)
            return False
        return True


class InitialValueSettingsDialog(_ConfigListDialog):
    dialog_title = "启动初值设置"
    columns = (("address", "西门子地址", 170), ("type", "类型", 80), ("value", "初值", 240))
    save_records = staticmethod(save_initial_values)

    @staticmethod
    def row_values(item):
        data_type = item["data_type"].upper()
        value = DATA_TYPE_INFO[data_type]["fmt_val"](item.get("value", 0))
        return _address_with_db(item), data_type, value

    @staticmethod
    def edit_row(parent, item):
        return _PointDialog(parent, item, subject="启动初值", value_label="初值").result


class ResetSettingsDialog(_ConfigListDialog):
    dialog_title = "自动复位设置"
    columns = (("trigger", "触发地址", 170), ("condition", "触发值", 100),
               ("targets", "复位动作", 280))
    save_records = staticmethod(save_reset_rules)

    @staticmethod
    def row_values(rule):
        count = len(other_reset_targets(rule))
        actions = []
        if rule.get("self_reset", True):
            delay = rule.get("self_reset_delay_ms", 0)
            actions.append(f"触发点延时 {delay} ms 清零" if delay else "触发点清零")
        if count:
            actions.append(f"{count} 个写入目标")
        summary = " + ".join(actions) or "无复位动作"
        return _address_with_db(rule["trigger"]), int(rule.get("condition", 1)), summary

    @staticmethod
    def edit_row(parent, rule):
        return _ResetRuleDialog(parent, rule).result

    def validate(self):
        self.rows.records = [normalize_reset_rule(rule) for rule in self.rows.records]
        return super().validate()


class _AddressFields:
    """监控点位、启动初值、触发点和复位目标共用的地址输入。"""

    def __init__(self, master, item, start_row=0):
        self.address = tk.StringVar(master, value=_item_address(item) if item else "")
        self.db = tk.StringVar(master, value=str(item.get("db_number", 1)))
        self.address_entry = self.add_entry(master, start_row, "西门子地址", self.address)
        self.db_entry = self.add_entry(master, start_row + 1, "DB 编号", self.db)
        self.address.trace_add("write", self._update_db_state)
        self._update_db_state()

    @staticmethod
    def add_entry(master, row, label, value):
        ttk.Label(master, text=label).grid(row=row, column=0, sticky=tk.W, padx=(4, 12), pady=4)
        entry = ttk.Entry(master, textvariable=value, width=28)
        entry.grid(row=row, column=1, sticky=tk.EW, pady=4)
        return entry

    def _update_db_state(self, *args):
        is_v_area = self.address.get().strip().upper().startswith("V")
        self.db_entry.configure(state=tk.NORMAL if is_v_area else tk.DISABLED)


class _PointDialog(simpledialog.Dialog):
    def __init__(self, parent, item=None, *, subject="点位", value_label=None, trigger=None):
        self.item = item or {}
        self.value_label = value_label
        self.trigger = trigger
        action = "编辑" if item is not None else "新增"
        super().__init__(parent, title=f"{action}{subject}")

    def body(self, master):
        self.resizable(False, False)
        self.fields = _AddressFields(master, self.item, start_row=0 if self.value_label else 1)
        hint = "例如 M0.4、MB1、VW2、VD150。V 区默认使用 DB 1。"
        if self.value_label:
            self.value = tk.StringVar(self, value=str(int(self.item.get("value", 0))))
            self.fields.add_entry(master, 2, self.value_label, self.value)
            focus = self.fields.address_entry
            hint += "\n数值支持十进制和 0x 开头的十六进制。"
        else:
            self.name = tk.StringVar(self, value=self.item.get("name", ""))
            focus = self.fields.add_entry(master, 0, "名称", self.name)
        ttk.Label(master, text=hint, wraplength=290).grid(
            row=3, column=0, columnspan=2, sticky=tk.W, padx=4, pady=4)
        return focus

    def buttonbox(self):
        _dialog_buttons(self, "确定")
        self.bind("<Return>", self.ok)

    def validate(self):
        address = self.fields.address.get()
        db = self.fields.db.get()
        try:
            if self.value_label:
                edited = parse_siemens_address(address, db)
                edited["value"] = parse_plc_value(self.value.get(), edited, self.value_label)
                if self.trigger is not None and is_trigger_clear(self.trigger, edited):
                    raise ValueError("触发点会自动清零，请在此处填写其他复位目标。")
            else:
                edited = monitor_item_from_address(self.name.get(), address, db)
        except ValueError as exc:
            messagebox.showerror("点位无效", str(exc), parent=self)
            return False
        self.result = _merge_address(self.item, edited)
        return True


class _ResetRuleDialog(simpledialog.Dialog):
    def __init__(self, parent, rule=None):
        self.rule = rule or {}
        super().__init__(parent, title="编辑自动复位规则" if rule is not None else "新增自动复位规则")

    def body(self, master):
        self.resizable(False, False)
        trigger_frame = ttk.LabelFrame(master, text="触发条件", padding=8)
        trigger_frame.pack(fill=tk.X)
        self.fields = _AddressFields(trigger_frame, self.rule.get("trigger", {}))
        self.condition = tk.StringVar(self, value=str(int(self.rule.get("condition", 1))))
        self.fields.add_entry(trigger_frame, 2, "触发值", self.condition)
        ttk.Label(trigger_frame, text="地址示例 M5.2、VW10。值支持十进制或 0x 十六进制。").grid(
            row=3, column=0, columnspan=2, sticky=tk.W, padx=4, pady=4)

        self_reset_frame = ttk.LabelFrame(master, text="触发点自动复位", padding=8)
        self_reset_frame.pack(fill=tk.X, pady=(8, 0))
        self.self_reset = tk.BooleanVar(self, value=self.rule.get("self_reset", True))
        self.reset_delay = tk.StringVar(self, value=str(self.rule.get("self_reset_delay_ms", 0)))
        ttk.Checkbutton(self_reset_frame, text="触发后清零", variable=self.self_reset).grid(
            row=0, column=0, columnspan=2, sticky=tk.W, padx=4)
        self.delay_entry = self.fields.add_entry(self_reset_frame, 1, "延时（毫秒）", self.reset_delay)
        ttk.Label(self_reset_frame, text="0 表示立即清零。其他目标在触发时写入。").grid(
            row=2, column=0, columnspan=2, sticky=tk.W, padx=4, pady=4)
        self.self_reset.trace_add("write", self._update_delay_state)
        self._update_delay_state()

        targets_frame = ttk.LabelFrame(master, text="写入目标（可选）", padding=8)
        targets_frame.pack(fill=tk.BOTH, expand=True, pady=(8, 0))
        self.targets = _EditableRows(
            targets_frame, other_reset_targets(self.rule),
            (("address", "西门子地址", 210), ("value", "写入值", 150)),
            self._target_values, self._edit_target, height=5)
        self.targets.pack(fill=tk.BOTH, expand=True)
        return self.fields.address_entry

    def _update_delay_state(self, *args):
        self.delay_entry.configure(state=tk.NORMAL if self.self_reset.get() else tk.DISABLED)

    @staticmethod
    def _target_values(target):
        return _address_with_db(target), int(target.get("value", 0))

    def _edit_target(self, parent, target):
        trigger = None
        if self.self_reset.get():
            try:
                trigger = parse_siemens_address(self.fields.address.get(), self.fields.db.get())
            except ValueError:
                pass
        return _PointDialog(parent, target, subject="复位目标", value_label="写入值", trigger=trigger).result

    def buttonbox(self):
        _dialog_buttons(self, "确定")

    def validate(self):
        try:
            trigger = parse_siemens_address(self.fields.address.get(), self.fields.db.get())
            condition = parse_plc_value(self.condition.get(), trigger, "触发值")
        except ValueError as exc:
            messagebox.showerror("触发条件无效", str(exc), parent=self)
            return False
        self_reset = self.self_reset.get()
        delay = self.rule.get("self_reset_delay_ms", 0)
        if self_reset:
            try:
                delay = int(self.reset_delay.get(), 10)
                validate_self_reset_delay(delay)
            except ValueError:
                messagebox.showerror("自复位延时无效", "请输入非负整数，单位为毫秒。", parent=self)
                self.delay_entry.focus_set()
                return False
        self.result = normalize_reset_rule(self.rule | {
            "trigger": _merge_address(self.rule.get("trigger", {}), trigger),
            "condition": condition,
            "self_reset": self_reset,
            "self_reset_delay_ms": delay,
            "targets": self.targets.records,
        })
        return True
