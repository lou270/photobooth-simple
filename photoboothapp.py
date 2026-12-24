#!/usr/bin/python3

import configparser
import hmac
import os
import shutil
import sys
import signal
import threading
import time
import traceback
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
LOG_DIRECTORY = PROJECT_ROOT / 'logs'
LOG_DIRECTORY.mkdir(exist_ok=True)

from kivy.config import Config as KivyConfig
KivyConfig.set('kivy', 'log_enable', '1')
KivyConfig.set('kivy', 'log_dir', str(LOG_DIRECTORY))
KivyConfig.set('kivy', 'log_name', 'photobooth_%y-%m-%d_%_.txt')
KivyConfig.set('kivy', 'exit_on_escape', '0')
# The Pi's VideoCore has no spare fill rate for antialiasing: multisampling costs
# several ms per frame here and buys nothing on a photobooth UI.
KivyConfig.set('graphics', 'multisamples', '0')

# The window is created by the first import of kivy.core.window, a few lines
# below, and takes its size and rotation from this config as it stands right
# then. Nothing set after that import moves it, so the booth's own settings are
# read here.
from libs.config import window_settings_from_config
WINDOW_WIDTH, WINDOW_HEIGHT, WINDOW_ROTATION = window_settings_from_config()
KivyConfig.set('graphics', 'width', str(WINDOW_WIDTH))
KivyConfig.set('graphics', 'height', str(WINDOW_HEIGHT))
KivyConfig.set('graphics', 'rotation', str(WINDOW_ROTATION))

# os.environ['KIVY_NO_CONSOLELOG'] = '1'
from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.logger import Logger
from kivy.uix.screenmanager import FadeTransition

import libs.config as config_module
from libs.config import CHEVRONS_ROWS, is_valid_service_pin, load_config
from libs.core import ProcessRunner, SessionStorage
from libs.core.storage import disk_usage
from libs.device_utils import CupsPrinter, DeviceUtils
from libs.file_utils import FileUtils
from libs.imaging import DEFAULT_FILTER, apply_filter, apply_filter_to_file
from libs import booth_settings, event, health, i18n, print_sizes, problem_log, rotation_trial, system_control, touch_source
from libs.login_throttle import LoginThrottle
from libs.net_utils import WILDCARD_HOSTS, build_url, build_wifi_payload
from libs.screens import LoadingScreen, ScreenMgr
from libs.screens.popups import ChoicePopup
from libs.screens.theme import CONFIRM_COLOR, ICON_ERROR_TRIGGER, STEPPER_COLOR, set_background_color
from libs.webserver import config_form
from libs.hardware.chevrons import NullChevrons, create_chevrons
from libs.hardware.led import NullLed, create_led
from libs.remote_store import RemoteStore
from libs.stats_store import StatsStore
from libs.template_collage import load_templates
from libs.timings import TIMINGS
from libs.usb_transfer import UsbTransfer
from libs.version import APP_VERSION
from libs.webserver import WebServer

RINGLED = None

# From here on: the service screen shows what went wrong since the booth
# started, and what goes wrong while it starts is the first thing asked of it.
problem_log.install()

# How long a capture abandoned after a timeout is given to leave the camera
# driver before we stop trying to release the device ourselves.
DEVICE_RELEASE_TIMEOUT_SECONDS = 5

# Raised by signal_handler, read by the application's clock.
STOP_REQUESTED = False

# How often the clock looks: well inside systemd's TimeoutStopSec.
STOP_POLL_SECONDS = 0.1

def signal_handler(sig, frame):
    """Ctrl+C, or systemd stopping the service: stop the way a restart does.

    Stopping the application runs on_stop, which turns the ring light and the
    chevrons off, releases the camera and stops the web server. Only Ctrl+C
    used to be caught: the SIGTERM of `systemctl stop` or of a shutdown ended
    the process where it stood, the lights still on.

    Kivy is not called from here: a signal can interrupt the main thread
    anywhere, holding any of its locks. The handler only raises a flag the
    application's clock reads. Asked twice, or before the application runs,
    it leaves at once, as it always did.
    """
    global STOP_REQUESTED
    if STOP_REQUESTED or App.get_running_app() is None:
        print("\nExiting now.")
        if RINGLED:
            RINGLED.clear()
        sys.exit(0)
    print("\nStopping...")
    STOP_REQUESTED = True

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

def config_failure_message(error):
    """What the loading screen says about a config.ini that could not be read.

    The line, and the option when it is written twice: the operator fixing it
    over SSH should not have to start the booth by hand to find out.
    """
    if isinstance(error, FileNotFoundError):
        return i18n.t('loading.failed.config_missing')
    if isinstance(error, UnicodeError):
        return i18n.t('loading.failed.config_encoding')
    line = getattr(error, 'lineno', None)
    if isinstance(error, configparser.DuplicateOptionError) and line is not None:
        # configparser lowercases option names; config.ini writes them upper.
        return i18n.t('loading.failed.config_duplicate', option=error.option.upper(), line=line)
    if line is None and isinstance(error, configparser.ParsingError) and error.errors:
        line = error.errors[0][0]
    if line is not None:
        return i18n.t('loading.failed.config_line', line=line)
    return i18n.t('loading.failed.config')

