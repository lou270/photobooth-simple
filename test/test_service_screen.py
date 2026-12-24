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
from libs.problem_log import Entry
from libs.screens.popups import CARD_ERROR_COLOR, ChoicePopup, ClockPopup, LogPopup, PhotoTestPopup, PinPopup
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
                                Fact('camera.dial', {'mode': 'Manual'})), ('test_photo', 'reconnect')),
    Check('printer', health.FAIL, (Fact('printer.problem.paper', {}), Fact('printer.queued_many', {'count': 2})),
          ('retry_printer', 'clear_queue')),
    Check('storage', health.OK, (Fact('storage.free', {'free': '41'}),)),
    Check('system', health.WARN, (Fact('system.clock_unchecked', {}), Fact('system.version', {'version': '1.2'})),
          ('set_clock',)),
]
# The printer once refilled: idle, nothing waiting.
REPORT_READY = [
    Check('printer', health.OK, (Fact('printer.ready', {'name': 'photobooth'}),), ('test_page',)),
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
        # What each of the rows' actions answers, and whether it waits to.
        self.outcomes = {}
        self.hold = False
        self.held = []
        self.problems = []
        self.photo = None
        self.devices = SimpleNamespace(get_preview_fps=lambda: 30, get_preview_frame_id=lambda: 0,
                                       get_preview=lambda aspect_ratio=None: None)

    def _act(self, what, on_done, default):
        self.asked.append(what)
        answer = lambda: on_done(*self.outcomes.get(what, default))
        if self.hold:
            self.held.append(answer)
        else:
            answer()

    def release(self):
        held, self.held = self.held, []
        for answer in held:
            answer()

    def reconnect_camera(self, on_done):
        self._act('reconnect', on_done, (True, True))

    def retry_printer(self, on_done):
        self._act('retry_printer', on_done, (True, None))

    def clear_print_queue(self, on_done):
        self._act('clear_queue', on_done, (True, (2, 0)))

    def print_test_page(self, on_done):
        self._act('test_page', on_done, (True, 41))

    def test_lights(self, on_done):
        self._act('test_lights', on_done, (True, None))

    def read_debug_hotspot(self, on_done):
        self._act('debug_wifi', on_done, (True, ('booth-debug', 'aB3dE5gH')))

    def get_debug_hotspot_invitation(self, ssid, password):
        return [(f'WIFI:{ssid}:{password}', 'join')], 'DEBUG', 'hint'

    def get_recent_problems(self, limit=40):
        return self.problems[:limit]

    def wake_camera_preview(self):
        self.asked.append('wake')

    def get_format_aspect_ratio(self, format_idx, shot_idx=0):
        return 1.5

    def take_test_photo(self, on_done):
        self._act('test_photo', on_done, (self.photo,))

    # The settings tab.
    settings_content = (Path(__file__).resolve().parents[1] / 'config.ini.example').read_text(encoding='utf-8')
    settings_refused = False
    saved = None
    prints = {'enabled': True, 'prints': 212, 'max_prints': 400}

    def get_booth_settings(self):
        from libs.booth_settings import BoothSettings
        if self.settings_refused:
            raise ValueError('config.ini: line 3 has no "="')
        return BoothSettings(self.settings_content, 'en')

    def save_booth_settings(self, settings):
        if self.saved is False:
            raise OSError('read-only file system')
        restart = settings.needs_restart()
        self.saved = [setting.key for setting in settings.changed()]
        settings.mark_saved()
        return restart

    applied = None
    camera = True
    web = True

    def apply_live_settings(self, values):
        self.applied = dict(values)

    def can_take_test_photo(self):
        return self.camera

    def is_web_server_running(self):
        return self.web

    def get_print_limit_info(self):
        return self.prints

    def reset_print_counter(self):
        self.asked.append('reset_prints')
        self.prints = dict(self.prints, prints=0)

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
    in_order = sorted(screen.footer, key=lambda button: button.x)
    assert in_order == list(screen.footer), 'what leaves the booth stays on the right'
    for left, right in zip(in_order, in_order[1:]):
        assert left.right < right.x


# --- what each row can do ------------------------------------------------------

def row_buttons(screen, key):
    return [button.text for button in screen.rows[key].buttons]


def test_a_row_carries_the_buttons_its_state_calls_for(shown):
    assert row_buttons(shown, 'camera') == [t('service.actions.test_photo'), t('service.actions.reconnect')]
    assert row_buttons(shown, 'printer') == [t('service.actions.retry_printer'), t('service.actions.clear_queue')]
    assert row_buttons(shown, 'system') == [t('service.actions.set_clock')]
    assert row_buttons(shown, 'storage') == []


def test_the_buttons_follow_the_state():
    """A refilled printer no longer needs trying again: it can prove itself instead."""
    screen = service()
    screen._show_report(REPORT)
    stuck = list(screen.rows['printer'].buttons)

    screen._show_report(REPORT_READY)

    assert row_buttons(screen, 'printer') == [t('service.actions.test_page')]
    assert all(button.parent is None for button in stuck)


def test_a_row_being_checked_keeps_the_buttons_it_had(shown):
    """Coming back to the screen must not make them blink."""
    shown.rows['camera'].show(health.OFF, t('service.checking'))

    assert len(shown.rows['camera'].buttons) == 2


@pytest.mark.parametrize('width, height', [(1024, 600), (600, 1024), (1920, 1080)])
def test_the_buttons_sit_in_their_row_and_leave_the_words_their_room(width, height):
    screen = service(width=width, height=height)
    screen._show_report(REPORT)

    for key in ('camera', 'printer', 'system'):
        row = screen.rows[key]
        buttons = row.buttons
        assert buttons
        for button in buttons:
            assert row.x < button.x and button.right < row.right
            assert row.y < button.y and button.top < row.top
        for left, right in zip(buttons, buttons[1:]):
            assert left.right < right.x
        assert row.detail.right <= buttons[0].x
        assert row.detail.width > row.width * 0.3, 'what is wrong stays readable beside its remedies'


def test_an_action_says_it_is_under_way_and_takes_no_second_press(shown):
    shown.app.hold = True
    row = shown.rows['printer']

    shown.retry_printer_event(None)

    assert row.detail.text == t('service.notes.retrying')
    assert all(button.disabled for button in row.buttons)
    assert shown.app.asked == ['retry_printer']


def test_an_action_says_how_it_went_then_lets_the_row_speak_again(shown, monkeypatch):
    monkeypatch.setattr(ServiceScreen, 'NOTE_SECONDS', 0.05)
    row = shown.rows['printer']
    state = row.detail.text

    shown.retry_printer_event(None)

    assert row.detail.text == t('service.notes.retried')
    assert not any(button.disabled for button in row.buttons)
    assert wait_for(lambda: row.detail.text == state)


def test_an_action_that_failed_says_so_in_the_colour_of_a_problem(shown):
    shown.app.outcomes['retry_printer'] = (False, None)
    row = shown.rows['printer']

    shown.retry_printer_event(None)

    assert row.detail.text == t('service.notes.retry_failed')
    assert row.detail.color == row.icon.color, 'the row is failing, and so did the remedy'


def test_the_state_goes_on_being_read_under_a_note(shown):
    """The note says how the action went; the icon keeps saying how the printer is."""
    shown.app.hold = True
    shown.retry_printer_event(None)

    shown._show_report(REPORT_READY)

    row = shown.rows['printer']
    assert row.status == health.OK
    assert row.detail.text == t('service.notes.retrying')


def test_emptying_the_queue_is_asked_twice(shown):
    shown.clear_queue_event(None)
    popup = shown.popup
    assert isinstance(popup, ChoicePopup)
    assert shown.app.asked == []

    popup.buttons[-1].dispatch('on_release')

    assert shown.app.asked == ['clear_queue']
    assert shown.popup is None
    assert shown.rows['printer'].detail.text == t('service.notes.cleared_many', count=2)


def test_cancelling_leaves_the_queue_alone(shown):
    shown.clear_queue_event(None)

    shown.popup.buttons[0].dispatch('on_release')
    Clock.tick()

    assert shown.app.asked == [] and shown.popup is None


@pytest.mark.parametrize('counts, note', [
    ((1, 0), 'service.notes.cleared_one'),
    ((0, 0), 'service.notes.cleared_many'),
    ((1, 2), 'service.notes.clear_refused'),
])
def test_emptying_the_queue_says_what_was_cancelled(shown, counts, note):
    shown.app.outcomes['clear_queue'] = (True, counts)
    shown.clear_queue_event(None)

    shown.popup.buttons[-1].dispatch('on_release')

    count = counts[1] if counts[1] else counts[0]
    assert shown.rows['printer'].detail.text == t(note, count=count)


def test_a_test_page_costs_a_sheet_and_is_asked_first(shown):
    shown.test_page_event(None)
    assert shown.app.asked == []

    shown.popup.buttons[-1].dispatch('on_release')

    assert shown.app.asked == ['test_page']
    assert shown.rows['printer'].detail.text == t('service.notes.test_page_sent')


def test_the_lights_are_played_from_their_row(shown):
    shown.test_lights_event(None)

    assert shown.app.asked == ['test_lights']
    assert shown.rows['lights'].detail.text == t('service.notes.lights_tested')


@pytest.mark.parametrize('answer, note', [
    ((True, True), 'service.notes.reconnected'),
    ((True, False), 'service.notes.reconnect_restarts'),
    ((False, None), 'service.notes.reconnect_failed'),
])
def test_reconnecting_the_camera_says_what_became_of_it(shown, answer, note):
    shown.app.outcomes['reconnect'] = answer

    shown.reconnect_event(None)

    assert shown.rows['camera'].detail.text == t(note)


def test_the_guests_code_leads_to_the_gallery(shown, monkeypatch):
    built = {}
    monkeypatch.setattr('libs.screens.service.QRCodePopup',
                        lambda steps, **kwargs: built.update(steps=steps, **kwargs) or ChoicePopup('', '', []))

    shown.guest_qr_event(None)

    assert built['steps'] == [('http://192.168.8.20/', '')]


def test_the_debug_wifi_is_written_out_and_its_code_drawn(shown):
    shown.debug_wifi_event(None)

    popup = shown.popup
    texts = [widget.text for widget in popup.walk() if hasattr(widget, 'text')]
    assert t('service.debug_wifi.name', name='booth-debug') in texts
    assert t('service.debug_wifi.password', password='aB3dE5gH') in texts
    # Nobody could preload this code: it still has to appear.
    assert wait_for(lambda: popup.qr_images[0][1].texture is not None)
    assert not any(button.disabled for button in shown.rows['network'].buttons)


def test_a_debug_wifi_that_cannot_be_read_says_so(shown):
    shown.app.outcomes['debug_wifi'] = (False, None)

    shown.debug_wifi_event(None)

    assert shown.popup is None
    assert shown.rows['network'].detail.text == t('service.notes.wifi_unreadable')


def test_the_debug_wifi_does_not_come_up_once_the_screen_is_left(shown):
    shown.app.hold = True
    shown.debug_wifi_event(None)

    shown.on_exit()
    shown.app.release()

    assert shown.popup is None


def test_leaving_forgets_the_notes_and_frees_the_buttons(shown):
    shown.app.hold = True
    shown.retry_printer_event(None)

    shown.on_exit()
    shown.on_entry({})

    row = shown.rows['printer']
    assert row.detail.text == t('service.checking')
    assert not any(button.disabled for button in row.buttons)
    assert shown._note_clocks == {}


# --- the log -------------------------------------------------------------------

def test_the_log_shows_what_went_wrong_latest_first_with_its_time(shown):
    at = datetime(2026, 12, 8, 21, 42, 7).timestamp()
    shown.app.problems = [
        Entry(at, 'ERROR', 'ProcessRunner: shot failed: [-7] I/O problem'),
        Entry(at - 60, 'WARNING', 'CupsPrinter: queue stuck'),
    ]

    shown.log_event(None)

    popup = shown.popup
    assert isinstance(popup, LogPopup)
    first, second = popup.lines
    assert '21:42:07' in first.text and 'shot failed' in first.text
    assert '21:41:07' in second.text
    assert tuple(first.color) == CARD_ERROR_COLOR and tuple(second.color) != CARD_ERROR_COLOR


def test_a_logged_line_cannot_pass_for_markup(shown):
    shown.app.problems = [Entry(0, 'WARNING', 'Config: [b]not bold[/b] & [color=ff0000]not red')]

    shown.log_event(None)

    assert '[b]' not in shown.popup.lines[0].text


def test_a_booth_with_nothing_to_report_says_so(shown):
    shown.log_event(None)

    assert shown.popup.lines == []


# --- the test photo ------------------------------------------------------------

@pytest.fixture
def photo_popup(shown, tmp_path):
    path = tmp_path / 'test_photo.jpg'
    import cv2
    import numpy as np
    cv2.imwrite(str(path), np.full((40, 60, 3), 128, dtype=np.uint8))
    shown.app.photo = str(path)
    shown.test_photo_event(None)
    return shown.popup


def test_the_test_photo_opens_on_the_live_image(shown, photo_popup):
    assert isinstance(photo_popup, PhotoTestPopup)
    assert photo_popup.state == 'preview'
    assert photo_popup.camera.parent is photo_popup.stage
    assert 'wake' in shown.app.asked, 'a DSLR asleep takes a second or two to show anything'


def test_the_photo_taken_replaces_the_live_image(shown, photo_popup):
    photo_popup._shoot_or_resume()

    assert shown.app.asked[-1] == 'test_photo'
    assert photo_popup.state == 'photo'
    assert photo_popup.photo.parent is photo_popup.stage and photo_popup.camera.parent is None
    assert photo_popup.photo.source == shown.app.photo
    assert photo_popup.btn_shoot.text == t('service.test_photo.again')


def test_the_same_button_goes_back_to_the_live_image(photo_popup):
    photo_popup._shoot_or_resume()

    photo_popup._shoot_or_resume()

    assert photo_popup.state == 'preview'
    assert photo_popup.camera.parent is photo_popup.stage


def test_nothing_is_pressed_while_the_camera_takes_the_photo(shown, photo_popup):
    shown.app.hold = True

    photo_popup._shoot_or_resume()
    photo_popup._shoot_or_resume()
    photo_popup.close()
    Clock.tick()

    assert shown.app.asked.count('test_photo') == 1
    assert photo_popup.btn_shoot.disabled and photo_popup.btn_close.disabled
    assert shown.popup is photo_popup, 'closing waits for the camera'
    shown.app.release()
    assert photo_popup.state == 'photo' and not photo_popup.btn_close.disabled


def test_a_photo_that_could_not_be_taken_says_so_and_offers_another_try(shown, photo_popup):
    shown.app.photo = None

    photo_popup._shoot_or_resume()

    assert photo_popup.state == 'failed'
    assert photo_popup.status.text == t('service.test_photo.failed')
    photo_popup._shoot_or_resume()
    assert photo_popup.state == 'preview'


def test_leaving_the_screen_stops_the_live_image(shown, photo_popup):
    """The walk-away delay takes the screen down without anyone closing the popup."""
    shown.on_exit()

    assert photo_popup.camera._stop is True
    assert shown.popup is None


def test_a_photo_that_arrives_after_the_screen_left_is_dropped(shown, photo_popup):
    shown.app.hold = True
    photo_popup._shoot_or_resume()
    shown.on_exit()

    shown.app.release()

    assert photo_popup.state == 'shooting', 'nothing is drawn on a popup that is gone'


@pytest.mark.parametrize('width, height', [(1024, 600), (600, 1024)])
def test_the_test_photo_keeps_its_words_and_buttons_on_the_screen(width, height):
    screen = service(width=width, height=height)
    popup = PhotoTestPopup(screen.app)
    popup.size = (width, height)
    popup._layout()

    for button in (popup.btn_close, popup.btn_shoot):
        assert 0 < button.x and button.right < width
        assert 0 < button.y and button.top < popup.stage.y
    assert popup.btn_close.right < popup.btn_shoot.x
    assert popup.status.width > width * 0.4
    assert popup.stage.top == height
    popup.release()


# --- the settings tab ----------------------------------------------------------

@pytest.fixture
def tuning(shown):
    shown.show_tab('settings')
    return shown.settings_view


def test_the_screen_opens_on_the_state_of_the_booth(shown):
    assert shown.tab == 'state'
    assert shown.state_view.parent is shown.layout and shown.settings_view.parent is None


def test_the_settings_tab_replaces_the_rows_and_their_footer(shown, tuning):
    assert shown.tab == 'settings'
    assert shown.state_view.parent is None and tuning.parent is shown.layout
    assert tuning.category == 'capture'
    assert [row.setting.key for row in tuning.rows][:2] == [('Capture', 'COUNTDOWN'), ('DSLR_Capture', 'ISO')]


def test_a_press_shows_the_change_and_counts_it(tuning):
    row = tuning.rows[1]

    row._step(+1)

    assert row.setting.value == '800'
    assert row.value.text == '800'
    assert row.badge.parent is row
    assert tuning.status.text == t('service.settings.one_change')
    assert not tuning.btn_save.disabled


def test_with_nothing_changed_there_is_nothing_to_save(tuning):
    assert tuning.status.text == t('service.settings.no_change')
    assert tuning.btn_save.disabled and tuning.btn_cancel.disabled


def test_a_switch_flips_with_a_tap(tuning):
    filters = next(row for row in tuning.rows if row.setting.key == ('Capture', 'FILTERS'))

    filters.toggle.dispatch('on_release')

    assert filters.setting.changed and filters.toggle.active


def test_the_pairs_of_chevrons_share_one_row_a_switch_each(tuning):
    tuning.show_category('lights')
    pairs = [row for row in tuning.rows if getattr(row, 'settings', None)]

    assert len(pairs) == 1
    assert [setting.key for setting in pairs[0].settings] == [
        ('Lights', 'CHEVRONS_INNER'), ('Lights', 'CHEVRONS_MIDDLE'), ('Lights', 'CHEVRONS_OUTER')]
    assert all(toggle.active for toggle in pairs[0].toggles), 'all three lit unless switched off'


def test_a_pair_of_chevrons_switched_off_is_counted_and_put_back(tuning):
    tuning.show_category('lights')
    pairs = next(row for row in tuning.rows if getattr(row, 'settings', None))

    pairs.toggles[1].dispatch('on_release')

    middle = pairs.settings[1]
    assert middle.changed and middle.value == 'False' and not pairs.toggles[1].active
    assert pairs.badge.parent is pairs
    assert tuning.status.text == t('service.settings.one_change')
    tuning.cancel()
    assert pairs.toggles[1].active and pairs.badge.parent is None


def test_changes_wait_while_another_category_is_looked_at(tuning):
    tuning.rows[0]._step(+1)

    tuning.show_category('lights')
    tuning.show_category('capture')

    assert tuning.rows[0].setting.value == '6'
    assert tuning.status.text == t('service.settings.one_change')


def test_changes_wait_across_the_tabs_and_go_with_the_screen(shown, tuning):
    tuning.rows[0]._step(+1)

    shown.show_tab('state')
    shown.show_tab('settings')
    assert tuning.settings.changed()

    shown.on_exit()
    shown.on_entry({})
    shown.show_tab('settings')
    assert not tuning.settings.changed(), 'read again from config.ini on the way in'


def test_cancel_puts_every_value_back(tuning):
    tuning.rows[0]._step(+1)
    tuning.show_category('print')
    tuning.rows[0]._flip()

    tuning.cancel()

    assert tuning.settings.changed() == []
    assert tuning.rows[0].toggle.active, 'and the rows on screen show it'


def toggle_row(panel, section, option):
    panel.show_category(next(name for name, settings in panel.settings.categories
                             if any(setting.key == (section, option) for setting in settings)))
    return next(row for row in panel.rows if getattr(row, 'setting', None) and row.setting.key == (section, option))


def test_saving_writes_the_changes_then_restarts_the_booth(shown, tuning):
    toggle_row(tuning, 'Global', 'SHARE')._flip()
    assert tuning.btn_save.text == t('service.settings.save')

    tuning.btn_save.dispatch('on_release')

    assert shown.app.saved == [('Global', 'SHARE')]
    assert shown.app.restarts == 1
    assert tuning.status.text == t('service.settings.restarting')
    assert shown._home_timeout_clock is None


def test_what_the_booth_takes_in_at_once_is_saved_without_a_restart(shown, tuning):
    """The exposure, the chevrons, the countdown: tried by hand until right."""
    tuning.rows[0]._step(+1)
    tuning.rows[1]._step(+1)
    assert tuning.btn_save.text == t('service.settings.save_live')

    tuning.btn_save.dispatch('on_release')

    assert shown.app.restarts == 0
    assert tuning.status.text == t('service.settings.applied')
    assert tuning.rows[1].badge.parent is None, 'saved: nothing is waiting any more'
    assert shown._home_timeout_clock is not None, 'the screen stays, and so does its walk-away delay'


def test_settings_that_cannot_be_saved_say_so_and_stay_as_they_were(shown, tuning):
    shown.app.saved = False
    tuning.rows[0]._step(+1)

    tuning.btn_save.dispatch('on_release')

    assert shown.app.restarts == 0
    assert tuning.status.text == t('service.settings.save_failed')
    assert tuning.settings.changed(), 'nothing lost: another try is a press away'
    assert not tuning.btn_save.disabled


def test_settings_that_cannot_be_read_say_so_instead_of_rows(shown):
    shown.app.settings_refused = True

    shown.show_tab('settings')

    panel = shown.settings_view
    assert panel.rows == [] and panel.message.parent is panel
    assert panel.message.text == t('service.settings.unreadable')
    assert panel.btn_save.disabled


def test_the_print_count_is_shown_and_reset_only_once_asked_twice(shown, tuning):
    tuning.show_category('print')
    counter = next(row for row in tuning.rows if not hasattr(row, 'setting'))
    assert counter.hint.text == t('service.settings.print_count.of', count=212, max=400)

    counter.button.dispatch('on_release')
    assert isinstance(shown.popup, ChoicePopup) and shown.app.asked == []
    shown.popup.buttons[-1].dispatch('on_release')

    assert shown.app.asked == ['reset_prints']
    assert counter.hint.text == t('service.settings.print_count.of', count=0, max=400)


def test_a_held_button_keeps_stepping_and_stops_at_the_end(tuning, monkeypatch):
    from libs.screens.service_settings import HoldRepeat
    monkeypatch.setattr(HoldRepeat, 'DELAY_SECONDS', 0.02)
    monkeypatch.setattr(HoldRepeat, 'INTERVAL_SECONDS', 0.01)
    countdown = tuning.rows[0]

    countdown._repeat.start(lambda: countdown._step(+1))

    assert wait_for(lambda: countdown.setting.value == '15')
    assert countdown._repeat._clock is None, 'nothing left to press at the end'
    assert countdown.plus.opacity < 1


def test_leaving_the_tab_lets_go_of_a_held_button(shown, tuning):
    countdown = tuning.rows[0]
    countdown._repeat.start(lambda: countdown._step(+1))

    shown.show_tab('state')

    assert countdown._repeat._clock is None


# --- an exposure tried before it is saved ---------------------------------------

def test_a_test_photo_from_the_settings_tries_the_exposure_shown(shown, tuning):
    tuning.rows[1]._step(+1)

    tuning.btn_test_photo.dispatch('on_release')

    assert shown.app.applied[('DSLR_Capture', 'ISO')] == '800'
    assert isinstance(shown.popup, PhotoTestPopup)


def test_with_nothing_changed_a_test_photo_changes_nothing(shown, tuning):
    tuning.btn_test_photo.dispatch('on_release')

    assert shown.app.applied is None


def test_an_exposure_tried_then_cancelled_is_put_back(shown, tuning):
    tuning.rows[1]._step(+1)
    tuning.btn_test_photo.dispatch('on_release')
    shown._close_popup()

    tuning.cancel()

    assert shown.app.applied[('DSLR_Capture', 'ISO')] == '400'


def test_an_exposure_tried_and_left_is_put_back(shown, tuning):
    """The walk-away delay must not leave the evening on an exposure nobody kept."""
    tuning.rows[1]._step(+1)
    tuning.btn_test_photo.dispatch('on_release')

    shown.on_exit()

    assert shown.app.applied[('DSLR_Capture', 'ISO')] == '400'


def test_an_exposure_tried_then_saved_stays(shown, tuning):
    tuning.rows[1]._step(+1)
    tuning.btn_test_photo.dispatch('on_release')
    shown._close_popup()
    tuning.btn_save.dispatch('on_release')
    shown.app.applied = None

    shown.on_exit()

    assert shown.app.applied is None


def test_no_test_photo_where_there_is_no_camera(shown):
    shown.app.camera = False

    shown.show_tab('settings')

    assert shown.settings_view.btn_test_photo.parent is None


# --- outside the screen manager ------------------------------------------------

def test_a_screen_shown_by_hand_is_left_by_hand():
    """From a booth that failed to start: no screen manager to go back through."""
    screen = service()
    left = []
    screen.on_entry({'back': lambda: left.append(1)})

    screen.home_event(None)

    assert left == [1] and screen.app.transitions == []
    screen.on_exit()


def test_admin_pages_that_do_not_run_are_said_to_be_down():
    booth = Booth()
    booth.web = False

    _steps, _title, hint = service(booth)._admin_invitation()

    assert hint == t('service.admin_qr.not_running')


def test_a_door_given_its_own_way_in_takes_it():
    host = Host(pin=None)
    entered = []

    ServiceDoor(host, app=host.app, enter=lambda: entered.append(1)).open()

    assert entered == [1] and host.app.transitions == []


@pytest.mark.parametrize('width, height', [(1024, 600), (600, 1024), (1920, 1080)])
def test_the_settings_stay_on_the_screen_and_off_each_other(width, height):
    screen = service(width=width, height=height)
    screen.on_entry({})
    screen.show_tab('settings')
    panel = screen.settings_view

    for category in panel.buttons:
        panel.show_category(category)
        rows = panel.rows
        for upper, lower in zip(rows, rows[1:]):
            assert lower.top < upper.y
        for row in rows:
            assert 0 < row.x and row.right < width
            assert panel.btn_save.top < row.y
            assert row.top <= screen.tabs['state'].y
            control = getattr(row, 'toggle', None) or getattr(row, 'minus', None) or row.button
            assert row.title.right <= control.x, f'{row.title.text} runs into its control'
    minuses = [row.minus.x for row in panel._rows_for('capture') if getattr(row, 'minus', None)]
    assert len(set(minuses)) == 1, 'the minuses line up down the screen'
    footer = [panel.btn_cancel, panel.btn_test_photo, panel.btn_save]
    assert 0 < footer[0].x and footer[-1].right < width
    for left, right in zip(footer, footer[1:]):
        assert left.right < right.x
    assert panel.status.width > 0 and (panel.status.right <= footer[0].x or panel.status.y >= footer[0].top)
    screen.on_exit()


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
