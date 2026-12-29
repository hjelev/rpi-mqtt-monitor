"""Tests for ext_sensor_lib/mfrc522.py against a simulated RC522 chip and card.
Run with: python -m unittest discover tests"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ext_sensor_lib'))

import mfrc522


def crc_a(data):
    crc = 0x6363
    for b in data:
        b ^= crc & 0xFF
        b = (b ^ (b << 4)) & 0xFF
        crc = ((crc >> 8) ^ (b << 8) ^ (b << 3) ^ (b >> 4)) & 0xFFFF
    return [crc & 0xFF, crc >> 8]


class FakeCard:
    """ISO 14443A card: IDLE -> READY (WUPA) -> ACTIVE (select) -> HALT (HLTA)."""

    def __init__(self, uid):
        self.uid = list(uid)
        self.state = 'IDLE'
        self.level = 0
        # cascade-level parts: 4-byte UIDs fit in one level, longer ones are
        # split as [CT, 3 bytes] + ... + [last 4 bytes]
        rest, self.parts = list(uid), []
        while len(rest) > 4:
            self.parts.append([0x88] + rest[:3])
            rest = rest[3:]
        self.parts.append(rest)

    def handle(self, frame, bits):
        if bits == 7 and frame == [0x52]:  # WUPA
            if self.state in ('IDLE', 'HALT'):
                self.state, self.level = 'READY', 0
                return [0x44, 0x00]
            return None
        sel = (0x93, 0x95, 0x97)
        if self.state == 'READY' and len(frame) == 2 and frame[0] == sel[self.level] and frame[1] == 0x20:
            part = self.parts[self.level]
            return part + [part[0] ^ part[1] ^ part[2] ^ part[3]]
        if self.state == 'READY' and len(frame) == 9 and frame[0] == sel[self.level] and frame[1] == 0x70:
            if crc_a(frame[:7]) != frame[7:]:
                return None
            if frame[2:6] != self.parts[self.level]:
                return None
            if self.level + 1 < len(self.parts):
                self.level += 1
                sak = 0x04
            else:
                self.state = 'ACTIVE'
                sak = 0x08
            return [sak] + crc_a([sak])
        if len(frame) == 4 and frame[:2] == [0x50, 0x00] and crc_a(frame[:2]) == frame[2:]:
            if self.state == 'ACTIVE':
                self.state = 'HALT'
            return None
        self.state = 'IDLE' if self.state != 'HALT' else 'HALT'
        return None


class FakeChip:
    """Register-level MFRC522 simulation behind spidev's xfer2()."""

    def __init__(self, version=0x92, card=None):
        self.regs = [0] * 64
        self.regs[0x37] = version
        self.fifo = []
        self.card = card
        self.closed = False
        self.alive = version not in (0x00, 0xFF)

    def close(self):
        self.closed = True

    def xfer2(self, data):
        addr, value = data
        reg = (addr >> 1) & 0x3F
        if addr & 0x80:
            if not self.alive:
                return [0, self.regs[0x37]]
            if reg == 0x09:
                return [0, self.fifo.pop(0) if self.fifo else 0]
            if reg == 0x0A:
                return [0, len(self.fifo)]
            return [0, self.regs[reg]]
        self._write(reg, value)
        return [0, 0]

    def _write(self, reg, value):
        if reg == 0x09:
            self.fifo.append(value)
        elif reg == 0x0A:
            if value & 0x80:
                self.fifo = []
        elif reg == 0x04:   # ComIrqReg: writing with bit7 clear clears the given bits
            self.regs[reg] &= ~value & 0x7F
        elif reg == 0x05:
            self.regs[reg] &= ~value & 0x7F
        elif reg == 0x01:
            self.regs[reg] = value
            if value == 0x03:  # CalcCRC
                crc = crc_a(self.fifo)
                self.fifo = []
                self.regs[0x22], self.regs[0x21] = crc
                self.regs[0x05] |= 0x04
        elif reg == 0x0D:
            self.regs[reg] = value & 0x7F
            if value & 0x80 and self.regs[0x01] == 0x0C:  # StartSend during Transceive
                frame, self.fifo = self.fifo, []
                bits = value & 0x07
                resp = self.card.handle(frame, bits) if self.card else None
                self.regs[0x06] = 0
                if resp is None:
                    self.regs[0x04] |= 0x01  # TimerIRq
                else:
                    self.fifo = list(resp)
                    self.regs[0x0C] = 0
                    self.regs[0x04] |= 0x30
        else:
            self.regs[reg] = value


def reader_with(card=None, version=0x92):
    chip = FakeChip(version=version, card=card)
    reader = mfrc522.MFRC522(spi=chip)
    reader.init()
    return reader, chip


