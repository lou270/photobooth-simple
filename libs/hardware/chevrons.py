"""The three rows of LED chevrons either side of the lens, dimmed over PWM.

Each row (the left and right chevron of the same rank, wired together) hangs
off its own MOSFET, so the three are driven independently. On the welcome
screen a slow wave, a little brighter than the ambient level, rolls towards
the lens; elsewhere they hold that ambient level. The countdown lights them
from the outside in, outer row at 3, middle at 2, inner at 1, at a level of
their own, and the shot is taken with all three at full power.

A row can be switched off for the evening, when the booth stands close to the
guests and three rows are too bright: it then stays dark through every effect,
the shot included, and the others go on as if it were lit.

The PWM comes either from the Pi's own GPIO, or from an RP2040 on the Pi's
serial port running firmware/chevrons_rp2040/main.py. The Pi can only make
PWM in software, and its jitter shows as a shimmer at low levels; the RP2040
makes it in hardware.
"""

import logging
import math
import threading
import time

try:
    from gpiozero import PWMLED
except ImportError:
    PWMLED = None

try:
    from gpiozero.pins.pigpio import PiGPIOFactory
except ImportError:
    PiGPIOFactory = None

try:
    import serial
except ImportError:
    serial = None

Logger = logging.getLogger('kivy.photobooth')

DRIVERS = ('gpio', 'serial')

# Inner (next to the lens), middle, outer: the wiring the chevrons were built with.
DEFAULT_PINS = (17, 27, 22)
# Which of those rows light up at all, in the same order.
ALL_ROWS = (True, True, True)
ROW_NAMES = ('inner', 'middle', 'outer')
DEFAULT_IDLE_PERCENT = 30
# How bright a row lit by the countdown is. The shot itself is always at 100 %.
DEFAULT_COUNTDOWN_PERCENT = 100
DEFAULT_SERIAL_PORT = '/dev/ttyAMA3'
SERIAL_BAUDRATE = 115200

# Fast enough for the eye, slow enough for the Pi's software PWM to stay
# regular: at 1 kHz its jitter showed as a visible shimmer, and MOSFET modules
# built around an optocoupler stretched every pulse until 30 % looked like full
# power. Only ever seen at the ambient level: the shot is taken at 100 %, a
# steady current the camera cannot catch as banding.
DEFAULT_PWM_FREQUENCY = 200

# Levels are brightness as the eye sees it, which grows much faster than the
# duty cycle: a 30 % duty cycle already looks nearly full. Raising to this power
# turns a perceived level into the duty cycle that produces it.
GAMMA = 2.2

# The welcome screen's wave: how much brighter than the ambient level it
# peaks, in points as the eye sees it, and how long it takes to roll from the
# outer row to the inner one and round again.
DEFAULT_WAVE_PERCENT = 15
DEFAULT_WAVE_SECONDS = 3.0
# Where each row's crest sits in the period, inner first: the outer row
# leads, so the wave travels towards the lens.
WAVE_CRESTS = (2 / 3, 1 / 3, 0.0)
WAVE_HALF_WIDTH = 0.35
FRAME_SECONDS = 1 / 50


def wave_levels(seconds, idle, boost=DEFAULT_WAVE_PERCENT / 100, period=DEFAULT_WAVE_SECONDS):
    """Brightness of each row, inner first, `seconds` into the welcome wave."""
    phase = (seconds / period) % 1.0
    peak = min(1.0, idle + boost)
    levels = []
    for crest in WAVE_CRESTS:
        distance = abs(phase - crest)
        distance = min(distance, 1.0 - distance)
        swell = 0.5 * (1 + math.cos(math.pi * distance / WAVE_HALF_WIDTH)) if distance < WAVE_HALF_WIDTH else 0.0
        levels.append(idle + (peak - idle) * swell)
    return levels


