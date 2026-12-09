import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))
import photoboothapp
from libs.core import ProcessRunner
from libs.device_utils import CupsPrinter, Cv2Camera, DeviceUtils, Gphoto2Camera, Picamera2Camera
from libs.hardware import Camera, FakeCamera
from libs.kivywidgets import KivyCamera
from photoboothapp import PhotoboothApp


class FakeStorage:
    def __init__(self, print_collage):
        self._print_collage = print_collage

    def get_print_collage(self):
        return self._print_collage

    def log_disk_usage(self, context):
        pass


class UnlimitedPrints:
    def can_print(self):
        return True


class FakePrinter:
    def __init__(self):
        self.file_path = None
        self.print_params = None
        self.jobs = []

    def print(self, file_path, print_params):
        self.file_path = file_path
        self.print_params = print_params
        self.jobs.append((file_path, dict(print_params)))
        return 123


class FakePrintFormat:
    def __init__(self, print_params=None, uses_print_version=False):
        self._print_params = print_params or {}
        self._uses_print_version = uses_print_version

    def get_print_params(self):
        return dict(self._print_params)

    def uses_print_version(self):
        return self._uses_print_version


def test_device_utils_print_returns_printer_task_id():
    devices = object.__new__(DeviceUtils)
    devices._printer = FakePrinter()

    assert devices.print('photo.jpg', {'copies': '1'}) == 123


def test_device_utils_print_without_printer_fails():
    devices = object.__new__(DeviceUtils)
    devices._printer = None

    with pytest.raises(RuntimeError):
        devices.print('photo.jpg', {'copies': '1'})


def test_photobooth_app_has_printer_uses_devices():
    class NoPrinterDevices:
        def has_printer(self):
            return False

    app = PhotoboothApp.__new__(PhotoboothApp)
    app.devices = NoPrinterDevices()

    assert app.has_printer() is False


def test_trigger_print_ignores_stale_print_collage_for_fullpage(tmp_path):
    printer = FakePrinter()
    collage = tmp_path / 'collage.jpg'
    print_collage = tmp_path / 'collage_print.jpg'
    collage.write_bytes(b'fullpage')
    print_collage.write_bytes(b'stale strip')

    app = PhotoboothApp.__new__(PhotoboothApp)
    app.devices = printer
    app.print_formats = [FakePrintFormat({'PageSize': 'w288h432'}, uses_print_version=False)]
    app.storage = FakeStorage(str(print_collage))
    app.stats_store = UnlimitedPrints()
    app.get_collage = lambda: str(collage)
    app.get_saved_collage = lambda: None
    app.has_printer = lambda: True
    app._queued_print_jobs = []
    app._queued_print_jobs_lock = threading.Lock()

    assert app.trigger_print(1, format=0) == [123]
    assert printer.file_path == str(collage)
    assert printer.print_params == {'PageSize': 'w288h432', 'copies': '1'}


def test_trigger_print_uses_print_collage_for_duplicated_strip(tmp_path):
    printer = FakePrinter()
    collage = tmp_path / 'collage.jpg'
    print_collage = tmp_path / 'collage_print.jpg'
    collage.write_bytes(b'strip')
    print_collage.write_bytes(b'duplicated strip')

    app = PhotoboothApp.__new__(PhotoboothApp)
    app.devices = printer
    app.print_formats = [FakePrintFormat({'PageSize': 'w288h432-div2'}, uses_print_version=True)]
    app.storage = FakeStorage(str(print_collage))
    app.stats_store = UnlimitedPrints()
    app.get_collage = lambda: str(collage)
    app.get_saved_collage = lambda: None
    app.has_printer = lambda: True
    app._queued_print_jobs = []
    app._queued_print_jobs_lock = threading.Lock()

    assert app.trigger_print(1, format=0) == [123]
    assert printer.file_path == str(print_collage)
    assert printer.print_params == {'PageSize': 'w288h432-div2', 'copies': '1'}


