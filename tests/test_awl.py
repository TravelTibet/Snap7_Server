import unittest
from contextlib import contextmanager

from awl_program import AREA_SIZES, Address, AwlError, parse_awl
from awl_runner import AwlRunner


class AwlScanTests(unittest.TestCase):
    def setUp(self):
        self.memory = {area: bytearray(AREA_SIZES[area]) for area in "IQMV"}

        @contextmanager
        def lock_area(area):
            yield self.memory[area]

        self.runner = AwlRunner(lock_area)

    def test_indirect_queue_and_timed_output(self):
        self.runner.load(parse_awl("""ORGANIZATION_BLOCK MAIN:OB1
BEGIN
NETWORK 1
LD SM0.1
MOVW 2, VW100
MOVD &VB108, VD20
FILL 42, *VD20, 1
NETWORK 2
LD I0.0
EU
CALL SBR0, VW108, VW0
S Q0.4, 1
NETWORK 3
LD Q0.4
TON T34, 3
A T34
R Q0.4, 1
END_ORGANIZATION_BLOCK
SUBROUTINE_BLOCK QUEUE:SBR0
VAR_INPUT
Item: WORD;
END_VAR
VAR_OUTPUT
Result: WORD;
END_VAR
BEGIN
NETWORK 1
LD SM0.0
ATT LW0, VW100
AENO
FIFO VW100, LW2
END_SUBROUTINE_BLOCK
"""))
        self.runner.step()
        self.runner.set_watch(Address("I", 0, 0), 1)
        self.runner.step()
        self.assertEqual(self.memory["V"][:2], b"\x00*")
        self.assertEqual(self.memory["V"][102:104], b"\x00\x00")
        self.assertEqual(self.memory["Q"][0], 16)
        for _ in range(3):
            self.runner.step()
        self.assertEqual(self.memory["Q"][0], 0)
        self.assertEqual(self.runner.snapshot().pulses[Address("Q", 0, 0, 4)], 1)

    def test_invalid_import_and_faulting_scan(self):
        with self.assertRaisesRegex(AwlError, r"bad.awl 第 4 行.*UNKNOWN"):
            parse_awl("ORGANIZATION_BLOCK OB1\nBEGIN\nNETWORK 1\nUNKNOWN\nEND_ORGANIZATION_BLOCK", "bad.awl")
        self.runner.load(parse_awl("""ORGANIZATION_BLOCK OB1
BEGIN
LD SM0.0
S Q0.0, 1
MOVW *VD4, VW0
END_ORGANIZATION_BLOCK
""", "fault.awl"))
        self.runner.step()
        self.assertIn("fault.awl 第 5 行", self.runner.snapshot().error)
        self.assertEqual(self.memory["Q"][0], 0)
        with self.assertRaises(AwlError):
            self.runner.run()

    def test_pulse_source_fan_out_frequency_pause_and_disconnect(self):
        program = parse_awl("""ORGANIZATION_BLOCK OB1
BEGIN
LD SM0.1
MOVB 16#98, SMB37
MOVB 16#98, SMB47
MOVB 16#98, SMB57
HDEF 0, 0
HDEF 1, 0
HDEF 2, 0
HSC 0
HSC 1
HSC 2
END_ORGANIZATION_BLOCK
""")
        self.runner.load(program)
        self.runner.step()
        self.runner.set_counter_source(1, 0)
        self.runner.set_pulse_source(0, frequency="12.5", running=True)
        self.runner.set_pulse_source(2, frequency=20_000, running=True)

        def counts_after(scans):
            for _ in range(scans):
                self.runner.step()
            return [counter.value for counter in self.runner.snapshot().counters]

        self.assertEqual(counts_after(4), [0, 0, 800])
        self.runner.set_pulse_source(0, running=False)
        self.assertEqual(counts_after(10), [0, 0, 2800])
        self.runner.set_pulse_source(0, running=True)
        self.assertEqual(counts_after(4), [1, 1, 3600])
        self.runner.set_pulse_source(0, frequency="25")
        self.assertEqual(counts_after(4), [2, 2, 4400])
        self.runner.set_counter_source(1, None)
        with self.assertRaises(AwlError):
            self.runner.set_pulse_source(0, frequency="1.0001", running=False)
        self.assertEqual(counts_after(4), [3, 2, 5200])

        added = [self.runner.add_pulse_source() for _ in range(6)]
        shared = added[-1]
        self.runner.remove_pulse_source(1)
        self.runner.set_counter_source(0, shared)
        self.runner.set_counter_source(1, shared)
        self.runner.set_pulse_source(shared, frequency="1000", running=True)
        self.assertEqual(counts_after(1), [13, 12, 5400])

        self.runner.remove_pulse_source(added[0])
        self.assertEqual(counts_after(1), [23, 22, 5600])
        self.runner.remove_pulse_source(shared)
        self.assertEqual([c.source for c in self.runner.snapshot().counters], [None, None, 2])
        self.assertEqual(counts_after(1), [23, 22, 5800])
        with self.assertRaises(AwlError):
            self.runner.set_counter_source(1, shared)
        for source in self.runner.snapshot().pulse_sources:
            self.runner.remove_pulse_source(source)
        self.assertEqual(counts_after(1), [23, 22, 5800])
        self.assertGreater(self.runner.add_pulse_source(), shared)

    def test_shared_batch_counts_after_preset_interrupt_and_honors_direction(self):
        self.runner.load(parse_awl("""ORGANIZATION_BLOCK OB1
BEGIN
LD SM0.1
MOVB 16#B8, SMB37
MOVD 3, SMD42
MOVB 16#90, SMB47
HDEF 0, 0
HDEF 1, 0
ATCH INT0, 12
ENI
HSC 0
HSC 1
END_ORGANIZATION_BLOCK
INTERRUPT_BLOCK RESET:INT0
BEGIN
LD SM0.0
INCD VD0
MOVB 16#C0, SMB37
MOVD 0, SMD38
HSC 0
END_INTERRUPT_BLOCK
"""))
        self.runner.step()
        self.runner.set_counter_source(1, 0)
        self.runner.set_pulse_source(0, frequency="1000", running=True)
        self.runner.step()
        self.assertEqual(int.from_bytes(self.memory["V"][:4], "big"), 3)
        self.assertEqual([counter.value for counter in self.runner.snapshot().counters], [1, -10, 0])