class PhotoboothApp(App):
    def __init__(self, **kwargs):
        global RINGLED
        Logger.info('PhotoboothApp: __init__().')
        super(PhotoboothApp, self).__init__(**kwargs)

        # Load configuration. A file that cannot be read is reported by
        # on_start, in place of starting the booth on what was salvaged of it.
        config, self._config_error = load_config()
        # Screens are built once at startup and kept for the life of the
        # process, so the language must be fixed before ScreenMgr builds any
        # of them.
        self.LANGUAGE = config.get_language()
        i18n.set_language(self.LANGUAGE)
        # Same constraint for the delays: screens read them as they run, but
        # nothing should run before the operator's values are in.
        TIMINGS.update(config.get_timings())
        set_background_color(config.get_background_color())
        self.FULLSCREEN = config.get_fullscreen()
        # The code asked on the booth before its service screen opens, and the
        # count of wrong ones: kept here so closing the keypad does not reset it.
        self.SERVICE_PIN = config.get_service_pin()
        self._service_throttle = LoginThrottle()
        self.SHARE = config.get_share()
        self.WEB_PORT = config.get_web_port()
        self.WEB_HOST = config.get_web_host()
        self.REMOTE_CAPTURE = config.get_remote_capture()
        self.FILTERS_ENABLED = config.get_filters()
        self.PREVIEW_BLUR_REFRESH_FRAMES = config.get_preview_blur_refresh_frames()
        self.BLUR_CAMERA = config.get_blur_camera()
        self.BLUR_IMAGES = config.get_blur_images()
        self.BLUR_COLLAGE = config.get_blur_collage()
        self.COUNTDOWN = config.get_countdown()
        self.DCIM_DIRECTORY = config.get_dcim_directory()
        self.DISK_MIN_FREE_GB = config.get_disk_min_free_gb()
        self.DISK_MAX_USED_PERCENT = config.get_disk_max_used_percent()
        self.PRINTER_WAIT_TIMEOUT = config.get_printer_wait_timeout()
        self.USB_EXPORT = config.get_usb_export_enabled()
        self.USB_MIN_FREE_GB = config.get_usb_min_free_gb()
        # PRINTING = False switches printing off and keeps the queue's name:
        # everything else reads PRINTER, which is then None as if none was set.
        self.PRINTER_QUEUE = config.get_printer()
        self.PRINTING = config.get_printing()
        self.PRINTER = self.PRINTER_QUEUE if self.PRINTING else None
        self.MAX_PRINTS = config.get_max_prints()
        self.MAX_COPIES = config.get_max_copies()
        self.COLLAGE_DPI = config.get_collage_dpi()
        self.CUT_OFFSET = config.get_cut_offset()
        self.PRINTER_MEDIA = config.get_printer_media()
        self.CALIBRATION = config.get_calibration()
        self.CAMERA_BACKEND = config.get_camera_backend()
        self._dslr_liveview_params = config.get_dslr_liveview_params()
        self._dslr_capture_params = config.get_dslr_capture_params()
        self.DSLR_HOT_PIXEL_FILTER = config.get_dslr_hot_pixel_filter()
        self.EVENT_NAME = config.get_event_name()
        self.DATE_FORMAT = config.get_date_format()
        self.WELCOME_TITLE = config.get_welcome_title()
        self.WELCOME_SUBTITLE = config.get_welcome_subtitle()
        self.WELCOME_FONT = config.get_welcome_font()
        self.SLIDESHOW = config.get_slideshow()
        self.SLIDESHOW_IDLE_SECONDS = config.get_slideshow_idle_seconds()
        self.SLIDESHOW_PHOTO_SECONDS = config.get_slideshow_photo_seconds()
        self._log_retention_days = config.get_log_retention_days()
        self._log_max_files = config.get_log_max_files()
        # The rest of the settings are read by the startup steps.
        self._config = config

        self._rotate_logs()

        # Always a usable object: a ring light that cannot be driven degrades to
        # a no-op instead of stopping the booth from starting.
        RINGLED = create_led(enabled=config.get_ringled(), num_pixels=config.get_ringled_pixels())
        CHEVRONS = create_chevrons(
            enabled=config.get_chevrons(),
            driver=config.get_chevrons_driver(),
            pins=config.get_chevrons_pins(),
            idle_percent=config.get_chevrons_idle_percent(),
            frequency=config.get_chevrons_pwm_frequency(),
            serial_port=config.get_chevrons_serial_port(),
            wave_percent=config.get_chevrons_wave_percent(),
            wave_seconds=config.get_chevrons_wave_seconds(),
            countdown_percent=config.get_chevrons_countdown_percent(),
            lit_rows=config.get_chevrons_rows(),
        )

        # Assign local variables
        self.sm = None
        self.loading = None
        self._startup_steps = []
        self._startup_step_count = 0
        self._requested_screen = None
        self._requested_kwargs = None
        self._templates_lock = threading.Lock()
        self._templates_generation = 0
        self._pending_print_formats = None
        # The printer's page sizes as its driver lists them, read with the
        # templates: what PRINTER_MEDIA is chosen among at the booth.
        self._printer_page_sizes = []
        # Every sheet sent to the printer and not yet out of it. The printing
        # screen only waits for the first, so these outlive it.
        self._queued_print_jobs = []
        self._queued_print_jobs_lock = threading.Lock()
        self.pending_photo_tasks = []
        self._pending_photo_error = None
        self._pending_photo_lock = threading.Lock()
        self._session_start_clock = None
        self.process_runner = ProcessRunner()
        self.usb_transfer = None
        self.web_server = None
        self.devices = None
        # Read with the storage, and asked for by the service screen before:
        # from a booth that failed to start, the codes carry the address alone.
        self.wifi_payload = None
        self._public_url_override = None
        self.ringled = RINGLED
        self.chevrons = CHEVRONS

    # --- getting ready ------------------------------------------------------

    def build(self):
        """Put the loading screen up; the booth itself is built once it shows.

        Everything that makes the booth usable - the camera, the templates, the
        web server, the screens - takes seconds on a Pi, and used to happen
        before the window had anything to draw: after the boot splash, guests
        watched a black window. Only the settings are read before this point.
        """
        Logger.info('PhotoboothApp: build().')
        Clock.schedule_interval(self._stop_if_requested, STOP_POLL_SECONDS)
        self._touch_source = touch_source.install(Window, Clock.get_boottime)
        if self.FULLSCREEN:
            Window.fullscreen = True
            # Guests use the touchscreen: a pointer parked in the middle of the
            # welcome picture is all a fullscreen booth would show of a mouse.
            Window.show_cursor = False
        _title_font, text_font = event.welcome_fonts(self.WELCOME_FONT)
        self.loading = LoadingScreen(font_name=text_font)
        return self.loading

    def _stop_if_requested(self, dt):
        if not STOP_REQUESTED:
            return True
        Logger.info('PhotoboothApp: stop requested by a signal')
        self.stop()
        return False

    def on_start(self):
        if self._config_error is not None:
            self._show_startup_failure(config_failure_message(self._config_error))
            return
        self._startup_steps = [
            ('loading.camera', self._open_devices),
            ('loading.templates', self._load_templates),
            ('loading.storage', self._open_storage),
            ('loading.services', self._start_services),
            ('loading.screens', self._build_screens),
        ]
        self._startup_step_count = len(self._startup_steps)
        self._announce_startup_step()

    def _announce_startup_step(self):
        if not self._startup_steps:
            self._show_booth()
            return
        key, _step = self._startup_steps[0]
        done = self._startup_step_count - len(self._startup_steps)
        self.loading.show_step(i18n.t(key), done / self._startup_step_count)
        # A step holds the main loop while it runs, so nothing is drawn during
        # one: it starts only once the frame naming it is on the screen.
        # Scheduling it straight from here is not enough - the first step, the
        # camera, then ran before its caption had ever been drawn.
        Window.bind(on_flip=self._on_startup_step_shown)

    def _on_startup_step_shown(self, *args):
        Window.unbind(on_flip=self._on_startup_step_shown)
        Clock.schedule_once(self._run_startup_step, 0)

    def _run_startup_step(self, dt):
        key, step = self._startup_steps.pop(0)
        started_at = time.monotonic()
        try:
            step()
        except Exception as exc:
            # Leaving the exception to end the application had systemd start it
            # again, straight into the same failure: a camera switched off sent
            # the booth round that loop forever, the loading screen flashing
            # with nothing on it to say why. The booth now says what failed and
            # waits for someone to fix it and press OK, which restarts it.
            Logger.error('PhotoboothApp: startup step %s failed: %s', key, exc)
            Logger.error(traceback.format_exc())
            self._startup_steps = []
            failure_key = 'loading.failed.camera' if key == 'loading.camera' else 'loading.failed.generic'
            self._show_startup_failure(i18n.t(failure_key))
            return
        Logger.info('PhotoboothApp: startup step %s took %.2fs', key, time.monotonic() - started_at)
        self._announce_startup_step()

    def _show_startup_failure(self, message):
        """Say why the booth cannot start, and restart it once OK is pressed.

        SERVICE beside OK opens the service screen there and then, with what
        did start: the log says why, and the booth can be switched off
        properly or its settings changed, with no laptop.
        """
        self.loading.show_failure(
            i18n.t('loading.failed.title'),
            message,
            i18n.t('loading.failed.ok'),
            self.request_restart,
            service_text=i18n.t('loading.failed.service'),
            on_service=self._open_service_from_failure,
        )

    def _open_service_from_failure(self):
        """The service screen in place of the startup failure, with no screen manager to hold it."""
        from libs.screens.service import ServiceDoor, ServiceScreen
        loading = self.loading

        def enter():
            service = ServiceScreen(self, name='service')
            loading.pause_keys()
            Window.remove_widget(loading)
            Window.add_widget(service)
            service.on_entry({'back': lambda: back(service)})

        def back(service):
            service.on_exit()
            Window.remove_widget(service)
            Window.add_widget(loading)
            loading.resume_keys()

        loading.service_door = ServiceDoor(loading, app=self, enter=enter)
        loading.service_door.open()

    def _build_devices(self):
        return DeviceUtils(
            printer_name=self.PRINTER,
            # No queue named, no printing: "None to disable", as config.ini says.
            printing=bool(self.PRINTER),
            zoom=self.CALIBRATION,
            dslr_liveview_params=self._dslr_liveview_params,
            dslr_capture_params=self._dslr_capture_params,
            dslr_hot_pixel_filter=self.DSLR_HOT_PIXEL_FILTER,
            camera_backend=self.CAMERA_BACKEND,
        )

    def _open_devices(self):
        self.devices = self._build_devices()
        # Here and not in reset_devices(): the devices are rebuilt after every
        # failed shot, and a print still waiting for paper is not forgotten.
        self.devices.cancel_stale_print_jobs()

    def _load_templates(self):
        # Always at least one format: load_templates() falls back to a built-in
        # template rather than returning an empty list.
        self.print_formats = self._read_templates()

    def _read_templates(self):
        """The templates on disk, each laid out on the page the printer's driver gives it."""
        formats = load_templates('templates', text_values=self.get_text_values, dpi=self.COLLAGE_DPI)
        pages = self.devices.get_printer_pages() if self.devices else {}
        self._printer_page_sizes = [(name, page.get('label', '')) for name, page in pages.items()]
        for print_format in formats:
            print_format.set_printer_page(pages.get(print_format.get_print_params().get('PageSize')), self.CUT_OFFSET)
        return formats

    def reload_templates(self):
        """Pick up templates the editor saved or deleted, without a restart.

        Callable from any thread. Loading and drawing the previews happen off
        the main loop; the new list only replaces the old one on the start
        screen, so a guest mid-session keeps the template they chose.
        """
        with self._templates_lock:
            self._templates_generation += 1
            generation = self._templates_generation

        def load():
            try:
                formats = self._read_templates()
                for print_format in formats:
                    print_format.get_preview()
            except Exception as exc:
                Logger.error('PhotoboothApp: could not reload the templates: %s', exc)
                return
            Clock.schedule_once(lambda dt: self._receive_templates(generation, formats), 0)

        threading.Thread(target=load, name='photobooth-template-reload', daemon=True).start()

    def _receive_templates(self, generation, formats):
        # Two saves in a row start two loads; only the last one is current.
        if generation != self._templates_generation:
            return
        self._pending_print_formats = formats
        self._install_pending_templates()

    def _install_pending_templates(self):
        if self._pending_print_formats is None or self.sm is None or self.sm.current != ScreenMgr.START:
            return
        self.print_formats = self._pending_print_formats
        self._pending_print_formats = None
        self.sm.get_screen(ScreenMgr.SELECT_FORMAT).rebuild_cards()
        Logger.info('PhotoboothApp: templates reloaded, %s format(s)', len(self.print_formats))

    def _open_storage(self):
        config = self._config
        self.storage = SessionStorage(
            self.DCIM_DIRECTORY,
            min_free_gb=self.DISK_MIN_FREE_GB,
            max_used_percent=self.DISK_MAX_USED_PERCENT,
        )
        # Kept as attributes: UsbTransfer and WebServer are wired with them.
        self.tmp_directory = self.storage.tmp_directory
        self.save_directory = self.storage.save_directory
        self.stats_store = StatsStore(
            os.path.join(self.save_directory, '.stats.json'),
            max_prints=self.MAX_PRINTS,
        )

        # The network every QR code tells a phone to join, when the operator
        # described one in [WiFi]. The booth does not run that network: it only
        # hands out its credentials, so a guest joins it without typing them.
        self.wifi_payload = build_wifi_payload(
            config.get_wifi_ssid(),
            config.get_wifi_password(),
            hidden=config.get_wifi_hidden(),
        )
        self._public_url_override = config.get_remote_url()

        # Photos guests take with their own phone, kept beside the sessions
        # rather than inside them: nothing here is a session until someone at the
        # booth picks it and prints it.
        self.remote_store = None
        if self.REMOTE_CAPTURE:
            self.remote_store = RemoteStore(
                os.path.join(self.DCIM_DIRECTORY, 'remote'),
                max_pending=config.get_remote_max_pending(),
                max_per_sender=config.get_remote_max_per_sender(),
                max_upload_bytes=config.get_remote_max_upload_mb() * 1024 * 1024,
                max_image_pixels=config.get_remote_max_image_pixels(),
                min_upload_interval=config.get_remote_min_upload_interval(),
            )
            Logger.info('PhotoboothApp: remote camera enabled, phones send photos to %s', self.get_remote_url())

    def _start_services(self):
        config = self._config

        # Start USB transfer
        if self.USB_EXPORT:
            self.usb_transfer = UsbTransfer(self, self.save_directory, min_free_gb=self.USB_MIN_FREE_GB)
            self.usb_transfer.start()
        else:
            Logger.info('PhotoboothApp: USB export disabled')

        self._printer_watch_stop = threading.Event()
        if self.PRINTER:
            threading.Thread(target=self._watch_printer, name='photobooth-printer-watch', daemon=True).start()

        # A clock set backwards from the service screen holds the host's time
        # synchronisation off until starting it can no longer undo the setting
        # (see system_control.set_clock). Asked again each time the booth
        # starts: it does nothing until then.
        threading.Thread(target=system_control.resume_time_sync, name='photobooth-time-sync', daemon=True).start()

        # The web server always runs for gallery/admin access; SHARE only controls UI buttons.
        abs_save_directory = os.path.abspath(self.save_directory)
        self.web_server = WebServer(
            abs_save_directory,
            host=self.WEB_HOST,
            port=self.WEB_PORT,
            admin_password=config.get_admin_password(),
            stats_store=self.stats_store,
            restart_callback=self.request_restart,
            templates_changed_callback=self.reload_templates,
            page_sizes_provider=self.devices.get_page_sizes,
            printer_media=self.PRINTER_MEDIA,
            remote_store=self.remote_store,
            remote_enabled=self.REMOTE_CAPTURE,
            share_enabled=self.SHARE,
            booth_language=self.LANGUAGE,
            secret_key_path=str(PROJECT_ROOT / '.web_session_key'),
        )
        if self.web_server.start():
            Logger.info(
                'PhotoboothApp: Web server started at %s:%s (share_ui=%s)',
                abs_save_directory,
                self.WEB_PORT,
                self.SHARE,
            )
        else:
            # The web server is a maintenance tool, not part of taking photos.
            # It can fail to bind for reasons that have nothing to do with the
            # booth being usable: its address not up yet at boot, or the port
            # still held by a process left over from a crash. Refusing to run
            # in front of guests over that is the worst possible trade; its
            # watchdog keeps trying in the background instead.
            Logger.error(
                'PhotoboothApp: web server could not bind %s:%s, gallery and admin are '
                'unavailable until a retry succeeds',
                self.WEB_HOST,
                self.WEB_PORT,
            )

        self.storage.log_disk_usage('startup')
        if self.is_disk_space_critical():
            self._requested_screen = ScreenMgr.ERROR
            self._requested_kwargs = self._disk_maintenance_kwargs()
        self._log_runtime_snapshot('startup')

    def _build_screens(self):
        self.sm = ScreenMgr(self, transition=FadeTransition(duration=0.08))

    def _show_booth(self):
        """Swap the loading screen for the booth, on the screen it should open on."""
        Window.remove_widget(self.loading)
        self.loading = None
        self.root = self.sm
        Window.add_widget(self.sm)
        if self._requested_screen:
            self.sm.current = self._requested_screen
        # Once, with what the screen was asked to show. A full disk at startup
        # entered the error screen twice, bare then with its message.
        self.sm.current_screen.on_entry(self._requested_kwargs or {})
        self._offer_rotation_trial()

    # --- an orientation on trial ---------------------------------------------

    def _offer_rotation_trial(self):
        """Ask whether to keep the orientation the service screen just set.

        Over every screen, and going back to the previous one by itself once
        rotation_trial.SECONDS pass unanswered: see libs/rotation_trial.py.
        """
        previous = rotation_trial.pending()
        if previous is None:
            return
        Logger.info('PhotoboothApp: orientation on trial, %s if not kept', previous)
        state = {'left': rotation_trial.SECONDS, 'clock': None}
        popup = ChoicePopup(
            i18n.t('service.rotation.title'),
            i18n.t('service.rotation.message'),
            [
                (i18n.t('service.rotation.revert'), STEPPER_COLOR, lambda popup: answer(False)),
                (i18n.t('service.rotation.keep'), CONFIRM_COLOR, lambda popup: answer(True)),
            ],
        )

        def tick(dt):
            if state['left'] <= 0:
                answer(False)
                return False
            popup.status.text = i18n.t('service.rotation.countdown', seconds=state['left'])
            state['left'] -= 1

        def answer(keep):
            if state['clock'] is None:
                return
            Clock.unschedule(state['clock'])
            state['clock'] = None
            if popup.parent is not None:
                popup.parent.remove_widget(popup)
            if keep:
                Logger.info('PhotoboothApp: new orientation kept')
                rotation_trial.end()
            else:
                self._revert_rotation(previous)

        Window.add_widget(popup)
        tick(0)
        state['clock'] = Clock.schedule_interval(tick, 1)

    def _revert_rotation(self, previous):
        """Write the orientation back to the one before the trial, and restart into it."""
        Logger.warning('PhotoboothApp: new orientation not kept, going back to %s', previous)
        try:
            content = self._read_config_text()
            FileUtils.write_text(config_module.CONFIG_PATH,
                                 config_form.apply_updates(content, {('Global', 'ROTATION'): previous}))
        except Exception as exc:
            Logger.error('PhotoboothApp: could not put the orientation back: %s', exc)
            return
        rotation_trial.end()
        self.request_restart()

    def on_stop(self):
        self._log_runtime_snapshot('shutdown')
        if self.ringled:
            self.ringled.clear()
        if self.chevrons:
            self.chevrons.close()
        if getattr(self, '_printer_watch_stop', None):
            self._printer_watch_stop.set()
        if getattr(self, 'web_server', None):
            self.web_server.stop()
        if getattr(self, 'usb_transfer', None):
            self.usb_transfer.stop()
        if getattr(self, 'devices', None):
            self.devices.close()
        # Only when that cannot move the clock, so restarting the booth never
        # undoes a setting; and quickly, systemd is waiting for it to leave.
        system_control.resume_time_sync(timeout=system_control.QUICK_TIMEOUT_SECONDS)

    def request_restart(self):
        """Request a clean application restart from a background thread."""
        Logger.warning('PhotoboothApp: restart requested')
        self._log_runtime_snapshot('restart_requested')
        Clock.schedule_once(lambda dt: self.stop(), 0)

    def request_transition_to(self, new_state, **kwargs):
        """
        Request a screen transition from any thread.
        """
        Clock.schedule_once(lambda dt: self.transition_to(new_state, **kwargs), 0)

    def transition_to(self, new_state, **kwargs):
        self.sm.current_screen.on_exit()
        self.sm.current = new_state
        # Templates the editor changed during a session wait for it to end.
        self._install_pending_templates()
        self.sm.current_screen.on_entry(kwargs)

    def enter_maintenance_mode(self, message, show_continue=False, show_restart=True):
        Logger.error('PhotoboothApp: entering maintenance mode message=%s', message)
        self.request_transition_to(
            ScreenMgr.ERROR,
            message=message,
            show_continue=show_continue,
            show_restart=show_restart,
        )

    # --- the service screen -------------------------------------------------

    def check_service_pin(self, digits):
        """(accepted, seconds to wait) for a code typed on the booth's keypad.

        Wrong codes are counted the way wrong admin passwords are: a booth
        left alone with its guests all evening is one a patient guest can try
        ten thousand codes on.
        """
        key = 'booth'
        wait = self._service_throttle.retry_after(key)
        if wait:
            return False, wait
        pin = self.SERVICE_PIN or ''
        if is_valid_service_pin(pin) and hmac.compare_digest(str(digits).encode(), pin.encode()):
            self._service_throttle.record_success(key)
            return True, 0
        return False, self._service_throttle.record_failure(key)

    def is_admin_enabled(self):
        """Whether the admin pages accept a login at all (see ADMIN_PASSWORD)."""
        web_server = getattr(self, 'web_server', None)
        return web_server is not None and web_server.admin_password is not None

    def is_web_server_running(self):
        """Whether the pages answer at all: not on a booth that failed before starting them."""
        web_server = getattr(self, 'web_server', None)
        return web_server is not None and web_server.server is not None

    def get_health_report(self):
        """How each part of the booth is doing, as libs/health.py judges it.

        Asks CUPS, the camera and the host: call it off the UI thread. A part
        that cannot be read is reported as such rather than taking the others
        down with it, on the one screen meant to be looked at when things fail.
        """
        report = []
        for key, check in (
            ('camera', self._camera_health),
            ('printer', self._printer_health),
            ('network', self._network_health),
            ('storage', self._storage_health),
            ('lights', self._lights_health),
            ('system', self._system_health),
        ):
            try:
                report.append(check())
            except Exception as exc:
                Logger.error('PhotoboothApp: could not check the %s: %s', key, exc)
                Logger.error(traceback.format_exc())
                report.append(health.Check(key, health.WARN, (health.Fact('unreadable', {}),)))
        return report

    def _camera_health(self):
        if self.devices is None:
            # The startup failed before the camera was opened, or opening it
            # is what failed.
            return health.check_camera(None)
        return health.check_camera(*self.devices.describe_cameras())

    def _printer_health(self):
        if not self.PRINTER:
            return health.check_printer(None, switched_off=bool(self.PRINTER_QUEUE))
        info = self.devices.describe_printer() if self.devices is not None else None
        missing = None
        if info is None:
            # No queue when the booth started. CUPS knowing it now means the
            # printer was registered since: only a restart picks it up. Or the
            # booth stopped starting before it opened one.
            started = 'not_at_start' if self.devices is not None else 'not_opened'
            missing = health.print_queue_problem(self.PRINTER)[0] or started
        # The count is kept with the storage, which a failed start may not have reached.
        prints = self.get_print_limit_info() if getattr(self, 'stats_store', None) is not None else None
        return health.check_printer(self.PRINTER, info, missing=missing, prints=prints)

    def _network_health(self):
        return health.check_network(
            self.get_public_url('/'),
            health.list_addresses(),
            web_running=self.is_web_server_running(),
            guests_need_it=bool(self.SHARE or self.REMOTE_CAPTURE),
            fixed=bool(getattr(self, '_public_url_override', None)),
            local_only=self.WEB_HOST in ('127.0.0.1', 'localhost', '::1'),
        )

    def _storage_health(self):
        try:
            usage = disk_usage(self.DCIM_DIRECTORY)
        except OSError as exc:
            Logger.warning('PhotoboothApp: disk usage check failed: %s', exc)
            usage = None
        try:
            sessions = sum(1 for entry in os.scandir(os.path.join(self.DCIM_DIRECTORY, 'save')) if entry.is_dir())
        except OSError:
            sessions = None
        drives = len(UsbTransfer.get_current_removable_media()) if self.USB_EXPORT else 0
        return health.check_storage(
            usage, self.DISK_MIN_FREE_GB, self.DISK_MAX_USED_PERCENT,
            sessions=sessions, usb_export=self.USB_EXPORT, usb_drives=drives,
        )

    def _lights_health(self):
        config = self._config
        ring = {
            'enabled': config.get_ringled(),
            'active': not isinstance(self.ringled, NullLed),
            'pixels': config.get_ringled_pixels(),
        }
        if ring['enabled'] and not ring['active']:
            ring['problem'] = health.led_ring_problem()

        driver = config.get_chevrons_driver()
        port = config.get_chevrons_serial_port()
        chevrons = {
            'enabled': config.get_chevrons(),
            'active': not isinstance(self.chevrons, NullChevrons),
            'driver': driver,
            'port': port,
            'failing': self.chevrons.is_failing(),
        }
        if chevrons['enabled'] and not chevrons['active']:
            chevrons['problem'] = health.chevrons_problem(driver, port)
        return health.check_lights(ring, chevrons)

    def _system_health(self):
        return health.check_system(
            APP_VERSION,
            clock_synchronized=health.read_clock_synchronized(),
            clock_set_by_hand=system_control.clock_set_by_hand(),
            temperature=health.read_temperature(),
            throttled=health.read_throttled(),
        )

    def _run_system_command(self, command, on_done):
        """Run a libs/system_control call off the UI thread; on_done(result) is called back on it."""
        def work():
            result = command()
            Clock.schedule_once(lambda dt: on_done(result), 0)

        threading.Thread(target=work, name='photobooth-system-command', daemon=True).start()

    def set_system_clock(self, moment, on_done):
        self._run_system_command(lambda: system_control.set_clock(moment), on_done)

    def power_off_machine(self, on_done):
        self._run_system_command(system_control.power_off, on_done)

    def reboot_machine(self, on_done):
        self._run_system_command(system_control.reboot, on_done)

    # What the rows' buttons do. CUPS and the camera take their time and may
    # not answer at all: each of these works off the UI thread and calls
    # on_done back on it, with whether it went through.

    def _run_service_action(self, name, work, on_done):
        """Run `work` off the UI thread; on_done(ok, value) is called back on it.

        ok is False when `work` raised, which is logged: the service screen
        says the action failed and points at its log, it does not word errors.
        """
        def run():
            try:
                ok, value = True, work()
            except Exception as exc:
                Logger.error('PhotoboothApp: service action %s failed: %s', name, exc)
                Logger.error(traceback.format_exc())
                ok, value = False, None
            Clock.schedule_once(lambda dt: on_done(ok, value), 0)

        threading.Thread(target=run, name=f'photobooth-service-{name}', daemon=True).start()

    def _service_directory(self):
        """Where the operator's test files go: beside the sessions, never among them."""
        directory = os.path.join(self.DCIM_DIRECTORY, 'service')
        os.makedirs(directory, exist_ok=True)
        return directory

    def reconnect_camera(self, on_done):
        """Rebuild the camera and the printer objects; on_done(ok, reconnected).

        What a failed shot does by itself, on the operator's word: a body
        switched off and on again, a cable pushed back in. `reconnected` is
        False when the camera could not be let go of and the application is
        restarting instead (see reset_devices).
        """
        self._run_service_action('reconnect', lambda: self.reset_devices(reason='service_screen'), on_done)

    def retry_printer(self, on_done):
        """Start the print queue again now, a pause made by hand included; on_done(ok, None)."""
        self._run_service_action('retry_printer', self.devices.start_printer_again, on_done)

    def clear_print_queue(self, on_done):
        """Cancel every sheet waiting in the printer; on_done(ok, (cancelled, refused))."""
        def work():
            counts = self.devices.cancel_queued_print_jobs()
            # Nothing of the booth's is waiting any more: the welcome screen
            # stops saying the printer holds photos back.
            with self._queued_print_jobs_lock:
                self._queued_print_jobs = []
            return counts

        self._run_service_action('clear_queue', work, on_done)

    def print_test_page(self, on_done):
        """Print the first format with the sample photos in it; on_done(ok, job id).

        One sheet of the evening's paper, laid out and cut like a guest's: it
        is not counted against MAX_PRINTS, which is the guests' quota.
        """
        def work():
            if not self.has_printer():
                raise RuntimeError('Printer is not available')
            template = self.print_formats[0]
            to_print = template.write_test_sheet(os.path.join(self._service_directory(), 'test_page.jpg'))
            options = template.get_print_params()
            options['copies'] = '1'
            job = self.devices.print(to_print, options)
            Logger.info('PhotoboothApp: test page queued format=%s job=%s', template.get_name(), job)
            return job

        self._run_service_action('test_page', work, on_done)

    def read_debug_hotspot(self, on_done):
        """Ask NetworkManager for the operator's network; on_done(ok, (name, password))."""
        self._run_service_action('debug_wifi', system_control.read_debug_hotspot, on_done)

    # The lights' test, a second at a time: long enough to walk round the
    # booth and look at each row of chevrons.
    LIGHTS_TEST_STEP_SECONDS = 0.8

    def test_lights(self, on_done):
        """Play what the lights do for a shot - countdown, then flash; on_done(ok, None)."""
        def work():
            steps = 3
            try:
                self.ringled.start_countdown(steps * self.LIGHTS_TEST_STEP_SECONDS)
                for remaining in range(steps, 0, -1):
                    self.chevrons.show_countdown(remaining)
                    time.sleep(self.LIGHTS_TEST_STEP_SECONDS)
                self.chevrons.flash()
                self.ringled.flash()
                time.sleep(self.LIGHTS_TEST_STEP_SECONDS)
            finally:
                self.ringled.clear()
                self.chevrons.idle()

        self._run_service_action('test_lights', work, on_done)

    # --- settings changed at the booth ---------------------------------------

    def _read_config_text(self):
        return Path(config_module.CONFIG_PATH).read_text(encoding='utf-8')

    def _address_choices(self):
        """Every address of the booth a phone may be sent to, with the way it is reached."""
        port = '' if int(self.WEB_PORT) == 80 else f':{self.WEB_PORT}'
        choices = []
        for name, address in health.list_addresses():
            kind = 'hotspot' if address == health.HOTSPOT_ADDRESS else health.interface_kind(name)
            note = i18n.t(f'service.settings.address.{kind}') if kind else name
            choices.append((f'{address}{port}', f'{address}{port}', note))
        return choices

    def get_booth_settings(self):
        """The settings the service screen offers, as config.ini holds them now.

        Read from the file each time the tab opens: the admin page may have
        changed it since the booth started. Raises when it cannot be read.
        """
        choices = {
            ('Remote', 'REMOTE_URL'): self._address_choices(),
            ('Print', 'PRINTER_MEDIA'): [(size, size) for size in print_sizes.media_sizes(self._printer_page_sizes)],
        }
        return booth_settings.BoothSettings(self._read_config_text(), self.LANGUAGE, choices)

    def save_booth_settings(self, settings):
        """Write the changes waiting in `settings` to config.ini; raises when it cannot.

        Onto the file as it is now, so what the admin page saved meanwhile is
        kept. A new orientation is put on trial: see libs/rotation_trial.py.
        Taken into account at the next start, which the caller asks for.
        """
        changed = settings.changed()
        if not changed:
            return False
        restart = settings.needs_restart()
        content = settings.apply_to(self._read_config_text())
        FileUtils.write_text(config_module.CONFIG_PATH, content)
        rotation = settings.get('Global', 'ROTATION')
        if rotation.changed:
            rotation_trial.begin(rotation.saved)
        Logger.info('PhotoboothApp: settings changed at the booth: %s',
                    ', '.join(f'{section}.{option}' for section, option in (setting.key for setting in changed)))
        settings.mark_saved()
        self.apply_live_settings(settings.live_values())
        return restart

    def apply_live_settings(self, values):
        """Take in at once the settings booth_settings.LIVE names: {(section, option): text}.

        The countdown is read as each one starts; the chevrons change level
        now; the exposure goes to the camera, the live image's at once and the
        photo's for the next shot. Also how the service screen tries an
        exposure before it is saved, and puts the saved one back after.
        """
        def number(key, current):
            try:
                return int(values[key]) if key in values else current
            except ValueError:
                return current

        self.COUNTDOWN = number(('Capture', 'COUNTDOWN'), self.COUNTDOWN)
        idle = number(('Lights', 'CHEVRONS_IDLE_PERCENT'), None)
        countdown = number(('Lights', 'CHEVRONS_COUNTDOWN_PERCENT'), None)
        # One per row, inner first; None leaves a row the screen did not send as it is.
        lit_rows = tuple(
            values[('Lights', f'CHEVRONS_{row}')].strip().lower() in config_form.TRUE_VALUES
            if ('Lights', f'CHEVRONS_{row}') in values else None
            for row in CHEVRONS_ROWS
        )
        if all(lit is None for lit in lit_rows):
            lit_rows = None
        if idle is not None or countdown is not None or lit_rows is not None:
            self.chevrons.set_levels(idle_percent=idle, countdown_percent=countdown, lit_rows=lit_rows)

        exposure = {'DSLR_Liveview': self._dslr_liveview_params, 'DSLR_Capture': self._dslr_capture_params}
        changed = False
        for (section, option), value in values.items():
            params = exposure.get(section)
            if params is None or params.get(option, '') == value:
                continue
            changed = True
            # Empty leaves the body as it is set, as config.ini reads it.
            if value and value.upper() != 'NONE':
                params[option] = value
            else:
                params.pop(option, None)
        if changed and self.devices is not None:
            try:
                self.devices.set_exposure(self._dslr_liveview_params, self._dslr_capture_params)
            except Exception as exc:
                Logger.warning('PhotoboothApp: could not set the camera exposure: %s', exc)

    def can_take_test_photo(self):
        """Whether there is a camera to take one with: not on a booth that failed to open it."""
        return self.devices is not None

    def reset_print_counter(self):
        """Count the prints from zero again: a new roll, or the evening after a rehearsal."""
        self.stats_store.reset_prints()
        Logger.info('PhotoboothApp: print count reset from the service screen')

    def get_recent_problems(self, limit=40):
        """The booth's latest warnings and errors, newest first: see libs/problem_log.py."""
        return problem_log.recent(limit)

    def wake_camera_preview(self):
        """Ask the camera for its live image ahead of the popup that shows it,
        as start_session() does ahead of the countdown."""
        try:
            self.devices.wake_preview()
        except Exception as exc:
            Logger.warning('PhotoboothApp: could not wake the preview: %s', exc)

    def take_test_photo(self, on_done):
        """Take a photo the way a session does, for the operator; on_done(path) on the UI thread.

        path is None when the camera failed. Through the same runner as a
        guest's shot and under the same timeout, so a camera that hangs is
        abandoned and rebuilt here too rather than left holding the screen.
        The photo is kept outside DCIM/tmp, where the next session would take
        it for one of its own.
        """
        if self.process_runner.is_running():
            on_done(None)
            return
        path = os.path.join(self._service_directory(), 'test_photo.jpg')
        try:
            # Lit as for a guest's shot: the exposure being tried is the one
            # the chevrons at full power give.
            self.chevrons.flash()
            self._start_background_process('test_shot', self.devices.capture, path,
                                           self.get_format_aspect_ratio(0, 0), self.ringled.flash)
        except Exception as exc:
            Logger.error('PhotoboothApp: could not start the test photo: %s', exc)
            self.chevrons.idle()
            on_done(None)
            return
        Clock.schedule_interval(lambda dt: self._follow_test_photo(path, on_done), 0.1)

    def _follow_test_photo(self, path, on_done):
        runner = self.process_runner
        if runner.is_running():
            if not runner.has_timed_out('test_shot', TIMINGS.shot_timeout):
                return True
            failure = 'test_photo_timeout'
        else:
            failure = 'test_photo_failure' if runner.has_failed('test_shot') else None
        self.ringled.clear()
        self.chevrons.idle()
        if failure is None:
            on_done(path)
            return False

        def recover():
            try:
                self.abandon_background_processes(kind='test_shot', reason=failure)
                self.reset_devices(reason=failure)
            except Exception as exc:
                Logger.error('PhotoboothApp: device recovery after a test photo failed: %s', exc)
            Clock.schedule_once(lambda dt: on_done(None), 0)

        threading.Thread(target=recover, name='photobooth-device-recovery', daemon=True).start()
        return False

    def start_session(self):
        """Where a guest goes when they ask to begin.

        A choice between one option is not a choice: with a single template
        installed, the format screen would be one tap asking nothing, so the
        booth goes straight to the camera.

        Not before the previous guest's session is written, though. It is
        moved out of DCIM/tmp in the background once they leave the review
        screen, which takes seconds with a filter on a DSLR's photos: a guest
        quick enough to be through the countdown by then saw their first shot
        overwrite the last guest's, and end up in the last guest's session.
        """
        # A DSLR idles out of live view between guests and takes a second or
        # two to come back: start it now rather than when the countdown shows.
        try:
            self.devices.wake_preview()
        except Exception as exc:
            Logger.warning('PhotoboothApp: could not wake the preview: %s', exc)
        if self._session_start_clock is not None:
            return  # a second touch while the first one waits
        if self._is_writing_a_session():
            Logger.info('PhotoboothApp: previous session still being written, starting once it is')
            self._session_start_clock = Clock.schedule_interval(self._start_session_once_written, 0.1)
            return
        self._enter_session()

    def _is_writing_a_session(self):
        return self.has_pending_photo_tasks() or self.has_background_processes()

    def _start_session_once_written(self, dt):
        if self._is_writing_a_session() and self.get_current_screen_name() == ScreenMgr.START:
            return True
        self._session_start_clock = None
        # Whoever touched the screen may have gone elsewhere in the meantime:
        # the phones' photos, or a USB export that took the screen.
        if self.get_current_screen_name() == ScreenMgr.START:
            self._enter_session()
        return False

    def _enter_session(self):
        # The welcome screen empties DCIM/tmp once it is idle, and may not
        # have had the chance: a session starts from an empty one either way.
        self.purge_tmp()
        if len(self.print_formats) == 1:
            self.transition_to(ScreenMgr.COUNTDOWN, shot=0, format=0)
        else:
            self.transition_to(ScreenMgr.SELECT_FORMAT)

    def get_current_screen_name(self):
        if self.sm is None:
            return None
        return self.sm.current

    def is_usb_copy_allowed(self):
        current_screen = self.get_current_screen_name()
        return current_screen == ScreenMgr.START

    def get_shot(self, shot_idx):
        return self.storage.get_shot(shot_idx)

    def get_collage(self):
        return self.storage.get_collage()

    def get_saved_collage(self):
        return self.storage.get_saved_collage()

    def get_shots_to_take(self, format=0):
        return self.print_formats[format].get_photos_required()

    def get_copies_per_sheet(self, format_idx=0):
        """Photos out of the printer for one sheet of this format."""
        return self.print_formats[format_idx].get_copies_per_sheet()

    def get_format_aspect_ratio(self, format_idx, shot_idx=0):
        """The aspect ratio (width/height) of the slot shot `shot_idx` goes into."""
        return self.print_formats[format_idx].get_aspect_ratio(shot_idx)

    def get_single_photo_format_index(self):
        """The format that prints one photo on its own.

        A photo sent from a phone arrives alone, so a strip expecting four of
        them would print the same face four times. Falls back to the first
        format when the booth only carries multi-photo templates.
        """
        for format_idx, print_format in enumerate(self.print_formats):
            if print_format.get_photos_required() == 1:
                return format_idx
        return 0

    # --- the event ---------------------------------------------------------

    def get_text_values(self):
        """What a template's {event}, {date} and {time} print as, right now."""
        return event.text_values(self.EVENT_NAME, self.DATE_FORMAT)

    def get_slideshow_photos(self, limit=30):
        """The evening's most recent collages, newest first, for the idle slideshow.

        The small copy when there is one: the slideshow never shows a collage
        bigger than the screen, and it reads one every few seconds all evening.
        """
        photos = []
        save_directory = self.storage.save_directory
        try:
            sessions = sorted(os.listdir(save_directory), reverse=True)
        except OSError as exc:
            Logger.warning('PhotoboothApp: cannot list sessions for the slideshow: %s', exc)
            return photos

        for session in sessions:
            directory = os.path.join(save_directory, session)
            for name in ('collage_small.jpg', 'collage.jpg'):
                path = os.path.join(directory, name)
                if os.path.isfile(path):
                    photos.append(path)
                    break
            if len(photos) >= limit:
                break
        return photos

    # --- addresses handed to phones ---------------------------------------

    def get_public_url(self, path=''):
        """Where a phone reaches `path` on this booth.

        Worked out each time a code is drawn rather than once at startup: a
        booth that joins its network after the application has started would
        otherwise hand out the loopback address all evening.
        """
        # The override is read with the storage: a booth that failed to start
        # before it has none yet, and derives the address.
        return build_url(self.WEB_PORT, path, host=self.WEB_HOST, override=getattr(self, '_public_url_override', None))

    def get_remote_url(self):
        return self.get_public_url('/remote')

    def get_photo_url(self, session_id):
        """The guest's own collage, rather than the whole evening's gallery."""
        return self.get_public_url(f'/collage/{session_id}')

    def get_qr_invitation(self, url, title_key='app.qr_title'):
        """What the QR codes must carry so a phone ends up at `url`.

        Two codes when a network is described in [WiFi], because no phone reads
        one that both joins a network and opens a page. One code carrying the
        address otherwise, for guests who are on the booth's network already.

        Returns (steps, title, hint) for QRCodePopup.
        """
        if self.wifi_payload:
            steps = [
                (self.wifi_payload, i18n.t('app.qr_join_wifi')),
                (url, i18n.t('app.qr_open_page')),
            ]
            return steps, i18n.t(title_key), url
        return [(url, '')], i18n.t(title_key), url

    def get_debug_hotspot_invitation(self, ssid, password):
        """The codes that bring the operator's phone onto the debug hotspot, then to the admin pages.

        Not get_qr_invitation(): that one joins the guests' network, [WiFi] in
        config.ini, and carries the booth's address there.
        """
        steps = [(build_wifi_payload(ssid, password), i18n.t('app.qr_join_wifi'))]
        # A server bound to one address does not answer on the hotspot's.
        if self.is_web_server_running() and self.WEB_HOST in WILDCARD_HOSTS:
            url = build_url(self.WEB_PORT, '/admin', host=health.HOTSPOT_ADDRESS)
            steps.append((url, i18n.t('app.qr_open_page')))
        return steps, i18n.t('service.debug_wifi.title'), i18n.t('service.debug_wifi.hint')

    def get_share_invitation(self, session_id):
        """The codes that lead a guest to the photo they are looking at."""
        return self.get_qr_invitation(self.get_photo_url(session_id), title_key='app.qr_share_title')

    def reserve_session_id(self):
        """Name the session on the review screen, so its link can be shown there.

        The web server is told at the same time, so a phone that opens the link
        while the booth is still writing the session waits for it.
        """
        session_id = self.storage.reserve_session_id()
        web_server = getattr(self, 'web_server', None)
        if web_server is not None:
            web_server.expect_session(session_id)
        return session_id

    # --- photos sent from phones -----------------------------------------

    def has_remote_capture(self):
        return bool(self.REMOTE_CAPTURE and self.remote_store is not None)

    def get_remote_pending_count(self):
        if not self.has_remote_capture():
            return 0
        return self.remote_store.count_pending()

    def get_pending_remote_photos(self):
        if not self.has_remote_capture():
            return []
        return self.remote_store.list_entries(status=RemoteStore.STATUS_PENDING)

    def get_remote_photo_path(self, entry_id, small=False):
        if not self.has_remote_capture():
            return None
        return self.remote_store.photo_path(entry_id, small=small)

    def delete_remote_photo(self, entry_id):
        """Drop a waiting photo and its files; returns whether one was removed.

        No sender_id is passed: this is the booth acting, not a phone, and the
        operator standing at it is allowed to clear a photo nobody claims.
        """
        if not self.has_remote_capture():
            return False
        Logger.info('PhotoboothApp: delete_remote_photo(%s).', entry_id)
        return self.remote_store.delete(entry_id)

    def stage_remote_photo(self, entry_id):
        """Put a photo a phone sent where the print pipeline expects a capture.

        From here on the photo is an ordinary session: the collage is assembled
        from it, the review screen offers print and share, and saving files it in
        the gallery next to the ones taken at the booth. It leaves the queue at
        the same moment, so two guests cannot walk off with the same print.
        """
        Logger.info('PhotoboothApp: stage_remote_photo(%s).', entry_id)
        photo_path = self.get_remote_photo_path(entry_id)
        if photo_path is None:
            raise FileNotFoundError(f'Remote photo {entry_id} is no longer available')

        self.storage.purge_tmp()
        shutil.copyfile(photo_path, self.get_shot(0))
        # The small copy travels with it: the review screen builds its filter
        # previews from that one, and the store already made it on upload.
        small_source = self.get_remote_photo_path(entry_id, small=True)
        if small_source and os.path.exists(small_source):
            shutil.copyfile(small_source, FileUtils.get_small_path(self.get_shot(0)))
        self.remote_store.set_status(entry_id, RemoteStore.STATUS_PRINTED)

    def _rotate_logs(self):
        try:
            now = time.time()
            max_age = self._log_retention_days * 86400
            log_files = [path for path in LOG_DIRECTORY.iterdir() if path.is_file()]

            removed = 0
            for path in log_files:
                try:
                    if now - path.stat().st_mtime > max_age:
                        path.unlink()
                        removed += 1
                except OSError as exc:
                    Logger.warning('PhotoboothApp: could not remove old log %s: %s', path, exc)

            remaining = sorted(
                [path for path in LOG_DIRECTORY.iterdir() if path.is_file()],
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
            for path in remaining[self._log_max_files:]:
                try:
                    path.unlink()
                    removed += 1
                except OSError as exc:
                    Logger.warning('PhotoboothApp: could not remove extra log %s: %s', path, exc)

            Logger.info('PhotoboothApp: log rotation removed_files=%s retention_days=%s max_files=%s', removed, self._log_retention_days, self._log_max_files)
        except Exception as exc:
            Logger.warning('PhotoboothApp: log rotation failed: %s', exc)

    def get_disk_usage(self):
        return self.storage.get_disk_usage()

    def is_disk_space_critical(self):
        return self.storage.is_disk_space_critical()

    def _disk_maintenance_kwargs(self):
        return {
            'message': i18n.t('app.disk_full'),
            'show_continue': False,
            'show_restart': True,
        }

    def ensure_disk_space_or_maintenance(self):
        if not self.is_disk_space_critical():
            return True
        self.enter_maintenance_mode(**self._disk_maintenance_kwargs())
        return False

    def _log_runtime_snapshot(self, context):
        Logger.info(
            'PhotoboothApp: runtime snapshot [%s] threads=%d current_screen=%s share=%s printer_configured=%s',
            context,
            len(threading.enumerate()),
            self.get_current_screen_name(),
            self.SHARE,
            self.PRINTER,
        )

    def _start_background_process(self, kind, target, *args, **kwargs):
        self.process_runner.start(kind, target, *args, **kwargs)

    def has_process_failed(self, kind=None):
        return self.process_runner.has_failed(kind)

    def get_process_error(self, kind=None):
        return self.process_runner.get_error(kind)

    def has_process_timed_out(self, kind, timeout_seconds):
        return self.process_runner.has_timed_out(kind, timeout_seconds)

    def abandon_background_processes(self, kind=None, reason='unknown'):
        self.process_runner.abandon(kind, reason)

    def trigger_shot(self, shot_idx, format_idx):
        Logger.info('PhotoboothApp: trigger_shot().')
        if not self.ensure_disk_space_or_maintenance():
            raise RuntimeError('Photo storage is almost full')
        aspect_ratio = self.get_format_aspect_ratio(format_idx, shot_idx)
        Logger.info('PhotoboothApp: shot request idx=%s format=%s aspect_ratio=%.4f', shot_idx, format_idx, aspect_ratio)
        self.storage.log_disk_usage('before_shot')
        flash_callback = self.ringled.flash if self.ringled else None
        self._start_background_process('shot', self.devices.capture, self.get_shot(shot_idx), aspect_ratio, flash_callback)

    def is_shot_completed(self, shot_idx):
        return not self.process_runner.is_running()

    def trigger_collage(self, format=0):
        Logger.info('PhotoboothApp: trigger_collage().')
        if not self.ensure_disk_space_or_maintenance():
            raise RuntimeError('Photo storage is almost full')
        photos = []
        for i in range(0, self.get_shots_to_take(format)): photos.append(self.get_shot(i))
        Logger.info('PhotoboothApp: collage request format=%s photos=%s', format, len(photos))
        self.storage.log_disk_usage('before_collage')
        # Pass for_print=True to enable horizontal duplication for strip formats
        self._start_background_process(
            'collage',
            self.print_formats[format].assemble,
            output_path=self.get_collage(),
            image_paths=photos,
            for_print=True,
        )

    def is_collage_completed(self):
        return not self.process_runner.is_running()

    def has_background_processes(self):
        return self.process_runner.is_running()

    def has_physical_flash(self):
        return self.devices.has_physical_flash()

    def has_printer(self):
        return self.devices.has_printer()

    def get_printer_problem(self):
        return self.devices.get_printer_problem()

    def _watch_printer(self):
        """Start the print queue again whenever its driver stops it.

        See CupsPrinter.resume_if_stopped: refilling the printer used to leave
        the queue paused, with the guest's photo in it, until someone ran
        cupsenable. Through self.devices each time, which a failed shot
        rebuilds.
        """
        while not self._printer_watch_stop.wait(CupsPrinter.RESUME_INTERVAL):
            try:
                self.devices.resume_stopped_printer()
            except Exception as exc:
                Logger.warning('PhotoboothApp: print queue watch failed: %s', exc)

    def can_start_print(self):
        if not self.has_printer():
            return False
        return self.stats_store.can_print()

    def get_print_limit_info(self):
        return self.stats_store.get_print_limit_info()

    def track_print_sent(self, copies=1):
        self.stats_store.track_print(copies)

    def trigger_print(self, copies, format=0):
        """Queue one job per sheet and return their task ids.

        One job asking for several copies is the obvious way to do this, and it
        is the way that comes out as a single photo: the Gutenprint dye-sub PPD
        declares cupsManualCopies False, which tells CUPS the device counts the
        copies itself, and the plain usb backend the queue is registered on
        never does. Nobody duplicates the sheet and the guest is handed one
        photo out of the three they asked for. Sheets the booth queues itself
        come out whatever the driver believes about copies, and each job asks
        for exactly one so a queue default cannot double them either.
        """
        Logger.info('PhotoboothApp: trigger_print().')
        if not self.has_printer():
            raise RuntimeError('Printer is not available')
        if not self.stats_store.can_print():
            raise RuntimeError('Print limit reached')
        copies = max(1, int(copies))
        options = self.print_formats[format].get_print_params()
        options['copies'] = '1'
        Logger.info('PhotoboothApp: print request format=%s copies=%s printer_available=%s', format, copies, self.has_printer())
        self.storage.log_disk_usage('before_print')

        # Use duplicated print output only for templates that generate one.
        print_collage = self.storage.get_print_collage()
        if self.print_formats[format].uses_print_version() and os.path.exists(print_collage):
            Logger.info(f'PhotoboothApp: Using print version: {print_collage}')
            to_print = print_collage
        else:
            collage = self.get_collage() if os.path.exists(self.get_collage()) else self.get_saved_collage()
            if collage is None:
                raise FileNotFoundError('No collage available to print')
            to_print = collage

        task_ids = [self.devices.print(to_print, options) for _ in range(copies)]
        with self._queued_print_jobs_lock:
            self._queued_print_jobs.extend(task_ids)
        Logger.info('PhotoboothApp: print jobs queued tasks=%s', task_ids)
        return task_ids

    def get_print_queue_problem(self):
        """What keeps the booth's queued sheets in the printer, or None.

        A CUPS round trip: call it off the UI thread. Sheets that came out, or
        that CUPS dropped, are forgotten along the way.
        """
        with self._queued_print_jobs_lock:
            asked = list(self._queued_print_jobs)
        if not asked:
            return None
        try:
            still_queued, problem = self.devices.get_print_queue_problem(asked)
        except Exception as exc:
            Logger.warning('PhotoboothApp: print queue check failed: %s', exc)
            return None
        with self._queued_print_jobs_lock:
            # Sheets queued while CUPS was being asked are kept as they are.
            done = set(asked) - set(still_queued)
            self._queued_print_jobs = [task_id for task_id in self._queued_print_jobs if task_id not in done]
        return problem

    def start_photo_task(self, target, *args):
        """Run `target` off the UI thread, after every photo task started before it.

        They all work in DCIM/tmp. A photo picked from the phones' queue
        empties it before copying itself in, and did so while the previous
        guest's session was still being moved out of it, taking their photos
        with it. One at a time, each finds the directory as the last one left it.
        """
        def run_target():
            for earlier_task in earlier_tasks:
                earlier_task.join()
            # What went wrong before belongs to an earlier session, whose
            # screens have already moved on: this one starts with a clean slate.
            with self._pending_photo_lock:
                self._pending_photo_error = None
            try:
                target(*args)
            except Exception:
                with self._pending_photo_lock:
                    self._pending_photo_error = traceback.format_exc()
                Logger.error(self._pending_photo_error)

        task = threading.Thread(target=run_target, name='photobooth-photo-task', daemon=True)
        with self._pending_photo_lock:
            self._pending_photo_error = None
            self.pending_photo_tasks = [task for task in self.pending_photo_tasks if task.is_alive()]
            earlier_tasks = list(self.pending_photo_tasks)
            self.pending_photo_tasks.append(task)
        task.start()

    def has_pending_photo_tasks(self):
        with self._pending_photo_lock:
            self.pending_photo_tasks = [task for task in self.pending_photo_tasks if task.is_alive()]
            return bool(self.pending_photo_tasks)

    def get_pending_photo_error(self):
        with self._pending_photo_lock:
            return self._pending_photo_error

    def clear_pending_photo_error(self):
        with self._pending_photo_lock:
            self._pending_photo_error = None

    def reset_devices(self, reason='unknown'):
        """Rebuild the capture devices. Returns False when that was not safe."""
        Logger.warning('PhotoboothApp: resetting devices reason=%s', reason)

        # The abandoned capture thread may still be inside libgphoto2, which
        # cannot be interrupted. Freeing the camera underneath it segfaults the
        # process rather than raising, so when it does not come back we hand the
        # problem to systemd, which restarts us, instead of guessing.
        if not self.process_runner.wait_for_abandoned(DEVICE_RELEASE_TIMEOUT_SECONDS):
            Logger.error(
                'PhotoboothApp: capture still inside the camera driver after %ss, restarting '
                'the application rather than freeing the device under a running thread',
                DEVICE_RELEASE_TIMEOUT_SECONDS,
            )
            self.request_restart()
            return False

        # The capture thread is not the only one holding the camera: each
        # backend runs a preview thread of its own, and it is just as stuck as
        # the capture when the device is the thing that stopped answering.
        # close() refuses to free a handle a thread is still inside, for exactly
        # the reason above, and says so by returning False.
        try:
            if getattr(self, 'devices', None) and not self.devices.close():
                Logger.error(
                    'PhotoboothApp: the camera could not be released, restarting the '
                    'application rather than reopening a device still held by a thread'
                )
                self.request_restart()
                return False
        except Exception as exc:
            Logger.warning('PhotoboothApp: device close during reset failed: %s', exc)

        self.devices = self._build_devices()
        self._log_runtime_snapshot('devices_reset')
        return True

    def recover_devices_and_return_home(self, reason='unknown', message=None):
        """Rebuild the camera after a failed capture, then tell the guest.

        `message` is shown on the error screen once the devices are back, which
        is why it is not displayed before: the guest presses continue and walks
        into a booth that is ready again. Without it the booth used to reappear
        at its welcome screen with no explanation, and a guest who had posed,
        seen the flash and then found themselves back at the start had no way
        to tell whether their photo existed, whether to try again, or whether
        to fetch someone.
        """
        def recover():
            try:
                self.abandon_background_processes(kind='shot', reason=reason)
                if not self.reset_devices(reason=reason):
                    return  # a restart is already on its way
                if message:
                    self.request_transition_to(
                        ScreenMgr.ERROR,
                        message=message,
                        error=ICON_ERROR_TRIGGER,
                        show_continue=True,
                        show_restart=False,
                    )
                else:
                    self.request_transition_to(ScreenMgr.START)
            except Exception as exc:
                Logger.error('PhotoboothApp: device recovery failed: %s', exc)
                Logger.error(traceback.format_exc())
                self.enter_maintenance_mode(
                    message=i18n.t('app.camera_recovery_failed'),
                )

        threading.Thread(target=recover, name='photobooth-device-recovery', daemon=True).start()

    def _shot_paths(self, format_idx, small=False):
        paths = []
        for idx in range(self.get_shots_to_take(format_idx)):
            path = self.get_shot(idx)
            if small:
                # Not every capture arrives with a small copy beside it, and a
                # preview built from a missing file is a hole in the collage.
                small_path = FileUtils.get_small_path(path)
                path = small_path if os.path.exists(small_path) else path
            paths.append(path)
        return paths

    def build_preview_collage(self, format_idx, filter_key):
        """A collage to look at, built from the small captures.

        The review screen rebuilds this every time a guest tries a filter, so it
        never touches the full-size captures: the small copies are a third of the
        size, and the result is only ever shown at screen size anyway. The files
        on disk are left alone until the guest is done choosing.
        """
        template = self.print_formats[format_idx]
        photo_filter = None
        if filter_key and filter_key != DEFAULT_FILTER:
            photo_filter = lambda image: apply_filter(image, filter_key)
        collage = template.assemble(self._shot_paths(format_idx, small=True), photo_filter=photo_filter,
                                    full_resolution=False)
        return FileUtils.resize(collage)

    def finalize_session(self, format_idx, filter_key=DEFAULT_FILTER):
        """Write the session in the form the guest chose, then file it away.

        Called once, when they leave the review screen or ask for a print —
        whichever comes first. Doing it any earlier would mean saving a collage
        they were still busy changing.
        """
        Logger.info('PhotoboothApp: finalize_session(format=%s, filter=%s).', format_idx, filter_key)
        if filter_key and filter_key != DEFAULT_FILTER:
            for path in self._shot_paths(format_idx):
                apply_filter_to_file(path, filter_key, small_path=FileUtils.get_small_path(path))
            self.print_formats[format_idx].assemble(
                image_paths=self._shot_paths(format_idx),
                output_path=self.get_collage(),
                for_print=True,
            )
        self.save_collage()

    def save_collage(self):
        Logger.info('PhotoboothApp: save_collage().')
        if not self.ensure_disk_space_or_maintenance():
            raise RuntimeError('Photo storage is almost full')
        session_id, photos = self.storage.save_session()
        self.storage.log_disk_usage('after_save')
        self.stats_store.track_session(session_id, photos)

    def purge_tmp(self):
        self.storage.purge_tmp()

if __name__ == '__main__':
    PhotoboothApp().run()