def test_three_copies_are_three_single_copy_jobs(tmp_path):
    """The dye-sub driver never duplicates a sheet, so the booth queues each one.

    A single job asking for three copies came out as one photo: the Gutenprint
    PPD says the device counts copies and the usb backend does not.
    """
    printer = FakePrinter()
    collage = tmp_path / 'collage.jpg'
    collage.write_bytes(b'fullpage')

    app = PhotoboothApp.__new__(PhotoboothApp)
    app.devices = printer
    app.print_formats = [FakePrintFormat({'PageSize': 'w288h432'}, uses_print_version=False)]
    app.storage = FakeStorage(str(tmp_path / 'missing_print.jpg'))
    app.stats_store = UnlimitedPrints()
    app.get_collage = lambda: str(collage)
    app.get_saved_collage = lambda: None
    app.has_printer = lambda: True
    app._queued_print_jobs = []
    app._queued_print_jobs_lock = threading.Lock()

    assert app.trigger_print(3, format=0) == [123, 123, 123]
    assert printer.jobs == [(str(collage), {'PageSize': 'w288h432', 'copies': '1'})] * 3


# --- what a finished capture has to leave on disk --------------------------

def test_a_capture_is_not_done_until_its_small_copy_is_written(tmp_path):
    """Nothing tracks the small copy, so it has to be there when capture returns.

    It used to be written by a thread of its own. The capture job was finished
    the moment _write_capture returned, so the confirm screen went looking for
    a file still being written — and it reads a missing preview as "nothing to
    show", leaving the previous shot on screen for the guest to keep or retake.
    """
    from libs.file_utils import FileUtils
    from libs.hardware import Camera

    output = tmp_path / 'capture-0.jpg'
    Camera()._write_capture(str(output), np.zeros((900, 1600, 3), dtype=np.uint8))

    assert output.exists()
    assert Path(FileUtils.get_small_path(str(output))).exists()


# --- releasing a camera nothing else is inside -----------------------------

def test_a_camera_whose_preview_thread_will_not_stop_is_not_freed():
    """Freeing a handle a thread is blocked inside segfaults instead of raising.

    PhotoboothApp already waits for the abandoned capture thread for this
    reason. The preview thread is just as stuck when the camera is what stopped
    answering, and close() used to free the device after a one second join
    whatever the answer.
    """
    camera = Camera()
    camera._preview_stop = False
    camera.PREVIEW_RELEASE_TIMEOUT_SECONDS = 0.1

    stuck = threading.Event()
    camera._preview_thread = threading.Thread(target=stuck.wait, daemon=True)
    camera._preview_thread.start()
    try:
        assert camera._release_preview_thread() is False
    finally:
        stuck.set()


def test_a_camera_that_lets_go_is_freed():
    camera = Camera()
    camera._preview_stop = False
    camera._preview_thread = threading.Thread(target=lambda: None, daemon=True)
    camera._preview_thread.start()
    camera._preview_thread.join()

    assert camera._release_preview_thread() is True
    assert camera._preview_stop is True


def test_one_camera_serving_both_roles_is_closed_once():
    """preview and capture are the same object on every rig that is not hybrid."""
    closed = []

    class OneCamera:
        def close(self):
            closed.append(1)
            return True

    devices = DeviceUtils.__new__(DeviceUtils)
    devices._preview = devices._capture = OneCamera()

    assert devices.close() is True
    assert closed == [1]


def test_a_device_that_cannot_be_released_is_reported():
    class StuckCamera:
        def close(self):
            return False

    devices = DeviceUtils.__new__(DeviceUtils)
    devices._preview = devices._capture = StuckCamera()

    assert devices.close() is False


# --- the preview contract every backend owes the widget --------------------

CAPTURE_BACKENDS = (Cv2Camera, Gphoto2Camera, Picamera2Camera, FakeCamera)


@pytest.mark.parametrize('backend', CAPTURE_BACKENDS, ids=lambda cls: cls.__name__)
def test_every_camera_reports_a_frame_of_its_own(backend):
    """Inheriting Camera.get_preview_frame_id() silently freezes the preview.

    KivyCamera reads that value to skip frames it has already drawn, and the
    base class answers a constant 0. Gphoto2Camera was missing the override, so
    a booth whose only camera is the DSLR — CAMERA = gphoto2, or auto with no
    picamera and no webcam — showed one frame and then a still image for the
    whole countdown. It is invisible on every hybrid rig, because there the
    preview comes from the other camera.
    """
    assert 'get_preview_frame_id' in backend.__dict__, (
        f'{backend.__name__} inherits the constant frame id and will freeze the preview'
    )


