"""What state the booth is in, said in facts an operator can act on.

Two readers. The service screen shows these to whoever is standing at the
booth, one row per organ: camera, printer, network, storage, lights, system.
tools/doctor.py asks the same probes over SSH, before the booth runs. Neither
should have to guess why a ring light stays dark or which address the QR codes
carry, and the two must not disagree about it.

Nothing here touches Kivy, and the checks take plain values rather than the
application: they are given what was observed and decide what it means, which
is what lets them be tested without a camera, a printer or a Raspberry Pi.

A check returns its facts as translation keys with their values, not as
sentences: the screen words them in the booth's language (service.facts.* in
locales/), problems first. It also names what can be done about them from the
booth - start the queue again, take a test photo - as keys the screen turns
into buttons: which remedy fits follows from the state, so it is decided where
the state is judged.
"""

import logging
import re
import socket
import subprocess
from collections import namedtuple
from pathlib import Path
from urllib.parse import urlsplit

Logger = logging.getLogger('kivy.photobooth')

# OFF is a part the operator switched off in config.ini: neither fine nor
# broken, and never a reason to call anyone.
OK, WARN, FAIL, OFF = 'ok', 'warn', 'fail', 'off'
_SEVERITY = {OFF: 0, OK: 1, WARN: 2, FAIL: 3}

Fact = namedtuple('Fact', 'key params')
Check = namedtuple('Check', 'key status facts actions', defaults=((),))

# The booth's address on the debug hotspot install.sh creates (setup/lib.sh).
# Guests are never on that network, so a code carrying it leads them nowhere.
HOTSPOT_ADDRESS = '10.42.0.1'

# A battery the body reports at or under this is worth changing before the
# evening rather than during it.
LOW_BATTERY_PERCENT = 25
LOW_SUPPLY_PERCENT = 10
# The Pi starts slowing itself down at 80 degrees, in a closed booth under a
# printer that runs warm.
HOT_DEGREES = 78

# vcgencmd get_throttled, bit by bit: the supply sagging right now, and having
# sagged at some point since the Pi started.
UNDER_VOLTAGE_NOW = 0x1
UNDER_VOLTAGE_EARLIER = 0x10000


class _Row:
    """Collects one row's facts, and keeps the worst status any of them raised."""

    def __init__(self, key):
        self.key = key
        self.status = OK
        self._problems = []
        self._facts = []
        self._actions = []

    def say(self, key, **params):
        self._facts.append(Fact(key, params))

    def offer(self, *actions):
        """What the operator can do about this row from the booth, in the order shown."""
        self._actions.extend(actions)

    def flag(self, status, key, **params):
        self._problems.append(Fact(key, params))
        if _SEVERITY[status] > _SEVERITY[self.status]:
            self.status = status

    def done(self, status=None):
        # Problems first: the row has one line, and it has to open on what
        # needs doing.
        return Check(self.key, status or self.status, tuple(self._problems + self._facts), tuple(self._actions))


def worst(checks):
    """The status of the whole booth: that of its worst row."""
    return max((check.status for check in checks), key=_SEVERITY.get, default=OK)


# --- camera --------------------------------------------------------------------

def _battery_percent(level):
    match = re.search(r'\d+', str(level))
    return int(match.group()) if match else None


