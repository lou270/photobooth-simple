"""Setting the host's clock and switching it off, from a booth with no keyboard.

Nothing here reaches the host: every test hands set_clock() and the power calls
a recorder in place of the commands, and a clock of its own. That is also how
the one thing that matters about the clock is held: a time service started
again too early puts the clock back where it was, and restarting the booth must
never be what does that.
"""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))
from libs import system_control
from libs.system_control import DENIED, FAILED, UNAVAILABLE, Result

# What the operator's watch says, and so what they set the booth to.
MOMENT = datetime(2026, 12, 8, 21, 42)


class Host:
    """Answers the commands the way a booth's host would, and remembers them.

    `clock` is what the host believes the time is, before anyone sets it.
    """

    def __init__(self, clock=MOMENT - timedelta(days=40), ntp='yes', answers=None):
        self.clock = clock.timestamp()
        self.ntp = ntp
        self.answers = dict(answers or {})
        self.commands = []

    def now(self):
        return self.clock

    def later(self, **delta):
        self.clock += timedelta(**delta).total_seconds()

    def __call__(self, command, timeout=None):
        words = [word for word in command if not word.startswith('--')]
        self.commands.append(' '.join(words))
        key = ' '.join(words[:2])
        if key in self.answers:
            answer = self.answers[key]
            if isinstance(answer, list):
                answer = answer.pop(0) if len(answer) > 1 else answer[0]
            if not answer.ok:
                return answer
        if words[:2] == ['timedatectl', 'show']:
            return Result(True, None, self.ntp)
        if words[:2] == ['timedatectl', 'set-ntp']:
            self.ntp = 'yes' if words[2] == 'true' else 'no'
        if words[:2] == ['timedatectl', 'set-time']:
            self.clock = datetime.strptime(words[2], '%Y-%m-%d %H:%M:%S').timestamp()
        return Result(True, None, '')

    def set_clock(self, moment=MOMENT, **kwargs):
        return system_control.set_clock(moment, run=self, now=self.now, **kwargs)

    def resume(self, **kwargs):
        return system_control.resume_time_sync(run=self, now=self.now, **kwargs)


def a_pi_that_lost_its_clock():
    """Unplugged for weeks with no clock of its own: it reads the last evening."""
    return Host(clock=MOMENT - timedelta(days=40))


def a_booth_reading_two_hours_ahead():
    return Host(clock=MOMENT + timedelta(hours=2))


@pytest.fixture(autouse=True)
def a_booth_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(system_control, 'NTP_PAUSED_MARKER', tmp_path / '.ntp_paused')
    monkeypatch.setattr(system_control, 'CLOCK_SET_MARKER', tmp_path / '.clock_set')
    monkeypatch.setattr(system_control, 'BOOT_ID_PATH', tmp_path / 'boot_id')
    monkeypatch.setattr(system_control, '_clock_set_in_this_run', False)
    (tmp_path / 'boot_id').write_text('this-power-up\n')


# --- setting it ------------------------------------------------------------------

def test_a_clock_the_time_service_owns_is_freed_before_it_is_set():
    host = a_pi_that_lost_its_clock()

    result = host.set_clock()

    assert result.ok
    assert host.commands[:3] == [
        'timedatectl show -p NTP',
        'timedatectl set-ntp false',
        'timedatectl set-time 2026-12-08 21:42:00',
    ]


def test_a_clock_set_forwards_gives_the_time_service_straight_back():
    """The usual case, and the host is left as it was found: the time service
    only moves a clock that reads earlier than the time it saved."""
    host = a_pi_that_lost_its_clock()

    host.set_clock()

    assert host.commands[-1] == 'timedatectl set-ntp true'
    assert not system_control.NTP_PAUSED_MARKER.exists()


def test_a_host_that_keeps_its_own_time_is_only_set():
    host = Host(ntp='no')

    host.set_clock()

    assert host.commands == ['timedatectl show -p NTP', 'timedatectl set-time 2026-12-08 21:42:00']
    assert not system_control.NTP_PAUSED_MARKER.exists()


