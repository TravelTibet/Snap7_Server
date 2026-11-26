# S7VirtualPLC - 模拟西门子Snap7服务端
[![CodeQL](https://github.com/TravelTibet/Snap7_Server/actions/workflows/github-code-scanning/codeql/badge.svg)](https://github.com/TravelTibet/Snap7_Server/actions/workflows/github-code-scanning/codeql)

一个基于 Snap7 的西门子 S7 PLC 模拟服务器，用于没有真实 PLC 环境时测试 SCADA、HMI、MES 和工业软件通信。
可以在图形界面管理监控点位。程序启动时显示点位初值，运行时记录数值变化并支持导出日志。

## 运行窗口示例

![ui.png](pic/example/ui.png)


## 环境要求

- Python 3.12
- 依赖列表见 [requirements.txt](requirements.txt)，执行 `pip install -r requirements.txt` 安装

## 快速开始

Windows 已配置好 `.venv` 时，可直接在 PowerShell 中运行：

```powershell
.\start.ps1           # GUI 模式
.\start.ps1 --console # 控制台模式
```

启动脚本使用项目目录下的 `.venv\Scripts\python.exe`。安装依赖时也建议使用
`.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。
项目移动目录后，需要重新生成虚拟环境的激活脚本和 pip 启动器，避免残留旧路径。

```powershell
pip install python-snap7
python main.py           # GUI 模式（默认）
python main.py --console # 控制台模式
```

## 在图形界面设置监控点位

1. 启动 GUI，在主窗口右上角点击 **点位设置**。窗口会载入已保存的点位。
2. 点击 **新增**，填写名称和西门子地址。修改已有点位时，选中一行后点击 **编辑**，也可以双击该行。选中后点击 **删除** 可将点位移出列表。
3. 点击列表窗口的 **保存**，改动会写入 `monitor_config.json` 的 `items`。点击 **取消** 可放弃本次改动。
4. **重新启动程序后，主窗口和控制台模式会使用新点位。** 重启时会重新分配模拟内存，并写入配置中的启动初值。

地址可以直接填写 `M0.4`、`MB1`、`MW2`、`MD4`，或者对应的 V 区地址 `V0.4`、`VB1`、`VW2`、`VD4`。程序从地址自动识别 BIT、BYTE、WORD、DWORD 类型，BIT 的位偏移可填 0 到 7。V 区默认使用 DB 1，也可指定其他 DB。比如要监控定量计数预设值，可以填写 `VD150`，DB 编号填 `1`。

源码运行时会保存到项目目录的 `monitor_config.json`，打包运行时会保存到 `.exe` 同目录的配置文件。监听 IP 和端口可在该配置文件中设置。

## 在图形界面设置启动初值

1. 在主窗口右上角点击 **启动初值**，查看已配置的初值。可以新增、编辑或删除记录。
2. 填写西门子地址和初值。例如将 `M0.4` 设为 `1`，或将 DB 1 的 `VD150` 设为 `1000`。BIT 初值可填 `0` 或 `1`，数值支持十进制和 `0x` 开头的十六进制。
3. 点击 **确定** 返回列表，再点击 **保存**。设置会写入 `monitor_config.json` 的 `init_values`，**重启程序时写入模拟内存**。

启动初值可以配置到未加入监控列表的地址。若多条记录覆盖同一地址，程序按列表顺序写入，后写入的值会覆盖重叠部分。

## 在图形界面设置自动复位

1. 在主窗口右上角点击 **自动复位**。已配置的规则会显示在列表中，可以新增、编辑或删除。
2. 在规则窗口填写触发地址和触发值。例如填写 `M5.2`，触发值填 `1`。V 区地址还可以指定 DB 编号。
3. 在 **触发点自动复位** 中按需勾选 **触发后清零**。延时单位为毫秒，填 `0` 表示立即清零，填 `500` 表示等待 500 毫秒。取消勾选后，该规则只执行配置的写入目标。
4. 在 **写入目标（可选）** 中添加地址和值，例如给 DB 1 的 `VD150` 写入 `0`。触发值和写入值支持十进制及 `0x` 开头的十六进制。写入目标在触发时执行。
5. 点击 **确定** 返回规则列表，再点击 **保存**。规则会写入 `monitor_config.json` 的 `reset_rules`，**重新启动程序后生效**。

启用延时或关闭自复位时，触发点每次从其他值变为触发值时执行一次规则。延时到期后的首次轮询会清零；如果等待期间轮询已发现触发点变为其他值，或者到期时触发值已变，程序会取消本次清零。轮询间隔 `poll_interval` 会影响实际执行时间。触发点和写入目标可以独立于监控列表配置，执行结果会显示在变化日志中。

JSON 中可为每条规则设置 `self_reset` 和 `self_reset_delay_ms`。旧规则缺少这两个字段时，默认开启自复位，延时为 `0`，沿用内存区变化时检查触发值并立即清零的行为。启用自复位时，给同一触发地址写 `0` 的目标会并入自动清零动作；关闭自复位时，所有显式写入目标都会保留。

## 项目结构

```
Snap7 Server/
├── main.py                # 主入口 - 命令行解析、启动服务器和监控
├── config.py              # 配置加载、数据类型定义、西门子寻址
├── plc_monitor.py         # PLCMonitor - 内存监控、快照对比、复位规则
├── gui.py                 # MonitorGUI - tkinter 图形界面
├── point_settings.py      # 监控点位、启动初值和自动复位设置窗口
├── logger.py              # 日志导出工具
├── monitor_config.json    # 监控配置文件
└── README.md
```

### 各模块职责

| 文件               | 职责                                                                          |
|------------------|-----------------------------------------------------------------------------|
| `main.py`        | 入口：加载配置 → 启动 Server → 启动 Monitor → 启动 GUI/Console                           |
| `config.py`      | 数据类型编解码、西门子地址转换、配置读写 |
| `plc_monitor.py` | `PLCMonitor` 类：注册内存块、后台轮询、快照比较、复位规则                                         |
| `gui.py`         | `MonitorGUI` 类：tkinter 窗口、变量表格、日志显示、导出按钮                                    |
| `point_settings.py` | 监控点位、启动初值和复位规则的设置窗口 |
| `logger.py`      | `export_log()` 函数将日志写入用户选择的文件 |

## PLC IP 设置

配置文件中的 `plc_ip` 决定了服务器监听在哪个 IP 上。**必须是本机网卡已绑定的 IP**，否则会报 `WinError 10049`。

### 本地测试（推荐）

C++ 客户端和 Python 服务器在同一台 PC 上运行：

```json
"plc_ip": "127.0.0.1"
```

C++ 客户端连接 `127.0.0.1:102`。

### 局域网内测试

如果 C++ 客户端在另一台机器上，填 PC 的局域网 IP：

```powershell
# 查看本机 IP
ipconfig
```

```json
"plc_ip": "192.168.0.27"
```

C++ 客户端连 `192.168.0.27:102`。

## monitor_config.json 配置说明

### 顶层字段

| 字段              | 类型     | 默认          | 说明                         |
|-----------------|--------|-------------|----------------------------|
| `plc_ip`        | string | `"0.0.0.0"` | 服务器监听 IP                   |
| `plc_port`      | number | `102`       | S7 协议端口（西门子标准）             |
| `poll_interval` | number | `0.5`       | 监控轮询间隔（秒）                  |
| `m_size`        | number | `0`         | 已注册 M 区的最小字节数，按监控点位、启动初值和复位规则的地址需求扩展 |
| `db_size`       | number | `0`         | 每个已注册 DB 块的最小字节数，扩展规则同上 |
| `items`         | array  | `[]`        | 监控项列表                      |
| `init_values`   | array  | `[]`        | 启动初值列表，启动时写入指定变量           |
| `reset_rules`   | array  | `[]`        | 复位规则列表                     |

### items 字段

图形界面会生成这些字段。使用控制台模式时，也可以直接编辑 `items`。

| 字段            | 类型     | 必填     | 说明                                                 |
|---------------|--------|--------|----------------------------------------------------|
| `name`        | string | 是      | 变量名称，显示用                                           |
| `area`        | string | 是      | `"M"` 或 `"V"`                                      |
| `db_number`   | number | V 区必填  | DB 块编号，模拟 S7-200 全部设为 `1`                          |
| `byte_offset` | number | 是      | 起始字节偏移，即西门子地址中的数字部分                                |
| `bit_offset`  | number | Bit 必填 | 位偏移 (0~7)，仅 `data_type: "Bit"` 需要                  |
| `data_type`   | string | 是      | `"Bit"` / `"Byte"` / `"WORD"` / `"DWORD"` （大小写不敏感） |

### init_values 字段

启动时向指定变量写入初值（在保存初始快照之前执行，因此不会触发变化事件）。字段结构与 items 相同，另加 `value`：

| 字段            | 类型     | 必填     | 说明                                        |
|---------------|--------|--------|-------------------------------------------|
| `area`        | string | 是      | `"M"` 或 `"V"`                             |
| `db_number`   | number | V 区必填  | DB 块编号                                    |
| `byte_offset` | number | 是      | 起始字节偏移                                    |
| `bit_offset`  | number | Bit 必填 | 位偏移 (0~7)                                 |
| `data_type`   | string | 是      | `"Bit"` / `"Byte"` / `"WORD"` / `"DWORD"` |
| `value`       | number | 是      | 初值（Bit 填 0/1，其余填数值）                       |

```json
"init_values": [
{
"area": "M",
"byte_offset": 0,
"bit_offset": 4,
"data_type": "Bit",
"value": 1
},
{
"area": "M",
"byte_offset": 5,
"bit_offset": 2,
"data_type": "Bit",
"value": 0
},
{
"area": "V",
"db_number": 1,
"byte_offset": 150,
"data_type": "DWORD",
"value": 1000
}
]
```

### 西门子寻址对照

`byte_offset` 直接对应西门子地址中的数字（以V区为例，M区同理）：

| 配置写法                                              | 西门子地址 | 含义              | 字节范围      |
|---------------------------------------------------|-------|-----------------|-----------|
| `byte_offset: 0, bit_offset: 0, data_type: "Bit"` | V0.0  | V区字节 0 的第 0 位   | VB0（1 字节） |
| `byte_offset: 1, data_type: "Byte"`               | VB1   | V区字节 1          | VB1（1 字节） |
| `byte_offset: 2, data_type: "WORD"`               | VW2   | V区字节 2 开始的 2 字节 | VB2~VB3   |
| `byte_offset: 4, data_type: "DWORD"`              | VD4   | V区字节 4 开始的 4 字节 | VB4~VB7   |

### 配置示例

```json
{
  "plc_ip": "127.0.0.1",
  "plc_port": 102,
  "poll_interval": 0.5,
  "m_size": 32,
  "db_size": 2000,
  "items": [
    {
      "name": "换卷标志位",
      "area": "M",
      "byte_offset": 0,
      "bit_offset": 4,
      "data_type": "Bit"
    },
    {
      "name": "定量计数复位标志位",
      "area": "M",
      "byte_offset": 5,
      "bit_offset": 2,
      "data_type": "Bit"
    },
    {
      "name": "定量计数预设值",
      "area": "V",
      "db_number": 1,
      "byte_offset": 150,
      "data_type": "DWORD"
    }
  ],
  "init_values": [
    {
      "area": "M",
      "byte_offset": 0,
      "bit_offset": 4,
      "data_type": "Bit",
      "value": 1
    },
    {
      "area": "M",
      "byte_offset": 5,
      "bit_offset": 2,
      "data_type": "Bit",
      "value": 0
    },
    {
      "area": "V",
      "db_number": 1,
      "byte_offset": 150,
      "data_type": "DWORD",
      "value": 1000
    }
  ],
  "reset_rules": [
    {
      "trigger": {
        "area": "M",
        "byte_offset": 5,
        "bit_offset": 2,
        "data_type": "Bit"
      },
      "condition": 1,
      "self_reset": true,
      "self_reset_delay_ms": 500,
      "targets": []
    }
  ]
}

```

## 运行效果

### 启动时

```
============================================================
  Snap7 Server - PLC 内存监控 (配置文件驱动)
============================================================

配置文件: D:\code\Snap7 Server\monitor_config.json
监控项数: 10
  - 启动信号: M0.0
  - 急停信号: M0.1
  - 运行状态: MB1
  - 产量计数: VD0
  ...

>>> 注册内存区域...
  [注册] M  大小: 32 字节  (内部 index=0)
  [注册] V  大小: 2000 字节  (内部 index=1)
  [注册] V  大小: 2000 字节  (内部 index=2)

>>> 监控项初始值:
  名称             地址             类型     初始值
  -------------- -------------- ------ --------------------
  启动信号           M0.0           BIT    0
  运行状态           MB1            BYTE   0x00 (0)
  产量计数           VD0            DWORD  0x00000000 (0)
  ...

[启动] S7 服务器已在 127.0.0.1:102 运行。
[监控] 已启动，轮询间隔 0.5s，检测到变化将自动输出。
```

### 运行中检测到变化

**已配置的监控项**只有在点位本身的值变化时才记录旧值和新值。同一字节里其他位的变化不会为该 BIT 点位生成日志。

```
[14:32:17.024] M 变化检测
  ├─ M0.0 (启动信号): 0 -> 1
  ├─ MB1 (运行状态): 0x00 (0) -> 0x01 (1)

[14:32:17.025] V 变化检测
  ├─ VD150 (VD150预设值): 0x00000000 (0) -> 0x00000064 (100)
  ├─ VW4 (速度设定): 0x0000 (0) -> 0x03E8 (1000)
```

**未被任何监控项覆盖的字节**发生变化时，控制台会显示原始字节值。

```
[14:32:18.500] M 变化检测
  ├─ [未监控] MB5: 0x04 (4)

[14:32:18.501] V 变化检测
  ├─ [未监控] VB153: 0x64 (100)
```

> 出现 `[未监控]` 时，在 GUI 的 **点位设置** 中添加该地址，保存并重新启动程序，即可按点位类型查看变化。

### 导出日志

在主窗口点击 **导出日志**，在另存为窗口选择目录和文件名。首次默认打开用户的 `Documents` 目录，找不到该目录时打开用户主目录。本次运行中的后续导出会打开上次保存的位置，导出成功后日志区会显示文件的完整路径。

## 注意事项

1. **`plc_ip` 必须是本机已绑定的 IP**，否则启动失败。本地测试用 `127.0.0.1`。
2. **`db_number` 不是地址偏移**，它是内存块编号。模拟 S7-200 时所有 item 都设 `"db_number": 1`。
3. **`byte_offset` 对应西门子地址中的数字**。例如 VD150 的 `byte_offset` 为 150，不是 0。
4. **Bit 类型必须填 `bit_offset`**（0~7），Byte/Word/DWord 不需要。
5. **大端序**：S7 协议使用 Big-Endian，WORD 和 DWORD 解码时已自动处理。

