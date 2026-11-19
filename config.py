"""
@Project ：Snap7 Server
@File    ：config.py
@Author  ：XiName

配置加载、数据类型定义、西门子寻址辅助函数。
遵循西门子 S7-200 寻址规范：
  Bit   : V0.0 / M0.0   (字节偏移.位偏移)
  Byte  : VB1  / MB1     (1 字节)
  Word  : VW2  / MW2     (2 字节: VB2+VB3)
  DWord : VD4  / MD4     (4 字节: VW4+VW6)
"""

import json
import re
import struct
import sys
import tempfile
from pathlib import Path

# ============================================================
# 配置文件路径（兼容 PyInstaller 打包）
# ============================================================
if getattr(sys, 'frozen', False):
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).parent

CONFIG_FILE = BASE_DIR / "monitor_config.json"

# ============================================================
# 数据类型定义：每种类型的 字节数 + decode/encode + 格式化
# S7 协议使用 Big-Endian 字节序
# ============================================================


def _write_bit(data: bytearray, byte_off: int, bit_off: int, val: int):
    """将 bit 写入 bytearray"""
    if val:
        data[byte_off] |= (1 << bit_off)
    else:
        data[byte_off] &= ~(1 << bit_off)


def _write_uint(data: bytearray, byte_off: int, size: int, val: int):
    """将无符号整数以 Big-Endian 写入 bytearray"""
    packed = val.to_bytes(size, "big")
    data[byte_off:byte_off + size] = packed


DATA_TYPE_INFO = {
    "BIT": {
        "size": 1,
        "bits": 1,
        "decode": lambda data, byte_off, bit_off: bool((data[byte_off] >> bit_off) & 1),
        "encode": lambda data, byte_off, bit_off, val: _write_bit(data, byte_off, bit_off, val),
        "fmt_val": lambda v: "1" if v else "0",
    },
    "BYTE": {
        "size": 1,
        "bits": 8,
        "decode": lambda data, byte_off, bit_off: data[byte_off],
        "encode": lambda data, byte_off, bit_off, val: _write_uint(data, byte_off, 1, val),
        "fmt_val": lambda v: f"0x{v:02X} ({v})",
    },
    "WORD": {
        "size": 2,
        "bits": 16,
        "decode": lambda data, byte_off, bit_off: struct.unpack(">H", data[byte_off:byte_off + 2])[0],
        "encode": lambda data, byte_off, bit_off, val: _write_uint(data, byte_off, 2, val),
        "fmt_val": lambda v: f"0x{v:04X} ({v})",
    },
    "DWORD": {
        "size": 4,
        "bits": 32,
        "decode": lambda data, byte_off, bit_off: struct.unpack(">I", data[byte_off:byte_off + 4])[0],
        "encode": lambda data, byte_off, bit_off, val: _write_uint(data, byte_off, 4, val),
        "fmt_val": lambda v: f"0x{v:08X} ({v})",
    },
}


def siemens_addr(area: str, db_num: int, byte_off: int, bit_off: int, data_type: str) -> str:
    """生成西门子风格的地址字符串。

    M区:  M0.0 / MB0 / MW0 / MD0
    V区:  V0.0 / VB0 / VW0 / VD0
    """
    if area == "M":
        if data_type == "BIT":
            return f"M{byte_off}.{bit_off}"
        prefixes = {"BYTE": "MB", "WORD": "MW", "DWORD": "MD"}
        return f"{prefixes.get(data_type, 'M?')}{byte_off}"
    else:  # V
        if data_type == "BIT":
            return f"V{byte_off}.{bit_off}"
        prefixes = {"BYTE": "VB", "WORD": "VW", "DWORD": "VD"}
        return f"{prefixes.get(data_type, 'V?')}{byte_off}"