def check_camera(capture, preview=None):
    """`capture` and `preview` are what each camera's describe() returned.

    `preview` only when another camera shows the live image, None otherwise.
    """
    row = _Row('camera')
    if not capture:
        row.flag(FAIL, 'camera.none')
        return row.done()

    backend = capture.get('backend', 'unknown')
    if capture.get('responding') is False:
        row.flag(FAIL, 'camera.silent')
    else:
        row.offer('test_photo')
    # Rebuilding the devices is what brings back a body that was switched off
    # and on again: the handle the booth holds on it is gone for good.
    row.offer('reconnect')

    if backend == 'fake':
        # Fine on a workstation, never on a booth in front of guests.
        row.flag(WARN, 'camera.fake')
    elif capture.get('model'):
        row.say('camera.model', model=capture['model'])
    else:
        row.say(f'camera.backend.{backend}')
    if preview:
        row.say(f'camera.preview.{preview.get("backend", "unknown")}')

    mode = capture.get('mode')
    ignored = set(capture.get('ignored_settings') or ())
    if ignored >= {'SHUTTERSPEED', 'APERTURE'}:
        row.flag(WARN, 'camera.dial_ignores_both', mode=mode)
    elif 'SHUTTERSPEED' in ignored:
        row.flag(WARN, 'camera.dial_ignores_shutter', mode=mode)
    elif 'APERTURE' in ignored:
        row.flag(WARN, 'camera.dial_ignores_aperture', mode=mode)
    elif mode:
        row.say('camera.dial', mode=mode)

    battery = capture.get('battery')
    if battery:
        percent = _battery_percent(battery)
        low = percent <= LOW_BATTERY_PERCENT if percent is not None else 'low' in str(battery).lower()
        if low:
            row.flag(WARN, 'camera.battery_low', level=battery)
        else:
            row.say('camera.battery', level=battery)
    return row.done()


# --- printer -------------------------------------------------------------------

def print_queue_problem(name):
    """Why CUPS has no usable queue called `name`: (code, detail), or (None, '').

    'no_cups': pycups is not installed. 'unreachable': the CUPS daemon does not
    answer. 'no_queue': it does, and knows no such queue; `detail` then lists
    the ones it has.
    """
    try:
        import cups
    except ImportError:
        return 'no_cups', ''
    try:
        printers = cups.Connection().getPrinters()
    except Exception as exc:
        return 'unreachable', str(exc)
    if name not in printers:
        return 'no_queue', ', '.join(sorted(printers))
    return None, printers[name].get('printer-state-message') or ''


def check_printer(configured, info=None, missing=None, prints=None, switched_off=False):
    """`configured` is PRINTER from config.ini, `info` the queue's describe().

    `info` is None when the booth found no queue at startup; `missing` is then
    the code print_queue_problem() gave. `prints` is the evening's count and
    quota, as StatsStore.get_print_limit_info() returns them. `switched_off`
    when PRINTING = False is what keeps a named queue from being used.
    """
    row = _Row('printer')
    if switched_off:
        row.say('printer.switched_off')
        return row.done(OFF)
    if not configured:
        row.say('printer.disabled')
        return row.done(OFF)

    if info is None:
        row.flag(FAIL, f'printer.missing.{missing or "unknown"}', name=configured)
        return row.done()

    problem = 'paused' if info.get('paused') else info.get('problem')
    if problem:
        row.flag(FAIL, f'printer.problem.{problem}')
    else:
        row.say('printer.ready', name=info.get('name') or configured)

    queued = info.get('queued') or 0
    if queued:
        row.say('printer.queued_one' if queued == 1 else 'printer.queued_many', count=queued)

    # One remedy per state rather than every button all the time: a queue that
    # is stuck is tried again or emptied, and only one with nothing in it and
    # nothing wrong is worth a sheet to prove it prints.
    if problem:
        row.offer('retry_printer')
    if queued:
        row.offer('clear_queue')
    if not problem and not queued:
        row.offer('test_page')

    if prints:
        if prints.get('enabled'):
            if prints.get('reached'):
                row.flag(WARN, 'printer.quota_reached', count=prints['prints'], max=prints['max_prints'])
            else:
                row.say('printer.prints_of', count=prints['prints'], max=prints['max_prints'])
        else:
            row.say('printer.prints', count=prints.get('prints', 0))

    supply = info.get('supply_percent')
    if supply is not None:
        if supply <= LOW_SUPPLY_PERCENT:
            row.flag(WARN, 'printer.supply_low', percent=supply)
        else:
            row.say('printer.supply', percent=supply)
    return row.done()


# --- network -------------------------------------------------------------------

def list_addresses():
    """The booth's own IPv4 addresses, as [(interface, address)], loopback left out."""
    try:
        import psutil
        interfaces = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except Exception as exc:
        Logger.warning('Health: cannot list the network interfaces: %s', exc)
        return []

    addresses = []
    for name, entries in interfaces.items():
        if name in stats and not stats[name].isup:
            continue
        for entry in entries:
            if entry.family != socket.AF_INET:
                continue
            # Loopback, and the address a card gives itself when nothing
            # answered its DHCP request: no phone reaches either.
            if entry.address.startswith(('127.', '169.254.')):
                continue
            addresses.append((name, entry.address))
    return addresses