def test_the_dslr_preview_loop_advances_its_frame_id():
    """The rule above only checks the method exists; this checks it moves.

    Built with __new__ and driven by hand: the real constructor needs a camera
    on the USB bus.
    """
    camera = _bare_dslr_preview()
    frames_left = [3]

    class FakeInstance:
        def capture_preview(self):
            if frames_left[0] <= 0:
                camera._preview_stop = True
                raise RuntimeError('the camera stopped answering')
            frames_left[0] -= 1
            return _PreviewFile()

    camera._instance = FakeInstance()
    camera._preview_loop()

    assert camera.get_preview_frame_id() == 3


def _bare_dslr_preview():
    """A Gphoto2Camera ready to run its preview loop, with no camera on USB."""
    camera = Gphoto2Camera.__new__(Gphoto2Camera)
    camera._preview_lock = threading.Lock()
    camera._camera_lock = threading.Lock()
    camera._preview_frame = None
    camera._preview_frame_id = 0
    camera._preview_failures = 0
    camera._last_reopen_at = None
    camera._preview_wanted_at = time.monotonic()
    camera._liveview_ended = False
    camera._preview_stop = False
    camera._preview_fps = 1000                    # do not sleep through the test
    camera._imread_preview = cv2.IMREAD_COLOR
    camera.dslr_liveview_params = {}
    camera.REOPEN_INTERVAL_SECONDS = 0            # every attempt is due at once
    return camera


class _PreviewFile:
    encoded = cv2.imencode('.jpg', np.zeros((32, 48, 3), dtype=np.uint8))[1].tobytes()

    def get_data(self, auto_clean=True):
        return self.encoded


# --- live view goes idle when no screen shows it ---------------------------

class _Widget:
    def __init__(self, value=None):
        self.value = value

    def get_value(self):
        return self.value

    def set_value(self, value):
        self.value = value


class _Config:
    def __init__(self, widgets):
        self.widgets = widgets

    def get_path(self, path):
        return self.widgets.get(path)


class _IdleDslr:
    """A body in live view, recording what the preview thread asks of it."""

    def __init__(self, manufacturer, switches):
        self.widgets = {'/main/status/manufacturer': _Widget(manufacturer)}
        self.widgets.update({path: _Widget(1) for path in switches})
        self.commits = 0
        self.previews = 0

    def get_config(self):
        return _Config(self.widgets)

    def commit_config(self, config):
        self.commits += 1

    def capture_preview(self):
        self.previews += 1
        return _PreviewFile()


def _idle(camera):
    camera._preview_wanted_at = time.monotonic() - camera.PREVIEW_IDLE_SECONDS - 1
    camera._preview_frame = np.zeros((32, 48, 3), dtype=np.uint8)


def _stop_after_idle_polls(monkeypatch, camera, polls, on_poll=None):
    count = [0]
    real_sleep = time.sleep

    def sleep(seconds):
        if seconds == camera.PREVIEW_IDLE_POLL_SECONDS:
            count[0] += 1
            if on_poll:
                on_poll(count[0])
            if count[0] >= polls:
                camera._preview_stop = True
        else:
            real_sleep(0)

    monkeypatch.setattr('libs.device_utils.time.sleep', sleep)


@pytest.mark.parametrize('switch', ['/main/actions/viewfinder', '/main/actions/eosviewfinder'])
def test_an_idle_preview_takes_a_canon_out_of_live_view_once(monkeypatch, switch):
    """Not calling capture_preview() is not enough: the body stays in live view.

    'eosviewfinder' is the same switch in libgphoto2 releases before the rename.
    """
    camera = _bare_dslr_preview()
    camera._instance = dslr = _IdleDslr('Canon Inc.', [switch])
    _idle(camera)
    _stop_after_idle_polls(monkeypatch, camera, polls=5)

    camera._preview_loop()

    assert dslr.widgets[switch].value == 0
    assert dslr.commits == 1, 'ended once, not on every poll'
    assert dslr.previews == 0
    assert camera._preview_frame is None, 'a minutes-old frame is not live'