def parse_siemens_address(address: str, db_number: str) -> dict:
    """将西门子地址转换为监控点位或复位规则使用的字段。"""
    address = address.strip().upper()
    bit = re.fullmatch(r"([MV])([0-9]+)\.([0-9]+)", address)
    sized = re.fullmatch(r"([MV])([BWD])([0-9]+)", address)
    if bit:
        area, byte_offset, bit_offset = bit.groups()
        item = {"bit_offset": int(bit_offset), "data_type": "BIT"}
    elif sized:
        area, prefix, byte_offset = sized.groups()
        item = {"data_type": {"B": "BYTE", "W": "WORD", "D": "DWORD"}[prefix]}
    else:
        raise ValueError("请输入西门子地址，例如 M0.4、MB1、VW2 或 VD150。")

    item.update(area=area, byte_offset=int(byte_offset))
    if area == "V":
        if not re.fullmatch(r"[0-9]+", db_number.strip()):
            raise ValueError("V 区的 DB 编号必须是 0 到 65535 之间的整数。")
        item["db_number"] = int(db_number)

    _validate_address(item)
    return item


def monitor_item_from_address(name: str, address: str, db_number: str) -> dict:
    name = name.strip()
    if not name:
        raise ValueError("请输入点位名称。")
    return {"name": name, **parse_siemens_address(address, db_number)}


def parse_plc_value(text: str, address: dict, label: str) -> int:
    text = text.strip()
    base = 16 if text.lower().startswith("0x") else 10
    try:
        value = int(text, base)
    except ValueError:
        raise ValueError(f"{label}必须是十进制整数或以 0x 开头的十六进制整数。") from None
    _validate_plc_value(value, address, label)
    return value


def _validate_monitor_item(item: dict):
    if not isinstance(item, dict) or not isinstance(item.get("name"), str):
        raise ValueError("每个监控点位都需要一个字符串名称。")
    _validate_address(item)


def _validate_address(item: dict, *, require_bit_offset: bool = True):
    if not isinstance(item, dict):
        raise ValueError("点位地址配置必须是 JSON 对象。")
    area = item.get("area")
    if not isinstance(area, str) or area.upper() not in ("M", "V"):
        raise ValueError(f"无效的 area '{item.get('area')}'，只支持 M 或 V。")
    if area.upper() == "V":
        db_number = item.get("db_number")
        if type(db_number) is not int or not 0 <= db_number <= 65535:
            raise ValueError("V 区的 DB 编号必须是 0 到 65535 之间的整数。")

    dt = item.get("data_type")
    if not isinstance(dt, str) or dt.upper() not in DATA_TYPE_INFO:
        raise ValueError(f"不支持的数据类型 '{dt}'。")
    dt = dt.upper()

    byte_offset = item.get("byte_offset")
    # S7 地址以 bit 为单位，占 24 位，单块最多可寻址 2 MiB。
    max_offset = (1 << 21) - DATA_TYPE_INFO[dt]["size"]
    if type(byte_offset) is not int or not 0 <= byte_offset <= max_offset:
        raise ValueError(f"{dt} 的字节偏移必须是 0 到 {max_offset} 之间的整数。")

    bit_offset = item.get("bit_offset", None if dt == "BIT" and require_bit_offset else 0)
    if type(bit_offset) is not int or not 0 <= bit_offset <= 7:
        raise ValueError("位偏移必须是 0 到 7 之间的整数。")


def _validate_plc_value(value: int, address: dict, label: str):
    data_type = address["data_type"].upper()
    limit = (1 << DATA_TYPE_INFO[data_type]["bits"]) - 1
    if not isinstance(value, int) or not 0 <= value <= limit:
        raise ValueError(f"{data_type} 的{label}必须是 0 到 {limit} 之间的整数。")


def _validate_reset_rule(rule: dict):
    if not isinstance(rule, dict) or not rule.get("trigger"):
        raise ValueError("每条复位规则都需要一个触发点。")
    trigger = rule["trigger"]
    _validate_address(trigger, require_bit_offset=False)
    condition = rule.get("condition", 1)
    if isinstance(condition, float) and condition.is_integer():
        condition = int(condition)
    _validate_plc_value(condition, trigger, "触发值")
    if not isinstance(rule.get("self_reset", True), bool):
        raise ValueError("触发点自动复位必须设置为 true 或 false。")
    validate_self_reset_delay(rule.get("self_reset_delay_ms", 0))

    targets = rule.get("targets", [])
    if not isinstance(targets, list):
        raise ValueError("复位目标必须是列表。")
    for target in targets:
        _validate_address(target, require_bit_offset=False)
        _validate_plc_value(target.get("value", 0), target, "写入值")