def interface_kind(name):
    """'cable' or 'wifi' for an interface name, None when it does not say."""
    name = name.lower()
    if name.startswith(('eth', 'en')):
        return 'cable'
    if name.startswith(('wl', 'wi')):
        return 'wifi'
    return None


def check_network(url, addresses, web_running, guests_need_it=False, fixed=False, local_only=False):
    """Whether the address the QR codes carry is one a phone can reach.

    `url` is what the codes carry, `addresses` what list_addresses() found.
    `fixed` when REMOTE_URL sets the address by hand: it may then name a
    router that forwards to the booth, and is not judged against the booth's
    own addresses. `guests_need_it` when SHARE or REMOTE_CAPTURE puts those
    codes in front of guests: only then is a network that leads nowhere a
    fault rather than a remark.
    """
    row = _Row('network')
    host = urlsplit(url).hostname or ''
    shown = urlsplit(url).netloc or host
    on_hotspot = any(address == HOTSPOT_ADDRESS for _name, address in addresses)
    severity = FAIL if guests_need_it else WARN

    if fixed:
        row.say('network.address_fixed', address=shown)
    elif local_only:
        # WEB_HOST keeps the pages on the booth itself: said below, and not
        # as a network that is missing.
        pass
    elif host in ('127.0.0.1', 'localhost', '') or not addresses:
        row.flag(severity, 'network.no_address')
    elif host == HOTSPOT_ADDRESS:
        # The cable to the guests' router is out: the route the address is
        # derived from then runs through the hotspot, the operator's network.
        if guests_need_it:
            row.flag(FAIL, 'network.only_hotspot')
        else:
            row.say('network.address', address=shown)
    else:
        kind = next((interface_kind(name) for name, address in addresses if address == host), None)
        row.say(f'network.address_{kind}' if kind else 'network.address', address=shown)

    if on_hotspot and host != HOTSPOT_ADDRESS:
        row.say('network.hotspot')

    if not web_running:
        row.flag(FAIL, 'network.web_down')
    elif local_only:
        row.flag(severity, 'network.web_local_only')
    else:
        row.say('network.web_ok')
    # The code guests are shown, to try with one's own phone: once the pages
    # it leads to answer.
    if web_running:
        row.offer('guest_qr')
    if on_hotspot:
        row.offer('debug_wifi')
    return row.done()


# --- storage -------------------------------------------------------------------

def _gigabytes(value):
    """Whole gigabytes, or one decimal once there are few enough to count."""
    return f'{value:.0f}' if value >= 10 else f'{value:.1f}'


def check_storage(usage, min_free_gb, max_used_percent, sessions=None, usb_export=False, usb_drives=0):
    """`usage` is SessionStorage.get_disk_usage(), or None when it could not be read."""
    row = _Row('storage')
    if usage is None:
        row.flag(WARN, 'storage.unreadable')
    else:
        free, used = usage['free_gb'], usage['used_percent']
        if free < min_free_gb or used >= max_used_percent:
            # What stops the booth: is_disk_space_critical() says the same.
            row.flag(FAIL, 'storage.full', free=_gigabytes(free))
        elif free < 2 * min_free_gb or used >= max_used_percent - 5:
            row.flag(WARN, 'storage.low', free=_gigabytes(free))
        else:
            row.say('storage.free', free=_gigabytes(free))

    if sessions is not None:
        key = {0: 'storage.sessions_none', 1: 'storage.sessions_one'}.get(sessions, 'storage.sessions_many')
        row.say(key, count=sessions)
    if usb_export:
        row.say('storage.usb_present' if usb_drives else 'storage.usb_absent')
    return row.done()


# --- lights --------------------------------------------------------------------

def spi_devices():
    return sorted(path.name for path in Path('/dev').glob('spidev*'))


