import os
import re
import threading
import time
import traceback
import numpy as np
from kivy.logger import Logger

from libs import print_sizes
from libs.hardware import Camera, FakeCamera

try:
    import cups
except ImportError:
    cups = None

try:
    from picamera2 import Picamera2
    from libcamera import controls, Transform
except ImportError:
    Picamera2 = None

try:
    import cv2
    from libs.imaging.hot_pixels import remove_hot_pixels
except ImportError:
    cv2 = None

try:
    import libs.gphoto2 as gp
except Exception:
    gp = None

class PrintDevice:
    _instance = None

    def print(self, file_path, print_params={}):
        pass

    def get_print_status(self, task_id):
        pass

class Cv2Camera(Camera):
    BACKEND = 'opencv'

    def __init__(self, port=-1):
        self._preview_lock = threading.Lock()
        self._camera_lock = threading.Lock()
        self._preview_frame = None
        self._preview_frame_id = 0
        self._preview_thread = None
        self._preview_stop = False
        self._preview_fps = 30
        self._preview_size = (1920, 1080)
        if cv2:
            if port > -1:
                camera = cv2.VideoCapture(port)
                if camera.isOpened():
                    self._configure_camera(camera, self._preview_size)
                    self._instance = camera
            else:
                for i in range(3):  # Test 3 first ports
                    camera = cv2.VideoCapture(i)
                    if camera.isOpened():
                        self._configure_camera(camera, self._preview_size)
                        self._instance = camera
                        break
                    camera.release()
        if not self._instance: raise Exception('Cannot find any CV2 camera or CV2 is not installed.')

    def _configure_camera(self, camera, size):
        camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
        camera.set(cv2.CAP_PROP_FPS, self._preview_fps)
        camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    def _read_latest_frame(self):
        return self._instance.read()

    def _preview_loop(self):
        """Read webcam frames continuously so Kivy never waits on camera I/O."""
        while not self._preview_stop:
            try:
                with self._camera_lock:
                    ret, buf = self._read_latest_frame()
                if ret:
                    im = cv2.flip(buf, -1)
                    with self._preview_lock:
                        self._preview_frame = im
                        self._preview_frame_id += 1
                else:
                    # An unplugged webcam answers at once, and with nothing to
                    # wait on this loop ate a whole core of the Pi, like the
                    # Pi camera's did before it.
                    time.sleep(1.0 / self._preview_fps)
            except Exception as e:
                Logger.debug('Cv2Camera preview thread: %s', e)
                time.sleep(1.0 / self._preview_fps)

    def _start_preview_thread(self):
        if self._preview_thread is not None and self._preview_thread.is_alive():
            return
        self._preview_stop = False
        self._preview_thread = threading.Thread(target=self._preview_loop, daemon=True)
        self._preview_thread.start()

    def get_preview(self, aspect_ratio=None, zoom=None):
        self._start_preview_thread()
        with self._preview_lock:
            im = self._preview_frame
        if im is None: return None
        im = self._crop_to_aspect_ratio(im, aspect_ratio)
        im = self._apply_preview_zoom(im, zoom)
        return im

    def get_preview_frame_id(self):
        with self._preview_lock:
            return self._preview_frame_id

    def capture(self, output_name, aspect_ratio=None, zoom=None, flash_fn=None):
        flash = flash_fn if flash_fn and not self.has_physical_flash() else None
        with self._camera_lock:
            if flash: flash()
            try:
                ret, im = self._instance.read()
            finally:
                # Off whatever happened: a read that raised left the ring light
                # white until the devices were rebuilt.
                if flash: flash(stop=True)
        if not ret:
            raise IOError('OpenCV camera capture failed')
        #im = cv2.flip(im, 0)
        im = self._crop_to_aspect_ratio(im, aspect_ratio)
        im = self._apply_capture_zoom(im, zoom)

        self._write_capture(output_name, im)
    
    def close(self):
        if not self._release_preview_thread():
            return False
        if self._instance is not None:
            self._instance.release()
            self._instance = None
        return True