def test_a_screen_asking_for_frames_brings_live_view_back(monkeypatch):
    camera = _bare_dslr_preview()
    camera._instance = dslr = _IdleDslr('Canon Inc.', ['/main/actions/viewfinder'])
    _idle(camera)

    def screen_shows_the_preview(poll):
        if poll == 2:
            camera.get_preview_frame_id()      # what the widget polls on each tick

    _stop_after_idle_polls(monkeypatch, camera, polls=100, on_poll=screen_shows_the_preview)
    real_capture = dslr.capture_preview

    def capture_preview():
        camera._preview_stop = True
        return real_capture()

    dslr.capture_preview = capture_preview

    camera._preview_loop()

    assert dslr.previews == 1
    assert camera._preview_frame_id == 1
    assert camera._liveview_ended is False, 'the next idle spell must end it again'


def test_a_body_without_a_live_view_switch_is_left_alone(monkeypatch):
    camera = _bare_dslr_preview()
    camera._instance = dslr = _IdleDslr('Sony Corporation', [])
    _idle(camera)
    _stop_after_idle_polls(monkeypatch, camera, polls=3)

    camera._preview_loop()

    assert dslr.commits == 0
    assert dslr.previews == 0


def test_a_preview_being_shown_keeps_live_view_on(monkeypatch):
    camera = _bare_dslr_preview()
    camera._instance = dslr = _IdleDslr('Canon Inc.', ['/main/actions/viewfinder'])
    real_capture = dslr.capture_preview

    def capture_preview():
        camera.get_preview_frame_id()
        if dslr.previews >= 5:
            camera._preview_stop = True
        return real_capture()

    dslr.capture_preview = capture_preview

    camera._preview_loop()

    assert dslr.commits == 0
    assert dslr.previews == 6


def test_a_session_wakes_the_preview_before_its_first_screen():
    calls = []
    app = SimpleNamespace(
        devices=SimpleNamespace(wake_preview=lambda: calls.append('wake')),
        print_formats=[object()],
        transition_to=lambda screen, **kwargs: calls.append(screen),
        _session_start_clock=None,
        has_pending_photo_tasks=lambda: False,
        has_background_processes=lambda: False,
        purge_tmp=lambda: None,
    )
    app._is_writing_a_session = lambda: PhotoboothApp._is_writing_a_session(app)
    app._enter_session = lambda: PhotoboothApp._enter_session(app)

    PhotoboothApp.start_session(app)

    assert calls[0] == 'wake'


def test_the_preview_widget_does_not_start_on_the_last_sessions_frame():
    widget = KivyCamera(app=SimpleNamespace(devices=None), fps=15, blur=False)
    widget.size = (48, 32)
    last_session = widget.texture

    widget.start()
    widget.stop()

    assert widget.texture is not last_session


def test_a_dslr_lost_from_the_usb_bus_is_reopened_and_the_preview_moves_again():
    """What froze the preview at an event: 1380 failures on a dead handle.

    The body came back on the bus under a new address, but the handle kept
    asking for the old one, failing with -52 forever while the widget showed
    the last frame it had drawn.
    """
    from libs.gphoto2 import libgphoto2error

    camera = _bare_dslr_preview()

    class LostThenFound:
        def __init__(self):
            self.lost = True
            self.reopens = 0
            self.frames = 0

        def reopen(self):
            self.reopens += 1
            self.lost = False

        def capture_preview(self):
            if self.lost:
                self.failures = getattr(self, 'failures', 0) + 1
                if self.failures >= 50:           # never reopened: fail, not hang
                    camera._preview_stop = True
                raise libgphoto2error(-52, 'Could not find the requested device on the USB port')
            self.frames += 1
            if self.frames >= 3:
                camera._preview_stop = True
            return _PreviewFile()

    camera._instance = instance = LostThenFound()
    camera._preview_loop()

    assert instance.reopens == 1
    assert camera.get_preview_frame_id() == 3
    assert camera._preview_failures == 0


