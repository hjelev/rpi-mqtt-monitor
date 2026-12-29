"""
Minimal MFRC522 (RC522) RFID reader driver over SPI, using only spidev.

No RPi.GPIO is needed (works on the Raspberry Pi 5): the chip is reset with
its SoftReset command, so the RST pin can stay tied to 3.3V.

Reads the UID (4, 7 or 10 bytes) of ISO 14443A cards and tags (MIFARE Classic,
Ultralight, NTAG21x...). Cards are woken with WUPA and halted after each read,
so a card resting on the reader is seen on every poll; RfidScanner turns that
into one event per presentation.

Wiring (SPI0, CE0 -> /dev/spidev0.0):
    SDA -> GPIO8 (CE0)   SCK  -> GPIO11   MOSI -> GPIO10   MISO -> GPIO9
    GND -> GND           RST  -> 3.3V     3.3V -> 3.3V     IRQ  -> not used
"""

import time

# registers
_COMMAND = 0x01
_COM_IEN = 0x02
_COM_IRQ = 0x04
_DIV_IRQ = 0x05
_ERROR = 0x06
_FIFO_DATA = 0x09
_FIFO_LEVEL = 0x0A
_CONTROL = 0x0C
_BIT_FRAMING = 0x0D
_COLL = 0x0E
_MODE = 0x11
_TX_CONTROL = 0x14
_TX_ASK = 0x15
_CRC_RESULT_H = 0x21
_CRC_RESULT_L = 0x22
_T_MODE = 0x2A
_T_PRESCALER = 0x2B
_T_RELOAD_H = 0x2C
_T_RELOAD_L = 0x2D
_VERSION = 0x37

# commands
_IDLE = 0x00
_CALC_CRC = 0x03
_TRANSCEIVE = 0x0C
_SOFT_RESET = 0x0F

# PICC commands
_WUPA = 0x52
_HLTA = 0x50
_SEL_CL = (0x93, 0x95, 0x97)
_CASCADE_TAG = 0x88

# VersionReg values of known chips (genuine 1.0/2.0, common clones)
KNOWN_VERSIONS = (0x88, 0x90, 0x91, 0x92, 0xB2, 0x12)


class MFRC522Error(Exception):
    pass


def parse_spi_address(value):
    """ext_sensors ID field -> (bus, device). 0 / None / '' = SPI0 CE0;
    "0.1" or "1.0" pick bus.device; a bare int picks the chip select on bus 0."""
    if value in (None, '', 0, '0'):
        return 0, 0
    if isinstance(value, int):
        return 0, value
    bus, _, dev = str(value).partition('.')
    return int(bus), int(dev or 0)


def format_uid(uid):
    return ''.join('%02X' % b for b in uid)


