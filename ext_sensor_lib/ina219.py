"""
Minimal INA219 (I2C current / voltage monitor) reader.

Used by UPS boards such as the Waveshare UPS Module 3S / UPS HAT (B) / (C).

The chip is only *read*: the shunt-voltage and bus-voltage registers are
valid in the power-on default configuration (and in any configuration a
vendor script may have written), so nothing is written to the device and a
UPS daemon talking to the same chip is not disturbed. Current is derived from
the shunt voltage and the shunt resistor value, so no calibration is needed.

No third-party dependencies: talks to /dev/i2c-N via ioctl, like sht21.py.
"""

import fcntl
import time

I2C_SLAVE = 0x0703

_REG_SHUNT_VOLTAGE = 0x01   # signed, LSB 10 uV
_REG_BUS_VOLTAGE = 0x02     # bits 15..3, LSB 4 mV

DEFAULT_ADDRESS = 0x40


class INA219:
    def __init__(self, bus=1, address=DEFAULT_ADDRESS):
        self.i2c = open('/dev/i2c-%s' % bus, 'rb+', 0)
        try:
            fcntl.ioctl(self.i2c, I2C_SLAVE, address)
        except Exception:
            self.i2c.close()
            raise

    def _read_register(self, register):
        self.i2c.write(bytes([register]))
        data = self.i2c.read(2)
        if len(data) != 2:
            raise IOError("short read from INA219 register 0x%02x" % register)
        return (data[0] << 8) | data[1]

    def read_shunt_voltage(self):
        """Shunt voltage in volts (signed)."""
        raw = self._read_register(_REG_SHUNT_VOLTAGE)
        if raw & 0x8000:
            raw -= 1 << 16
        return raw * 0.00001

    def read_bus_voltage(self):
        """Bus (load side) voltage in volts."""
        return (self._read_register(_REG_BUS_VOLTAGE) >> 3) * 0.004

    def close(self):
        self.i2c.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def battery_percent(voltage, cells, cell_empty=3.0, cell_full=4.2):
    """Rough state of charge from pack voltage (linear between empty and full)."""
    empty = cells * cell_empty
    full = cells * cell_full
    pct = (voltage - empty) / (full - empty) * 100
    return max(0.0, min(100.0, pct))


def read(bus=1, address=DEFAULT_ADDRESS, shunt_ohms=0.1, samples=5,
         battery_cells=0, cell_empty_v=3.0, cell_full_v=4.2,
         charge_threshold=0.05, invert_current=False):
    """
    Read the sensor and return a dict:
      voltage (V), current (A, positive = charging), power (W, signed),
      and - when battery_cells > 0 - battery (%) and charging ("ON"/"OFF").
    Shunt readings are averaged over `samples` reads to smooth out noise.
    """
    samples = max(1, int(samples))
    with INA219(bus, address) as ina:
        shunt = 0.0
        for i in range(samples):
            if i:
                time.sleep(0.01)
            shunt += ina.read_shunt_voltage()
        shunt /= samples
        voltage = ina.read_bus_voltage()

    current = shunt / shunt_ohms
    if invert_current:
        current = -current

    result = {
        "voltage": round(voltage, 3),
        "current": round(current, 3),
        "power": round(voltage * current, 3),
    }
    if battery_cells:
        result["battery"] = round(battery_percent(voltage, battery_cells, cell_empty_v, cell_full_v), 1)
        result["charging"] = "ON" if current > charge_threshold else "OFF"
    return result