def validate_self_reset_delay(delay_ms: int):
    if type(delay_ms) is not int or delay_ms < 0:
        raise ValueError("自复位延时必须是非负整数，单位为毫秒。")


def _address_key(item: dict) -> tuple:
    area = item["area"].upper()
    data_type = item["data_type"].upper()
    db_number = item["db_number"] if area == "V" else 0
    bit_offset = item.get("bit_offset", 0) if data_type == "BIT" else 0
    return area, db_number, data_type, item["byte_offset"], bit_offset


def is_trigger_clear(trigger: dict, target: dict) -> bool:
    return target.get("value", 0) == 0 and _address_key(trigger) == _address_key(target)


def other_reset_targets(rule: dict) -> list[dict]:
    """启用自复位时，省去对触发地址的重复清零。"""
    targets = rule.get("targets", [])
    if not rule.get("self_reset", True):
        return targets
    return [target for target in targets if not is_trigger_clear(rule["trigger"], target)]


def normalize_reset_rule(rule: dict) -> dict:
    targets = other_reset_targets(rule)
    if len(targets) == len(rule.get("targets", [])):
        return rule
    return rule | {"targets": targets}


def load_config(path: Path) -> dict:
    """加载 JSON 配置文件并校验"""
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with open(path, "r", encoding="utf-8-sig") as f:
        cfg = json.load(f)

    if not isinstance(cfg, dict):
        raise ValueError("配置文件的顶层必须是 JSON 对象。")
    items = cfg.get("items", [])
    if not isinstance(items, list):
        raise ValueError("items 必须是监控点位列表。")
    for item in items:
        _validate_monitor_item(item)

    # 校验 init_values（启动初值，结构同 reset targets）
    for init in cfg.get("init_values", []):
        area = init.get("area", "").upper()
        if area not in ("M", "V"):
            raise ValueError(f"无效的 init area '{init.get('area')}'，只支持 'M' 或 'V'")
        if area == "V" and "db_number" not in init:
            raise ValueError("V 区 init_value 必须包含 'db_number'")
        dt = init.get("data_type", "").upper()
        if dt not in DATA_TYPE_INFO:
            raise ValueError(f"不支持的数据类型 '{dt}'，支持: {list(DATA_TYPE_INFO.keys())}")
        if dt == "BIT" and "bit_offset" not in init:
            raise ValueError(f"Bit 类型 init_value 必须包含 'bit_offset' (0~7)")

    rules = cfg.get("reset_rules", [])
    if not isinstance(rules, list):
        raise ValueError("reset_rules 必须是自动复位规则列表。")
    for rule in rules:
        _validate_reset_rule(rule)

    return cfg


def save_monitor_items(path: Path, items: list[dict], previous_items: list[dict]):
    """保存点位列表，并保留文件中的其他配置。"""
    for item in items:
        _validate_monitor_item(item)
    _save_config_list(path, "items", items, previous_items, "点位")


def save_reset_rules(path: Path, rules: list[dict], previous_rules: list[dict]):
    """保存自动复位规则，并保留文件中的其他配置。"""
    for rule in rules:
        _validate_reset_rule(rule)
    _save_config_list(path, "reset_rules", [normalize_reset_rule(rule) for rule in rules],
                      previous_rules, "复位规则")


def _save_config_list(path: Path, key: str, records: list[dict], previous: list[dict], label: str):
    cfg = load_config(path)
    if cfg.get(key, []) != previous:
        raise ValueError(f"配置文件中的{label}已被修改，请关闭后重新打开设置窗口。")
    cfg[key] = records

    temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                       prefix=f".{path.name}.", suffix=".tmp", delete=False)
    temp_path = Path(temp.name)
    try:
        with temp as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
