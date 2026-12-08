"""The service screen: who gets in, what it shows, and what it can do to the booth.

It restarts the application and switches the machine off, on a screen every
guest can touch. So the ways in are held here as much as the screen itself: a
hold nobody makes by accident, a code when one is set, and a screen that closes
behind an operator who walked away.
"""

import os
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault('KIVY_NO_ARGS', '1')
os.environ.setdefault('KIVY_GL_BACKEND', 'mock')

sys.path.append(str(Path(__file__).resolve().parents[1]))
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.input.providers.mouse import MouseMotionEvent

from libs import event, health, i18n
from libs.hardware.chevrons import NullChevrons
from libs.health import Check, Fact
from libs.i18n import t
from libs.login_throttle import LoginThrottle
from libs.screens import ErrorScreen, ScreenNames, ServiceScreen, StartScreen
from libs.screens.popups import ChoicePopup, ClockPopup, PinPopup
from libs.screens.service import LongPressCorner, ServiceDoor, word_facts
from libs.system_control import DENIED, Result
from libs.timings import TIMINGS
from photoboothapp import PhotoboothApp


@pytest.fixture(autouse=True)
def a_clock_that_starts_here():
    """See test_ways_out: time spent in the previous test arrives on the first tick."""
    Clock.tick()
    yield