def test_a_time_service_still_stopping_is_waited_for():
    """timedated refuses a new request until the last one is done."""
    busy = Result(False, FAILED, 'Failed to set time: Previous request is not finished, refusing.')
    host = a_pi_that_lost_its_clock()
    host.answers['timedatectl set-time'] = [busy, busy, Result(True, None, '')]
    naps = []

    result = host.set_clock(sleep=naps.append)

    assert result.ok
    assert len(naps) == 2


def test_a_clock_the_booth_may_not_set_leaves_the_host_as_it_was():
    refused = Result(False, DENIED, 'Failed to set time: Interactive authentication required.')
    host = a_pi_that_lost_its_clock()
    host.answers['timedatectl set-time'] = refused

    result = host.set_clock()

    assert result == refused
    assert host.commands[-1] == 'timedatectl set-ntp true', 'the time service is given back'
    assert not system_control.NTP_PAUSED_MARKER.exists()
    assert not system_control.clock_set_by_hand()


def test_a_machine_without_the_tool_says_so():
    host = Host(answers={'timedatectl show': Result(False, UNAVAILABLE, 'timedatectl')})

    result = host.set_clock()

    assert result.reason == UNAVAILABLE
    assert host.commands == ['timedatectl show -p NTP']


# --- a clock set backwards ---------------------------------------------------------

def test_a_clock_set_backwards_keeps_the_time_service_stopped():
    """Started, it would put back the time it saved as it stopped: 21:42 again."""
    host = a_booth_reading_two_hours_ahead()

    host.set_clock()

    assert 'timedatectl set-ntp true' not in host.commands
    assert system_control.NTP_PAUSED_MARKER.exists()


def test_restarting_the_booth_does_not_undo_a_clock_set_backwards():
    """Saving the settings restarts the application, minutes after the clock was
    set: that is exactly when starting the time service would undo it."""
    host = a_booth_reading_two_hours_ahead()
    host.set_clock()

    host.later(minutes=10)
    host.resume()   # the application stops
    host.resume()   # and starts again

    assert 'timedatectl set-ntp true' not in host.commands
    assert host.now() == pytest.approx((MOMENT + timedelta(minutes=10)).timestamp())


def test_switching_off_does_not_undo_it_either():
    host = a_booth_reading_two_hours_ahead()
    host.set_clock()

    system_control.power_off(run=host, now=host.now)

    assert host.commands[-1] == 'systemctl poweroff'
    assert 'timedatectl set-ntp true' not in host.commands


def test_switching_off_gives_the_time_service_back_when_it_is_safe_to():
    """It saves the clock as it shuts down: where the next power-up starts from."""
    host = a_booth_reading_two_hours_ahead()
    host.set_clock()
    host.later(hours=3)

    system_control.reboot(run=host, now=host.now)

    assert host.commands[-2:] == ['timedatectl set-ntp true', 'systemctl reboot']


def test_the_time_service_comes_back_once_it_can_no_longer_move_the_clock():
    """Past the reading it saved, starting it changes nothing."""
    host = a_booth_reading_two_hours_ahead()
    host.set_clock()

    host.later(hours=2, minutes=5)
    host.resume()

    assert host.commands[-1] == 'timedatectl set-ntp true'
    assert not system_control.NTP_PAUSED_MARKER.exists()


def test_a_typo_corrected_backwards_holds():
    """Set forwards by mistake, then back: the time service came back in between
    and saved the mistake, which is the reading it must not be started before."""
    host = a_pi_that_lost_its_clock()
    host.set_clock(MOMENT + timedelta(hours=10))   # 07:42 the next morning, typed for 21:42

    host.set_clock(MOMENT)
    host.later(minutes=1)
    host.resume()

    assert host.commands[-1] == 'timedatectl set-time 2026-12-08 21:42:00'
    assert system_control.NTP_PAUSED_MARKER.exists()


