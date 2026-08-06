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
import struct
import sys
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


def load_config(path: Path) -> dict:
    """加载 JSON 配置文件并校验"""
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with open(path, "r", encoding="utf-8-sig") as f:
        cfg = json.load(f)

    # 校验每个 item
    for item in cfg.get("items", []):
        area = item.get("area", "").upper()
        if area not in ("M", "V"):
            raise ValueError(f"无效的 area '{item.get('area')}'，只支持 'M' 或 'V'")
        if area == "V" and "db_number" not in item:
            raise ValueError("V 区 item 必须包含 'db_number'")
        dt = item.get("data_type", "").upper()
        if dt not in DATA_TYPE_INFO:
            raise ValueError(f"不支持的数据类型 '{dt}'，支持: {list(DATA_TYPE_INFO.keys())}")
        if dt == "BIT" and "bit_offset" not in item:
            raise ValueError(f"Bit 类型 item '{item.get('name')}' 必须包含 'bit_offset' (0~7)")
        bit_off = item.get("bit_offset", 0)
        if not (0 <= bit_off <= 7):
            raise ValueError(f"bit_offset 必须在 0~7 之间，当前 {bit_off}")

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

    # 校验 reset_rules
    for rule in cfg.get("reset_rules", []):
        trig = rule.get("trigger", {})
        if not trig:
            raise ValueError("reset_rule 必须包含 'trigger'")
        for tgt in rule.get("targets", []):
            if tgt.get("area", "").upper() not in ("M", "V"):
                raise ValueError(f"reset target area 无效: '{tgt.get('area')}'")

    return cfg