def test_a_camera_that_is_not_back_yet_is_looked_for_again():
    from libs.gphoto2 import libgphoto2error

    camera = _bare_dslr_preview()

    class ComesBackOnThirdLook:
        reopens = 0

        def reopen(self):
            self.reopens += 1
            if self.reopens < 3:
                raise libgphoto2error(-105, 'Unknown model')

        def capture_preview(self):
            if self.reopens < 3:
                self.failures = getattr(self, 'failures', 0) + 1
                if self.failures >= 50:           # never reopened: fail, not hang
                    camera._preview_stop = True
                raise libgphoto2error(-52, 'Could not find the requested device on the USB port')
            camera._preview_stop = True
            return _PreviewFile()

    camera._instance = instance = ComesBackOnThirdLook()
    camera._preview_loop()

    assert instance.reopens == 3
    assert camera.get_preview_frame_id() == 1


def test_a_busy_dslr_is_not_reopened():
    """Busy is the body doing something else, not a handle that lost it."""
    from libs.gphoto2 import libgphoto2error

    camera = _bare_dslr_preview()

    class Busy:
        reopens = 0
        calls = 0

        def reopen(self):
            self.reopens += 1

        def capture_preview(self):
            self.calls += 1
            if self.calls >= 10:
                camera._preview_stop = True
            raise libgphoto2error(-110, 'I/O in progress')

    camera._instance = instance = Busy()
    camera._preview_loop()

    assert instance.reopens == 0


def test_the_pi_preview_loop_counts_captures_not_addresses():
    """id() of the frame looks like a free counter and is not one.

    Nothing holds the previous array, so CPython may hand the next
    capture_array() the address the last one just vacated — and the widget then
    skips a frame that really is new. Feeding the same array back is the
    deterministic version of that collision: the id has to move anyway, because
    what it counts is captures.
    """
    camera = Picamera2Camera.__new__(Picamera2Camera)
    camera._preview_lock = threading.Lock()
    camera._camera_lock = threading.Lock()
    camera._preview_frame = None
    camera._preview_frame_id = 0
    camera._preview_stop = False
    camera._capturing = False
    camera._preview_fps = 1000                    # do not sleep through the test

    same_frame = np.zeros((32, 48, 3), dtype=np.uint8)
    frames_left = [3]

    class FakeInstance:
        def capture_array(self):
            if frames_left[0] <= 0:
                camera._preview_stop = True
                raise RuntimeError('the camera stopped answering')
            frames_left[0] -= 1
            return same_frame                     # always the same object

    camera._instance = FakeInstance()
    camera._preview_loop()

    assert camera.get_preview_frame_id() == 3


def test_a_frame_id_that_never_moves_stops_the_preview():
    """Why the rule above exists, stated as the behaviour it protects."""
    reads = []

    class FrozenId:
        def get_preview_fps(self):
            return 15

        def get_preview_frame_id(self):
            return 0                      # what the base class answers

        def get_preview(self, aspect_ratio=None):
            reads.append(1)
            return np.zeros((48, 64, 3), dtype=np.uint8)

    widget = KivyCamera(app=SimpleNamespace(devices=FrozenId()), fps=15, blur=False)
    widget._stop = True                   # no self-rescheduling in a test
    widget._aspect_ratio = None
    widget._blur_cache = None
    widget._frame_count = 0
    widget._last_frame_id = None
    widget._reset_stats()

    for _ in range(10):
        widget._update(None)

    assert len(reads) == 1


# --- print jobs left behind ------------------------------------------------------


class FakeCupsJobs:
    """getJobs() the way CUPS answers it: only the attributes asked for."""

    def __init__(self, jobs):
        self._jobs = jobs
        self.canceled = []

    def getJobs(self, which_jobs='not-completed', requested_attributes=None):
        wanted = set(requested_attributes or ('job-id', 'job-uri'))
        return {job_id: {key: value for key, value in job.items() if key in wanted}
                for job_id, job in self._jobs.items()}

    def cancelJob(self, job_id):
        self.canceled.append(job_id)


def printer_with_jobs(jobs):
    printer = CupsPrinter.__new__(CupsPrinter)
    printer._name = 'photobooth'
    printer._instance = FakeCupsJobs(jobs)
    return printer


