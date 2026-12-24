"""What the service screen asks of the host: set its clock, switch it off, start it again.

The booth runs as an ordinary user, alone on the screen, with no keyboard to
type a password on. These go through systemd's own tools, which ask polkit
whether that user may: install.sh writes the rule that says yes
(setup/templates/49-photobooth-service.rules.tmpl). Without it, or on a machine
that is not the booth, every call here comes back refused and says why; none of
them raises.

Kept free of Kivy: the callers run these off the UI thread.
"""

import logging
import subprocess
import time
from collections import namedtuple
from pathlib import Path

Logger = logging.getLogger('kivy.photobooth')

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Written while the booth holds the host's time synchronisation off, and holds
# what the clock read when it was stopped: see set_clock(). Beside config.ini,
# so it survives the power being pulled.
NTP_PAUSED_MARKER = PROJECT_ROOT / '.ntp_paused'
# How far past that reading the clock must be before the time service is
# started again: it saves its own timestamp a moment after it is told to stop.
RESUME_MARGIN_SECONDS = 30
# Which power-up the clock was last set by hand in: see clock_set_by_hand().
CLOCK_SET_MARKER = PROJECT_ROOT / '.clock_set'
BOOT_ID_PATH = Path('/proc/sys/kernel/random/boot_id')

COMMAND_TIMEOUT_SECONDS = 15
# The booth is being stopped: systemd gives it fifteen seconds in all.
QUICK_TIMEOUT_SECONDS = 3

# Why a command did not do what was asked. UNAVAILABLE: the tool does not exist
# here, a development machine. DENIED: polkit said no, the rule is missing.
UNAVAILABLE, DENIED, FAILED = 'unavailable', 'denied', 'failed'

Result = namedtuple('Result', 'ok reason detail')
DONE = Result(True, None, '')

# --no-ask-password: with no rule allowing it, these would otherwise wait for a
# password on the booth's console, which nobody can type.
TIMEDATECTL = ['timedatectl', '--no-ask-password']
SYSTEMCTL = ['systemctl', '--no-ask-password']

_DENIED_WORDS = ('authentication', 'not authorized', 'access denied', 'permission denied')
# timedated starts and stops the time service in the background, and refuses a
# new request until that is done.
_BUSY_WORDS = 'not finished'
SET_TIME_ATTEMPTS = 12
SET_TIME_RETRY_SECONDS = 0.3

_clock_set_in_this_run = False


def run_command(command, timeout=COMMAND_TIMEOUT_SECONDS):
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                   stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return Result(False, UNAVAILABLE, command[0])
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Result(False, FAILED, str(exc))
    if completed.returncode == 0:
        return Result(True, None, completed.stdout.strip())
    detail = (completed.stderr or completed.stdout).strip()
    denied = any(word in detail.lower() for word in _DENIED_WORDS)
    Logger.warning('SystemControl: %s failed: %s', ' '.join(command), detail)
    return Result(False, DENIED if denied else FAILED, detail)


# --- the clock -----------------------------------------------------------------

def _boot_id():
    try:
        return BOOT_ID_PATH.read_text().strip()
    except OSError:
        return None


def clock_set_by_hand():
    """True once the clock was set from the booth since the machine was powered.

    A Pi keeps no clock while unplugged, so what matters is this power-up, not
    this run of the application: restarting the booth does not unset the clock.
    """
    if _clock_set_in_this_run:
        return True
    boot_id = _boot_id()
    if boot_id is None:
        return False
    try:
        return CLOCK_SET_MARKER.read_text().strip() == boot_id
    except OSError:
        return False


def _remember_clock_set():
    global _clock_set_in_this_run
    _clock_set_in_this_run = True
    boot_id = _boot_id()
    if boot_id is None:
        return
    try:
        CLOCK_SET_MARKER.write_text(boot_id + '\n')
    except OSError as exc:
        Logger.warning('SystemControl: cannot note that the clock was set: %s', exc)


def _held_since():
    """What the clock read when the time service was stopped, or None when it was not."""
    try:
        return float(NTP_PAUSED_MARKER.read_text().split()[0])
    except OSError:
        return None
    except (ValueError, IndexError):
        # A marker nobody can read holds nothing back.
        return 0.0


def _hold_time_sync(reading):
    # The latest reading wins: it is the one the time service saved as it stopped.
    reading = max(reading, _held_since() or 0.0)
    try:
        NTP_PAUSED_MARKER.write_text(f'{reading:.0f}\n')
    except OSError as exc:
        Logger.warning('SystemControl: cannot note that time sync is paused: %s', exc)