class Gphoto2Camera(Camera):
    BACKEND = 'gphoto2'
    # How long describe() waits for the camera to be free. A capture holds it
    # for seconds; the service screen would rather repeat what it knew.
    DESCRIBE_LOCK_SECONDS = 2
    # Failures that mean the handle has lost the body, not that the body is busy:
    # GP_ERROR_IO and GP_ERROR_IO_USB_FIND. Retrying on the same handle cannot
    # cure them, only reopening it can.
    DEVICE_LOST_RESULTS = (-7, -52)
    # A lost camera is looked for at this pace, not at the preview's 15 fps: an
    # attempt re-runs camera discovery and holds the camera lock while it does.
    REOPEN_INTERVAL_SECONDS = 2.0
    # One stray I/O error must not cost a reopen and a liveview restart.
    REOPEN_AFTER_FAILURES = 3
    # Live view keeps the sensor exposed and warming, and the Pi decoding frames
    # nobody sees. It ends once no screen has asked for a frame for this long:
    # longer than a guest takes between the shots of a strip, since restarting
    # it costs a Canon one to two seconds of black screen.
    PREVIEW_IDLE_SECONDS = 60
    # How often an idle preview thread checks whether a screen wants frames again.
    PREVIEW_IDLE_POLL_SECONDS = 0.1
    # Off unless config.ini asks: see libs/imaging/hot_pixels.py.
    _hot_pixel_filter = False

    def __init__(self, dslr_liveview_params=None, dslr_capture_params=None, hot_pixel_filter=False):
        self._hot_pixel_filter = hot_pixel_filter
        self._preview_failures = 0
        self._last_reopen_at = None
        self._preview_wanted_at = time.monotonic()
        self._liveview_ended = False
        if gp:
            # List connected DSLR cameras
            if gp.cameraList().count():
                self._instance = gp.camera()

                self.dslr_liveview_params = dslr_liveview_params or {}
                self.dslr_capture_params = dslr_capture_params or {}
                self._preview_lock = threading.Lock()
                self._camera_lock = threading.Lock()
                self._preview_frame = None
                self._preview_frame_id = 0
                self._preview_thread = None
                self._preview_stop = False
                self._preview_fps = 15  # DSLR preview limited by USB throughput
                # Reduced JPEG decode (1/2 resolution) for smoother preview (OpenCV 4+)
                self._imread_preview = getattr(cv2, 'IMREAD_REDUCED_COLOR_2', cv2.IMREAD_COLOR)

                try:
                    self._set_parameters(self.dslr_liveview_params)
                except Exception:
                    Logger.info('Could not set default DSLR settings, maybe unsupported camera model.')

        if not self._instance: raise Exception('Cannot find any gPhoto2 camera or gPhoto2 is not installed.')

    def _clean_frame(self, image):
        """Paint over the sensor's hot pixels, when config.ini asks for it."""
        if not self._hot_pixel_filter:
            return image
        return remove_hot_pixels(image)

    def _get_param(self, params, key):
        """Returns the value if defined and non-empty, otherwise None."""
        v = params.get(key) or params.get(key.upper())
        if v is None or (isinstance(v, str) and v.strip() == ''): return None
        return v

    def _normalize_aperture_for_manufacturer(self, value, manufacturer):
        """Accept either '1.8' or 'f/1.8' and convert to the camera-specific format."""
        if value is None:
            return None

        normalized = str(value).strip()
        if not normalized:
            return None

        bare_value = normalized[2:] if normalized.lower().startswith('f/') else normalized
        if not bare_value:
            return None

        if manufacturer == 'Canon Inc.':
            return bare_value

        if manufacturer in ('Nikon Corporation', 'Sony Corporation'):
            return f'f/{bare_value}'

        return normalized

    # Config paths per manufacturer, and the exposure modes in which each setting
    # can actually be written (None = writable in any mode). Sourced from the
    # libgphoto2 camera notes:
    # https://github.com/gphoto/libgphoto2/tree/master/camlibs/ptp2/cameras
    DSLR_PROFILES = {
        'Canon Inc.': {
            'mode_path': '/main/capturesettings/autoexposuremode',
            # The switch that ends live view: 'viewfinder' in current libgphoto2,
            # 'eosviewfinder' in the releases before it was renamed.
            'viewfinder_paths': ('/main/actions/viewfinder', '/main/actions/eosviewfinder'),
            'SHUTTERSPEED': ('/main/capturesettings/shutterspeed', ('Manual', 'TV')),
            'APERTURE': ('/main/capturesettings/aperture', ('Manual', 'AV')),
            'FOCUSMODE': ('/main/capturesettings/focusmode', None),
            'ISO': ('/main/imgsettings/iso', None),
        },
        'Nikon Corporation': {
            'mode_path': '/main/capturesettings/expprogram',
            'viewfinder_paths': ('/main/actions/viewfinder',),
            'SHUTTERSPEED': ('/main/capturesettings/shutterspeed', ('M', 'S')),
            'APERTURE': ('/main/capturesettings/f-number', ('M', 'A')),
            'FOCUSMODE': ('/main/capturesettings/focusmode', None),
            'ISO': ('/main/imgsettings/iso', None),
        },
        'Sony Corporation': {
            'mode_path': '/main/capturesettings/expprogram',
            'SHUTTERSPEED': ('/main/capturesettings/shutterspeed', ('M', 'S')),
            'APERTURE': ('/main/capturesettings/f-number', ('M', 'A')),
            'FOCUSMODE': ('/main/capturesettings/focusmode', None),
            'ISO': ('/main/imgsettings/iso', None),
        },
    }
    DSLR_SETTINGS = ('SHUTTERSPEED', 'APERTURE', 'FOCUSMODE', 'ISO')

    @staticmethod
    def _read_config(config, path):
        """Read a widget, or None when this camera model does not expose it."""
        widget = config.get_path(path)
        return widget.get_value() if widget is not None else None

    @staticmethod
    def _write_config(config, path, value):
        """Write a widget when the camera exposes it; report when it does not."""
        widget = config.get_path(path)
        if widget is None:
            Logger.warning('Gphoto2Camera: camera does not expose %s, setting skipped', path)
            return False
        widget.set_value(value)
        return True

    def _set_parameters(self, params):
        """
        Applies DSLR parameters (config.ini key -> value dict) according to manufacturer.
        If a parameter is missing or None, it is not changed.

        Every lookup goes through _read_config/_write_config: get_path() returns
        None for a widget the model does not expose, and dereferencing that used
        to raise AttributeError inside a caller that swallows failures at debug
        level, so configured settings silently never reached the camera.
        """
        if not params: return

        config = self._instance.get_config()
        manufacturer = self._read_config(config, '/main/status/manufacturer')
        profile = self.DSLR_PROFILES.get(manufacturer)
        if profile is None:
            Logger.info('Gphoto2Camera: unsupported camera model: %s', manufacturer)
            return

        current_mode = self._read_config(config, profile['mode_path'])
        wrote_any_setting = False

        for setting in self.DSLR_SETTINGS:
            path, required_modes = profile[setting]
            value = self._get_param(params, setting)
            if setting == 'APERTURE':
                value = self._normalize_aperture_for_manufacturer(value, manufacturer)
            if not value:
                continue

            if required_modes is not None and current_mode not in required_modes:
                # Worth saying out loud: this is the usual reason a configured
                # aperture or shutter speed appears to be ignored.
                Logger.info(
                    'Gphoto2Camera: %s needs exposure mode %s but the camera is in %s, setting skipped',
                    setting, '/'.join(required_modes), current_mode,
                )
                continue

            wrote_any_setting |= self._write_config(config, path, value)

        if wrote_any_setting:
            self._instance.commit_config(config)

    def _settings_the_dial_ignores(self, profile, mode):
        """The configured settings this exposure mode will not take.

        _set_parameters() skips them with a line in the log, which nobody reads
        during an event: the photos simply come out at whatever the body chose.
        """
        if mode is None:
            return ()
        ignored = []
        for setting in ('SHUTTERSPEED', 'APERTURE'):
            _path, required_modes = profile.get(setting, (None, None))
            configured = (self._get_param(self.dslr_capture_params, setting)
                          or self._get_param(self.dslr_liveview_params, setting))
            if configured and required_modes is not None and mode not in required_modes:
                ignored.append(setting)
        return tuple(ignored)

    def set_exposure(self, liveview_params, capture_params):
        """Tried from the service screen: the next photo is taken with
        `capture_params`, and the live image shows `liveview_params` now."""
        self.dslr_liveview_params = dict(liveview_params or {})
        self.dslr_capture_params = dict(capture_params or {})
        with self._camera_lock:
            self._set_parameters(self.dslr_liveview_params)

    def describe(self):
        """The body's own account of itself: model, exposure dial, battery.

        None for what this model does not report. A body that no longer
        answers is said to be silent rather than described from memory.
        """
        info = {'backend': self.BACKEND, 'responding': True}
        if not self._camera_lock.acquire(timeout=self.DESCRIBE_LOCK_SECONDS):
            return info
        try:
            config = self._instance.get_config()
            manufacturer = self._read_config(config, '/main/status/manufacturer')
            profile = self.DSLR_PROFILES.get(manufacturer) or {}
            mode = self._read_config(config, profile['mode_path']) if 'mode_path' in profile else None
            info.update(
                model=self._read_config(config, '/main/status/cameramodel'),
                battery=self._read_config(config, '/main/status/batterylevel'),
                mode=mode,
                ignored_settings=self._settings_the_dial_ignores(profile, mode),
            )
        except Exception as exc:
            Logger.warning('Gphoto2Camera: the camera did not describe itself: %s', exc)
            info['responding'] = False
        finally:
            self._camera_lock.release()
        return info

    def _preview_loop(self):
        """Dedicated thread: continuous capture + decode so as not to block the UI."""
        while not self._preview_stop:
            if time.monotonic() - self._preview_wanted_at > self.PREVIEW_IDLE_SECONDS:
                self._end_liveview_once()
                time.sleep(self.PREVIEW_IDLE_POLL_SECONDS)
                continue
            # capture_preview() starts live view again by itself.
            self._liveview_ended = False
            frame_started_at = time.monotonic()
            try:
                with self._camera_lock:
                    cfile = self._instance.capture_preview()
                buf = np.frombuffer(cfile.get_data(auto_clean=False), dtype=np.uint8)
                im = cv2.imdecode(buf, self._imread_preview)
                if im is not None:
                    self._preview_failures = 0
                    im = self._clean_frame(im)
                    im = cv2.rotate(im, cv2.ROTATE_180)
                    with self._preview_lock:
                        self._preview_frame = im
                        self._preview_frame_id += 1
                # Only what is left of the frame period. Sleeping the whole
                # period on top of the USB transfer and the decode made each
                # frame cost both: a camera answering in 60 ms gave 8 fps, not
                # the 15 this is meant to cap at.
                time.sleep(max(0.0, 1.0 / self._preview_fps - (time.monotonic() - frame_started_at)))
            except Exception as e:
                self._preview_failures += 1
                if self._preview_failures in (5, 15) or self._preview_failures % 60 == 0:
                    Logger.warning('Gphoto2Camera preview thread failed %s times: %s', self._preview_failures, e)
                else:
                    Logger.debug('Gphoto2Camera preview thread: %s', e)
                self._reopen_if_lost(e)
                time.sleep(1.0 / self._preview_fps)

    def _end_liveview_once(self):
        """Take the camera out of live view the first time the preview goes idle.

        Stopping the capture_preview() calls is not enough: a Canon stays in
        live view, mirror up and sensor warming, until told otherwise.
        """
        if self._liveview_ended:
            return
        self._liveview_ended = True

        # The last frame is minutes old by the time a screen asks again, and
        # would be shown as live until the camera sends a new one.
        with self._preview_lock:
            self._preview_frame = None

        with self._camera_lock:
            try:
                ended = self._end_liveview()
            except Exception as e:
                Logger.info('Gphoto2Camera: could not end live view: %s', e)
                return
        if ended:
            Logger.info('Gphoto2Camera: no preview wanted for %ss, live view ended', self.PREVIEW_IDLE_SECONDS)

    def _end_liveview(self):
        config = self._instance.get_config()
        manufacturer = self._read_config(config, '/main/status/manufacturer')
        profile = self.DSLR_PROFILES.get(manufacturer) or {}
        for path in profile.get('viewfinder_paths', ()):
            widget = config.get_path(path)
            if widget is not None:
                widget.set_value(0)
                self._instance.commit_config(config)
                return True
        Logger.info('Gphoto2Camera: %s exposes no live view switch, live view left on', manufacturer)
        return False

    def wake_preview(self):
        """Start live view now, so it is running by the time the countdown shows."""
        self._preview_wanted_at = time.monotonic()
        self._start_preview_thread()

    def _reopen_if_lost(self, error):
        """Reopen the camera when the preview failed because the handle lost it.

        Without this the preview thread retried the dead handle for the rest of
        the evening: the widget kept the last frame it had drawn, so the guest
        posed in front of a still image while the log counted failures by the
        thousand. The capture path recovers on its own, by rebuilding the
        devices after a failed shot; an idle preview never fails a shot, so it
        has to heal itself.
        """
        if getattr(error, 'result', None) not in self.DEVICE_LOST_RESULTS:
            return False
        if self._preview_failures < self.REOPEN_AFTER_FAILURES:
            return False
        now = time.monotonic()
        if self._last_reopen_at is not None and now - self._last_reopen_at < self.REOPEN_INTERVAL_SECONDS:
            return False
        self._last_reopen_at = now

        # Under the camera lock, so a capture never runs on a handle mid-swap.
        with self._camera_lock:
            try:
                self._instance.reopen()
            except Exception as e:
                Logger.debug('Gphoto2Camera: camera not back on the USB bus yet: %s', e)
                return False
            try:
                self._set_parameters(self.dslr_liveview_params)
            except Exception as e:
                Logger.info('Gphoto2Camera: could not reapply liveview params after reopening: %s', e)

        Logger.warning(
            'Gphoto2Camera: camera reopened after %s failed previews (%s)',
            self._preview_failures, error,
        )
        self._preview_failures = 0
        return True

    def _start_preview_thread(self):
        if self._preview_thread is not None and self._preview_thread.is_alive():
            return
        self._preview_stop = False
        self._preview_thread = threading.Thread(target=self._preview_loop, daemon=True)
        self._preview_thread.start()

    def has_physical_flash(self):
        return True

    def get_preview_fps(self):
        """Recommended FPS for preview (DSLR limited by USB throughput)."""
        return self._preview_fps

    def get_preview_frame_id(self):
        """Counter the preview widget uses to skip frames it has already drawn.

        Without it this class inherited Camera's constant 0, and KivyCamera read
        that as "no new frame" for every frame after the first: a booth whose
        only camera is the DSLR showed a still image for the whole countdown.

        The widget polls this on every tick while it is on screen, so it is
        also what keeps live view from going idle.
        """
        self._preview_wanted_at = time.monotonic()
        with self._preview_lock:
            return self._preview_frame_id

    def get_preview(self, aspect_ratio=None, zoom=None):
        self._preview_wanted_at = time.monotonic()
        self._start_preview_thread()
        with self._preview_lock:
            im = (self._preview_frame.copy() if self._preview_frame is not None else None)
        if im is None:
            return None
        im = self._crop_to_aspect_ratio(im, aspect_ratio)
        im = self._apply_preview_zoom(im, zoom)
        return im

    def capture(self, output_name, aspect_ratio=None, zoom=None, flash_fn=None):
        with self._camera_lock:
            # Apply capture parameters (config.ini [DSLR_Capture]) right before capture
            try:
                self._set_parameters(self.dslr_capture_params or {})
            except Exception as e:
                Logger.debug('Gphoto2Camera: could not apply capture params: %s', e)

            # Capture photo
            flash = flash_fn if flash_fn and not self.has_physical_flash() else None
            if flash: flash()
            try:
                cfile = self._instance.capture_image()
            finally:
                if flash: flash(stop=True)
                # Set DSLR back to liveview before the preview thread can
                # resume, whether the shot worked or not: a capture that raised
                # left the body on its capture exposure for the preview.
                try:
                    self._set_parameters(self.dslr_liveview_params)
                except Exception as e:
                    Logger.debug('Gphoto2Camera: could not apply liveview params: %s', e)

        # Rotate and crop if necessary
        buf = np.frombuffer(cfile.get_data(), dtype=np.uint8)
        im = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if im is None:
            raise IOError('gPhoto2 returned an unreadable image buffer')
        im = self._clean_frame(im)
        #im = cv2.rotate(im, cv2.ROTATE_180)
        im = self._crop_to_aspect_ratio(im, aspect_ratio)
        im = self._apply_capture_zoom(im, zoom)

        self._write_capture(output_name, im)


    def close(self):
        if not self._release_preview_thread():
            return False
        if self._instance is not None:
            try:
                self._instance.close()
            except Exception as e:
                Logger.warning('Gphoto2Camera: could not close camera cleanly: %s', e)
            self._instance = None
        return True

