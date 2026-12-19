"""What the service screen's buttons ask of the application.

Each is something an operator does with a guest waiting behind them: it must
go through the same paths as the booth's own work - the capture runner and its
timeout, the queue the prints go to - and must never leave the booth worse off
than it found it: the lights back down, the camera rebuilt, the guests' quota
untouched.
"""

import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault('KIVY_NO_ARGS', '1')
os.environ.setdefault('KIVY_GL_BACKEND', 'mock')

sys.path.append(str(Path(__file__).resolve().parents[1]))
from kivy.clock import Clock

from libs.core import ProcessRunner
from libs.timings import TIMINGS
from photoboothapp import PhotoboothApp


@pytest.fixture(autouse=True)
def a_clock_that_starts_here():
    Clock.tick()
    yield


def wait_for(predicate, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        Clock.tick()
        if predicate():
            return True
        time.sleep(0.01)
    return False


class Lights:
    """The ring and the chevrons, as one list of what they were told."""

    def __init__(self):
        self.told = []

    def __getattr__(self, name):
        def tell(*args, **kwargs):
            self.told.append((name, *args))
        return tell


class Template:
    def __init__(self, directory):
        self.directory = directory
        self.written = []

    def get_name(self):
        return 'strip'

    def get_aspect_ratio(self, shot_idx=0):
        return 1.5

    def get_print_params(self):
        return {'PageSize': 'w288h432'}

    def write_test_sheet(self, output_path):
        self.written.append(output_path)
        Path(output_path).write_bytes(b'jpeg')
        return output_path.replace('.jpg', '_print.jpg')


class Devices:
    def __init__(self, capture=None, printer=True):
        self._capture = capture or (lambda path, *args: Path(path).write_bytes(b'jpeg'))
        self.printer = printer
        self.printed = []
        self.started = 0
        self.cancelled = (2, 0)

    def capture(self, path, aspect_ratio=None, flash_fn=None):
        return self._capture(path, aspect_ratio, flash_fn)

    def has_printer(self):
        return self.printer

    def print(self, path, options):
        self.printed.append((path, options))
        return 41

    def start_printer_again(self):
        self.started += 1

    def cancel_queued_print_jobs(self):
        return self.cancelled


def booth(tmp_path, devices=None):
    app = PhotoboothApp.__new__(PhotoboothApp)
    app.DCIM_DIRECTORY = str(tmp_path)
    app.process_runner = ProcessRunner()
    app.devices = devices or Devices()
    app.lights = Lights()
    app.ringled = app.chevrons = app.lights
    app.print_formats = [Template(tmp_path)]
    app._queued_print_jobs = [7, 8]
    app._queued_print_jobs_lock = threading.Lock()
    app.resets = []
    app.reset_devices = lambda reason='unknown': app.resets.append(reason) or True
    return app


def answered(app, start):
    """Run one action to its end; what on_done was given."""
    got = []
    start(lambda *answer: got.append(answer))
    assert wait_for(lambda: got), 'the action never answered'
    return got[0]


# --- the test photo ------------------------------------------------------------

def test_a_test_photo_is_kept_away_from_the_guests_sessions(tmp_path):
    app = booth(tmp_path)

    (path,) = answered(app, app.take_test_photo)

    assert Path(path).is_file()
    assert Path(path).parent == tmp_path / 'service'
    assert not (tmp_path / 'tmp').exists(), 'DCIM/tmp is what the next session is made of'


def test_a_test_photo_is_lit_like_a_guests_and_the_lights_come_back_down(tmp_path):
    app = booth(tmp_path)

    answered(app, app.take_test_photo)

    told = [name for name, *_args in app.lights.told]
    assert told[0] == 'flash'
    assert told[-2:] == ['clear', 'idle']


def test_a_test_photo_the_camera_refused_rebuilds_the_camera(tmp_path):
    def broken(path, *args):
        raise RuntimeError('[-7] I/O problem')

    app = booth(tmp_path, Devices(capture=broken))

    assert answered(app, app.take_test_photo) == (None,)
    assert app.resets == ['test_photo_failure']
    assert app.lights.told[-1] == ('idle',)


def test_a_test_photo_that_hangs_is_abandoned_like_a_guests(tmp_path, monkeypatch):
    monkeypatch.setattr(TIMINGS, 'shot_timeout', 0.05)
    let_go = threading.Event()
    app = booth(tmp_path, Devices(capture=lambda path, *args: let_go.wait(5)))

    try:
        assert answered(app, app.take_test_photo) == (None,)
        assert app.resets == ['test_photo_timeout']
        assert not app.process_runner.is_running(), 'the runner no longer follows the capture that hung'
    finally:
        let_go.set()


def test_no_test_photo_while_the_camera_is_already_at_work(tmp_path):
    busy = threading.Event()
    app = booth(tmp_path)
    app.process_runner.start('collage', busy.wait, 5)

    try:
        assert answered(app, app.take_test_photo) == (None,)
        assert app.lights.told == [], 'nothing was started, nothing to bring back down'
    finally:
        busy.set()


# --- the printer ---------------------------------------------------------------

def test_the_test_page_is_the_first_format_as_a_guest_would_get_it(tmp_path):
    app = booth(tmp_path)

    assert answered(app, app.print_test_page) == (True, 41)

    template = app.print_formats[0]
    assert template.written == [str(tmp_path / 'service' / 'test_page.jpg')]
    assert app.devices.printed == [(str(tmp_path / 'service' / 'test_page_print.jpg'),
                                    {'PageSize': 'w288h432', 'copies': '1'})]


def test_the_test_page_is_not_one_of_the_guests_prints(tmp_path):
    """No stats store on this booth at all: counting it would raise."""
    app = booth(tmp_path)

    assert answered(app, app.print_test_page)[0] is True
    assert app._queued_print_jobs == [7, 8], 'nor a sheet the welcome screen waits for'


def test_a_test_page_without_a_printer_fails_instead_of_queueing(tmp_path):
    app = booth(tmp_path, Devices(printer=False))

    assert answered(app, app.print_test_page) == (False, None)
    assert app.devices.printed == []


def test_emptying_the_queue_forgets_the_sheets_the_booth_was_waiting_for(tmp_path):
    app = booth(tmp_path)

    assert answered(app, app.clear_print_queue) == (True, (2, 0))
    assert app._queued_print_jobs == []


def test_starting_the_queue_again_goes_to_the_printer(tmp_path):
    app = booth(tmp_path)

    assert answered(app, app.retry_printer) == (True, None)
    assert app.devices.started == 1


def test_a_queue_cups_will_not_start_is_a_failure_not_a_crash(tmp_path):
    app = booth(tmp_path)

    def refuse():
        raise RuntimeError('Forbidden')
    app.devices.start_printer_again = refuse

    assert answered(app, app.retry_printer) == (False, None)


# --- the camera and the lights -------------------------------------------------

def test_reconnecting_rebuilds_the_devices(tmp_path):
    app = booth(tmp_path)

    assert answered(app, app.reconnect_camera) == (True, True)
    assert app.resets == ['service_screen']


def test_a_reconnection_that_ends_in_a_restart_says_so(tmp_path):
    app = booth(tmp_path)
    app.reset_devices = lambda reason='unknown': False

    assert answered(app, app.reconnect_camera) == (True, False)


def test_the_lights_play_a_countdown_then_a_flash_and_go_back_to_rest(tmp_path, monkeypatch):
    monkeypatch.setattr(PhotoboothApp, 'LIGHTS_TEST_STEP_SECONDS', 0)
    app = booth(tmp_path)

    assert answered(app, app.test_lights) == (True, None)

    assert app.lights.told == [
        ('start_countdown', 0),
        ('show_countdown', 3), ('show_countdown', 2), ('show_countdown', 1),
        ('flash',), ('flash',),
        ('clear',), ('idle',),
    ]


def test_lights_that_fail_mid_test_are_still_brought_back_down(tmp_path, monkeypatch):
    monkeypatch.setattr(PhotoboothApp, 'LIGHTS_TEST_STEP_SECONDS', 0)
    app = booth(tmp_path)
    told = app.lights.told

    class Failing(Lights):
        def show_countdown(self, remaining):
            raise OSError('the RP2040 went away')

    app.chevrons = Failing()
    app.chevrons.told = told

    assert answered(app, app.test_lights) == (False, None)
    assert told[-2:] == [('clear',), ('idle',)]


# --- the log -------------------------------------------------------------------

def test_the_application_hands_the_screen_its_latest_problems(monkeypatch):
    from libs import problem_log
    asked = []
    monkeypatch.setattr(problem_log, 'recent', lambda limit=None: asked.append(limit) or ['entry'])

    assert PhotoboothApp.__new__(PhotoboothApp).get_recent_problems(limit=12) == ['entry']
    assert asked == [12]


# --- settings changed at the booth ---------------------------------------------

import libs.config as config_module
from libs import health, rotation_trial
from libs.booth_settings import BoothSettings

EXAMPLE = (Path(__file__).resolve().parents[1] / 'config.ini.example').read_text(encoding='utf-8')


@pytest.fixture
def configured(tmp_path, monkeypatch):
    """A booth whose config.ini and orientation trial live in tmp_path."""
    path = tmp_path / 'config.ini'
    path.write_text(EXAMPLE, encoding='utf-8')
    monkeypatch.setattr(config_module, 'CONFIG_PATH', path)
    monkeypatch.setattr(rotation_trial, 'MARKER', tmp_path / '.rotation_trial')
    app = booth(tmp_path)
    app.LANGUAGE = 'en'
    app.WEB_PORT = 80
    app._printer_page_sizes = [('w288h432', '4x6'), ('w288h432-div2', '4x3*2'), ('w324h576', '4.5x8')]
    app.restarts = 0
    app.request_restart = lambda: setattr(app, 'restarts', app.restarts + 1)
    app.COUNTDOWN = 5
    app._dslr_liveview_params, app._dslr_capture_params = {}, {}
    return app, path


def test_the_settings_are_read_from_config_ini_as_it_is_now(configured, monkeypatch):
    app, path = configured
    monkeypatch.setattr(health, 'list_addresses', lambda: [])
    path.write_text(EXAMPLE.replace('COUNTDOWN = 5', 'COUNTDOWN = 8'), encoding='utf-8')

    assert app.get_booth_settings().get('Capture', 'COUNTDOWN').value == '8'


def test_the_qr_address_is_offered_among_the_booths_own_with_how_each_is_reached(configured, monkeypatch):
    app, _path = configured
    app.WEB_PORT = 8080
    monkeypatch.setattr(health, 'list_addresses', lambda: [('eth0', '192.168.8.20'), ('wlan0', '10.42.0.1')])

    url = app.get_booth_settings().get('Remote', 'REMOTE_URL')

    assert [(choice.value, choice.note) for choice in url.choices[1:]] == [
        ('192.168.8.20:8080', 'by cable'),
        ('10.42.0.1:8080', 'debug hotspot, guests never reach it'),
    ]


def test_the_paper_is_offered_among_the_sheets_of_the_printers_sizes(configured, monkeypatch):
    app, _path = configured
    monkeypatch.setattr(health, 'list_addresses', lambda: [])

    media = app.get_booth_settings().get('Print', 'PRINTER_MEDIA')

    assert [choice.value for choice in media.choices] == ['None', '4x6', '4.5x8']


def test_saving_writes_config_ini_and_nothing_is_left_waiting(configured):
    app, path = configured
    settings = BoothSettings(EXAMPLE, 'en')
    settings.get('Capture', 'COUNTDOWN').step(+1)

    app.save_booth_settings(settings)

    assert 'COUNTDOWN = 6' in path.read_text(encoding='utf-8').splitlines()
    assert settings.changed() == []
    assert rotation_trial.pending() is None, 'no orientation changed, nothing on trial'


def test_a_new_orientation_is_saved_on_trial(configured):
    app, path = configured
    settings = BoothSettings(EXAMPLE, 'en')
    settings.get('Global', 'ROTATION').step(+1)

    app.save_booth_settings(settings)

    assert 'ROTATION = 90' in path.read_text(encoding='utf-8').splitlines()
    assert rotation_trial.pending() == '0'


def test_resetting_the_print_count_goes_to_the_stats(configured):
    app, _path = configured
    reset = []
    app.stats_store = SimpleNamespace(reset_prints=lambda: reset.append(1))

    app.reset_print_counter()

    assert reset == [1]


def on_trial(app, path):
    path.write_text(EXAMPLE.replace('ROTATION = 0', 'ROTATION = 90'), encoding='utf-8')
    rotation_trial.begin('0')
    app._offer_rotation_trial()
    from kivy.core.window import Window
    popup = Window.children[0]
    return popup


def test_an_orientation_on_trial_is_asked_about_after_the_restart(configured):
    app, path = configured

    popup = on_trial(app, path)

    assert popup.buttons and popup.status.text.endswith('20 s')
    popup.buttons[-1].dispatch('on_release')


def test_an_orientation_kept_stays_and_the_trial_ends(configured):
    app, path = configured
    popup = on_trial(app, path)

    popup.buttons[-1].dispatch('on_release')

    assert rotation_trial.pending() is None
    assert 'ROTATION = 90' in path.read_text(encoding='utf-8').splitlines()
    assert app.restarts == 0 and popup.parent is None


def test_an_orientation_refused_goes_back_and_restarts(configured):
    app, path = configured
    popup = on_trial(app, path)

    popup.buttons[0].dispatch('on_release')

    assert rotation_trial.pending() is None
    assert 'ROTATION = 0' in path.read_text(encoding='utf-8').splitlines()
    assert app.restarts == 1


def test_an_orientation_nobody_answers_for_goes_back_by_itself(configured, monkeypatch):
    """A booth turned the wrong way may be one nobody can read any more."""
    monkeypatch.setattr(rotation_trial, 'SECONDS', 1)
    app, path = configured
    popup = on_trial(app, path)

    assert wait_for(lambda: app.restarts == 1, seconds=4)
    assert 'ROTATION = 0' in path.read_text(encoding='utf-8').splitlines()
    assert popup.parent is None


def test_no_trial_no_question(configured):
    app, _path = configured
    from kivy.core.window import Window
    before = list(Window.children)

    app._offer_rotation_trial()

    assert list(Window.children) == before


# --- printing switched off -----------------------------------------------------

def test_a_booth_told_not_to_print_opens_no_print_queue(monkeypatch):
    import photoboothapp
    built = {}
    monkeypatch.setattr(photoboothapp, 'DeviceUtils', lambda **kwargs: built.update(kwargs))
    app = PhotoboothApp.__new__(PhotoboothApp)
    app.PRINTER = None
    app.CALIBRATION = app._dslr_liveview_params = app._dslr_capture_params = None
    app.DSLR_HOT_PIXEL_FILTER = False
    app.CAMERA_BACKEND = 'fake'

    app._build_devices()

    assert built['printing'] is False, "no name is not CUPS's default queue"


# --- taken in without a restart ------------------------------------------------

class Chevrons:
    def __init__(self):
        self.levels = []

    def set_levels(self, idle_percent=None, countdown_percent=None, lit_rows=None):
        self.levels.append((idle_percent, countdown_percent) if lit_rows is None
                           else (idle_percent, countdown_percent, lit_rows))


def live_booth(tmp_path, devices=True):
    app = booth(tmp_path)
    app.COUNTDOWN = 5
    app.chevrons = Chevrons()
    app._dslr_liveview_params = {'ISO': '1600'}
    app._dslr_capture_params = {'ISO': '400', 'SHUTTERSPEED': '1/125'}
    app.exposures = []
    if devices:
        app.devices.set_exposure = lambda liveview, capture: app.exposures.append((dict(liveview), dict(capture)))
    else:
        app.devices = None
    return app


def test_the_countdown_is_taken_in_for_the_next_session(tmp_path):
    app = live_booth(tmp_path)

    app.apply_live_settings({('Capture', 'COUNTDOWN'): '8'})

    assert app.COUNTDOWN == 8
    assert app.chevrons.levels == [] and app.exposures == []


def test_the_chevrons_change_level_at_once(tmp_path):
    app = live_booth(tmp_path)

    app.apply_live_settings({('Lights', 'CHEVRONS_IDLE_PERCENT'): '45', ('Lights', 'CHEVRONS_COUNTDOWN_PERCENT'): '80'})

    assert app.chevrons.levels == [(45, 80)]


def test_a_pair_of_chevrons_switched_off_goes_dark_at_once(tmp_path):
    app = live_booth(tmp_path)

    app.apply_live_settings({
        ('Lights', 'CHEVRONS_INNER'): 'True',
        ('Lights', 'CHEVRONS_MIDDLE'): 'False',
        ('Lights', 'CHEVRONS_OUTER'): 'True',
    })

    assert app.chevrons.levels == [(None, None, (True, False, True))]


def test_the_exposure_goes_to_the_camera(tmp_path):
    app = live_booth(tmp_path)

    app.apply_live_settings({('DSLR_Capture', 'ISO'): '800', ('DSLR_Liveview', 'ISO'): '1600'})

    assert app.exposures == [({'ISO': '1600'}, {'ISO': '800', 'SHUTTERSPEED': '1/125'})]
    assert app._dslr_capture_params['ISO'] == '800', 'kept for the camera rebuilt after a failed shot'


def test_an_exposure_left_to_the_body_is_no_longer_set_by_the_booth(tmp_path):
    app = live_booth(tmp_path)

    app.apply_live_settings({('DSLR_Capture', 'SHUTTERSPEED'): ''})

    assert app._dslr_capture_params == {'ISO': '400'}


def test_an_exposure_already_set_is_not_sent_again(tmp_path):
    """Every save sends the live settings: the camera is only asked when one moved."""
    app = live_booth(tmp_path)

    app.apply_live_settings({('DSLR_Capture', 'ISO'): '400', ('DSLR_Liveview', 'ISO'): '1600'})

    assert app.exposures == []


def test_a_booth_without_its_camera_takes_the_rest_in(tmp_path):
    app = live_booth(tmp_path, devices=False)

    app.apply_live_settings({('DSLR_Capture', 'ISO'): '800', ('Capture', 'COUNTDOWN'): '3'})

    assert app.COUNTDOWN == 3 and app._dslr_capture_params['ISO'] == '800'


def test_saving_only_what_is_taken_in_at_once_needs_no_restart(configured):
    app, path = configured
    app.COUNTDOWN = 5
    app.chevrons = Chevrons()
    app._dslr_liveview_params, app._dslr_capture_params = {}, {}
    settings = BoothSettings(EXAMPLE, 'en')
    settings.get('Capture', 'COUNTDOWN').step(+1)

    assert app.save_booth_settings(settings) is False
    assert app.COUNTDOWN == 6
    assert 'COUNTDOWN = 6' in path.read_text(encoding='utf-8').splitlines()


def test_saving_anything_else_needs_one(configured):
    app, _path = configured
    app.COUNTDOWN = 5
    app.chevrons = Chevrons()
    app._dslr_liveview_params, app._dslr_capture_params = {}, {}
    settings = BoothSettings(EXAMPLE, 'en')
    settings.get('Global', 'SHARE').toggle()

    assert app.save_booth_settings(settings) is True


# --- a booth that failed to start ----------------------------------------------

def unstarted(tmp_path):
    """The application as the startup failure leaves it: nothing opened past __init__."""
    app = PhotoboothApp.__new__(PhotoboothApp)
    app.devices = None
    app.web_server = None
    app.wifi_payload = None
    app._public_url_override = None
    app.PRINTER = 'photobooth'
    app.DCIM_DIRECTORY = str(tmp_path)
    return app


def test_a_camera_never_opened_is_said_to_be_missing(tmp_path):
    check = unstarted(tmp_path)._camera_health()

    assert [fact.key for fact in check.facts] == ['camera.none']


def test_a_print_queue_never_opened_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(health, 'print_queue_problem', lambda name: (None, ''))

    check = unstarted(tmp_path)._printer_health()

    assert [fact.key for fact in check.facts] == ['printer.missing.not_opened']


def test_the_disk_is_read_without_the_storage_open(tmp_path):
    app = unstarted(tmp_path)
    app.DISK_MIN_FREE_GB, app.DISK_MAX_USED_PERCENT, app.USB_EXPORT = 0.0, 100.0, False

    check = app._storage_health()

    assert check.facts[0].key in ('storage.free', 'storage.low', 'storage.full'), 'read, however full'


def test_no_test_photo_without_a_camera(tmp_path):
    assert not unstarted(tmp_path).can_take_test_photo()


def test_the_service_screen_takes_the_failures_place_and_gives_it_back(tmp_path, monkeypatch):
    from kivy.core.window import Window
    from libs.screens.loading import LoadingScreen
    from libs.screens.service import ServiceScreen

    app = unstarted(tmp_path)
    app.SERVICE_PIN = None
    app.WEB_PORT, app.WEB_HOST, app.DATE_FORMAT = 80, '0.0.0.0', '%d/%m/%Y'
    app.get_health_report = lambda: []
    app.loading = LoadingScreen()
    app.loading.show_failure('title', 'message', 'OK', lambda: None,
                             service_text='SERVICE', on_service=app._open_service_from_failure)
    Window.add_widget(app.loading)
    try:
        app.loading.service_button.dispatch('on_release')

        service = next(child for child in Window.children if isinstance(child, ServiceScreen))
        assert app.loading.parent is None
        service.home_event(None)

        assert service.parent is None and app.loading.parent is Window
    finally:
        app.loading.pause_keys()
        Window.remove_widget(app.loading)