class MFRC522:
    def __init__(self, bus=0, device=0, speed_hz=1000000, spi=None):
        if spi is None:
            import spidev
            spi = spidev.SpiDev()
            spi.open(bus, device)
            spi.max_speed_hz = speed_hz
            spi.mode = 0
        self.spi = spi
        self.version = None

    def close(self):
        try:
            self.spi.close()
        except Exception:
            pass

    # --- register access -------------------------------------------------
    def _write(self, reg, value):
        self.spi.xfer2([(reg << 1) & 0x7E, value])

    def _read(self, reg):
        return self.spi.xfer2([((reg << 1) & 0x7E) | 0x80, 0])[1]

    def _set_bits(self, reg, mask):
        self._write(reg, self._read(reg) | mask)

    def _clear_bits(self, reg, mask):
        self._write(reg, self._read(reg) & ~mask & 0xFF)

    # --- setup -----------------------------------------------------------
    def init(self):
        """Reset and configure the chip. Raises MFRC522Error if no reader answers."""
        self._write(_COMMAND, _SOFT_RESET)
        time.sleep(0.05)
        version = self._read(_VERSION)
        if version in (0x00, 0xFF):
            raise MFRC522Error("no MFRC522 found on SPI (VersionReg=0x%02X)" % version)
        self.version = version
        # timer: ~25 ms timeout, started automatically after each transmission
        self._write(_T_MODE, 0x80)
        self._write(_T_PRESCALER, 0xA9)
        self._write(_T_RELOAD_H, 0x03)
        self._write(_T_RELOAD_L, 0xE8)
        self._write(_TX_ASK, 0x40)   # 100% ASK modulation
        self._write(_MODE, 0x3D)     # CRC preset 0x6363
        self._set_bits(_TX_CONTROL, 0x03)  # antenna on
        return version

    def check(self):
        """Raise MFRC522Error if the reader is gone or was reset since init(). Without
        this, a reader that lost power looks the same as one with no card on it."""
        version = self._read(_VERSION)
        if version != self.version:
            raise MFRC522Error("reader stopped answering (VersionReg=0x%02X)" % version)
        if self._read(_TX_CONTROL) & 0x03 != 0x03:
            raise MFRC522Error("reader was reset (antenna is off)")

    # --- low level card I/O ------------------------------------------------
    def _transceive(self, data, last_bits=0):
        """Send data to the card; return (bytes, valid bits in last byte) or None."""
        self._write(_COMMAND, _IDLE)
        self._write(_COM_IRQ, 0x7F)
        self._write(_FIFO_LEVEL, 0x80)  # flush
        for b in data:
            self._write(_FIFO_DATA, b)
        self._write(_BIT_FRAMING, last_bits & 0x07)
        self._write(_COMMAND, _TRANSCEIVE)
        self._set_bits(_BIT_FRAMING, 0x80)  # StartSend

        deadline = time.monotonic() + 0.05
        while True:
            irq = self._read(_COM_IRQ)
            if irq & 0x30:      # RxIRq | IdleIRq
                break
            if irq & 0x01 or time.monotonic() > deadline:  # TimerIRq: no answer
                self._clear_bits(_BIT_FRAMING, 0x80)
                return None
        self._clear_bits(_BIT_FRAMING, 0x80)

        if self._read(_ERROR) & 0x1B:  # BufferOvfl, CollErr, ParityErr, ProtocolErr
            return None
        n = self._read(_FIFO_LEVEL)
        out = [self._read(_FIFO_DATA) for _ in range(n)]
        return out, self._read(_CONTROL) & 0x07

    def _crc(self, data):
        self._write(_COMMAND, _IDLE)
        self._write(_DIV_IRQ, 0x04)
        self._write(_FIFO_LEVEL, 0x80)
        for b in data:
            self._write(_FIFO_DATA, b)
        self._write(_COMMAND, _CALC_CRC)
        deadline = time.monotonic() + 0.05
        while not self._read(_DIV_IRQ) & 0x04:
            if time.monotonic() > deadline:
                raise MFRC522Error("CRC calculation timed out")
        self._write(_COMMAND, _IDLE)
        return [self._read(_CRC_RESULT_L), self._read(_CRC_RESULT_H)]

    # --- ISO 14443A ----------------------------------------------------------
    def read_uid(self):
        """Wake a card in the field and return its UID as a list of bytes,
        or None when no card (or an unreadable one) is present."""
        resp = self._transceive([_WUPA], last_bits=7)
        if not resp or len(resp[0]) != 2:
            return None

        uid = []
        for sel in _SEL_CL:
            resp = self._transceive([sel, 0x20])  # anticollision
            if not resp or len(resp[0]) != 5:
                return None
            part = resp[0]
            if part[0] ^ part[1] ^ part[2] ^ part[3] != part[4]:
                return None  # BCC mismatch
            frame = [sel, 0x70] + part
            resp = self._transceive(frame + self._crc(frame))  # select
            if not resp or len(resp[0]) != 3:
                return None
            sak = resp[0][0]
            if sak & 0x04:  # UID not complete, first byte is the cascade tag
                if part[0] != _CASCADE_TAG:
                    return None
                uid.extend(part[1:4])
                continue
            uid.extend(part[:4])
            self._halt()
            return uid
        return None

    def _halt(self):
        frame = [_HLTA, 0x00]
        self._transceive(frame + self._crc(frame))  # no answer = success


class RfidScanner:
    """Polls a reader and calls on_scan(uid_hex) once each time a card is
    presented. A card must be gone for `release` seconds before the same
    card counts as a new scan, so a tag left on the reader fires only once."""

    def __init__(self, reader, on_scan, interval=0.1, release=0.5, check_interval=5):
        self.reader = reader
        self.on_scan = on_scan
        self.interval = interval
        self.release = release
        self.check_interval = check_interval
        self.current = None
        self.last_seen = 0.0

    def poll(self, now=None):
        now = time.monotonic() if now is None else now
        uid = self.reader.read_uid()
        if uid:
            uid_hex = format_uid(uid)
            if uid_hex != self.current:
                self.current = uid_hex
                self.on_scan(uid_hex)
            self.last_seen = now
        elif self.current is not None and now - self.last_seen >= self.release:
            self.current = None

    def run(self, stop_event):
        """Poll until stop_event is set. Raises MFRC522Error when the reader is lost."""
        next_check = time.monotonic() + self.check_interval
        while not stop_event.is_set():
            if time.monotonic() >= next_check:
                self.reader.check()
                next_check = time.monotonic() + self.check_interval
            self.poll()
            stop_event.wait(self.interval)