class Picamera2Camera(Camera):
    BACKEND = 'picamera2'

    def __init__(self, port=0):
        self._preview_lock = threading.Lock()
        self._camera_lock = threading.Lock()
        self._preview_frame = None
        self._preview_frame_id = 0
        self._preview_thread = None
        self._preview_stop = False
        self._preview_fps = 30
        self._capturing = False
        if Picamera2:
            try:
                self._instance = Picamera2(camera_num=port)
                self._preview_config = self._instance.create_preview_configuration(
                    main={'format': 'RGB888', 'size': (1280, 720)},
                    transform=Transform(hflip=1, vflip=1),
                    controls={'FrameRate': 30},
                )
                self._still_config = self._instance.create_still_configuration(main={"size": (2304, 1296), "format": "RGB888"}, buffer_count=2, controls={'FrameRate': 30})
                self._instance.configure(self._preview_config)
                self._instance.set_controls({'AfMode': controls.AfModeEnum.Continuous, 'AfSpeed': controls.AfSpeedEnum.Fast})
                self._instance.start()
            except Exception as e:
                Logger.error('Picamera2Camera: initialization failed: %s', e)
                Logger.error(traceback.format_exc())
                self.close()
        if not self._instance: raise Exception('Cannot find any Picamera2 or picamera2 is not installed.')

    def _preview_loop(self):
        """Read PiCamera frames continuously so Kivy never waits on camera I/O."""
        while not self._preview_stop:
            try:
                if self._capturing:
                    time.sleep(1.0 / self._preview_fps)
                    continue
                with self._camera_lock:
                    im = self._instance.capture_array()
                with self._preview_lock:
                    self._preview_frame = im
                    self._preview_frame_id += 1
                time.sleep(1.0 / self._preview_fps)
            except Exception as e:
                Logger.debug('Picamera2Camera preview thread: %s', e)
                # Sleep here too, like the other two backends: an error that
                # persists - the camera busy across a switch_mode, say - turned
                # this into a spin that ate a whole core of the Pi.
                time.sleep(1.0 / self._preview_fps)

    def _start_preview_thread(self):
        if self._preview_thread is not None and self._preview_thread.is_alive():
            return
        self._preview_stop = False
        self._preview_thread = threading.Thread(target=self._preview_loop, daemon=True)
        self._preview_thread.start()

    def get_preview_fps(self):
        return self._preview_fps

    def get_preview_frame_id(self):
        """A counter, like the other backends, not the frame's address.

        id() looks like a free frame counter and is not one: nothing here holds
        the previous array, so CPython is free to hand the next capture_array()
        the address the last one just vacated. A genuinely new frame then
        compares equal to the one already drawn and the widget skips it.
        """
        with self._preview_lock:
            return self._preview_frame_id

    def get_preview(self, aspect_ratio=None, zoom=None):
        self._start_preview_thread()
        with self._preview_lock:
            im = self._preview_frame
        if im is None: return None
        im = self._crop_to_aspect_ratio(im, aspect_ratio)
        im = self._apply_preview_zoom(im, zoom)
        return im

    def capture(self, output_name, aspect_ratio=None, zoom=None, flash_fn=None):
        flash = flash_fn if flash_fn and not self.has_physical_flash() else None
        self._capturing = True
        try:
            with self._camera_lock:
                self._instance.switch_mode(self._still_config)
                try:
                    if flash: flash()
                    try:
                        im = self._instance.capture_array()
                    finally:
                        if flash: flash(stop=True)
                except Exception:
                    # Back to the preview before the error goes up: left in the
                    # still configuration, the preview read full-size frames,
                    # and the ring light stayed white, until the devices were
                    # rebuilt. The capture's own error is the one reported.
                    try:
                        self._instance.switch_mode(self._preview_config)
                    except Exception as exc:
                        Logger.warning('Picamera2Camera: could not go back to the preview: %s', exc)
                    raise
                self._instance.switch_mode(self._preview_config)
        finally:
            self._capturing = False
        #im = cv2.rotate(im, cv2.ROTATE_180)
        im = self._crop_to_aspect_ratio(im, aspect_ratio)
        im = self._apply_capture_zoom(im, zoom)

        self._write_capture(output_name, im)
    
    def close(self):
        if not self._release_preview_thread():
            return False
        if self._instance is not None:
            try:
                self._instance.stop()
            except Exception:
                pass
            try:
                self._instance.close()
            except Exception:
                pass
            self._instance = None
        return True