def countdown_levels(remaining, idle, lit=DEFAULT_COUNTDOWN_PERCENT / 100):
    """Brightness of each row, inner first, with `remaining` seconds on the counter.

    The outer row lights at 3, the middle one joins it at 2 and the inner one
    at 1, each at `lit`; a longer countdown holds the ambient level until it
    reaches 3.
    """
    return [lit if remaining <= rows_from_lens else idle for rows_from_lens in (1, 2, 3)]


def duty_cycle(level):
    """The duty cycle, 0 to 1, that looks like `level` to the eye."""
    return level ** GAMMA


class GpioRows:
    """Three gpiozero PWMLEDs, inner row first."""

    def __init__(self, rows):
        self._rows = tuple(rows)

    def write(self, duties):
        for row, duty in zip(self._rows, duties):
            row.value = duty

    def close(self):
        for row in self._rows:
            row.close()


class SerialRows:
    """Three hardware PWM outputs on an RP2040, reached over a serial port.

    Each change is one line, `L inner middle outer`, duty cycles from 0 to
    65535. The levels are resent every HEARTBEAT_SECONDS along with the ambient
    one (`I ...`): the firmware falls back to that once the booth goes quiet, so
    a crashed booth never leaves the chevrons blazing at 100 %, and an RP2040
    that rebooted is put back where it was within a second.
    """

    HEARTBEAT_SECONDS = 1

    def __init__(self, port, frequency, idle_duties):
        self._port = port
        self._duties = (0.0, 0.0, 0.0)
        self._idle_duties = tuple(idle_duties)
        self._frequency = frequency
        self._failing = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        with self._lock:
            self._send_state()
        self._heartbeat = threading.Thread(target=self._beat, name='chevrons-heartbeat', daemon=True)
        self._heartbeat.start()

    @staticmethod
    def _line(command, duties):
        return f'{command} ' + ' '.join(str(round(duty * 65535)) for duty in duties)

    def _send(self, *lines):
        try:
            self._port.write(''.join(f'{line}\n' for line in lines).encode('ascii'))
        except Exception as exc:
            # Once, not fifty times a second for the rest of the evening.
            if not self._failing:
                Logger.warning('Chevrons: serial write failed: %s', exc)
            self._failing = True
        else:
            if self._failing:
                Logger.info('Chevrons: serial link back')
            self._failing = False

    def _send_state(self):
        self._send(
            f'F {self._frequency}',
            self._line('I', self._idle_duties),
            self._line('L', self._duties),
        )

    def _beat(self):
        while not self._stop.wait(self.HEARTBEAT_SECONDS):
            with self._lock:
                self._send_state()

    def write(self, duties):
        with self._lock:
            self._duties = tuple(duties)
            self._send(self._line('L', self._duties))

    def set_idle_duties(self, idle_duties):
        """The levels, inner row first, the firmware falls back to once the booth goes quiet."""
        with self._lock:
            self._idle_duties = tuple(idle_duties)
            self._send_state()

    @property
    def failing(self):
        """True while the last write did not go through: an RP2040 unplugged since the booth started."""
        return self._failing

    def close(self):
        """Off for good: an ambient level of 0, so the firmware stays dark."""
        self._stop.set()
        self._heartbeat.join(timeout=self.HEARTBEAT_SECONDS * 2)
        with self._lock:
            self._idle_duties = self._duties = (0.0, 0.0, 0.0)
            self._send_state()
        try:
            self._port.close()
        except Exception:
            pass


class Chevrons:
    """Contract for the chevrons.

    `NullChevrons` implements every effect as a no-op, so the application can
    call them unconditionally whether the hardware is present or not.
    """

    def idle(self):
        pass

    def wave(self):
        pass

    def show_countdown(self, remaining):
        pass

    def flash(self):
        pass

    def off(self):
        pass

    def is_failing(self):
        """True when the hardware stopped answering after the booth started."""
        return False

    def set_levels(self, idle_percent=None, countdown_percent=None, lit_rows=None):
        """New levels at rest and in a countdown, and which rows light up, taken in at once.

        None keeps a setting as it is, and so does None for one row in `lit_rows`.
        """

    def close(self):
        """Off, and the hardware released: the booth is shutting down."""


