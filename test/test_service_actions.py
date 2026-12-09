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