class CupsPrinter(PrintDevice):
    _name = None
    # What had stopped the queue when the booth last started it again, and
    # when, by time.monotonic(): see resume_if_stopped() and start_again().
    # Written as one tuple, so get_problem() never reads half of it.
    _resumed = (None, None)

    # IPP printer-state, RFC 8011 section 5.4.11: 3 idle, 4 processing.
    PRINTER_STATE_STOPPED = 5

    # How often a queue its driver stopped is given another try. Each try
    # renders the sheet again, hence no more often than this; it is also the
    # longest a refilled printer waits before the booth finds it out.
    RESUME_INTERVAL = 30

    # What keeps a sheet in the printer, and the word the screens use for it.
    #
    # IPP printers say it in printer-state-reasons, matched here on the
    # prefix: CUPS appends -error, -warning or -report, and only a -report is
    # not something going wrong.
    QUEUE_PROBLEMS = (
        ('media-empty', 'paper'),
        ('media-needed', 'paper'),
        ('input-tray-missing', 'paper'),
        ('marker-supply-empty', 'ribbon'),
        ('marker-supply-missing', 'ribbon'),
        ('toner-empty', 'ribbon'),
        ('media-jam', 'jam'),
        ('door-open', 'cover'),
        ('cover-open', 'cover'),
    )
    # Gutenprint's dye-sub backends name no reason. A queue one of them stopped
    # keeps its last error as printer-state-message instead, in its own words:
    # "Printer not ready: Paper End, please correct..." on a DNP, or Ribbon
    # End, Paper Jam, Cover Open.
    STOP_MESSAGES = (
        (re.compile(r'\b(paper|media)\s+(end|empty|out)\b|\b(out\s+of|no)\s+(paper|media)\b', re.I), 'paper'),
        (re.compile(r'\bribbon\s+(end|empty|out)\b|\b(out\s+of|no)\s+ribbon\b', re.I), 'ribbon'),
        (re.compile(r'\bjam(med)?\b', re.I), 'jam'),
        (re.compile(r'\b(cover|door|lid)\s+(is\s+)?open\b', re.I), 'cover'),
    )

    def __init__(self, name=None):
        if cups:
            # Try to detect connected printer
            printer_found = False
            cups_conn = cups.Connection()
            if not name or name.lower() == 'default':
                printer_found = cups_conn.getDefault()
                if not printer_found and cups_conn.getPrinters(): printer_found = list(cups_conn.getPrinters().keys())[0]
            elif name in cups_conn.getPrinters():
                printer_found = name

            # Cannot find any printer
            if printer_found:
                self._name = printer_found
                self._instance = cups_conn
                Logger.info('CupsPrinter: Connected to printer \'%s\'', printer_found)
            elif not name or name.lower() == 'default':
                Logger.warning('CupsPrinter: No printer configured in CUPS (see http://localhost:631)')
            else:
                Logger.warning('CupsPrinter: No printer named \'%s\' in CUPS (see http://localhost:631)', name)
        if not self._instance: raise Exception('Cannot find any CUPS printer or cups is not installed.')

    def print(self, file_path, print_params={}):
        if not self.is_available():
            raise RuntimeError(f"Printer '{self._name}' is not available")
        return self._instance.printFile(self._name, os.path.abspath(file_path), os.path.basename(file_path), print_params)

    def get_pages(self):
        """Every page size the printer's driver offers, see print_sizes.read_ppd.

        Read from its PPD, where Gutenprint labels each size after the prints
        it comes out as ("2x4*3"): that label, not the name, says how the
        sheet is cut, and it differs from one printer to the next.

        Asked from the web server's thread too, so on a connection of its own:
        the booth's is in use by the print jobs it is following.
        """
        ppd_path = cups.Connection().getPPD(self._name)
        try:
            with open(ppd_path, 'r', encoding='latin-1') as handle:
                return print_sizes.read_ppd(handle.read())
        finally:
            try:
                os.unlink(ppd_path)
            except OSError:
                pass

    # IPP job-state values, RFC 8011 section 5.3.7. Naming them because the bare
    # numbers were read backwards: 9 is completed, not canceled, so every
    # successful print was reported as a failure and every failed one as a
    # success. The print counter never advanced either, which left MAX_PRINTS
    # unable to ever trigger.
    JOB_STATE_PROCESSING_STOPPED = 6
    JOB_STATE_CANCELED = 7
    JOB_STATE_ABORTED = 8
    JOB_STATE_COMPLETED = 9

    @staticmethod
    def _reason_list(reasons):
        """*-state-reasons is a string on some CUPS versions, a list on others."""
        if not reasons:
            return []
        if isinstance(reasons, str):
            reasons = reasons.split(',')
        return [str(reason).strip() for reason in reasons if str(reason).strip()]

    @classmethod
    def _format_job_reasons(cls, attributes):
        return ', '.join(cls._reason_list(attributes.get('job-state-reasons'))) or 'unknown'

    def get_print_status(self, task_id):
        attributes = self._instance.getJobAttributes(task_id)
        state = attributes['job-state']

        if state == self.JOB_STATE_COMPLETED:
            return 'done'

        if state == self.JOB_STATE_CANCELED:
            raise RuntimeError(f'Print job canceled: {self._format_job_reasons(attributes)}')

        if state == self.JOB_STATE_ABORTED:
            raise RuntimeError(f'Print job aborted: {self._format_job_reasons(attributes)}')

        if state == self.JOB_STATE_PROCESSING_STOPPED:
            # Recoverable and common: out of paper, ribbon spent, cover open.
            # Keep waiting so the job finishes once the operator intervenes; the
            # caller's timeout is what eventually gives up.
            Logger.warning(
                'CupsPrinter: printer stopped on job %s: %s',
                task_id, self._format_job_reasons(attributes),
            )
            return 'pending'

        return 'pending'

    @staticmethod
    def _connect():
        return cups.Connection()

    def get_queue_problem(self, task_ids):
        """Which of `task_ids` are still to come out, and what holds them up.

        Returns (still_queued, problem). problem is None while they are simply
        waiting their turn, else a word of QUEUE_PROBLEMS or 'stopped' for a
        queue that is stuck for a reason nobody names (see why_stopped). A job
        CUPS no longer knows, or that ended one way or another, is not waited
        for.

        Asked from the welcome screen's own thread, so on a connection of its
        own, like get_pages.
        """
        connection = self._connect()
        still_queued = []
        job_stopped = False
        for task_id in task_ids:
            try:
                state = connection.getJobAttributes(task_id, requested_attributes=['job-state'])['job-state']
            except Exception:
                continue
            if state in (self.JOB_STATE_CANCELED, self.JOB_STATE_ABORTED, self.JOB_STATE_COMPLETED):
                continue
            still_queued.append(task_id)
            job_stopped = job_stopped or state == self.JOB_STATE_PROCESSING_STOPPED
        if not still_queued:
            return [], None

        printer = (connection.getPrinters() or {}).get(self._name)
        if not printer:
            return still_queued, 'stopped'
        problem = self._named_problem(printer)
        if problem:
            return still_queued, problem
        if (job_stopped or printer.get('printer-state') == self.PRINTER_STATE_STOPPED
                or printer.get('printer-is-accepting-jobs') is False):
            Logger.warning(
                'CupsPrinter: queue stuck, reasons=%s message=%s',
                printer.get('printer-state-reasons'), printer.get('printer-state-message'),
            )
            return still_queued, self.why_stopped(printer)
        # Started again by the booth and being tried: see get_problem.
        return still_queued, self._resumed_problem(time.monotonic())

    # A job nobody can still be waiting for: far beyond what the printing
    # screen gives a printer to come back (PRINTER_WAIT_TIMEOUT) plus three
    # minutes a sheet for the copies a guest may ask for.
    STALE_JOB_SECONDS = 15 * 60

    def cancel_stale_jobs(self, now=None):
        """Cancel this queue's forgotten jobs. Meant for the booth's start only.

        A job left over from an earlier run - the printer out of paper all
        night, the booth restarted - would otherwise come out whenever the
        printer is next able to, for guests long gone. A recent one is left
        alone: restarting from the admin page must not cut a print short, and
        neither must the camera being reset after a failed shot, which is why
        this is no longer run each time the printer object is built.
        """
        if self._instance is None or not self._name:
            return 0
        now = time.time() if now is None else now
        canceled = 0
        try:
            # CUPS counts time-at-creation in Unix seconds.
            jobs = self._queue_jobs(self._instance, ['time-at-creation'])
            for job_id, job in jobs.items():
                created_at = job.get('time-at-creation')
                if not isinstance(created_at, int) or now - created_at < self.STALE_JOB_SECONDS:
                    continue
                try:
                    self._instance.cancelJob(job_id)
                    canceled += 1
                except Exception as exc:
                    Logger.warning('CupsPrinter: could not cancel stale job %s: %s', job_id, exc)
        except Exception as exc:
            Logger.warning('CupsPrinter: stale job cleanup failed for %s: %s', self._name, exc)
        if canceled:
            Logger.warning('CupsPrinter: canceled stale jobs count=%s printer=%s', canceled, self._name)
        return canceled

    def _queue_jobs(self, connection, attributes=()):
        """This queue's jobs that are not completed yet, by job id.

        Attributes asked for by name: without requested_attributes CUPS answers
        with job-id and job-uri alone, and the job's printer is in
        job-printer-uri, not printer-uri. Looking for the latter is what left
        cancel_stale_jobs cancelling nothing at all.
        """
        jobs = connection.getJobs(
            which_jobs='not-completed',
            requested_attributes=['job-id', 'job-printer-uri', *attributes],
        )
        return {
            job_id: job for job_id, job in jobs.items()
            if str(job.get('job-printer-uri') or '').endswith('/' + self._name)
        }

    @classmethod
    def _named_problem(cls, printer):
        """The word of QUEUE_PROBLEMS the queue's reasons name, or None.

        `printer` is the queue as getPrinters() describes it.
        """
        for reason in cls._reason_list(printer.get('printer-state-reasons')):
            if reason.endswith('-report'):
                continue
            for prefix, problem in cls.QUEUE_PROBLEMS:
                if reason.startswith(prefix):
                    return problem
        return None

    @classmethod
    def why_stopped(cls, printer):
        """What stopped a stopped queue: a word of QUEUE_PROBLEMS, else 'stopped'."""
        problem = cls._named_problem(printer)
        if problem:
            return problem
        message = printer.get('printer-state-message') or ''
        for pattern, problem in cls.STOP_MESSAGES:
            if pattern.search(message):
                return problem
        return 'stopped'

    def _resumed_problem(self, now):
        """What had stopped the queue, while the booth's last try of it may still fail."""
        problem, resumed_at = self._resumed
        if problem and now - resumed_at < self.RESUME_INTERVAL:
            return problem
        return None

    @staticmethod
    def _paused_by_hand(printer):
        """True for a queue someone paused, which the booth leaves paused.

        CUPS words a pause "Paused" when cupsdisable or its web page give no
        reason; a queue its driver stopped keeps the driver's last error instead
        (stop_printer() in CUPS's ipp.c, finalize_job() in its job.c).
        """
        return (printer.get('printer-state-message') or '').strip().lower() == 'paused'

    def describe(self):
        """What an operator is told about this queue: see health.check_printer.

        Asked from the service screen's own thread, so on a connection of its
        own, like get_pages.
        """
        info = {'name': self._name, 'problem': 'unavailable', 'paused': False, 'queued': 0, 'supply_percent': None}
        if self._instance is None or not self._name:
            return info
        try:
            connection = self._connect()
            info['problem'] = self.get_problem(connection=connection)
            printer = connection.getPrinters().get(self._name) or {}
            info['paused'] = (printer.get('printer-state') == self.PRINTER_STATE_STOPPED
                              and self._paused_by_hand(printer))
            info['queued'] = len(self._queue_jobs(connection))
            info['supply_percent'] = self._supply_percent(connection)
        except Exception as exc:
            Logger.warning('CupsPrinter: could not describe %s: %s', self._name, exc)
        return info

    def _supply_percent(self, connection):
        """What is left of the ribbon or the ink, in percent, or None when the driver does not say.

        IPP's marker-levels: 0 to 100, or a negative number for "unknown". The
        lowest of them, on a printer with several.
        """
        try:
            attributes = connection.getPrinterAttributes(self._name, requested_attributes=['marker-levels'])
        except Exception:
            return None
        levels = attributes.get('marker-levels')
        if isinstance(levels, int):
            levels = [levels]
        known = [level for level in levels or () if isinstance(level, int) and 0 <= level <= 100]
        return min(known) if known else None

    def get_problem(self, now=None, connection=None):
        """Why this queue cannot print a guest's photo now, or None when it can.

        For a stopped queue, what stopped it (see why_stopped): 'paper',
        'ribbon', 'jam', 'cover' or 'stopped'. 'unavailable' when it is out of
        reach: unknown to CUPS, refusing jobs, or CUPS not answering.

        A queue the booth has just started again still counts as stopped until
        the next try, unless its jobs are through. The driver only says whether
        the paper is back once it has rendered the sheet again, and in the
        meantime the queue looks like it is printing: the guest would read
        that their photo is coming out, every thirty seconds, for as long as
        nobody refills the printer.

        On the booth's own connection unless given another: a caller on a
        thread of its own brings one.
        """
        if self._instance is None or not self._name:
            return 'unavailable'
        connection = connection or self._instance
        try:
            printer = connection.getPrinters().get(self._name)
            if not printer or printer.get('printer-is-accepting-jobs') is False:
                return 'unavailable'
            if printer.get('printer-state') == self.PRINTER_STATE_STOPPED:
                return self.why_stopped(printer)
            problem = self._resumed_problem(time.monotonic() if now is None else now)
            if problem and self._queue_jobs(connection):
                return problem
            return None
        except Exception as e:
            Logger.warning('CupsPrinter: availability check failed for %s: %s', self._name, e)
            return 'unavailable'

    def is_available(self):
        return self.get_problem() is None

    def resume_if_stopped(self, now=None):
        """Start this queue again if its driver stopped it. True when it did.

        Meant to run every RESUME_INTERVAL. Gutenprint's dye-sub backends stop
        their queue for anything the printer reports, running out of paper
        included, and CUPS leaves a stopped queue alone until someone runs
        cupsenable: refilling the printer was only half the fix. The guest's
        job stays in the queue, so trying it again is how a refilled printer
        is found out: still empty, and the driver stops the queue again;
        refilled, and the photo comes out.

        On a connection of its own: it runs on the booth's watch thread, while
        the screens use the booth's.
        """
        if self._instance is None or not self._name:
            return False
        try:
            connection = self._connect()
            printer = connection.getPrinters().get(self._name)
            if not printer or printer.get('printer-state') != self.PRINTER_STATE_STOPPED:
                return False
            if self._paused_by_hand(printer):
                return False
            problem = self.why_stopped(printer)
            connection.enablePrinter(self._name)
        except Exception as exc:
            # Resume-Printer is an administrator's operation in CUPS: the
            # booth's user needs to be in lpadmin, which install.sh sees to.
            Logger.warning('CupsPrinter: could not start %s again: %s', self._name, exc)
            return False
        self._resumed = (problem, time.monotonic() if now is None else now)
        Logger.warning(
            'CupsPrinter: started %s again, stopped by its driver (%s): %s',
            self._name, problem, printer.get('printer-state-message') or '-',
        )
        return True

    def start_again(self, now=None):
        """Start this queue again because the operator asked, whatever stopped it.

        What resume_if_stopped() does every RESUME_INTERVAL, without the wait
        and without its one exception: a queue paused by hand stays paused for
        the booth, not for the person standing at it. A queue that stopped
        taking jobs is opened again too. Raises when CUPS refuses.

        On a connection of its own: asked from the service screen's thread.
        """
        if self._instance is None or not self._name:
            raise RuntimeError('No print queue to start')
        connection = self._connect()
        printer = connection.getPrinters().get(self._name)
        if not printer:
            raise RuntimeError(f"CUPS no longer knows the queue '{self._name}'")
        stopped_by_driver = (printer.get('printer-state') == self.PRINTER_STATE_STOPPED
                             and not self._paused_by_hand(printer))
        problem = self.why_stopped(printer) if stopped_by_driver else None
        connection.enablePrinter(self._name)
        connection.acceptJobs(self._name)
        if problem:
            # Still what holds the sheets until this try proves otherwise:
            # see get_problem.
            self._resumed = (problem, time.monotonic() if now is None else now)
        Logger.warning('CupsPrinter: started %s again on the operator\'s request (%s)', self._name, problem or 'paused')

    def cancel_queued_jobs(self):
        """Cancel every sheet waiting in this queue: (cancelled, refused).

        For the photos nobody is waiting for any more: the guests left while
        the printer was out of paper. `refused` counts the jobs CUPS would not
        let the booth cancel, which are someone else's.

        On a connection of its own, like start_again.
        """
        if self._instance is None or not self._name:
            return 0, 0
        connection = self._connect()
        cancelled = refused = 0
        for job_id in self._queue_jobs(connection):
            try:
                connection.cancelJob(job_id)
                cancelled += 1
            except Exception as exc:
                Logger.warning('CupsPrinter: could not cancel job %s: %s', job_id, exc)
                refused += 1
        Logger.warning('CupsPrinter: cancelled %s queued job(s) on %s, %s refused', cancelled, self._name, refused)
        return cancelled, refused

