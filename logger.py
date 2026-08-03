"""
@Project ：Snap7 Server
@File    ：logger.py
@Author  ：XiName

日志导出工具 - 将缓存的日志行写入文件。
"""

from datetime import datetime
from pathlib import Path


def export_log(log_lines: list[str], log_dir: Path) -> Path | None:
    """将日志导出到指定目录，文件名基于当前时间自动生成。

    Args:
        log_lines: 日志行列表
        log_dir:   导出目录路径

    Returns:
        生成的文件路径；无日志内容时返回 None
    """
    if not log_lines:
        return None

    log_dir.mkdir(parents=True, exist_ok=True)
    filename = datetime.now().strftime("%Y%m%d_%H%M%S") + ".log"
    filepath = log_dir / filename

    with open(filepath, "w", encoding="utf-8") as f:
        f.write("Snap7 PLC Monitor - 日志导出\n")
        f.write(f"导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"{'=' * 50}\n\n")
        for line in log_lines:
            f.write(line + "\n")
        f.write(f"\n{'=' * 50}\n")
        f.write(f"共 {len(log_lines)} 条日志\n")

    return filepath
