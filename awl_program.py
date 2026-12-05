"""Parser for the STEP 7 Micro/WIN S7-200 AWL source format."""

import operator
import re
from dataclasses import dataclass, field
from pathlib import Path


AREA_SIZES = {"I": 32, "Q": 32, "M": 32, "V": 10240, "SM": 550, "L": 64}
COMPARE = {"=": operator.eq, "<>": operator.ne, "<": operator.lt,
           "<=": operator.le, ">": operator.gt, ">=": operator.ge}
CONDITIONS = {op + width + test: (op, size, compare)
              for op in ("LD", "A", "O") for width, size in (("B", 1), ("W", 2), ("D", 4))
              for test, compare in COMPARE.items()}
# Operand formats: 0 is a bit, 1/2/4 are byte widths, and capital letters are block operands.
FORMATS = {
    "LD": "0", "LDN": "0", "A": "0", "AN": "0", "O": "0", "ON": "0", "=": "!0",
    "ALD": "", "OLD": "", "NOT": "", "LPS": "", "LRD": "", "LPP": "",
    "EU": "", "ED": "", "AENO": "", "NOP": "",
    "S": "!01", "R": "!01", "TON": "T2",
    "MOVB": "1!1", "MOVW": "2!2", "MOVD": "4!4", "ITB": "2!1",
    "+D": "4!4", "-D": "4!4", "+I": "2!2", "-I": "2!2", "MUL": "2!4",
    "INCW": "!2", "DECW": "!2", "INCD": "!4", "DECD": "!4",
    "FILL": "2!21", "ATT": "2!2", "FIFO": "!2!2",
    "FOR": "!222", "NEXT": "", "ENI": "", "DISI": "", "HDEF": "11", "HSC": "1", "ATCH": "J1",
}
FORMATS.update({op: str(size) * 2 for op, (_, size, _) in CONDITIONS.items()})
ADDRESS = re.compile(r"(SM|[IQMVL])([BWD]?)(\d+)(?:\.([0-7]))?")
BLOCK = re.compile(r"(ORGANIZATION_BLOCK|SUBROUTINE_BLOCK|INTERRUPT_BLOCK)\s+(?:(?:[\w]+)\s*:\s*)?(OB1|SBR\d+|INT\d+)")
BLOCK_PREFIX = {"ORGANIZATION_BLOCK": "OB", "SUBROUTINE_BLOCK": "SBR", "INTERRUPT_BLOCK": "INT"}
TON_NUMBERS = frozenset(range(32, 64)) | frozenset(range(96, 256))
PARAMETERS = {"VAR_INPUT": "in", "VAR_OUTPUT": "out", "VAR_IN_OUT": "inout", "VAR": "local"}
TYPE_SIZES = {"BYTE": 1, "WORD": 2, "INT": 2, "DWORD": 4, "DINT": 4}


class AwlError(ValueError):
    """An error that can be shown directly in the simulator."""


@dataclass(frozen=True)
class Address:
    area: str
    offset: int
    size: int
    bit: int = 0
    mode: str = ""

    @property
    def label(self):
        if self.area in ("T", "HC"):
            return f"{self.area}{self.offset}"
        if self.size == 0:
            return f"{self.area}{self.offset}.{self.bit}"
        prefix = {1: "B", 2: "W", 4: "D"}[self.size]
        return f"{self.area}{prefix}{self.offset}"


@dataclass
class Instruction:
    op: str
    args: tuple
    line: int
    partner: int = -1


@dataclass
class Block:
    instructions: list[Instruction] = field(default_factory=list)
    parameters: list[tuple[str, int, int]] = field(default_factory=list)


@dataclass
class Program:
    name: str
    blocks: dict[str, Block]
    watches: tuple[Address, ...]


def parse_operand(token, size, writable=False):
    mode, address = (token[0], token[1:]) if token.startswith(("&", "*")) else ("", token)
    if match := ADDRESS.fullmatch(address):
        area, prefix, offset, bit = match.groups()
        offset = int(offset)
        width = {"": 0, "B": 1, "W": 2, "D": 4}[prefix]
        if bool(prefix) == (bit is not None) or offset + (width or 1) > AREA_SIZES[area]:
            raise AwlError(f"地址无效或超出范围 {token}")
        if mode == "&":
            valid = area == "V" and bool(width) and size == 4 and not writable
        elif mode == "*":
            valid = area in ("V", "L") and width == 4 and bool(size)
        else:
            valid = width == size and (not writable or area != "I")
        if not valid:
            raise AwlError(f"操作数类型不匹配 {token}")
        return Address(area, offset, width, int(bit or 0), mode)
    if not mode and (match := re.fullmatch(r"(T|HC)(\d+)", token)):
        area, offset = match[1], int(match[2])
        if area == "T" and offset < 256 and size in (0, 2) and (not writable or size == 0):
            return Address(area, offset, size)
        if area == "HC" and offset < 3 and size == 4 and not writable:
            return Address(area, offset, size)
    if not mode and not writable and size:
        if re.fullmatch(r"[+-]?\d+", token):
            value = int(token)
        elif match := re.fullmatch(r"(2|16)#([0-9A-F]+)", token):
            try:
                value = int(match[2], int(match[1]))
            except ValueError:
                raise AwlError(f"常数无效 {token}") from None
        else:
            raise AwlError(f"不支持的操作数 {token}")
        bits = size * 8
        if -(1 << (bits - 1)) <= value < (1 << bits):
            return value
    raise AwlError(f"操作数无效 {token}")