def wait_for(predicate, seconds=3.0):
    """Tick the clock until a worker thread's answer has been shown, or give up."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        Clock.tick()
        if predicate():
            return True
        time.sleep(0.01)
    return False


REPORT = [
    Check('camera', health.OK, (Fact('camera.model', {'model': 'Canon EOS 1100D'}),
                                Fact('camera.dial', {'mode': 'Manual'}))),
    Check('printer', health.FAIL, (Fact('printer.problem.paper', {}), Fact('printer.queued_many', {'count': 2}))),
    Check('system', health.WARN, (Fact('system.clock_unchecked', {}), Fact('system.version', {'version': '1.2'}))),
]


class Booth:
    """What the service screen asks of the application, recorded."""

    DATE_FORMAT = '%d/%m/%Y'
    SERVICE_PIN = None

    def __init__(self, report=REPORT, admin=True):
        self.report = report
        self.admin = admin
        self.transitions = []
        self.restarts = 0
        self.asked = []
        self.answer = Result(True, None, '')
        self.codes = []

    def get_health_report(self):
        if isinstance(self.report, Exception):
            raise self.report
        return self.report

    def transition_to(self, screen, **kwargs):
        self.transitions.append((screen, kwargs))

    def get_public_url(self, path=''):
        return 'http://192.168.8.20' + path

    def get_qr_invitation(self, url, title_key='app.qr_title'):
        return [(url, '')], t(title_key), url

    def is_admin_enabled(self):
        return self.admin

    def check_service_pin(self, digits):
        self.codes.append(digits)
        return digits == self.SERVICE_PIN, 0

    def request_restart(self):
        self.restarts += 1

    def _system(self, what, on_done):
        self.asked.append(what)
        on_done(self.answer)

    def set_system_clock(self, moment, on_done):
        self._system(('clock', moment), on_done)

    def power_off_machine(self, on_done):
        self._system('off', on_done)

    def reboot_machine(self, on_done):
        self._system('reboot', on_done)


def service(app=None, width=1024, height=600):
    Window.size = (width, height)
    Clock.tick()
    screen = ServiceScreen(app or Booth(), name=f'service-{time.monotonic_ns()}')
    screen.size = (width, height)
    screen.layout.size = (width, height)
    screen._layout()
    return screen


@pytest.fixture
def shown():
    screen = service()
    screen.on_entry({})
    assert wait_for(lambda: screen.rows['printer'].status == health.FAIL)
    yield screen
    screen.on_exit()


# --- what it shows -------------------------------------------------------------

def test_each_part_of_the_booth_says_how_it_is_doing(shown):
    assert shown.rows['camera'].detail.text == 'Canon EOS 1100D  ·  ' + t('service.facts.camera.dial', mode='Manual')
    assert shown.rows['printer'].status == health.FAIL
    assert shown.rows['system'].status == health.WARN


def test_a_line_starts_with_what_needs_doing_as_a_sentence():
    line = word_facts((Fact('printer.problem.paper', {}), Fact('printer.prints', {'count': 212})))

    assert line.startswith(t('service.facts.printer.problem.paper').capitalize())


def test_only_a_row_that_asks_for_something_is_coloured(shown):
    """Green tells an operator nothing they need to read twice."""
    fine, failing = shown.rows['camera'], shown.rows['printer']

    assert fine.detail.color != fine.icon.color
    assert failing.detail.color == failing.icon.color
    assert failing._plate_color.rgba != fine._plate_color.rgba


def test_a_part_nobody_reported_on_keeps_saying_it_is_being_checked(shown):
    assert shown.rows['lights'].detail.text == t('service.checking')


def test_a_report_that_cannot_be_read_leaves_the_screen_standing():
    """It is the screen looked at when things fail: it must not be one of them."""
    screen = service(Booth(report=RuntimeError('CUPS went away')))
    screen.on_entry({})

    assert wait_for(lambda: not screen._refreshing)
    assert screen.rows['printer'].detail.text == t('service.checking')
    screen.on_exit()


def test_the_report_is_asked_off_the_ui_thread_and_not_twice_at_once(shown):
    shown._refreshing = True
    asked = []
    shown.app.get_health_report = lambda: asked.append(1) or REPORT

    shown._refresh()

    assert asked == []


def test_the_date_is_shown_the_way_the_photos_carry_it(shown):
    assert shown.lbl_clock.text.startswith(datetime.now().strftime('%d/%m/%Y'))


@pytest.mark.parametrize('width, height', [(1024, 600), (600, 1024), (1920, 1080)])
def test_rows_and_buttons_stay_on_the_screen_and_off_each_other(width, height):
    screen = service(width=width, height=height)

    rows = [screen.rows[key] for key in ('camera', 'printer', 'network', 'storage', 'lights', 'system')]
    for upper, lower in zip(rows, rows[1:]):
        assert lower.top < upper.y
    assert rows[0].top <= screen.btn_home.y
    for button in screen.footer:
        assert 0 <= button.x and button.right <= width
        assert button.top < rows[-1].y
    left, middle, right = sorted(screen.footer, key=lambda button: button.x)
    assert left.right < middle.x and middle.right < right.x


# --- leaving -------------------------------------------------------------------

def test_the_house_goes_back_to_the_welcome_screen(shown):
    shown.home_event(None)

    assert shown.app.transitions == [(ScreenNames.START, {})]


def test_a_booth_in_maintenance_goes_back_to_its_error():
    """Opened from an error that waits for an operator, it must not hand guests
    a welcome screen that walks them into the same wall."""
    screen = service()
    screen.on_entry({'back': (ScreenNames.ERROR, {'message': 'disk full', 'show_continue': False})})

    screen.home_event(None)

    assert screen.app.transitions == [(ScreenNames.ERROR, {'message': 'disk full', 'show_continue': False})]
    screen.on_exit()


def test_an_operator_who_walked_away_does_not_leave_it_to_the_guests(monkeypatch):
    monkeypatch.setattr(TIMINGS, 'service_home', 0.05)
    screen = service()
    screen.on_entry({})

    assert wait_for(lambda: screen.app.transitions)
    assert screen.app.transitions == [(ScreenNames.START, {})]
    screen.on_exit()


def test_leaving_stops_everything_the_screen_started(shown):
    shown.clock_event(None)

    shown.on_exit()

    assert shown.popup is None
    assert shown._refresh_clock is None and shown._tick_clock is None
    assert shown._home_timeout_clock is None


# --- what it does --------------------------------------------------------------

def test_setting_the_clock_hands_the_application_the_moment_chosen(shown):
    shown.clock_event(None)
    popup = shown.popup
    assert isinstance(popup, ClockPopup)
    popup.values.update(day=8, month=12, year=2026, hour=21, minute=42)

    popup._set()

    assert shown.app.asked == [('clock', datetime(2026, 12, 8, 21, 42))]
    assert shown.popup is None


def test_a_clock_the_booth_may_not_set_says_why_and_keeps_the_numbers(shown):
    shown.app.answer = Result(False, DENIED, 'Interactive authentication required.')
    shown.clock_event(None)
    popup = shown.popup

    popup._set()

    assert shown.popup is popup
    assert popup.status.text == t('service.clock.failed.denied')
    assert not popup.btn_set.disabled


def test_restarting_the_application_is_asked_twice(shown):
    shown.restart_event(None)
    popup = shown.popup
    assert isinstance(popup, ChoicePopup)
    assert shown.app.restarts == 0

    popup.buttons[-1].dispatch('on_release')

    assert shown.app.restarts == 1


def test_cancel_is_the_first_answer_and_does_nothing(shown):
    shown.power_event(None)
    popup = shown.popup

    popup.buttons[0].dispatch('on_release')
    Clock.tick()

    assert shown.app.asked == []
    assert shown.popup is None


@pytest.mark.parametrize('button, asked', [(1, 'reboot'), (2, 'off')])
def test_switching_off_and_rebooting_go_through_the_application(shown, button, asked):
    shown.power_event(None)

    shown.popup.buttons[button].dispatch('on_release')

    assert shown.app.asked == [asked]
    assert shown._home_timeout_clock is None, 'the welcome screen must not come back meanwhile'


def test_a_machine_that_did_not_obey_gives_the_screen_back(shown):
    shown.app.answer = Result(False, DENIED, '')
    shown.power_event(None)
    popup = shown.popup

    popup.buttons[2].dispatch('on_release')

    assert popup.status.text == t('service.power.failed.denied')
    assert not popup.buttons[2].disabled
    assert shown._home_timeout_clock is not None


def test_the_admin_code_leads_to_the_admin_pages(shown, monkeypatch):
    built = {}
    monkeypatch.setattr('libs.screens.service.QRCodePopup',
                        lambda steps, **kwargs: built.update(steps=steps, **kwargs) or ChoicePopup('', '', []))

    shown.admin_qr_event(None)

    assert built['steps'] == [('http://192.168.8.20/admin', '')]
    assert built['title'] == t('service.admin_qr.title')


def test_a_closed_admin_is_said_before_anyone_scans_the_code():
    screen = service(Booth(admin=False))

    _steps, _title, hint = screen._admin_invitation()

    assert hint == t('service.admin_qr.closed')


# --- the code ------------------------------------------------------------------

class Host:
    """A screen that offers the way in: a real widget would do, this records."""

    def __init__(self, pin=None):
        self.app = Booth()
        self.app.SERVICE_PIN = pin
        self.widgets = []

    def add_widget(self, widget):
        self.widgets.append(widget)
        widget.parent = self

    def remove_widget(self, widget):
        self.widgets.remove(widget)
        widget.parent = None


def test_a_booth_without_a_code_opens_straight_away():
    host = Host(pin=None)

    ServiceDoor(host).open()

    assert host.app.transitions == [(ScreenNames.SERVICE, {'back': None})]
    assert host.widgets == []


def test_a_booth_with_a_code_asks_for_it_first():
    host = Host(pin='4821')
    door = ServiceDoor(host)

    door.open()

    assert host.app.transitions == []
    assert isinstance(door.popup, PinPopup) and door.is_open


def test_the_right_code_opens_the_screen_and_takes_the_keypad_down():
    host = Host(pin='4821')
    door = ServiceDoor(host, back=lambda: (ScreenNames.ERROR, {'message': 'x'}))
    door.open()
    keypad = door.popup

    for digit in '4821':
        keypad._press(digit)
    keypad._submit()

    assert host.app.transitions == [(ScreenNames.SERVICE, {'back': (ScreenNames.ERROR, {'message': 'x'})})]
    assert host.widgets == [] and not door.is_open


def test_a_wrong_code_says_so_and_starts_over():
    host = Host(pin='4821')
    door = ServiceDoor(host)
    door.open()
    keypad = door.popup

    for digit in '1234':
        keypad._press(digit)
    keypad._submit()

    assert host.app.transitions == []
    assert keypad.message.text == t('service.pin.wrong')
    assert keypad.dots.filled == 0


def test_a_second_press_does_not_stack_two_keypads():
    host = Host(pin='4821')
    door = ServiceDoor(host)

    door.open()
    door.open()

    assert len(host.widgets) == 1


def test_a_code_no_keypad_can_type_keeps_the_screen_closed_and_says_why():
    """SERVICE_PIN = secret: read as "no code", it would open the screen to everyone."""
    host = Host(pin='secret')
    door = ServiceDoor(host)
    door.open()
    keypad = door.popup

    keypad._press('1')
    keypad._submit()

    assert keypad.message.text == t('service.pin.invalid')
    assert host.app.codes == [] and host.app.transitions == []


def test_closing_the_keypad_tells_the_screen_behind_it():
    told = []
    host = Host(pin='4821')
    door = ServiceDoor(host, on_keypad_closed=lambda: told.append(1))
    door.open()

    door.close()
    door.close()

    assert told == [1]


def keypad(check=lambda digits: (False, 0)):
    return PinPopup(check=check, on_accepted=lambda: None)


def test_the_keypad_takes_no_more_digits_than_a_code_can_have():
    pad = keypad()

    for digit in '1234567890':
        pad._press(digit)

    assert pad._digits == '12345678'


def test_the_keypad_erases_one_digit_at_a_time():
    pad = keypad()
    for digit in '123':
        pad._press(digit)

    pad._erase()

    assert pad._digits == '12' and pad.dots.filled == 2


def test_too_many_wrong_codes_are_told_how_long_to_wait():
    pad = keypad(check=lambda digits: (False, 290))
    pad._press('1')

    pad._submit()

    assert pad.message.text == t('service.pin.locked', minutes=5)


def booth_with_code(pin, attempts=3):
    app = PhotoboothApp.__new__(PhotoboothApp)
    app.SERVICE_PIN = pin
    app._service_throttle = LoginThrottle(max_attempts=attempts, lockout_seconds=300)
    return app


def test_the_application_accepts_its_code_and_no_other():
    app = booth_with_code('4821')

    assert app.check_service_pin('4821') == (True, 0)
    assert app.check_service_pin('4822') == (False, 0)
    assert app.check_service_pin('') == (False, 0)


def test_wrong_codes_are_counted_like_wrong_admin_passwords():
    """Left alone with its guests all evening, a booth is one a patient guest
    can try every code on."""
    app = booth_with_code('4821', attempts=3)

    answers = [app.check_service_pin('0000') for _ in range(3)]

    assert answers[-1] == (False, 300)
    accepted, wait = app.check_service_pin('4821')
    assert not accepted and wait > 0, 'the right code waits too'


@pytest.mark.parametrize('pin', ['secret', '12', '123456789', None])
def test_the_application_accepts_nothing_for_a_code_that_is_not_one(pin):
    app = booth_with_code(pin)

    assert app.check_service_pin(pin or '')[0] is False


def test_one_part_that_cannot_be_checked_does_not_hide_the_others():
    app = PhotoboothApp.__new__(PhotoboothApp)
    fine = Check('camera', health.OK, ())
    for name in ('_camera_health', '_network_health', '_storage_health', '_lights_health', '_system_health'):
        setattr(app, name, lambda fine=fine: fine)

    def broken():
        raise RuntimeError('CUPS went away')

    app._printer_health = broken

    report = app.get_health_report()

    assert [check.key for check in report][1] == 'printer'
    assert report[1].status == health.WARN and report[1].facts == (Fact('unreadable', {}),)
    assert len(report) == 6


# --- the date and the time -----------------------------------------------------

def clock_at(moment):
    return ClockPopup(moment, on_set=lambda chosen: None)


def test_each_part_goes_round_at_its_ends():
    popup = clock_at(datetime(2026, 12, 31, 23, 59))

    popup.step('minute', +1)
    popup.step('hour', +1)
    popup.step('day', +1)
    popup.step('month', +1)

    assert popup.chosen() == datetime(2026, 1, 1, 0, 0)


def test_the_31st_does_not_follow_into_a_shorter_month():
    popup = clock_at(datetime(2026, 1, 31, 12, 0))

    popup.step('month', +1)

    assert popup.chosen() == datetime(2026, 2, 28, 12, 0)


def test_february_has_its_29th_in_a_leap_year():
    popup = clock_at(datetime(2028, 2, 28, 12, 0))

    popup.step('day', +1)
    assert popup.chosen().day == 29
    popup.step('day', +1)
    assert popup.chosen().day == 1


def test_the_year_stops_at_its_ends_instead_of_going_round():
    popup = clock_at(datetime(2026, 6, 15, 12, 0))

    for _ in range(200):
        popup.step('year', -1)

    assert popup.chosen().year == ClockPopup.YEARS[0]


def test_a_held_button_keeps_stepping(monkeypatch):
    """Fifty-nine taps to reach the right minute is how a clock stays wrong."""
    monkeypatch.setattr(ClockPopup, 'REPEAT_DELAY_SECONDS', 0.02)
    monkeypatch.setattr(ClockPopup, 'REPEAT_INTERVAL_SECONDS', 0.01)
    popup = clock_at(datetime(2026, 6, 15, 12, 0))

    popup._start_repeat('minute', +1)
    assert wait_for(lambda: popup.values['minute'] >= 4)
    popup._stop_repeat()
    reached = popup.values['minute']
    time.sleep(0.05)
    Clock.tick()

    assert popup.values['minute'] == reached, 'letting go stops it'


def test_the_numbers_are_shown_two_digits_wide():
    popup = clock_at(datetime(2026, 3, 7, 9, 5))

    assert [popup.value_labels[field].text for field in ClockPopup.FIELDS] == ['07', '03', '2026', '09', '05']


# --- the corner of the welcome screen ------------------------------------------

def touch_at(x, y):
    touch = MouseMotionEvent('mouse', f'service-{time.monotonic_ns()}', (0.5, 0.5))
    touch.pos = (x, y)
    return touch


def corner():
    held, tapped = [], []
    widget = LongPressCorner(0.05, lambda: held.append(1), on_tap=lambda: tapped.append(1))
    widget.pos, widget.size = (900, 500), (100, 100)
    return widget, held, tapped


def test_a_finger_held_on_the_corner_opens_the_way_in():
    widget, held, tapped = corner()
    touch = touch_at(950, 550)

    assert widget.on_touch_down(touch) is True
    assert wait_for(lambda: held)
    touch.grab_current = widget
    widget.on_touch_up(touch)

    assert held == [1] and tapped == [], 'the hold is not also a tap'


def test_a_tap_on_the_corner_starts_a_session_like_anywhere_else():
    """Every pixel of the welcome screen answers a guest: this one too."""
    widget, held, tapped = corner()
    touch = touch_at(950, 550)

    widget.on_touch_down(touch)
    touch.grab_current = widget
    widget.on_touch_up(touch)
    time.sleep(0.08)
    Clock.tick()

    assert tapped == [1] and held == []


def test_a_finger_that_slides_off_the_corner_is_neither():
    widget, held, tapped = corner()
    touch = touch_at(950, 550)
    widget.on_touch_down(touch)

    touch.pos = (400, 300)
    touch.grab_current = widget
    widget.on_touch_move(touch)
    time.sleep(0.08)
    Clock.tick()

    assert held == [] and tapped == []


def test_a_touch_elsewhere_is_left_to_the_screen():
    widget, _held, _tapped = corner()

    assert widget.on_touch_down(touch_at(100, 100)) is False


class WelcomeApp:
    SHARE = False
    WELCOME_TITLE = ''
    WELCOME_SUBTITLE = ''
    WELCOME_FONT = event.DEFAULT_WELCOME_FONT
    SLIDESHOW = False
    SLIDESHOW_IDLE_SECONDS = 60
    SLIDESHOW_PHOTO_SECONDS = 6
    PRINTER = ''
    SERVICE_PIN = None

    def __init__(self):
        self.transitions = []
        self.sessions = 0
        self.ringled = SimpleNamespace(start_rainbow=lambda: None, clear=lambda: None)
        self.chevrons = NullChevrons()

    def has_remote_capture(self):
        return False

    def start_session(self):
        self.sessions += 1

    def get_current_screen_name(self):
        return ScreenNames.START

    def transition_to(self, screen, **kwargs):
        self.transitions.append((screen, kwargs))


@pytest.mark.parametrize('width, height', [(1024, 600), (600, 1024)])
def test_the_way_in_sits_in_the_top_right_corner_of_the_welcome_screen(width, height):
    Window.size = (width, height)
    Clock.tick()
    screen = StartScreen(WelcomeApp(), name=f'welcome-service-{width}')
    screen.overlay_layout.size = (width, height)
    screen._layout_corners()

    spot = screen.service_corner
    assert (spot.right, spot.top) == (width, height)
    assert spot.width == spot.height == pytest.approx(min(width, height) * 0.16)
    # Over the layout whose every touch starts a session, or the hold would too.
    assert screen.children.index(spot) < screen.children.index(screen.overlay_layout)


def test_the_welcome_screen_opens_the_service_screen_and_starts_no_session():
    screen = StartScreen(WelcomeApp(), name='welcome-service-hold')

    screen.service_corner._fire(0)

    assert screen.app.transitions == [(ScreenNames.SERVICE, {'back': None})]
    assert screen.app.sessions == 0


def test_the_hold_is_longer_than_anyone_leans_on_a_screen():
    assert StartScreen.SERVICE_HOLD_SECONDS >= 3


# --- the error screen ----------------------------------------------------------

def error_screen():
    Window.size = (1024, 600)
    Clock.tick()
    return ErrorScreen(Booth(), name=f'error-{time.monotonic_ns()}')


def test_an_error_that_waits_for_an_operator_offers_the_service_screen():
    screen = error_screen()

    screen.on_entry({'message': 'disk full', 'show_continue': False, 'show_restart': True})

    assert screen.btn_service.parent is screen.actions
    assert screen.btn_continue.parent is None
    screen.btn_service.dispatch('on_release')
    assert screen.app.transitions == [
        (ScreenNames.SERVICE, {'back': (ScreenNames.ERROR, {'message': 'disk full', 'show_continue': False,
                                                            'show_restart': True})}),
    ]
    screen.on_exit()


def test_an_error_a_guest_continues_past_offers_them_no_such_door():
    screen = error_screen()
    screen.on_entry({'message': 'disk full', 'show_continue': False, 'show_restart': True})

    screen.on_entry({'message': 'the print failed', 'show_continue': True, 'show_restart': False})

    assert screen.btn_service.parent is None
    assert screen.btn_continue.parent is screen.actions
    screen.on_exit()


def test_both_languages_name_the_screen():
    for lang in i18n.AVAILABLE_LANGUAGES:
        assert i18n.translate(lang, 'service.title') != 'service.title'
        assert i18n.translate(lang, 'error.service') != 'error.service'
