"""
@Project ：Snap7 Server
@File    ：plc_monitor.py
@Author  ：XiName

PLC 内存区域监控器 - 轮询比较快照，检测变化，处理复位规则。
"""

import queue
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from snap7 import Server
from snap7.type import SrvArea

from awl_program import AREA_SIZES, load_awl
from awl_runner import AwlRunner
from config import DATA_TYPE_INFO, other_reset_targets, parse_plc_value, siemens_addr


AWL_AREAS = {"I": (SrvArea.PE, 0), "Q": (SrvArea.PA, 0), "M": (SrvArea.MK, 0), "V": (SrvArea.DB, 1)}
AREA_LABELS = {SrvArea.PE: "I", SrvArea.PA: "Q", SrvArea.MK: "M", SrvArea.DB: "V"}


class PLCMonitor:
    """PLC 内存区域监控器 - 支持按数据类型解析"""

    def __init__(self, server: Server, poll_interval: float = 0.5):
        self.server = server
        self._interval = poll_interval
        self._snapshots: dict = {}            # (area_key, block_index) -> bytearray
        self._items: list[dict] = []          # 解析后的监控项列表
        self._area_blocks: dict = {}          # (area_key, block_index) -> registered data
        self._reset_rules: list[dict] = []    # 复位规则
        self._change_queue: queue.Queue = queue.Queue()  # GUI 用：变化事件队列
        self._running = False
        self._poll_wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._reset_lock = threading.Lock()
        self.awl = AwlRunner(self._locked_awl_area)

    @property
    def items(self) -> list[dict]:
        return self._items

    @property
    def change_queue(self) -> queue.Queue:
        return self._change_queue

    def get_item_value(self, idx: int) -> any:
        """供 GUI 线程读取第 idx 个 item 的当前值"""
        if 0 <= idx < len(self._items):
            return self._decode_item(self._items[idx])
        return None

    def set_item_value(self, idx: int, text: str):
        """将界面输入的值写入监控点位，并唤醒轮询线程。"""
        if not 0 <= idx < len(self._items):
            raise ValueError("监控点位不存在。")
        item = self._items[idx]
        value = parse_plc_value(text, item, "新值")
        with self._locked_area(item["area"], item["index"]) as data:
            item["dt_info"]["encode"](data, item["byte_offset"], item["bit_offset"], value)
        self._poll_wake.set()

    @contextmanager
    def _locked_area(self, area: SrvArea, index: int):
        self.server.lock_area(area, index)
        try:
            yield self._area_blocks[(area, index)]
        finally:
            self.server.unlock_area(area, index)

    def _locked_awl_area(self, area):
        return self._locked_area(*AWL_AREAS[area])

    def load_awl(self, path):
        program = load_awl(path)
        with self._reset_lock:
            self.awl.load(program)

    # ------------------------------------------------------------------
    # 注册阶段
    # ------------------------------------------------------------------
    def register_from_config(self, items: list[dict], m_size: int = 0, db_size: int = 0,
                             init_values: list[dict] | None = None,
                             reset_rules: list[dict] | None = None):
        """根据配置项自动计算所需内存块，注册并保存初始快照。"""
        init_values = init_values or []

        # Step 1: 为每个 item 计算它覆盖的字节范围，并生成西门子地址标签
        processed = []
        for item in items:
            dt_info = DATA_TYPE_INFO[item["data_type"].upper()]
            byte_off = item["byte_offset"]
            size = dt_info["size"]
            bit_off = item.get("bit_offset", 0)
            dt = item["data_type"].upper()

            if item["area"].upper() == "M":
                area = SrvArea.MK
                index = 0
                addr = siemens_addr("M", 0, byte_off, bit_off, dt)
            else:
                area = SrvArea.DB
                index = item["db_number"]
                addr = siemens_addr("V", item["db_number"], byte_off, bit_off, dt)

            processed.append({
                "name": item["name"],
                "area": area,
                "index": index,
                "byte_offset": byte_off,
                "bit_offset": bit_off,
                "size": size,
                "data_type": dt,
                "dt_info": dt_info,
                "addr": addr,
            })

        self._items = processed

        # Step 2: 按 (area, index) 分组，取 items 需求和配置最小值中的较大者
        groups: dict[tuple, int] = {}
        for it in processed:
            key = (it["area"], it["index"])
            needed_end = it["byte_offset"] + it["size"]
            groups[key] = max(groups.get(key, 0), needed_end)

        # 启动初值和复位规则所需的区域独立于监控列表。
        addresses = init_values.copy()
        for rule in reset_rules or []:
            addresses.append(rule["trigger"])
            addresses.extend(rule.get("targets", []))
        for item in addresses:
            area, index, dt_info = self._resolve_area(item)
            key = (area, index)
            needed_end = item["byte_offset"] + dt_info["size"]
            groups[key] = max(groups.get(key, 0), needed_end)

        # Fixed process images allow importing AWL while Snap7 clients stay connected.
        for name, key in AWL_AREAS.items():
            groups[key] = max(groups.get(key, 0), AREA_SIZES[name])

        for (area, index) in groups:
            if area == SrvArea.MK and m_size > 0:
                groups[(area, index)] = max(groups[(area, index)], m_size)
            elif area == SrvArea.DB and db_size > 0:
                groups[(area, index)] = max(groups[(area, index)], db_size)

        # Step 3: 注册内存块
        print("\n>>> 注册内存区域...")
        for (area, index), total_size in groups.items():
            area_name = AREA_LABELS[area]
            data = bytearray(total_size)
            self.server.register_area(area, index, data)
            self._area_blocks[(area, index)] = data
            print(f"  [注册] {area_name}  大小: {total_size} 字节  (内部 index={index})")

        # Step 3.5: 应用启动初值（在保存快照之前，避免启动时触发变化事件）
        if init_values:
            print("\n>>> 应用启动初值...")
            for init in init_values:
                self._apply_init_value(init)
        self._snapshots = {key: bytearray(data) for key, data in self._area_blocks.items()}

        # Step 4: 显示初始值
        self._print_initial_values()

    def _apply_init_value(self, init: dict):
        """将配置的启动初值写入已注册的内存块"""
        area_key, index, dt_info = self._resolve_area(init)
        data = self._area_blocks[(area_key, index)]
        addr = siemens_addr(init["area"].upper(), init.get("db_number", 0),
                            init["byte_offset"], init.get("bit_offset", 0),
                            init["data_type"].upper())
        value = init.get("value", 0)
        dt_info["encode"](data, init["byte_offset"], init.get("bit_offset", 0), value)
        print(f"  [初值] {addr} = {dt_info['fmt_val'](value)}")

    def setup_reset_rules(self, rules: list[dict]):
        """解析复位规则，转换为内部结构。"""
        parsed = []
        for rule in rules:
            trig = rule["trigger"]
            trig_area_key, trig_index, trig_dt_info = self._resolve_area(trig)

            targets = []
            for tgt in other_reset_targets(rule):
                tgt_area_key, tgt_index, tgt_dt_info = self._resolve_area(tgt)
                targets.append({
                    "area_key": tgt_area_key,
                    "index": tgt_index,
                    "byte_offset": tgt["byte_offset"],
                    "bit_offset": tgt.get("bit_offset", 0),
                    "data_type": tgt["data_type"].upper(),
                    "dt_info": tgt_dt_info,
                    "value": tgt.get("value", 0),
                    "addr": siemens_addr(tgt["area"].upper(), tgt.get("db_number", 0),
                                         tgt["byte_offset"], tgt.get("bit_offset", 0),
                                         tgt["data_type"].upper()),
                })

            parsed.append({
                "area_key": trig_area_key,
                "index": trig_index,
                "byte_offset": trig["byte_offset"],
                "bit_offset": trig.get("bit_offset", 0),
                "data_type": trig["data_type"].upper(),
                "dt_info": trig_dt_info,
                "condition": rule.get("condition", 1),
                "self_reset": rule.get("self_reset", True),
                "reset_delay_ms": rule.get("self_reset_delay_ms", 0),
                "reset_due_ns": None,
                "targets": targets,
                "trigger_name": self._trigger_name(trig),
            })

        self._reset_rules = parsed
        if parsed:
            print(f"\n>>> 复位规则: {len(parsed)} 条")
            for r in parsed:
                actions = [f"写入 {t['addr']}" for t in r["targets"]]
                if r["self_reset"]:
                    actions.append(f"触发点清零（延时 {r['reset_delay_ms']} ms）")
                summary = ", ".join(actions) or "无复位动作"
                print(f"  {r['trigger_name']} == {r['condition']} -> {summary}")

    def _resolve_area(self, item: dict) -> tuple:
        """将配置中的 area 字符串解析为 (SrvArea, index, dt_info)"""
        dt_info = DATA_TYPE_INFO[item["data_type"].upper()]
        if item["area"].upper() == "M":
            return SrvArea.MK, 0, dt_info
        else:
            return SrvArea.DB, item["db_number"], dt_info

    def _trigger_name(self, trig: dict) -> str:
        """生成触发器的可读名称"""
        return siemens_addr(
            trig["area"].upper(),
            trig.get("db_number", 0),
            trig["byte_offset"],
            trig.get("bit_offset", 0),
            trig["data_type"].upper(),
        )

    def _check_reset_rules(self, area: int, index: int, snapshot: bytearray):
        """检查当前内存区域是否有复位规则被触发"""
        data = self._area_blocks.get((area, index))
        if data is None:
            return

        for rule in self._reset_rules:
            if rule["area_key"] != area or rule["index"] != index:
                continue

            decode = rule["dt_info"]["decode"]
            offset = rule["byte_offset"]
            bit_offset = rule["bit_offset"]
            current_val = decode(data, offset, bit_offset)
            if current_val != rule["condition"]:
                rule["reset_due_ns"] = None
                continue

            delay_ms = rule["reset_delay_ms"]
            if not rule["self_reset"] or delay_ms:
                # 等待期间或关闭自复位时，每次达到触发值只执行一次。
                if decode(snapshot, offset, bit_offset) == current_val:
                    continue
            if not rule["self_reset"] and not rule["targets"]:
                continue

            timestamp = datetime.now().strftime("%m-%d %H:%M:%S.%f")[:-3]
            print(f"[{timestamp}] >>> 复位触发: {rule['trigger_name']} == {rule['condition']}")
            reset_msgs = []
            for tgt in rule["targets"]:
                target_key = (tgt["area_key"], tgt["index"])
                if target_key not in self._area_blocks:
                    msg = f"X {tgt['addr']}: 目标区域未注册"
                    print(f"     {msg}")
                    reset_msgs.append(msg)
                    continue
                with self._locked_area(*target_key) as tgt_data:
                    tgt["dt_info"]["encode"](tgt_data, tgt["byte_offset"], tgt["bit_offset"], tgt["value"])
                formatted = tgt["dt_info"]["fmt_val"](tgt["value"])
                msg = f"{tgt['addr']} -> {formatted}"
                print(f"     V {msg}")
                reset_msgs.append(msg)

            if rule["self_reset"]:
                if delay_ms:
                    rule["reset_due_ns"] = time.monotonic_ns() + delay_ms * 1_000_000
                    msg = f"{rule['trigger_name']} 将在 {delay_ms} ms 后自复位"
                else:
                    with self._locked_area(area, index) as trigger_data:
                        msg = self._clear_trigger(rule, trigger_data)
                print(f"     V {msg}")
                reset_msgs.append(msg)

            self._queue_reset_log(timestamp, "复位触发!", reset_msgs)

    def _clear_trigger(self, rule: dict, data: bytearray) -> str:
        rule["dt_info"]["encode"](data, rule["byte_offset"], rule["bit_offset"], 0)
        return f"{rule['trigger_name']} 自复位 -> 0"

    def _check_delayed_resets(self):
        now_ns = time.monotonic_ns()
        for rule in self._reset_rules:
            due_ns = rule["reset_due_ns"]
            if due_ns is None or now_ns < due_ns:
                continue
            rule["reset_due_ns"] = None
            area, index = rule["area_key"], rule["index"]
            with self._locked_area(area, index) as data:
                current_val = rule["dt_info"]["decode"](data, rule["byte_offset"], rule["bit_offset"])
                if current_val != rule["condition"]:
                    continue
                msg = self._clear_trigger(rule, data)
            timestamp = datetime.now().strftime("%m-%d %H:%M:%S.%f")[:-3]
            print(f"[{timestamp}] >>> {msg}")
            self._queue_reset_log(timestamp, "触发点自复位", [msg])

    def _queue_reset_log(self, timestamp: str, title: str, messages: list[str]):
        self._change_queue.put({
            "timestamp": timestamp,
            "area": "RESET",
            "reset_title": title,
            "reset_msgs": messages,
        })

    def _print_initial_values(self):
        """启动时打印每个监控项的初始值"""
        print("\n>>> 监控项初始值:")
        self._print_values_table("初始值")

    def _print_values_table(self, label: str):
        """打印所有监控项的当前值表格"""
        print(f"  {'名称':<14} {'地址':<14} {'类型':<6} {label}")
        print(f"  {'-'*14} {'-'*14} {'-'*6} {'-'*20}")
        for it in self._items:
            value = self._decode_item(it)
            print(f"  {it['name']:<14} {it['addr']:<14} {it['data_type']:<6} {it['dt_info']['fmt_val'](value)}")

    def _print_current_values(self, timestamp: str):
        """有变化时打印全部监控项当前值"""
        print(f"\n[{timestamp}] --- 全部监控变量 ---")
        self._print_values_table("当前值")

    # ------------------------------------------------------------------
    # 监控循环
    # ------------------------------------------------------------------
    def start(self):
        for rule in self._reset_rules:
            rule["reset_due_ns"] = None
        self._poll_wake.clear()
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="PLC-Monitor")
        self._thread.start()
        self.awl.start()
        print(f"\n[监控] 已启动，轮询间隔 {self._interval}s，检测到变化将自动输出。\n")

    def stop(self):
        self.awl.close()
        self._running = False
        self._poll_wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _poll_loop(self):
        """后台轮询：逐字节比较快照，发现变化后定位受影响的 item 并输出"""
        while self._running:
            self._poll_wake.wait(self._interval)
            self._poll_wake.clear()
            if not self._running:
                break
            try:
                with self._reset_lock:
                    if not self.awl.loaded:
                        self._check_delayed_resets()
                for area, index in self._area_blocks:
                    if area in (SrvArea.PE, SrvArea.PA):
                        continue
                    snapshot = self._snapshots.get((area, index))
                    if snapshot is None:
                        continue

                    with self._locked_area(area, index) as current:
                        sampled = current.copy()
                    changed_offsets = {i for i, (old, new) in enumerate(zip(snapshot, sampled))
                                       if old != new}

                    if not changed_offsets:
                        continue

                    changes = []
                    unmapped: set[int] = set(changed_offsets)
                    for item_idx, it in enumerate(self._items):
                        if it["area"] != area or it["index"] != index:
                            continue
                        offset = it["byte_offset"]
                        overlap = changed_offsets.intersection(range(offset, offset + it["size"]))
                        if not overlap:
                            continue
                        unmapped -= overlap

                        decode = it["dt_info"]["decode"]
                        old_val = decode(snapshot, offset, it["bit_offset"])
                        new_val = decode(sampled, offset, it["bit_offset"])
                        if old_val == new_val:
                            continue
                        changes.append({
                            "idx": item_idx,
                            "addr": it["addr"],
                            "name": it["name"],
                            "old_val": old_val,
                            "new_val": new_val,
                            "old_str": it["dt_info"]["fmt_val"](old_val),
                            "new_str": it["dt_info"]["fmt_val"](new_val),
                        })

                    if self.awl.loaded and (area, index) in AWL_AREAS.values():
                        unmapped.clear()
                    if changes or unmapped:
                        area_label = AREA_LABELS[area]
                        timestamp = datetime.now().strftime("%m-%d %H:%M:%S.%f")[:-3]
                        print(f"[{timestamp}] {area_label} 变化检测")
                        for change in changes:
                            print(f"  |- {change['addr']} ({change['name']}): "
                                  f"{change['old_str']} -> {change['new_str']}")
                        for off in sorted(unmapped):
                            self._print_raw_change(area, off, sampled)

                    if changes:
                        self._change_queue.put({
                            "timestamp": timestamp,
                            "area": area_label,
                            "changes": changes,
                        })

                    self._snapshots[(area, index)] = sampled
                    with self._reset_lock:
                        if not self.awl.loaded:
                            self._check_reset_rules(area, index, snapshot)

                    if changes:
                        self._print_current_values(timestamp)

            except Exception as e:
                print(f"[监控] 轮询异常: {e}")

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------
    def _decode_item(self, it: dict) -> any:
        key = (it["area"], it["index"])
        if key not in self._area_blocks:
            return None
        with self._locked_area(*key) as data:
            return it["dt_info"]["decode"](data, it["byte_offset"], it["bit_offset"])

    def _print_raw_change(self, area: int, off: int, current: bytearray):
        prefix = "M" if area == SrvArea.MK else "V"
        addr = f"{prefix}B{off}"
        print(f"  |- [未监控] {addr}: 0x{current[off]:02X} ({current[off]})")
