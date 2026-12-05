"""Cyclic execution of the S7-200 instructions used by the Micro/WIN program."""

from dataclasses import dataclass

from awl_program import AREA_SIZES, CONDITIONS, Address, AwlError, Program


SCAN_MS = 10
V_POINTER = 0x84000000
HSC_CONTROL = (37, 47, 57)
HSC_EVENTS = (12, 13, 16)
HSC_COUNT = len(HSC_CONTROL)
HSC_RANGE = 1 << 32
INSTRUCTION_LIMIT = 50_000


def signed(value, size):
    limit = 1 << (8 * size)
    value %= limit
    return value - limit if value >= limit // 2 else value


@dataclass
class Timer:
    start: int
    preset: int
    elapsed: int = 0
    done: bool = False


@dataclass
class HighSpeedCounter:
    defined: bool = False
    enabled: bool = False
    value: int = 0
    preset: int = 0
    direction: int = 1


@dataclass
class PulseSource:
    frequency_millihz: int = 1_000_000
    running: bool = False
    phase: int = 0

    def scan_pulses(self):
        if not self.running:
            return 0
        # mHz * ms gives millionths of a pulse. Carry the remainder into the next scan.
        pulses, self.phase = divmod(self.phase + self.frequency_millihz * SCAN_MS, 1_000_000)
        return pulses


