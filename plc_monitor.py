"""
@Project ：Snap7 Server
@File    ：plc_monitor.py
@Author  ：XiName

PLC 内存区域监控器 - 轮询比较快照，检测变化，处理复位规则。
"""

import queue
import threading
import time
from datetime import datetime

from snap7 import Server
from snap7.type import SrvArea

from config import CONFIG_FILE, DATA_TYPE_INFO, load_config, siemens_addr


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
        self._thread: threading.Thread | None = None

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

    # ------------------------------------------------------------------
    # 注册阶段
    # ------------------------------------------------------------------
    def register_from_config(self, items: list[dict], m_size: int = 0, db_size: int = 0,
                             init_values: list[dict] | None = None):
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

        # 初值目标地址也纳入分组，确保对应区域被注册且大小足够
        for init in init_values:
            area, index, dt_info = self._resolve_area(init)
            key = (area, index)
            needed_end = init["byte_offset"] + dt_info["size"]
            groups[key] = max(groups.get(key, 0), needed_end)

        for (area, index) in groups:
            if area == SrvArea.MK and m_size > 0:
                groups[(area, index)] = max(groups[(area, index)], m_size)
            elif area == SrvArea.DB and db_size > 0:
                groups[(area, index)] = max(groups[(area, index)], db_size)

        # Step 3: 注册内存块
        print("\n>>> 注册内存区域...")
        for (area, index), total_size in groups.items():
            area_name = {SrvArea.MK: "M", SrvArea.DB: "V"}.get(area, "?")
            data = bytearray(total_size)
            self.server.register_area(area, index, data)
            self._area_blocks[(area, index)] = data
            self._snapshots[(area, index)] = bytearray(data)
            print(f"  [注册] {area_name}  大小: {total_size} 字节  (内部 index={index})")

        # Step 3.5: 应用启动初值（在保存快照之前，避免启动时触发变化事件）
        if init_values:
            print("\n>>> 应用启动初值...")
            for init in init_values:
                self._apply_init_value(init)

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
            for tgt in rule["targets"]:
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
                "targets": targets,
                "trigger_name": self._trigger_name(trig),
            })

        self._reset_rules = parsed
        if parsed:
            print(f"\n>>> 复位规则: {len(parsed)} 条")
            for r in parsed:
                tgt_names = [t["addr"] for t in r["targets"]]
                print(f"  {r['trigger_name']} == {r['condition']} -> 复位 {', '.join(tgt_names)}")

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

    def _check_reset_rules(self, area: int, index: int):
        """检查当前内存区域是否有复位规则被触发"""
        data = self._area_blocks.get((area, index))
        if data is None:
            return

        for rule in self._reset_rules:
            if rule["area_key"] != area or rule["index"] != index:
                continue

            current_val = rule["dt_info"]["decode"](
                data, rule["byte_offset"], rule["bit_offset"]
            )
            if current_val != rule["condition"]:
                continue

            timestamp = datetime.now().strftime("%m-%d %H:%M:%S.%f")[:-3]
            print(f"[{timestamp}] >>> 复位触发: {rule['trigger_name']} == {rule['condition']}")
            reset_msgs = []
            for tgt in rule["targets"]:
                tgt_data = self._area_blocks.get((tgt["area_key"], tgt["index"]))
                if tgt_data is None:
                    msg = f"X {tgt['addr']}: 目标区域未注册"
                    print(f"     {msg}")
                    reset_msgs.append(msg)
                    continue
                tgt["dt_info"]["encode"](tgt_data, tgt["byte_offset"], tgt["bit_offset"], tgt["value"])
                formatted = tgt["dt_info"]["fmt_val"](tgt["value"])
                msg = f"{tgt['addr']} -> {formatted}"
                print(f"     V {msg}")
                reset_msgs.append(msg)

            rule["dt_info"]["encode"](data, rule["byte_offset"], rule["bit_offset"], 0)
            self_reset_msg = f"{rule['trigger_name']} 自复位 -> 0"
            print(f"     V {self_reset_msg}\n")
            reset_msgs.append(self_reset_msg)

            self._change_queue.put({
                "timestamp": timestamp,
                "area": "RESET",
                "changes": [{
                    "idx": -1,
                    "addr": rule["trigger_name"],
                    "name": f"复位: {rule['trigger_name']}",
                    "old_str": str(rule["condition"]),
                    "new_str": "0",
                }],
                "reset_msgs": reset_msgs,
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
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="PLC-Monitor")
        self._thread.start()
        print(f"\n[监控] 已启动，轮询间隔 {self._interval}s，检测到变化将自动输出。\n")

    def stop(self):
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _poll_loop(self):
        """后台轮询：逐字节比较快照，发现变化后定位受影响的 item 并输出"""
        while self._running:
            time.sleep(self._interval)
            try:
                for (area, index), current in self._area_blocks.items():
                    snapshot = self._snapshots.get((area, index))
                    if snapshot is None:
                        continue

                    changed_offsets: set[int] = set()
                    length = min(len(snapshot), len(current))
                    for i in range(length):
                        if snapshot[i] != current[i]:
                            changed_offsets.add(i)

                    if not changed_offsets:
                        continue

                    affected = []
                    unmapped: set[int] = set(changed_offsets)
                    for it in self._items:
                        if it["area"] == area and it["index"] == index:
                            item_range = set(range(it["byte_offset"], it["byte_offset"] + it["size"]))
                            overlap = changed_offsets & item_range
                            if overlap:
                                affected.append(it)
                                unmapped -= overlap

                    if affected or unmapped:
                        area_label = {SrvArea.MK: "M", SrvArea.DB: "V"}.get(area, "?")
                        timestamp = datetime.now().strftime("%m-%d %H:%M:%S.%f")[:-3]
                        print(f"[{timestamp}] {area_label} 变化检测")
                        changes = []
                        for it in affected:
                            old_val = self._decode_item_from_snapshot(it)
                            new_val = self._decode_item(it)
                            try:
                                item_idx = self._items.index(it)
                            except ValueError:
                                item_idx = -1
                            changes.append({
                                "idx": item_idx,
                                "addr": it["addr"],
                                "name": it["name"],
                                "old_val": old_val,
                                "new_val": new_val,
                                "old_str": it["dt_info"]["fmt_val"](old_val),
                                "new_str": it["dt_info"]["fmt_val"](new_val),
                            })
                            print(f"  |- {it['addr']} ({it['name']}): {changes[-1]['old_str']} -> {changes[-1]['new_str']}")
                        for off in sorted(unmapped):
                            self._print_raw_change(area, off, current)
                        self._change_queue.put({
                            "timestamp": timestamp,
                            "area": area_label,
                            "changes": changes,
                        })

                    self._snapshots[(area, index)] = bytearray(current)
                    self._check_reset_rules(area, index)

                    if affected:
                        self._print_current_values(timestamp)

            except Exception as e:
                print(f"[监控] 轮询异常: {e}")

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------
    def _decode_item(self, it: dict) -> any:
        data = self._area_blocks.get((it["area"], it["index"]))
        if data is None:
            return None
        return it["dt_info"]["decode"](data, it["byte_offset"], it["bit_offset"])

    def _decode_item_from_snapshot(self, it: dict) -> any:
        data = self._snapshots.get((it["area"], it["index"]))
        if data is None:
            return None
        return it["dt_info"]["decode"](data, it["byte_offset"], it["bit_offset"])

    def _print_raw_change(self, area: int, off: int, current: bytearray):
        prefix = "M" if area == SrvArea.MK else "V"
        addr = f"{prefix}B{off}"
        print(f"  |- [未监控] {addr}: 0x{current[off]:02X} ({current[off]})")