def _compile_instruction(op, tokens, blocks):
    if op == "CALL":
        if not tokens or not re.fullmatch(r"SBR\d+", tokens[0]) or tokens[0] not in blocks:
            raise AwlError("CALL 必须引用文件中的子程序")
        params = blocks[tokens[0]].parameters
        if len(tokens) - 1 != len(params):
            raise AwlError(f"{tokens[0]} 需要 {len(params)} 个参数")
        return (tokens[0], *(parse_operand(token, size, kind != "in")
                            for token, (kind, _, size) in zip(tokens[1:], params)))
    if op not in FORMATS:
        raise AwlError(f"不支持的 S7-200 指令 {op}")
    formats = re.findall(r"!?[0124TJ]", FORMATS[op])
    if len(tokens) != len(formats):
        raise AwlError(f"{op} 需要 {len(formats)} 个操作数")
    args = []
    for token, fmt in zip(tokens, formats):
        if fmt == "J":
            if not re.fullmatch(r"INT\d+", token) or token not in blocks:
                raise AwlError("ATCH 必须引用文件中的中断程序")
            args.append(token)
        else:
            arg = parse_operand(token, 0 if fmt == "T" else int(fmt[-1]), fmt.startswith("!"))
            if fmt == "T" and (arg.area != "T" or arg.offset not in TON_NUMBERS):
                raise AwlError(f"无效的 TON 定时器 {token}")
            if isinstance(arg, Address) and arg.area == "T" and fmt == "!0" and op != "R":
                raise AwlError(f"{op} 不能写定时器位")
            args.append(arg)
    return tuple(args)


def parse_awl(source: str, name: str = "AWL"):
    blocks = {}
    raw = {}
    current = section = end = None
    offset = 0
    started = False
    line_no = 0
    try:
        for line_no, line in enumerate(source.splitlines(), 1):
            line = line.split("//", 1)[0].strip().upper()
            if not line:
                continue
            if current is None:
                match = BLOCK.fullmatch(line)
                if not match or not match[2].startswith(BLOCK_PREFIX[match[1]]):
                    raise AwlError("需要 Micro/WIN 的 OB1、SBR 或 INT 块头")
                kind, current = match.groups()
                if current in blocks:
                    raise AwlError(f"重复的块 {current}")
                end = "END_" + kind
                blocks[current], raw[current] = Block(), []
                section, offset, started = None, 0, False
            elif started:
                if line == end:
                    current = None
                elif not re.fullmatch(r"NETWORK(?:\s+\d+)?", line) and not re.match(r"TITLE\s*=", line):
                    raw[current].append((line_no, line.rstrip(";").strip()))
            elif section:
                if line == "END_VAR":
                    section = None
                    continue
                declaration = re.fullmatch(r"[\w]+\s*:\s*(\w+)\s*;", line)
                if not declaration or declaration[1] not in TYPE_SIZES:
                    raise AwlError(f"不支持的局部变量声明 {line}")
                size = TYPE_SIZES[declaration[1]]
                if section != "local":
                    blocks[current].parameters.append((section, offset, size))
                offset += size
                if offset > AREA_SIZES["L"]:
                    raise AwlError("局部变量超出 L 区")
            elif line in PARAMETERS:
                section = PARAMETERS[line]
                if section != "local" and not current.startswith("SBR"):
                    raise AwlError("只有子程序允许声明调用参数")
            elif line == "BEGIN":
                started = True
            elif not re.match(r"TITLE\s*=", line):
                raise AwlError(f"无法识别的块声明 {line}")
        if current is not None:
            raise AwlError(f"{current} 缺少 {end}")
        if "OB1" not in blocks:
            raise AwlError("源文件缺少主程序 OB1")

        watches = set()
        for block_name, lines in raw.items():
            instructions = blocks[block_name].instructions
            loops = []
            for line_no, line in lines:
                op, *operands = line.split(maxsplit=1)
                tokens = [value.strip() for value in operands[0].split(",")] if operands else []
                args = _compile_instruction(op, tokens, blocks)
                for arg in args:
                    if isinstance(arg, Address) and arg.area != "L" and not arg.mode:
                        watches.add(Address("T", arg.offset, 0) if arg.area == "T" else arg)
                ins = Instruction(op, args, line_no)
                if op == "FOR":
                    loops.append(len(instructions))
                elif op == "NEXT":
                    if not loops:
                        raise AwlError("NEXT 缺少对应的 FOR")
                    ins.partner = loops.pop()
                    instructions[ins.partner].partner = len(instructions)
                instructions.append(ins)
            if loops:
                line_no = instructions[loops[-1]].line
                raise AwlError("FOR 缺少对应的 NEXT")
    except ValueError as exc:
        raise AwlError(f"{name} 第 {line_no} 行：{exc}") from None
    watches.update(Address("SM", 1, 0, bit) for bit in (0, 1, 2, 4, 5))
    return Program(name, blocks, tuple(sorted(watches, key=lambda a: (a.area, a.offset, a.size, a.bit))))


def load_awl(path: Path):
    data = path.read_bytes()
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            source = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        return parse_awl(source, path.name)
    raise AwlError("无法读取 AWL 文本，请使用 UTF-8、UTF-16 或 GBK 编码。")