class DeviceUtils:
    _preview = None
    _capture = None
    _printer = None

    def __init__(self, printer_name=None, picamera2_port=0, cv2_port=-1, zoom=None,
                 dslr_liveview_params=None, dslr_capture_params=None, dslr_hot_pixel_filter=False,
                 camera_backend='auto', printing=True):
        self._zoom = zoom
        backend = (camera_backend or 'auto').strip().lower()

        if not printing:
            # Not even looked for: a booth told not to print used to pick up
            # CUPS's default queue all the same, since no name means "the
            # default one" to CupsPrinter, and offered prints nobody wanted.
            Logger.info('DeviceUtils: printing is switched off, no print queue opened')
            self._printer = None
        else:
            try:
                self._printer = CupsPrinter(printer_name)
            except Exception as e:
                Logger.warning('DeviceUtils: printer initialization failed: %s', e)
                self._printer = None

        if backend == 'fake':
            Logger.warning('DeviceUtils: CAMERA=fake, running without any capture hardware')
            self._preview = self._capture = FakeCamera()
            return

        # An explicit backend keeps startup fast and predictable: probing every
        # backend opens webcams that are not meant to be used and costs seconds.
        pi2_camera = g2_camera = cv2_camera = None
        if backend in ('auto', 'picamera2'):
            try:
                pi2_camera = Picamera2Camera(picamera2_port)
            except Exception as e:
                Logger.warning('DeviceUtils: Picamera2 unavailable: %s', e)
        if backend in ('auto', 'gphoto2'):
            try:
                g2_camera = Gphoto2Camera(dslr_liveview_params=dslr_liveview_params,
                                          dslr_capture_params=dslr_capture_params,
                                          hot_pixel_filter=dslr_hot_pixel_filter)
            except Exception as e:
                Logger.warning('DeviceUtils: gPhoto2 unavailable: %s', e)
        if backend in ('auto', 'opencv'):
            try:
                cv2_camera = Cv2Camera(cv2_port)
            except Exception as e:
                Logger.warning('DeviceUtils: OpenCV camera unavailable: %s', e)

        # Switch to the best option
        if pi2_camera and g2_camera:
            Logger.info('Switch to hybrid camera (Picamera + gPhoto2)')
            self._preview = pi2_camera
            self._capture = g2_camera
        elif cv2_camera and g2_camera:
            Logger.info('Switch to hybrid camera (OpenCV + gPhoto2)')
            self._preview = cv2_camera
            self._capture = g2_camera
        elif pi2_camera:
            Logger.info('Switch to Picamera camera')
            self._preview = pi2_camera
            self._capture = pi2_camera
        elif g2_camera:
            Logger.info('Switch to gPhoto2 camera')
            self._preview = g2_camera
            self._capture = g2_camera
        elif cv2_camera:
            Logger.info('Switch to CV2 camera')
            self._preview = cv2_camera
            self._capture = cv2_camera
        else:
            Logger.error('DeviceUtils: no camera available (CAMERA=%s)', backend)
            raise Exception(
                'This app requires at least a piCamera, a DSLR or a webcam to work. '
                'Set CAMERA = fake in config.ini to run without hardware.'
            )

    def describe_cameras(self):
        """(capture, preview) as each camera describes itself, for the service screen.

        preview is None when one camera does both, which is every booth but a
        hybrid one.
        """
        capture = self._capture.describe() if self._capture is not None else None
        preview = None
        if self._preview is not None and self._preview is not self._capture:
            preview = self._preview.describe()
        return capture, preview

    def describe_printer(self):
        """The queue as CupsPrinter.describe() tells it, or None when the booth found none."""
        return self._printer.describe() if self._printer is not None else None

    def has_physical_flash(self):
        return self._capture.has_physical_flash()

    def get_preview_fps(self):
        return self._preview.get_preview_fps()

    def get_preview_frame_id(self):
        return self._preview.get_preview_frame_id()

    def get_preview(self, aspect_ratio=None):
        return self._preview.get_preview(aspect_ratio=aspect_ratio, zoom=self._zoom)

    def wake_preview(self):
        return self._preview.wake_preview()

    def set_exposure(self, liveview_params, capture_params):
        """See Camera.set_exposure: told to each camera, once for a camera doing both."""
        for camera in dict.fromkeys(camera for camera in (self._capture, self._preview) if camera is not None):
            camera.set_exposure(liveview_params, capture_params)

    def capture(self, output_name, aspect_ratio=None, flash_fn=None):
        return self._capture.capture(output_name, aspect_ratio, self._zoom, flash_fn)

    def has_printer(self):
        if self._printer is None:
            return False
        return self._printer.is_available()

    def get_printer_problem(self):
        """Why the printer cannot print now, or None: see CupsPrinter.get_problem."""
        if self._printer is None:
            return 'unavailable'
        return self._printer.get_problem()

    def resume_stopped_printer(self):
        if self._printer is None:
            return False
        return self._printer.resume_if_stopped()

    def cancel_stale_print_jobs(self):
        if self._printer is None:
            return 0
        return self._printer.cancel_stale_jobs()

    def start_printer_again(self):
        """See CupsPrinter.start_again; raises when there is no queue or CUPS refuses."""
        if self._printer is None:
            raise RuntimeError('No printer configured')
        self._printer.start_again()

    def cancel_queued_print_jobs(self):
        """See CupsPrinter.cancel_queued_jobs."""
        if self._printer is None:
            return 0, 0
        return self._printer.cancel_queued_jobs()

    def print(self, file_path, print_params={}):
        if not self._printer: raise RuntimeError('No printer configured')
        return self._printer.print(file_path, print_params)

    def get_printer_pages(self):
        """The printer's page sizes and their geometry, or an empty dict without one."""
        if self._printer is None:
            return {}
        try:
            return self._printer.get_pages()
        except Exception as exc:
            Logger.warning('DeviceUtils: could not read the printer page sizes: %s', exc)
            return {}

    def get_page_sizes(self):
        """The printer's (name, label) page sizes, in its driver's order."""
        return [(name, page['label']) for name, page in self.get_printer_pages().items()]

    def get_print_status(self, task_id):
        if not self._printer: return 'done'
        return self._printer.get_print_status(task_id)

    def get_print_queue_problem(self, task_ids):
        """See CupsPrinter.get_queue_problem; jobs with no printer left are stuck."""
        if not task_ids:
            return [], None
        if not self._printer:
            return list(task_ids), 'stopped'
        return self._printer.get_queue_problem(task_ids)

    def close(self):
        """Release every device. False when one of them could not be freed.

        A False here is not a tidy-up failure to log and move past: it means a
        thread is still inside the driver, and the caller must restart the
        process rather than carry on with a device it cannot reopen.
        """
        # dict.fromkeys dedupes by identity: preview and capture are the same
        # object on every rig that is not a hybrid, and closing twice made the
        # second call work on a handle the first had already dropped.
        devices = dict.fromkeys(d for d in (self._preview, self._capture) if d is not None)
        released = True
        for device in devices:
            try:
                if not device.close():
                    released = False
            except Exception as e:
                Logger.warning('DeviceUtils: could not close device cleanly: %s', e)
                released = False
        return released