def led_ring_problem():
    """Why a ring light asked for cannot be driven, or None."""
    try:
        import spidev  # noqa: F401
    except ImportError:
        return 'no_spidev'
    if not spi_devices():
        return 'no_spi_device'
    return None


def chevrons_problem(driver, serial_port=None):
    """Why chevrons asked for cannot be driven, or None."""
    if driver == 'serial':
        try:
            import serial  # noqa: F401
        except ImportError:
            return 'no_pyserial'
        if not serial_port or not Path(serial_port).exists():
            return 'no_port'
        return None
    try:
        import gpiozero  # noqa: F401
    except ImportError:
        return 'no_gpiozero'
    return None


def check_lights(ring, chevrons):
    """Each part as a dict: enabled (config.ini), active (really driven).

    ring adds pixels and problem (led_ring_problem); chevrons adds driver,
    port, problem (chevrons_problem) and failing, for an RP2040 that stopped
    answering after the booth started.
    """
    row = _Row('lights')
    if not ring.get('enabled') and not chevrons.get('enabled'):
        row.say('lights.disabled')
        return row.done(OFF)

    if ring.get('enabled'):
        if ring.get('active'):
            row.say('lights.ring', pixels=ring.get('pixels'))
        else:
            row.flag(FAIL, f'lights.ring_missing.{ring.get("problem") or "unknown"}')

    if chevrons.get('enabled'):
        driver = chevrons.get('driver', 'gpio')
        if not chevrons.get('active'):
            row.flag(FAIL, f'lights.chevrons_missing.{chevrons.get("problem") or "unknown"}',
                     port=chevrons.get('port'))
        elif chevrons.get('failing'):
            row.flag(FAIL, 'lights.chevrons_silent', port=chevrons.get('port'))
        else:
            row.say(f'lights.chevrons_{driver}')

    if (ring.get('enabled') and ring.get('active')) or (chevrons.get('enabled') and chevrons.get('active')):
        row.offer('test_lights')
    return row.done()


# --- system --------------------------------------------------------------------

def _command_output(command, timeout=3):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def read_temperature():
    """The processor's temperature in degrees, or None where nothing reports one."""
    try:
        return int(Path('/sys/class/thermal/thermal_zone0/temp').read_text().strip()) / 1000.0
    except (OSError, ValueError):
        return None


def read_throttled():
    """The Pi's own account of its power supply (vcgencmd get_throttled), or None."""
    output = _command_output(['vcgencmd', 'get_throttled'])
    match = re.search(r'0x[0-9a-fA-F]+', output or '')
    return int(match.group(), 16) if match else None


def read_clock_synchronized():
    """True when the clock was set from the network, False when not, None when unknown."""
    output = _command_output(['timedatectl', 'show', '-p', 'NTPSynchronized', '--value'])
    if output is None:
        return None
    return output == 'yes'


def check_system(version, clock_synchronized=None, clock_set_by_hand=False, temperature=None, throttled=None):
    """`clock_set_by_hand` once the operator set the clock since the booth was powered.

    A booth on a travel router never hears from a time server, and a Pi keeps
    no clock while unplugged: the date printed on the photos is then whatever
    the last evening left. That is a warning until someone has looked at it,
    not for as long as there is no internet.
    """
    row = _Row('system')
    row.say('system.version', version=version)

    if clock_synchronized:
        row.say('system.clock_synchronized')
    elif clock_set_by_hand:
        row.say('system.clock_set_by_hand')
    elif clock_synchronized is False:
        row.flag(WARN, 'system.clock_unchecked')

    if temperature is not None:
        degrees = round(temperature)
        if degrees >= HOT_DEGREES:
            row.flag(WARN, 'system.hot', degrees=degrees)
        else:
            row.say('system.temperature', degrees=degrees)

    if throttled is not None:
        if throttled & UNDER_VOLTAGE_NOW:
            row.flag(FAIL, 'system.under_voltage')
        elif throttled & UNDER_VOLTAGE_EARLIER:
            row.flag(WARN, 'system.under_voltage_earlier')
        else:
            row.say('system.power_ok')
    row.offer('set_clock')
    return row.done()