class AwlCPU:
    def __init__(self, program: Program):
        self.program = program
        self.memory = {area: bytearray(size) for area, size in AREA_SIZES.items() if area != "L"}
        self.timers: dict[int, Timer] = {}
        self.counters = [HighSpeedCounter() for _ in range(HSC_COUNT)]
        self.pulse_sources = {number: PulseSource() for number in range(HSC_COUNT)}
        self.next_pulse_source = len(self.pulse_sources)
        self.counter_sources: list[int | None] = list(self.pulse_sources)
        self.pending_counts: dict[int, int] = {}
        self.interrupts: dict[int, str] = {}
        self.interrupts_enabled = False
        self.edges: dict[int, bool] = {}
        self.scans = 0
        self.clock = 0
        self.remaining = 0
        self.last_rlo = False

    def scan(self):
        sm = self.memory["SM"]
        sm[0] = (0x81 | (0x02 if self.scans == 0 else 0) | (0x40 if self.scans % 2 else 0)
                 | (0x20 if self.clock // 500 % 2 else 0) | (0x10 if self.clock // 30000 % 2 else 0))
        self.remaining = INSTRUCTION_LIMIT
        for number, timer in self.timers.items():
            if self._timer_resolution(number) < 100:
                self._update_timer(number, timer)
        for number, value in self.pending_counts.items():
            counter = self.counters[number]
            if counter.enabled:
                self._set_count(number, value)
        self.pending_counts.clear()
        source_pulses = {number: source.scan_pulses() for number, source in self.pulse_sources.items()}
        for number, source in enumerate(self.counter_sources):
            if source is not None:
                self._count_pulses(number, source_pulses[source])
        self.last_rlo = self._execute("OB1", bytearray(AREA_SIZES["L"]), 0)
        self.scans += 1
        self.clock += SCAN_MS

    def _set_count(self, number, value):
        counter = self.counters[number]
        previous = counter.value
        counter.value = value
        interrupt = self.interrupts.get(HSC_EVENTS[number])
        if (self.interrupts_enabled and interrupt and previous != value
                and min(previous, value) <= counter.preset <= max(previous, value)
                and previous != counter.preset):
            self._execute(interrupt, bytearray(AREA_SIZES["L"]), 0)

    def _count_pulses(self, number, pulses):
        counter = self.counters[number]
        while pulses and counter.enabled:
            interrupt = self.interrupts.get(HSC_EVENTS[number]) if self.interrupts_enabled else None
            if interrupt is None:
                counter.value = signed(counter.value + counter.direction * pulses, 4)
                return
            # Advance to the first preset hit, including across signed rollover. The interrupt
            # can reset the current value, so use the new counter state for the remaining pulses.
            distance = (counter.direction * (counter.preset - counter.value)) % HSC_RANGE or HSC_RANGE
            advance = min(pulses, distance)
            counter.value = signed(counter.value + counter.direction * advance, 4)
            pulses -= advance
            if advance == distance:
                self._execute(interrupt, bytearray(AREA_SIZES["L"]), 0)

    def _span(self, address, local, width):
        if address.mode == "*":
            pointer = self._read(Address(address.area, address.offset, 4), local)
            data, offset = self.memory["V"], pointer - V_POINTER
        else:
            data = local if address.area == "L" else self.memory[address.area]
            offset = address.offset
        if not 0 <= offset <= len(data) - width:
            raise AwlError(f"{address.label} 的访问超出内存范围")
        return data, offset

    def _read(self, operand, local):
        if isinstance(operand, int):
            return operand
        area, offset, width = operand.area, operand.offset, operand.size
        if area == "T":
            timer = self.timers.get(offset)
            return (timer.elapsed if width else timer.done) if timer else 0
        if area == "HC":
            return self.counters[offset].value
        if operand.mode == "&":
            return V_POINTER + offset
        data, offset = self._span(operand, local, width or 1)
        if not width:
            return (data[offset] >> operand.bit) & 1
        return int.from_bytes(data[offset:offset + width], "big")

    def _write(self, address, local, value):
        width = address.size
        data, offset = self._span(address, local, width or 1)
        if width:
            value %= 1 << (8 * width)
            data[offset:offset + width] = value.to_bytes(width, "big")
        else:
            mask = 1 << address.bit
            data[offset] = data[offset] | mask if value else data[offset] & ~mask

    def read_watch(self, address):
        if address.area == "T":
            timer = self.timers.get(address.offset)
            return f"{int(timer.done)} / {timer.elapsed}" if timer else "0 / 0"
        return str(self._read(address, None))

    def _call(self, block_name, arguments, caller, depth):
        called = bytearray(AREA_SIZES["L"])
        params = self.program.blocks[block_name].parameters
        for arg, (kind, offset, width) in zip(arguments, params):
            if kind != "out":
                self._write(Address("L", offset, width), called, self._read(arg, caller))
        self._execute(block_name, called, depth + 1)
        for arg, (kind, offset, width) in zip(arguments, params):
            if kind != "in":
                self._write(arg, caller, self._read(Address("L", offset, width), called))

    def _execute(self, name, local, depth):
        if depth > 8:
            raise AwlError("子程序调用超过 8 层")
        instructions = self.program.blocks[name].instructions
        stack, eno, loops = [True] + [False] * 8, True, {}
        pc = 0
        while pc < len(instructions):
            ins = instructions[pc]
            op, args = ins.op, ins.args
            rlo = stack[0]
            try:
                self.remaining -= 1
                if self.remaining < 0:
                    raise AwlError("单次扫描执行指令过多，请检查循环或递归调用")
                if op in ("LD", "LDN", "A", "AN", "O", "ON"):
                    value = bool(self._read(args[0], local)) ^ op.endswith("N")
                    self._logic(stack, op.rstrip("N"), value)
                elif op in CONDITIONS:
                    logic, size, compare = CONDITIONS[op]
                    left, right = (self._read(arg, local) for arg in args)
                    if size > 1:
                        left, right = signed(left, size), signed(right, size)
                    self._logic(stack, logic, compare(left, right))
                elif op == "=":
                    self._write(args[0], local, rlo)
                elif op == "LPS":
                    stack.insert(0, rlo)
                    stack.pop()
                elif op == "LRD":
                    stack[0] = stack[1]
                elif op in ("LPP", "ALD", "OLD"):
                    stack.pop(0)
                    stack.append(False)
                    if op == "ALD":
                        stack[0] = rlo and stack[0]
                    elif op == "OLD":
                        stack[0] = rlo or stack[0]
                elif op == "NOT":
                    stack[0] = not rlo
                elif op == "AENO":
                    stack[0] = rlo and eno
                elif op in ("EU", "ED"):
                    previous = self.edges.get(ins.line, False)
                    stack[0] = (rlo and not previous) if op == "EU" else (previous and not rlo)
                    self.edges[ins.line] = rlo
                elif op == "FOR":
                    index, initial, final = args
                    start = signed(self._read(initial, local), 2)
                    if not rlo or start > signed(self._read(final, local), 2):
                        pc = ins.partner + 1
                        continue
                    self._write(index, local, start)
                    loops[pc] = (rlo, start)
                elif op == "NEXT":
                    index, _, final = instructions[ins.partner].args
                    entry_rlo, iteration = loops[ins.partner]
                    iteration += 1
                    self._write(index, local, iteration)
                    if iteration <= signed(self._read(final, local), 2):
                        loops[ins.partner] = (entry_rlo, iteration)
                        pc = ins.partner + 1
                        continue
                    stack[0] = entry_rlo
                    del loops[ins.partner]
                elif op == "TON":
                    self._ton(args[0].offset, signed(self._read(args[1], local), 2), rlo)
                    eno = rlo
                elif op == "CALL":
                    if rlo:
                        self._call(args[0], args[1:], local, depth)
                    eno = rlo
                elif op != "NOP":
                    eno = self._action(op, args, local) if rlo else False
            except AwlError as exc:
                if not getattr(exc, "source_line", None):
                    error = AwlError(f"{self.program.name} 第 {ins.line} 行（{name} {op}）：{exc}")
                    error.source_line = ins.line
                    raise error from None
                raise
            pc += 1
        return stack[0]

    @staticmethod
    def _logic(stack, op, value):
        if op == "LD":
            stack.insert(0, value)
            stack.pop()
        elif op == "A":
            stack[0] = stack[0] and value
        else:
            stack[0] = stack[0] or value

    def _action(self, op, args, local):
        if op in ("MOVB", "MOVW", "MOVD"):
            self._write(args[1], local, self._read(args[0], local))
        elif op == "ITB":
            value = signed(self._read(args[0], local), 2)
            if not 0 <= value <= 255:
                self._status_bit(1, True)
                return False
            self._status_bit(1, False)
            self._write(args[1], local, value)
        elif op in ("+I", "-I", "+D", "-D", "MUL", "INCW", "DECW", "INCD", "DECD"):
            return self._arithmetic(op, args, local)
        elif op in ("S", "R"):
            self._set_reset(args[0], self._read(args[1], local) & 255, op == "S", local)
        elif op == "FILL":
            value, target, count = args
            count = self._read(count, local) & 255
            data, offset = self._span(target, local, count * 2)
            word = (self._read(value, local) & 0xffff).to_bytes(2, "big")
            data[offset:offset + count * 2] = word * count
        elif op in ("ATT", "FIFO"):
            return self._table(op, args, local)
        elif op in ("ENI", "DISI"):
            self.interrupts_enabled = op == "ENI"
        elif op == "ATCH":
            event = self._read(args[1], local)
            if event not in HSC_EVENTS:
                raise AwlError(f"不支持的中断事件 {event}")
            self.interrupts[event] = args[0]
        elif op in ("HDEF", "HSC"):
            self._configure_counter(op, args, local)
        return True

    def _status_bit(self, bit, value):
        self._write(Address("SM", 1, 0, bit), None, value)

    def _arithmetic(self, op, args, local):
        width = 4 if op.endswith("D") or op == "MUL" else 2
        dest = args[-1]
        current = signed(self._read(dest, local), 2 if op == "MUL" else width)
        if len(args) == 1:
            value = current + (1 if op.startswith("INC") else -1)
        else:
            source = signed(self._read(args[0], local), 2 if op == "MUL" else width)
            value = current * source if op == "MUL" else current + source if op.startswith("+") else current - source
        result = signed(value, width)
        self._write(dest, local, result)
        self._status_bit(0, result == 0)
        self._status_bit(1, result != value)
        self._status_bit(2, result < 0)
        return result == value

    def _set_reset(self, start, count, value, local):
        if start.area == "T":
            if start.offset + count > 256:
                raise AwlError("定时器复位范围无效")
            for number in range(start.offset, start.offset + count):
                self.timers.pop(number, None)
            return
        if start.offset * 8 + start.bit + count > AREA_SIZES[start.area] * 8:
            raise AwlError("置位或复位范围超出内存")
        for bit in range(start.bit, start.bit + count):
            self._write(Address(start.area, start.offset + bit // 8, 0, bit % 8), local, value)

    @staticmethod
    def _timer_resolution(number):
        if number in (32, 96):
            return 1
        if number in (33, 34, 35, 36, 97, 98, 99, 100):
            return 10
        return 100

    def _update_timer(self, number, timer):
        timer.elapsed = min((self.clock - timer.start) // self._timer_resolution(number), 32767)
        timer.done = timer.elapsed >= timer.preset

    def _ton(self, number, preset, enabled):
        if not enabled:
            self.timers.pop(number, None)
            return
        timer = self.timers.setdefault(number, Timer(self.clock, preset))
        timer.preset = preset
        self._update_timer(number, timer)

    def _table(self, op, args, local):
        table = args[1] if op == "ATT" else args[0]
        data, base = self._span(table, local, 4)
        length = int.from_bytes(data[base:base + 2], "big")
        count = int.from_bytes(data[base + 2:base + 4], "big")
        self._span(table, local, 4 + 2 * length)
        if not count <= length <= 100:
            raise AwlError("队列表头无效")
        entries = base + 4
        end = entries + 2 * count
        if op == "ATT":
            self._status_bit(4, count == length)
            if count == length:
                return False
            value = self._read(args[0], local) & 0xffff
            data[end:end + 2] = value.to_bytes(2, "big")
            count += 1
        else:
            self._status_bit(5, count == 0)
            if count == 0:
                return False
            self._write(args[1], local, int.from_bytes(data[entries:entries + 2], "big"))
            data[entries:end - 2] = data[entries + 2:end]
            count -= 1
        data[base + 2:base + 4] = count.to_bytes(2, "big")
        return True

    def _configure_counter(self, op, args, local):
        number = self._read(args[0], local)
        if not 0 <= number < len(self.counters):
            raise AwlError(f"不支持的高速计数器 HC{number}")
        counter = self.counters[number]
        if op == "HDEF":
            if self._read(args[1], local) != 0 or counter.defined:
                raise AwlError("高速计数器仅支持一次模式 0 定义")
            counter.defined = True
            return
        if not counter.defined:
            raise AwlError(f"HC{number} 尚未由 HDEF 定义")
        offset = HSC_CONTROL[number]
        control = self.memory["SM"][offset]
        counter.enabled = bool(control & 0x80)
        if control & 0x10:
            counter.direction = 1 if control & 0x08 else -1
        if control & 0x20:
            counter.preset = signed(self._read(Address("SM", offset + 5, 4), None), 4)
        if control & 0x40:
            counter.value = signed(self._read(Address("SM", offset + 1, 4), None), 4)