class ReaderTests(unittest.TestCase):
    def test_init_turns_antenna_on(self):
        reader, chip = reader_with()
        self.assertEqual(reader.version, 0x92)
        self.assertEqual(chip.regs[0x14] & 0x03, 0x03)

    def test_init_fails_without_reader(self):
        reader = mfrc522.MFRC522(spi=FakeChip(version=0x00))
        with self.assertRaises(mfrc522.MFRC522Error):
            reader.init()

    def test_no_card(self):
        reader, _ = reader_with()
        self.assertIsNone(reader.read_uid())

    def test_reads_4_byte_uid(self):
        reader, _ = reader_with(FakeCard([0xDE, 0xAD, 0xBE, 0xEF]))
        self.assertEqual(reader.read_uid(), [0xDE, 0xAD, 0xBE, 0xEF])

    def test_reads_7_byte_uid(self):
        uid = [0x04, 0xA2, 0xB3, 0xC4, 0xD5, 0xE6, 0x80]
        reader, _ = reader_with(FakeCard(uid))
        self.assertEqual(reader.read_uid(), uid)

    def test_reads_10_byte_uid(self):
        uid = list(range(1, 11))
        reader, _ = reader_with(FakeCard(uid))
        self.assertEqual(reader.read_uid(), uid)

    def test_card_left_on_reader_is_read_every_poll(self):
        card = FakeCard([1, 2, 3, 4])
        reader, _ = reader_with(card)
        for _ in range(3):
            self.assertEqual(reader.read_uid(), [1, 2, 3, 4])
        self.assertEqual(card.state, 'HALT')

    def test_bad_bcc_is_rejected(self):
        card = FakeCard([1, 2, 3, 4])
        orig = card.handle

        def corrupt(frame, bits):
            resp = orig(frame, bits)
            if frame == [0x93, 0x20]:
                resp[4] ^= 0xFF
            return resp
        card.handle = corrupt
        reader, _ = reader_with(card)
        self.assertIsNone(reader.read_uid())


class LostReaderTests(unittest.TestCase):
    def run_scanner(self, break_chip):
        """Run the scanner on a chip that breaks_chip() changes; stops after 20 polls."""
        reader, chip = reader_with()
        break_chip(chip)

        class Stop:
            polls = 0

            def is_set(self):
                return self.polls >= 20

            def wait(self, seconds):
                self.polls += 1
        mfrc522.RfidScanner(reader, lambda uid: None, check_interval=0).run(Stop())

    def test_working_reader_keeps_running(self):
        self.run_scanner(lambda chip: None)

    def test_disconnected_reader_is_reported(self):
        for value in (0x00, 0xFF):
            with self.subTest(value=value), self.assertRaises(mfrc522.MFRC522Error):
                def disconnect(chip):
                    chip.alive, chip.regs[0x37] = False, value
                self.run_scanner(disconnect)

    def test_reader_that_was_reset_is_reported(self):
        with self.assertRaises(mfrc522.MFRC522Error):
            self.run_scanner(lambda chip: chip.regs.__setitem__(0x14, 0x80))


class HelperTests(unittest.TestCase):
    def test_crc_a_reference(self):
        # HLTA is "50 00 57 CD" on the wire (ISO 14443-3)
        self.assertEqual(crc_a([0x50, 0x00]), [0x57, 0xCD])

    def test_parse_spi_address(self):
        self.assertEqual(mfrc522.parse_spi_address(0), (0, 0))
        self.assertEqual(mfrc522.parse_spi_address(None), (0, 0))
        self.assertEqual(mfrc522.parse_spi_address(1), (0, 1))
        self.assertEqual(mfrc522.parse_spi_address("0.1"), (0, 1))
        self.assertEqual(mfrc522.parse_spi_address("1.2"), (1, 2))

    def test_format_uid(self):
        self.assertEqual(mfrc522.format_uid([0x04, 0xA2, 0x0F]), "04A20F")


class ScannerTests(unittest.TestCase):
    class SeqReader:
        def __init__(self, seq):
            self.seq = list(seq)

        def read_uid(self):
            return self.seq.pop(0)

    def run_polls(self, seq, step=0.1, release=0.5):
        scans = []
        scanner = mfrc522.RfidScanner(self.SeqReader(seq), scans.append, release=release)
        for i in range(len(seq)):
            scanner.poll(now=i * step)
        return scans

    def test_card_held_on_reader_fires_once(self):
        A = [1, 2, 3, 4]
        self.assertEqual(self.run_polls([A] * 10), ["01020304"])

    def test_brief_dropout_does_not_refire(self):
        A = [1, 2, 3, 4]
        self.assertEqual(self.run_polls([A, A, None, None, A, A]), ["01020304"])

    def test_same_card_after_removal_fires_again(self):
        A = [1, 2, 3, 4]
        self.assertEqual(self.run_polls([A] + [None] * 7 + [A]), ["01020304", "01020304"])

    def test_different_card_fires_immediately(self):
        A, B = [1, 2, 3, 4], [5, 6, 7, 8]
        self.assertEqual(self.run_polls([A, B]), ["01020304", "05060708"])


if __name__ == '__main__':
    unittest.main()