def set_clock(moment, run=run_command, sleep=time.sleep, now=time.time):
    """Set the host's clock to `moment`, a local datetime.

    A clock the time service owns cannot be set by hand, so that service is
    stopped first. Started again, it puts the clock back to the time it saved
    as it stopped whenever the clock reads earlier than that: a correction
    backwards - 21:40 typed for 20:40 - would be undone by the first restart
    of the booth. So it is only started again once the clock has passed that
    reading, when starting it can no longer move anything (resume_time_sync).

    Set forwards, as on a Pi that kept no clock while unplugged, the clock is
    past it at once and the time service goes straight back.
    """
    following = run(TIMEDATECTL + ['show', '-p', 'NTP', '--value'])
    if not following.ok:
        return following
    paused_now = following.detail == 'yes'
    if paused_now:
        reading = now()
        paused = run(TIMEDATECTL + ['set-ntp', 'false'])
        if not paused.ok:
            return paused
        _hold_time_sync(reading)

    stamp = moment.strftime('%Y-%m-%d %H:%M:%S')
    result = None
    for _attempt in range(SET_TIME_ATTEMPTS):
        result = run(TIMEDATECTL + ['set-time', stamp])
        if result.ok or _BUSY_WORDS not in result.detail.lower():
            break
        sleep(SET_TIME_RETRY_SECONDS)

    if result.ok:
        Logger.warning('SystemControl: clock set by hand to %s', stamp)
        _remember_clock_set()
        resume_time_sync(run=run, now=now)
    elif paused_now:
        # Nothing was changed: the host goes back to how it was found. Not when
        # the time service was already held off by an earlier setting, which
        # starting it again could undo.
        resume_time_sync(run=run, now=now, force=True)
    return result


def resume_time_sync(run=run_command, timeout=COMMAND_TIMEOUT_SECONDS, now=time.time, force=False):
    """Start the time service again if set_clock() stopped it and it is safe to.

    Called whenever the booth starts, stops, or is about to switch the machine
    off, and safe to call anytime: while the clock still reads earlier than it
    did when the time service was stopped, this does nothing, so restarting
    the booth never undoes a clock that was set backwards. `force` starts it
    regardless, for a clock that was not changed after all.
    """
    held_since = _held_since()
    if held_since is None:
        return DONE
    if not force and now() < held_since + RESUME_MARGIN_SECONDS:
        return DONE
    result = run(TIMEDATECTL + ['set-ntp', 'true'], timeout=timeout)
    if result.ok:
        try:
            NTP_PAUSED_MARKER.unlink()
        except OSError as exc:
            Logger.warning('SystemControl: cannot remove %s: %s', NTP_PAUSED_MARKER, exc)
    return result


# --- the debug hotspot ---------------------------------------------------------

# As setup/lib.sh names it.
HOTSPOT_CONNECTION = 'photobooth-debug'
# -e no: otherwise nmcli puts a backslash before every colon.
NMCLI_GET = ['/usr/bin/nmcli', '-e', 'no', '-s', '-g']
# NetworkManager only gives the password to root. install.sh lets the booth's
# user run this very command and no other: change it here and in
# setup/templates/photobooth-hotspot.sudoers.tmpl together.
READ_HOTSPOT_PASSWORD = ['sudo', '-n'] + NMCLI_GET + [
    '802-11-wireless-security.psk', 'connection', 'show', HOTSPOT_CONNECTION]
READ_HOTSPOT_SSID = NMCLI_GET + ['802-11-wireless.ssid', 'connection', 'show', HOTSPOT_CONNECTION]


def read_debug_hotspot(run=run_command):
    """(network name, password) of the debug hotspot, asked of NetworkManager.

    It is the only one that knows the password: install.sh generates it and
    keeps no copy, and nmcli may have changed it since. Raises RuntimeError
    when either cannot be read.
    """
    values = []
    for command in (READ_HOTSPOT_SSID, READ_HOTSPOT_PASSWORD):
        result = run(command)
        if not result.ok or not result.detail:
            raise RuntimeError(f'cannot read the debug hotspot: {result.detail or "empty answer"}')
        values.append(result.detail)
    return tuple(values)


# --- power ---------------------------------------------------------------------

def power_off(run=run_command, now=time.time):
    """Ask systemd to switch the machine off: it stops the booth cleanly first."""
    return _leave('poweroff', run, now)


def reboot(run=run_command, now=time.time):
    return _leave('reboot', run, now)


def _leave(verb, run, now):
    # Before, not as the booth is being stopped: the time service saves the
    # clock as it shuts down, and that is where the next power-up starts from.
    # Only if it is safe to, like everywhere else.
    resume_time_sync(run=run, timeout=QUICK_TIMEOUT_SECONDS, now=now)
    Logger.warning('SystemControl: %s requested from the service screen', verb)
    return run(SYSTEMCTL + [verb])
