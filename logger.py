"""
@Project ：Snap7 Server
@File    ：logger.py
@Author  ：XiName

日志导出工具 - 将缓存的日志行写入文件。
"""

from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


def export_log(log_lines: list[str], filepath: Path) -> Path | None:
    """将日志导出到指定文件，无日志时返回 None。"""
    if not log_lines:
        return None

    temp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=filepath.parent, delete=False)
    temp_path = Path(temp.name)
    try:
        with temp as f:
            f.write("Snap7 PLC Monitor - 日志导出\n")
            f.write(f"导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"{'=' * 50}\n\n")
            for line in log_lines:
                f.write(line + "\n")
            f.write(f"\n{'=' * 50}\n")
            f.write(f"共 {len(log_lines)} 条日志\n")
        temp_path.replace(filepath)
    finally:
        temp_path.unlink(missing_ok=True)

    return filepath