def test_only_this_queues_forgotten_jobs_are_canceled():
    now = 1_000_000
    hour_ago = now - 3600
    printer = printer_with_jobs({
        1: {'job-printer-uri': 'ipp://localhost/printers/photobooth', 'time-at-creation': hour_ago, 'job-uri': 'ipp://localhost/jobs/1'},
        2: {'job-printer-uri': 'ipp://localhost/printers/photobooth', 'time-at-creation': now - 60},
        3: {'job-printer-uri': 'ipp://localhost/printers/office', 'time-at-creation': hour_ago},
        4: {'job-printer-uri': 'ipp://localhost/printers/photobooth2', 'time-at-creation': hour_ago},
        5: {'job-printer-uri': 'ipp://localhost/printers/photobooth'},
    })

    assert printer.cancel_stale_jobs(now=now) == 1
    # 2 is a guest's print still on its way, 3 and 4 belong to other queues,
    # and 5 says nothing about its age: none of them is the booth's to cancel.
    assert printer._instance.canceled == [1]


def test_forgotten_jobs_are_canceled_when_the_booth_starts_not_when_the_camera_resets(monkeypatch):
    """Rebuilding the devices after a failed shot also rebuilt the printer, which
    canceled its jobs: a guest's print waiting for paper went with them."""
    built = []

    class Devices:
        def __init__(self, **kwargs):
            self.cleanups = 0
            built.append(self)

        def cancel_stale_print_jobs(self):
            self.cleanups += 1

        def close(self):
            return True

    monkeypatch.setattr(photoboothapp, 'DeviceUtils', Devices)
    app = PhotoboothApp.__new__(PhotoboothApp)
    app.PRINTER, app.CALIBRATION, app.CAMERA_BACKEND, app.SHARE = 'photobooth', None, 'fake', False
    app._dslr_liveview_params, app._dslr_capture_params, app.DSLR_HOT_PIXEL_FILTER = {}, {}, False
    app.process_runner = ProcessRunner()
    app.sm = None

    app._open_devices()
    assert app.reset_devices(reason='capture_failure')

    assert [devices.cleanups for devices in built] == [1, 0]


# --- a webcam that went away ------------------------------------------------------


def test_an_unplugged_webcam_does_not_spin_the_preview_thread():
    """read() fails at once without the device, and the loop never slept."""
    camera = Cv2Camera.__new__(Cv2Camera)
    camera._camera_lock = threading.Lock()
    camera._preview_lock = threading.Lock()
    camera._preview_frame = None
    camera._preview_frame_id = 0
    camera._preview_fps = 30
    camera._preview_stop = False
    reads = []

    def unplugged():
        reads.append(1)
        return False, None

    camera._read_latest_frame = unplugged
    thread = threading.Thread(target=camera._preview_loop, daemon=True)
    thread.start()
    time.sleep(0.3)
    camera._preview_stop = True
    thread.join(1)

    # Thirty frames a second for 0.3 s is nine reads; spinning was tens of thousands.
    assert len(reads) < 30


# --- stopping ----------------------------------------------------------------------


def test_systemd_stopping_the_booth_is_caught_like_ctrl_c():
    """SIGTERM used to end the process where it stood, the lights still on."""
    assert signal.getsignal(signal.SIGTERM) is photoboothapp.signal_handler
    assert signal.getsignal(signal.SIGINT) is photoboothapp.signal_handler


def test_a_signal_asks_the_running_booth_to_stop_cleanly(monkeypatch):
    monkeypatch.setattr(photoboothapp, 'STOP_REQUESTED', False)
    monkeypatch.setattr(photoboothapp.App, 'get_running_app', staticmethod(lambda: object()))
    stopped = []
    app = SimpleNamespace(stop=lambda: stopped.append(True))

    photoboothapp.signal_handler(signal.SIGTERM, None)

    assert photoboothapp.STOP_REQUESTED is True
    assert PhotoboothApp._stop_if_requested(app, 0.1) is False
    assert stopped == [True]


def test_the_clock_leaves_a_booth_nobody_asked_to_stop_alone(monkeypatch):
    monkeypatch.setattr(photoboothapp, 'STOP_REQUESTED', False)
    app = SimpleNamespace(stop=lambda: pytest.fail('stopped without being asked'))

    assert PhotoboothApp._stop_if_requested(app, 0.1) is True