class NullChevrons(Chevrons):
    """Chevrons that do nothing: used when the hardware is absent or disabled."""


class PwmChevrons(Chevrons):
    """The effects, played on rows whose `write()` takes three duty cycles."""

    WORKER_STOP_TIMEOUT_SECONDS = 1

    def __init__(self, rows, idle_percent=DEFAULT_IDLE_PERCENT, wave_percent=DEFAULT_WAVE_PERCENT,
                 wave_seconds=DEFAULT_WAVE_SECONDS, countdown_percent=DEFAULT_COUNTDOWN_PERCENT, lit_rows=ALL_ROWS):
        self._rows = rows
        self._lit_rows = tuple(bool(lit) for lit in lit_rows)
        self._idle = min(100, max(0, idle_percent)) / 100
        self._countdown = min(100, max(0, countdown_percent)) / 100
        self._wave_boost = min(100, max(0, wave_percent)) / 100
        self._wave_period = max(FRAME_SECONDS, wave_seconds)
        self._proc = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def _set(self, levels):
        self._rows.write([duty_cycle(level) if lit else 0.0 for level, lit in zip(levels, self._lit_rows)])

    def _stop_worker(self):
        if self._proc and self._proc.is_alive():
            self._stop.set()
            self._proc.join(timeout=self.WORKER_STOP_TIMEOUT_SECONDS)
            if self._proc.is_alive():
                Logger.warning('Chevrons: wave thread did not stop cleanly')
        self._proc = None
        self._stop.clear()

    def _show(self, levels):
        with self._lock:
            self._stop_worker()
            self._set(levels)

    def _hold(self, level):
        self._show([level] * 3)

    def idle(self):
        Logger.info('Chevrons: idle() at %d%%.', round(self._idle * 100))
        self._hold(self._idle)

    def flash(self):
        Logger.info('Chevrons: flash().')
        self._hold(1.0)

    def off(self):
        Logger.info('Chevrons: off().')
        self._hold(0.0)

    def close(self):
        self.off()
        self._rows.close()

    def is_failing(self):
        # Only the serial link can tell: a GPIO pin is driven whether or not
        # anything is wired to it.
        return bool(getattr(self._rows, 'failing', False))

    def set_levels(self, idle_percent=None, countdown_percent=None, lit_rows=None):
        """Tried from the service screen: the rest level and the rows lit show
        at once, the countdown's level at the next countdown."""
        if countdown_percent is not None:
            self._countdown = min(100, max(0, countdown_percent)) / 100
        if idle_percent is None and lit_rows is None:
            return
        if idle_percent is not None:
            self._idle = min(100, max(0, idle_percent)) / 100
        if lit_rows is not None:
            self._lit_rows = tuple(old if new is None else bool(new) for old, new in zip(self._lit_rows, lit_rows))
        set_idle_duties = getattr(self._rows, 'set_idle_duties', None)
        if set_idle_duties is not None:
            # A row switched off stays dark when the RP2040 falls back too.
            set_idle_duties([duty_cycle(self._idle) if lit else 0.0 for lit in self._lit_rows])
        self.idle()

    def show_countdown(self, remaining):
        """Light the rows for the number on screen.

        Driven by the screen at each tick rather than by a timer of its own, so
        the rows can never drift from the number the guests are reading.
        """
        Logger.info('Chevrons: show_countdown(%s).', remaining)
        self._show(countdown_levels(remaining, self._idle, self._countdown))

    def wave(self):
        Logger.info('Chevrons: wave().')
        if not self._wave_boost:
            # A flat wave: nothing to redraw fifty times a second.
            self._hold(self._idle)
            return
        with self._lock:
            self._stop_worker()
            self._proc = threading.Thread(target=self._wave, name='chevrons-wave', daemon=True)
            self._proc.start()

    def _wave(self):
        start = time.monotonic()
        while True:
            self._set(wave_levels(time.monotonic() - start, self._idle, self._wave_boost, self._wave_period))
            if self._stop.wait(FRAME_SECONDS):
                return