def test_a_second_setting_that_fails_does_not_undo_the_first():
    host = a_booth_reading_two_hours_ahead()
    host.set_clock()
    host.answers['timedatectl set-time'] = Result(False, FAILED, 'Failed to set time: Invalid argument')

    host.set_clock()

    assert 'timedatectl set-ntp true' not in host.commands
    assert system_control.NTP_PAUSED_MARKER.exists()
    assert system_control.clock_set_by_hand()


def test_a_time_service_the_booth_did_not_stop_is_left_alone():
    host = Host()

    assert host.resume().ok
    assert host.commands == []


def test_a_marker_nobody_can_read_holds_nothing_back():
    system_control.NTP_PAUSED_MARKER.write_text('left by an older version\n')
    host = Host(ntp='no')

    host.resume()

    assert host.commands == ['timedatectl set-ntp true']


# --- remembering that it was set -----------------------------------------------------

def test_a_clock_set_by_hand_stays_set_across_a_restart_of_the_booth():
    """What matters is this power-up of the machine, not this run of the application."""
    a_pi_that_lost_its_clock().set_clock()
    system_control._clock_set_in_this_run = False  # the application starts again

    assert system_control.clock_set_by_hand()


def test_a_machine_powered_up_again_has_forgotten_its_clock(tmp_path):
    a_pi_that_lost_its_clock().set_clock()
    system_control._clock_set_in_this_run = False
    (tmp_path / 'boot_id').write_text('the-next-power-up\n')

    assert not system_control.clock_set_by_hand()


# --- power -------------------------------------------------------------------------

@pytest.mark.parametrize('ask, verb', [(system_control.power_off, 'poweroff'), (system_control.reboot, 'reboot')])
def test_leaving_goes_through_systemd(ask, verb):
    host = Host()

    assert ask(run=host).ok
    assert host.commands == [f'systemctl {verb}']


def test_a_command_that_does_not_exist_is_reported_not_raised():
    result = system_control.run_command(['a-command-no-machine-has-photobooth'])

    assert result == Result(False, UNAVAILABLE, 'a-command-no-machine-has-photobooth')


def test_the_commands_never_wait_for_a_password_nobody_can_type():
    assert '--no-ask-password' in system_control.TIMEDATECTL
    assert '--no-ask-password' in system_control.SYSTEMCTL


# --- the debug hotspot ---------------------------------------------------------

def test_the_hotspot_is_read_from_networkmanager():
    answers = {'802-11-wireless.ssid': 'photobooth-debug', '802-11-wireless-security.psk': 'a:b\\c'}

    def run(command):
        return Result(True, None, next(value for key, value in answers.items() if key in command))

    assert system_control.read_debug_hotspot(run=run) == ('photobooth-debug', 'a:b\\c')


@pytest.mark.parametrize('answer', [Result(False, DENIED, 'a password is required'), Result(True, None, '')])
def test_a_hotspot_that_cannot_be_read_is_an_error(answer):
    with pytest.raises(RuntimeError):
        system_control.read_debug_hotspot(run=lambda command: answer)


def test_sudo_allows_the_very_command_the_booth_runs():
    """sudo compares it word for word: any difference and the password is refused."""
    root = Path(__file__).resolve().parents[1]
    rule = (root / 'setup/templates/photobooth-hotspot.sudoers.tmpl').read_text().splitlines()[-1]
    allowed = rule.split('NOPASSWD: ')[1].replace('${DEBUG_HOTSPOT_CONNECTION}', system_control.HOTSPOT_CONNECTION)

    assert allowed.split() == system_control.READ_HOTSPOT_PASSWORD[2:]
    assert f'DEBUG_HOTSPOT_CONNECTION={system_control.HOTSPOT_CONNECTION}\n' in (root / 'setup/lib.sh').read_text()
