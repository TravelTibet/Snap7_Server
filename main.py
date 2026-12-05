"""
@Project ：Snap7 Server
@File    ：main.py
@Author  ：XiName
@Date    ：2026/8/1 16:09

Snap7 服务器主入口 - 配置文件驱动的 PLC 内存监控。
"""

import argparse
import sys
import time
import traceback
from pathlib import Path

from snap7 import Server

from awl_program import AwlError
from config import CONFIG_FILE, load_config, siemens_addr
from plc_monitor import PLCMonitor


def main():
    parser = argparse.ArgumentParser(description="Snap7 PLC 模拟器")
    parser.add_argument("--console", action="store_true", help="使用控制台模式")
    parser.add_argument("--awl", type=Path, help="启动时导入并执行 Micro/WIN AWL 文件")
    args = parser.parse_args()

    print("=" * 60)
    print("  Snap7 Server - PLC 内存监控 (配置文件驱动)")
    print("=" * 60)

    cfg = load_config(CONFIG_FILE)
    items = cfg.get("items", [])
    reset_rules = cfg.get("reset_rules", [])

    print(f"\n配置文件: {CONFIG_FILE}")
    print(f"监控项数: {len(items)}")
    for it in items:
        area = it["area"].upper()
        dt = it["data_type"].upper()
        addr = siemens_addr(area, it.get("db_number", 0), it["byte_offset"],
                            it.get("bit_offset", 0), dt)
        print(f"  - {it['name']}: {addr}")

    server = Server(log=False)
    monitor = PLCMonitor(server, poll_interval=cfg.get("poll_interval", 0.5))

    monitor.register_from_config(items,
                                 m_size=cfg.get("m_size", 0),
                                 db_size=cfg.get("db_size", 0),
                                 init_values=cfg.get("init_values", []),
                                 reset_rules=reset_rules)
    monitor.setup_reset_rules(reset_rules)
    if args.awl is not None:
        try:
            monitor.load_awl(args.awl)
        except (OSError, AwlError) as exc:
            parser.error(str(exc))

    plc_ip = cfg.get("plc_ip", "0.0.0.0")
    plc_port = cfg.get("plc_port", 102)
    try:
        server.start_to(plc_ip, plc_port)
        print(f"\n[启动] S7 服务器已在 {plc_ip}:{plc_port} 运行。")
    except Exception as e:
        print(f"[错误] 服务器启动失败: {e}")
        return

    monitor.start()
    if args.awl is not None:
        monitor.awl.run()
        print(f"[AWL] 执行 {args.awl.name}")

    if args.console:
        print("按 Ctrl+C 停止服务器...\n")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\n[退出] 正在停止...")
        finally:
            monitor.stop()
            server.stop()
            print("[退出] 服务器已关闭。")
    else:
        from gui import MonitorGUI
        print("\n[GUI] 启动图形界面...")
        try:
            gui = MonitorGUI(monitor, plc_ip, plc_port, CONFIG_FILE)
            gui.run()
        except KeyboardInterrupt:
            pass
        finally:
            monitor.stop()
            server.stop()
            print("[退出] 服务器已关闭。")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        err_msg = traceback.format_exc()
        print(err_msg)

        # 写入 error.log，方便双击 exe 时也能保留错误信息
        log_path = Path(sys.executable).parent / "log" / "error.log"
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(err_msg)
            print(f"\n错误已写入: {log_path}")
        except Exception:
            pass