def _pin_factory():
    """The pigpio daemon when it runs, else gpiozero's own choice.

    pigpio times the pulses by DMA, so they stay regular whatever the CPU is
    doing; the default factory toggles the pins from a thread, and assembling a
    collage is enough to make the chevrons waver.
    """
    if PiGPIOFactory is None:
        return None, 'default (pigpio not installed)'
    try:
        return PiGPIOFactory(), 'pigpio'
    except Exception as exc:
        return None, f'default (pigpiod unreachable: {exc})'


def _open_gpio_rows(pins, frequency):
    if PWMLED is None:
        raise RuntimeError('gpiozero is not installed')
    factory, factory_name = _pin_factory()
    rows = []
    try:
        for pin in pins:
            rows.append(PWMLED(pin, frequency=frequency, pin_factory=factory))
    except Exception:
        # Release the pins already claimed, so a retry or another tool can have them.
        for row in rows:
            row.close()
        raise
    description = f"GPIO {', '.join(str(pin) for pin in pins)}, pin factory {factory_name}"
    return GpioRows(rows), description


def _open_serial_rows(port, frequency, idle_percent, lit_rows):
    if serial is None:
        raise RuntimeError('pyserial is not installed')
    link = serial.Serial(port, SERIAL_BAUDRATE, write_timeout=1)
    # What the firmware falls back to when the booth goes quiet: a row switched
    # off must stay dark then too.
    idle_duty = duty_cycle(min(100, max(0, idle_percent)) / 100)
    idle_duties = [idle_duty if lit else 0.0 for lit in lit_rows]
    return SerialRows(link, frequency, idle_duties), f'RP2040 on {port}'


def create_chevrons(enabled=True, driver='gpio', pins=DEFAULT_PINS, idle_percent=DEFAULT_IDLE_PERCENT,
                    frequency=DEFAULT_PWM_FREQUENCY, serial_port=DEFAULT_SERIAL_PORT,
                    wave_percent=DEFAULT_WAVE_PERCENT, wave_seconds=DEFAULT_WAVE_SECONDS,
                    countdown_percent=DEFAULT_COUNTDOWN_PERCENT, lit_rows=ALL_ROWS):
    """Return usable chevrons, never raising.

    `lit_rows` says which rows, inner first, light up at all: the others stay
    dark, but keep their pin or their output so they are never left floating.

    A missing library, a machine that is not a Pi or an unplugged RP2040 must
    degrade to a booth that still takes photos, not to one that refuses to start.
    """
    if not enabled:
        Logger.info('Chevrons: disabled by configuration')
        return NullChevrons()

    try:
        if driver == 'serial':
            rows, description = _open_serial_rows(serial_port, frequency, idle_percent, lit_rows)
        else:
            rows, description = _open_gpio_rows(pins, frequency)
    except Exception as exc:
        Logger.warning('Chevrons: unavailable (%s), continuing without them', exc)
        return NullChevrons()

    lit_names = [name for name, lit in zip(ROW_NAMES, lit_rows) if lit]
    Logger.info('Chevrons: enabled on %s, rows lit: %s, ambient %s%%, wave +%s%% every %s s, countdown %s%%, %s Hz',
                description, ', '.join(lit_names) or 'none', idle_percent, wave_percent, wave_seconds,
                countdown_percent, frequency)
    chevrons = PwmChevrons(rows, idle_percent=idle_percent, wave_percent=wave_percent, wave_seconds=wave_seconds,
                           countdown_percent=countdown_percent, lit_rows=lit_rows)
    chevrons.idle()
    return chevrons