def test_a_second_signal_leaves_at_once(monkeypatch):
    monkeypatch.setattr(photoboothapp, 'STOP_REQUESTED', True)
    monkeypatch.setattr(photoboothapp, 'RINGLED', None)
    monkeypatch.setattr(photoboothapp.App, 'get_running_app', staticmethod(lambda: object()))

    with pytest.raises(SystemExit):
        photoboothapp.signal_handler(signal.SIGINT, None)


# --- a capture that fails --------------------------------------------------------


class RecordingFlash:
    def __init__(self):
        self.calls = []

    def __call__(self, stop=False):
        self.calls.append('off' if stop else 'on')


class CameraGone(Exception):
    pass


def test_a_failed_webcam_capture_turns_the_flash_off():
    camera = Cv2Camera.__new__(Cv2Camera)
    camera._camera_lock = threading.Lock()

    def unplugged():
        raise CameraGone('device disconnected')

    camera._instance = SimpleNamespace(read=unplugged)
    flash = RecordingFlash()

    with pytest.raises(CameraGone):
        camera.capture('unused.jpg', flash_fn=flash)

    assert flash.calls == ['on', 'off']


def test_a_failed_pi_capture_turns_the_flash_off_and_goes_back_to_the_preview():
    """Left in the still configuration, the preview read full-size frames."""
    camera = Picamera2Camera.__new__(Picamera2Camera)
    camera._camera_lock = threading.Lock()
    camera._still_config, camera._preview_config = 'still', 'preview'
    modes = []

    def capture_array():
        raise CameraGone('frame timeout')

    camera._instance = SimpleNamespace(switch_mode=modes.append, capture_array=capture_array)
    flash = RecordingFlash()

    with pytest.raises(CameraGone):
        camera.capture('unused.jpg', flash_fn=flash)

    assert flash.calls == ['on', 'off']
    assert modes == ['still', 'preview']
    assert camera._capturing is False


def test_a_pi_capture_that_works_goes_back_to_the_preview(tmp_path):
    camera = Picamera2Camera.__new__(Picamera2Camera)
    camera._camera_lock = threading.Lock()
    camera._still_config, camera._preview_config = 'still', 'preview'
    modes = []
    camera._instance = SimpleNamespace(
        switch_mode=modes.append,
        capture_array=lambda: np.full((90, 160, 3), 128, dtype=np.uint8),
    )

    camera.capture(str(tmp_path / 'capture-0.jpg'), aspect_ratio=1.0)

    assert modes == ['still', 'preview']
    assert cv2.imread(str(tmp_path / 'capture-0.jpg')).shape[:2] == (90, 90)


def test_a_failed_dslr_capture_puts_the_live_view_settings_back():
    camera = Gphoto2Camera.__new__(Gphoto2Camera)
    camera._camera_lock = threading.Lock()
    camera.dslr_capture_params = {'ISO': '400'}
    camera.dslr_liveview_params = {'ISO': '1600'}
    applied = []
    camera._set_parameters = lambda params: applied.append(dict(params))

    def capture_image():
        raise CameraGone('PTP timeout')

    camera._instance = SimpleNamespace(capture_image=capture_image)

    with pytest.raises(CameraGone):
        camera.capture('unused.jpg')

    assert applied == [{'ISO': '400'}, {'ISO': '1600'}]


# --- sheets the printing screen no longer waits for --------------------------


class QueueDevices:
    """CUPS as get_print_queue_problem sees it: jobs still in, and why."""

    def __init__(self, still_queued, problem):
        self.still_queued = still_queued
        self.problem = problem
        self.asked = []

    def get_print_queue_problem(self, task_ids):
        self.asked.append(list(task_ids))
        return [task_id for task_id in task_ids if task_id in self.still_queued], self.problem


def queue_app(devices, queued):
    app = PhotoboothApp.__new__(PhotoboothApp)
    app.devices = devices
    app._queued_print_jobs = list(queued)
    app._queued_print_jobs_lock = threading.Lock()
    return app


