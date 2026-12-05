"""Bridge the AWL scan cycle to the Snap7 process image."""

import re
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass, field

from awl_cpu import SCAN_MS, AwlCPU, PulseSource
from awl_program import Address, AwlError, Program


@dataclass(frozen=True)
class PulseSourceSnapshot:
    frequency_millihz: int
    running: bool


@dataclass(frozen=True)
class CounterSnapshot:
    value: int
    enabled: bool
    source: int | None


@dataclass
class ScanSnapshot:
    program: Program | None
    running: bool
    scans: int
    values: dict[Address, str]
    pulses: dict[Address, int]
    rlo: bool = False
    error: str = ""
    pulse_sources: dict[int, PulseSourceSnapshot] = field(default_factory=dict)
    counters: tuple[CounterSnapshot, ...] = ()


class AwlRunner:
    def __init__(self, lock_area):
        self._lock_area = lock_area
        self._control = threading.Condition()
        self._cpu: AwlCPU | None = None
        self._running = False
        self._closed = False
        self._thread = None
        self._error = ""
        self._pulses: dict[Address, int] = {}

    @property
    def loaded(self):
        return self._cpu is not None

    def load(self, program):
        cpu = AwlCPU(program)
        with self._control, self._lock_area("Q") as outputs:
            outputs[:] = bytes(len(outputs))
            self._cpu = cpu
            self._running = False
            self._error = ""
            self._pulses = {a: 0 for a in program.watches if a.area == "Q" and a.size == 0}
            self._control.notify_all()

    def start(self):
        with self._control:
            if self._thread and self._thread.is_alive():
                return
            self._closed = False
        self._thread = threading.Thread(target=self._loop, daemon=True, name="AWL-Scan")
        self._thread.start()

    def close(self):
        with self._control:
            self._running = False
            self._closed = True
            self._control.notify_all()
        if self._thread:
            self._thread.join()

    def run(self):
        with self._control:
            self._require_cpu()
            self._running = True
            self._control.notify_all()

    def pause(self):
        with self._control:
            self._running = False
            self._control.notify_all()

    def step(self):
        with self._control:
            self._require_cpu()
            if self._running:
                raise AwlError("请先暂停再执行单次扫描")
            self._scan()

    def _require_cpu(self):
        if self._cpu is None:
            raise AwlError("请先导入 AWL 文件")
        if self._error:
            raise AwlError(self._error)

    def add_pulse_source(self):
        with self._control:
            self._require_cpu()
            number = self._cpu.next_pulse_source
            self._cpu.pulse_sources[number] = PulseSource()
            self._cpu.next_pulse_source += 1
            return number

    def remove_pulse_source(self, number):
        with self._control:
            self._require_cpu()
            if number not in self._cpu.pulse_sources:
                raise AwlError("脉冲源编号无效")
            for counter, source in enumerate(self._cpu.counter_sources):
                if source == number:
                    self._cpu.counter_sources[counter] = None
            del self._cpu.pulse_sources[number]

    def set_pulse_source(self, number, *, frequency=None, running=None):
        with self._control:
            self._require_cpu()
            if number not in self._cpu.pulse_sources:
                raise AwlError("脉冲源编号无效")
            source = self._cpu.pulse_sources[number]
            if frequency is not None:
                match = re.fullmatch(r"([0-9]{1,7})(?:\.([0-9]{1,3}))?", str(frequency).strip())
                if match:
                    whole, fraction = match.groups()
                    rate = int(whole) * 1000 + int((fraction or "").ljust(3, "0"))
                else:
                    rate = -1
                if not 0 <= rate <= 1_000_000_000:
                    raise AwlError("频率须在 0 至 1,000,000 Hz 之间，最多支持三位小数")
                source.frequency_millihz = rate
            if running is not None:
                source.running = running

    def set_counter_source(self, number, source):
        with self._control:
            self._require_cpu()
            if not 0 <= number < len(self._cpu.counters):
                raise AwlError("高速计数器编号无效")
            if source is not None and source not in self._cpu.pulse_sources:
                raise AwlError("脉冲源编号无效")
            self._cpu.counter_sources[number] = source

    def set_watch(self, address, value):
        with self._control:
            self._require_cpu()
            if address not in self._cpu.program.watches or address.area not in ("I", "M", "V", "HC"):
                raise AwlError("此点位不可编辑")
            if address.area == "HC":
                if not self._cpu.counters[address.offset].enabled:
                    raise AwlError("请先运行一轮扫描以初始化高速计数器")
                if not -(1 << 31) <= value < (1 << 31):
                    raise AwlError("高速计数值须为 32 位有符号整数")
                self._cpu.pending_counts[address.offset] = value
                return
            bits = address.size * 8 or 1
            if not 0 <= value < (1 << bits):
                raise AwlError(f"点位值须在 0 至 {(1 << bits) - 1} 之间")
            with self._lock_area(address.area) as data:
                self._cpu.memory[address.area][:] = data[:len(self._cpu.memory[address.area])]
                self._cpu._write(address, None, value)
                start, end = address.offset, address.offset + (address.size or 1)
                data[start:end] = self._cpu.memory[address.area][start:end]

    def snapshot(self):
        with self._control, ExitStack() as locks:
            cpu = self._cpu
            if cpu is None:
                return ScanSnapshot(None, False, 0, {}, {})
            memories = {area: locks.enter_context(self._lock_area(area)) for area in "IQMV"}
            for area, data in memories.items():
                cpu.memory[area][:] = data[:len(cpu.memory[area])]
            values = {address: cpu.read_watch(address) for address in cpu.program.watches}
            for address in cpu.program.watches:
                if address.area == "HC" and address.offset in cpu.pending_counts:
                    values[address] += f" → {cpu.pending_counts[address.offset]}"
            sources = {number: PulseSourceSnapshot(source.frequency_millihz, source.running)
                       for number, source in cpu.pulse_sources.items()}
            counters = tuple(CounterSnapshot(counter.value, counter.enabled, source)
                             for counter, source in zip(cpu.counters, cpu.counter_sources))
            return ScanSnapshot(cpu.program, self._running, cpu.scans, values, self._pulses.copy(),
                                cpu.last_rlo, self._error, sources, counters)

    def _loop(self):
        with self._control:
            while not self._closed:
                if not self._running:
                    self._control.wait()
                    continue
                started = time.monotonic()
                self._scan()
                self._control.wait(max(0, SCAN_MS / 1000 - (time.monotonic() - started)))

    def _scan(self):
        cpu = self._cpu
        try:
            with ExitStack() as locks:
                memories = {area: locks.enter_context(self._lock_area(area)) for area in "IQMV"}
                for area, data in memories.items():
                    cpu.memory[area][:] = data[:len(cpu.memory[area])]
                previous = {address: cpu._read(address, None) for address in self._pulses}
                cpu.scan()
                for area in "QMV":
                    memories[area][:len(cpu.memory[area])] = cpu.memory[area]
                for address, old in previous.items():
                    if not old and cpu._read(address, None):
                        self._pulses[address] += 1
        except Exception as exc:
            self._running = False
            self._error = str(exc)
            print(f"[AWL] {self._error}")