def test_trigger_print_remembers_every_sheet_it_queues(tmp_path):
    collage = tmp_path / 'collage.jpg'
    collage.write_bytes(b'fullpage')
    app = queue_app(FakePrinter(), [])
    app.print_formats = [FakePrintFormat({'PageSize': 'w288h432'})]
    app.storage = FakeStorage(str(tmp_path / 'missing_print.jpg'))
    app.stats_store = UnlimitedPrints()
    app.get_collage = lambda: str(collage)
    app.get_saved_collage = lambda: None
    app.has_printer = lambda: True

    app.trigger_print(2, format=0)

    assert app._queued_print_jobs == [123, 123]


def test_a_stuck_queue_is_reported_and_its_sheets_kept():
    app = queue_app(QueueDevices([8, 9], 'paper'), [7, 8, 9])

    assert app.get_print_queue_problem() == 'paper'
    assert app._queued_print_jobs == [8, 9]


def test_sheets_that_came_out_are_forgotten():
    app = queue_app(QueueDevices([], None), [7, 8])

    assert app.get_print_queue_problem() is None
    assert app._queued_print_jobs == []


def test_nothing_queued_asks_cups_nothing():
    devices = QueueDevices([], None)
    app = queue_app(devices, [])

    assert app.get_print_queue_problem() is None
    assert devices.asked == []


def test_a_failed_queue_check_shows_no_banner_and_forgets_nothing():
    class Broken:
        def get_print_queue_problem(self, task_ids):
            raise RuntimeError('cups is down')

    app = queue_app(Broken(), [7])

    assert app.get_print_queue_problem() is None
    assert app._queued_print_jobs == [7]


class QueueCups:
    def __init__(self, job_states, printer):
        self.job_states = job_states
        self.printer = printer

    def getJobAttributes(self, task_id, requested_attributes=None):
        if task_id not in self.job_states:
            raise RuntimeError('client-error-not-found')
        return {'job-state': self.job_states[task_id]}

    def getPrinters(self):
        return {'QW410': self.printer} if self.printer is not None else {}


def cups_queue(job_states, printer, monkeypatch):
    connection = QueueCups(job_states, printer)
    monkeypatch.setattr(CupsPrinter, '_connect', staticmethod(lambda: connection))
    instance = CupsPrinter.__new__(CupsPrinter)
    instance._name = 'QW410'
    instance._instance = object()  # the booth's connection is left alone
    return instance


def test_cups_names_a_printer_out_of_paper(monkeypatch):
    printer = cups_queue({7: 4, 8: 3}, {'printer-state': 4, 'printer-state-reasons': ['media-empty-error']}, monkeypatch)

    assert printer.get_queue_problem([7, 8]) == ([7, 8], 'paper')


def test_cups_reasons_that_only_report_are_not_a_problem(monkeypatch):
    printer = cups_queue({7: 4}, {'printer-state': 4, 'printer-state-reasons': ['marker-supply-low-report', 'media-empty-report']}, monkeypatch)

    assert printer.get_queue_problem([7]) == ([7], None)


def test_cups_sheets_waiting_their_turn_are_not_a_problem(monkeypatch):
    printer = cups_queue({7: 4, 8: 3}, {'printer-state': 4, 'printer-state-reasons': 'none'}, monkeypatch)

    assert printer.get_queue_problem([7, 8]) == ([7, 8], None)


def test_cups_a_stopped_queue_with_no_reason_is_still_stuck(monkeypatch):
    printer = cups_queue({7: 6}, {'printer-state': 5, 'printer-state-reasons': ['none']}, monkeypatch)

    assert printer.get_queue_problem([7]) == ([7], 'stopped')


def test_cups_finished_or_vanished_jobs_are_not_waited_for(monkeypatch):
    printer = cups_queue({7: 9, 8: 7, 9: 8}, {'printer-state': 5, 'printer-state-reasons': ['media-empty-error']}, monkeypatch)

    assert printer.get_queue_problem([7, 8, 9, 10]) == ([], None)


def test_devices_told_not_to_print_do_not_even_look_for_a_queue(monkeypatch):
    """No queue name used to mean CUPS's default one, which install.sh sets."""
    import libs.device_utils as device_utils

    def looked(*args, **kwargs):
        raise AssertionError('the print queue was looked for')

    monkeypatch.setattr(device_utils, 'CupsPrinter', looked)

    devices = device_utils.DeviceUtils(camera_backend='fake', printing=False)

    assert not devices.has_printer()
    assert devices.describe_printer() is None
