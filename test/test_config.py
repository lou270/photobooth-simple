"""A malformed config.ini must never keep the booth from starting on site."""

import sys
import textwrap
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))
import libs.config as config_module
from libs.config import Config


def write_config(tmp_path, monkeypatch, body):
    config_path = tmp_path / 'config.ini'
    config_path.write_text(textwrap.dedent(body), encoding='utf-8')
    monkeypatch.setattr(config_module, 'CONFIG_PATH', config_path)
    return Config()


def test_missing_config_file_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, 'CONFIG_PATH', tmp_path / 'absent.ini')
    with pytest.raises(FileNotFoundError):
        Config()


@pytest.mark.parametrize('raw', ['not-a-tuple', '(1.5, 0)', '[[[', ''])
def test_invalid_calibration_is_disabled_instead_of_raising(tmp_path, monkeypatch, raw):
    config = write_config(tmp_path, monkeypatch, f"""
        [Capture]
        CALIBRATION = {raw}
    """)
    assert config.get_calibration() is None


def test_valid_calibration_is_returned_as_a_triple(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Capture]
        CALIBRATION = (1.4, 10, -5)
    """)
    assert config.get_calibration() == (1.4, 10, -5)


def test_invalid_max_prints_falls_back_to_unlimited(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Print]
        MAX_PRINTS = beaucoup
    """)
    assert config.get_max_prints() is None


def test_valid_max_prints_is_returned(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Print]
        MAX_PRINTS = 120
    """)
    assert config.get_max_prints() == 120


def test_unknown_camera_backend_falls_back_to_auto(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Capture]
        CAMERA = quantum
    """)
    assert config.get_camera_backend() == 'auto'


def test_camera_backend_is_case_insensitive(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Capture]
        CAMERA = Fake
    """)
    assert config.get_camera_backend() == 'fake'


def test_camera_backend_defaults_to_auto_when_absent(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        SHARE = True
    """)
    assert config.get_camera_backend() == 'auto'


def test_remote_capture_is_off_when_the_section_is_absent(tmp_path, monkeypatch):
    """An existing installation upgrading must not start accepting uploads."""
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        SHARE = True
    """)
    assert config.get_remote_capture() is False
    assert config.get_remote_url() is None


def test_remote_url_none_means_derive_it(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Remote]
        REMOTE_URL = None
    """)
    assert config.get_remote_url() is None


def test_remote_url_is_returned_when_set(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Remote]
        REMOTE_URL = photobooth.local:5000
    """)
    assert config.get_remote_url() == 'photobooth.local:5000'


def test_remote_limits_are_clamped_to_something_usable(tmp_path, monkeypatch):
    """A zero or negative limit would refuse every photo, or store none of it."""
    config = write_config(tmp_path, monkeypatch, """
        [Remote]
        REMOTE_MAX_UPLOAD_MB = 0
        REMOTE_MAX_IMAGE_PIXELS = 10
        REMOTE_MAX_PER_SENDER = 0
        REMOTE_MAX_PENDING = -5
        REMOTE_MIN_UPLOAD_INTERVAL = -1
    """)
    assert config.get_remote_max_upload_mb() == 1
    assert config.get_remote_max_image_pixels() == 640
    assert config.get_remote_max_per_sender() == 1
    assert config.get_remote_max_pending() == 1
    assert config.get_remote_min_upload_interval() == 0


def test_no_guest_network_is_described_by_default(tmp_path, monkeypatch):
    """The booth creates no network, so it has none to name until told one."""
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        SHARE = True
    """)
    assert config.get_wifi_ssid() == ''


def test_a_described_guest_network_is_returned(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [WiFi]
        WIFI_SSID = Mariage Lou
        WIFI_PASSWORD = unmotdepasse
    """)
    assert config.get_wifi_ssid() == 'Mariage Lou'
    assert config.get_wifi_password() == 'unmotdepasse'


def test_max_copies_defaults_to_three(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Print]
    """)

    assert config.get_max_copies() == 3


def test_max_copies_is_clamped_to_something_a_guest_could_want(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Print]
        MAX_COPIES = 99
    """)

    assert config.get_max_copies() == 10


def test_collages_are_assembled_at_print_resolution_by_default(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Print]
    """)

    assert config.get_collage_dpi() == 300


def test_a_collage_can_be_assembled_at_600_dpi(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Print]
        COLLAGE_DPI = 600
    """)

    assert config.get_collage_dpi() == 600


@pytest.mark.parametrize('raw', ['450', '1200', 'high'])
def test_a_resolution_templates_cannot_be_scaled_to_falls_back(tmp_path, monkeypatch, raw):
    config = write_config(tmp_path, monkeypatch, f"""
        [Print]
        COLLAGE_DPI = {raw}
    """)

    assert config.get_collage_dpi() == 300


def test_the_loaded_media_is_unknown_by_default(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Print]
        PRINTER = photobooth
    """)

    assert config.get_printer_media() is None


@pytest.mark.parametrize('raw, media', [('4x6', (4, 6)), ('6x4', (4, 6)), ('4.5x8', (4.5, 8)), (' 4 x 6 ', (4, 6))])
def test_the_loaded_media_is_read_short_side_first(tmp_path, monkeypatch, raw, media):
    config = write_config(tmp_path, monkeypatch, f"""
        [Print]
        PRINTER_MEDIA = {raw}
    """)

    assert config.get_printer_media() == media


@pytest.mark.parametrize('raw', ['A6', '4x3*2', '0x6', 'roll'])
def test_media_that_is_not_a_size_is_ignored(tmp_path, monkeypatch, raw):
    config = write_config(tmp_path, monkeypatch, f"""
        [Print]
        PRINTER_MEDIA = {raw}
    """)

    assert config.get_printer_media() is None


@pytest.mark.parametrize('raw', ['abc', '', '5s', '1,5'])
def test_a_malformed_number_falls_back_instead_of_raising(tmp_path, monkeypatch, raw):
    """The admin form rewrites this file on site; a typo must not brick the booth.

    ROTATION, MAX_PRINTS, CALIBRATION and the window sides each grew their own
    guard after being bitten. Every other number went straight to configparser,
    which raises, and the booth would not start at all.
    """
    config = write_config(tmp_path, monkeypatch, f"""
        [Capture]
        COUNTDOWN = {raw}
    """)

    assert config.get_countdown() == 5


def test_a_malformed_web_port_falls_back_too(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Web]
        WEB_PORT = eighty
    """)

    assert config.get_web_port() == 80


def test_a_malformed_float_falls_back_too(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Storage]
        DISK_MIN_FREE_GB = plenty
    """)

    assert config.get_disk_min_free_gb() == 2.0


def test_countdown_defaults_to_five(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Capture]
    """)

    assert config.get_countdown() == 5


def test_a_countdown_of_zero_is_kept(tmp_path, monkeypatch):
    """It is the minimum the admin form offers, and it means "shoot on demand"."""
    config = write_config(tmp_path, monkeypatch, """
        [Capture]
        COUNTDOWN = 0
    """)

    assert config.get_countdown() == 0


def test_a_negative_countdown_is_floored_at_zero(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Capture]
        COUNTDOWN = -3
    """)

    assert config.get_countdown() == 0


def test_window_size_defaults_to_the_reference_panel(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        FULLSCREEN = False
    """)
    assert config.get_window_size() == (1024, 600)


def test_window_size_is_read_from_the_file(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        WINDOW_WIDTH = 1920
        WINDOW_HEIGHT = 1080
    """)
    assert config.get_window_size() == (1920, 1080)


@pytest.mark.parametrize('raw', ['grand', '', '64'])
def test_an_unusable_window_side_falls_back_instead_of_raising(tmp_path, monkeypatch, raw):
    config = write_config(tmp_path, monkeypatch, f"""
        [Global]
        WINDOW_WIDTH = {raw}
        WINDOW_HEIGHT = 1080
    """)
    assert config.get_window_size() == (1024, 1080)


def test_the_window_settings_helper_survives_a_missing_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, 'CONFIG_PATH', tmp_path / 'absent.ini')
    assert config_module.window_settings_from_config() == (1024, 600, 0)


def test_rotation_defaults_to_none(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        FULLSCREEN = False
    """)
    assert config.get_window_rotation() == 0


@pytest.mark.parametrize('raw', ['0', '90', '180', '270'])
def test_every_quarter_turn_is_accepted(tmp_path, monkeypatch, raw):
    config = write_config(tmp_path, monkeypatch, f"""
        [Global]
        ROTATION = {raw}
    """)
    assert config.get_window_rotation() == int(raw)


@pytest.mark.parametrize('raw', ['portrait', '45', '-90', ''])
def test_an_impossible_rotation_leaves_the_screen_alone(tmp_path, monkeypatch, raw):
    config = write_config(tmp_path, monkeypatch, f"""
        [Global]
        ROTATION = {raw}
    """)
    assert config.get_window_rotation() == 0


def test_a_rotated_booth_keeps_the_panel_mode_unswapped(tmp_path, monkeypatch):
    """The size is what the panel runs at; Kivy is what turns the interface."""
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        WINDOW_WIDTH = 1920
        WINDOW_HEIGHT = 1080
        ROTATION = 90
    """)
    assert config.get_window_size() == (1920, 1080)
    assert config.get_window_rotation() == 90


# --- delays and the ring light ------------------------------------------------

def test_a_file_without_timing_keeps_every_delay_the_booth_had(tmp_path, monkeypatch):
    from libs.timings import DEFAULTS

    config = write_config(tmp_path, monkeypatch, """
        [Global]
    """)
    assert config.get_timings() == DEFAULTS


def test_a_delay_set_in_the_file_is_used(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Timing]
        REVIEW_IDLE_SECONDS = 120
    """)
    assert config.get_timings()['review_home'] == 120


@pytest.mark.parametrize('raw', ['0', '-5', '1'])
def test_a_delay_too_short_to_read_is_raised_to_its_floor(tmp_path, monkeypatch, raw):
    config = write_config(tmp_path, monkeypatch, f"""
        [Timing]
        QR_CODES_IDLE_SECONDS = {raw}
    """)
    assert config.get_timings()['qr_popup'] == config_module.TIMING_OPTIONS['qr_popup'][1]


def test_a_malformed_delay_keeps_its_default(tmp_path, monkeypatch):
    from libs.timings import DEFAULTS

    config = write_config(tmp_path, monkeypatch, """
        [Timing]
        AUTO_KEEP_SECONDS = six
    """)
    assert config.get_timings()['auto_keep'] == DEFAULTS['auto_keep']


def test_every_delay_the_booth_has_can_be_set():
    from libs.timings import DEFAULTS

    assert set(config_module.TIMING_OPTIONS) == set(DEFAULTS)


@pytest.mark.parametrize('raw,expected', [('24', 24), ('0', 1), ('9999', 256), ('lots', 12)])
def test_the_ring_size_stays_one_a_ring_can_have(tmp_path, monkeypatch, raw, expected):
    config = write_config(tmp_path, monkeypatch, f"""
        [Lights]
        RINGLED_PIXELS = {raw}
    """)
    assert config.get_ringled_pixels() == expected


@pytest.mark.parametrize('raw,expected', [
    ('5, 6, 13', (5, 6, 13)),
    ('17,27', (17, 27, 22)),
    ('17, 17, 22', (17, 27, 22)),
    ('17, 27, 40', (17, 27, 22)),
    ('none', (17, 27, 22)),
])
def test_the_chevrons_take_three_distinct_gpio(tmp_path, monkeypatch, raw, expected):
    config = write_config(tmp_path, monkeypatch, f"""
        [Lights]
        CHEVRONS_PINS = {raw}
    """)
    assert config.get_chevrons_pins() == expected


@pytest.mark.parametrize('raw,expected', [('45', 45), ('-5', 0), ('150', 100), ('bright', 30)])
def test_the_chevrons_ambient_level_is_a_percentage(tmp_path, monkeypatch, raw, expected):
    config = write_config(tmp_path, monkeypatch, f"""
        [Lights]
        CHEVRONS_IDLE_PERCENT = {raw}
    """)
    assert config.get_chevrons_idle_percent() == expected


@pytest.mark.parametrize('raw,expected', [('25', 25), ('0', 0), ('-5', 0), ('150', 100), ('strong', 15)])
def test_the_chevrons_wave_rises_a_percentage_above_the_ambient_level(tmp_path, monkeypatch, raw, expected):
    config = write_config(tmp_path, monkeypatch, f"""
        [Lights]
        CHEVRONS_WAVE_PERCENT = {raw}
    """)
    assert config.get_chevrons_wave_percent() == expected


@pytest.mark.parametrize('raw,expected', [('4.5', 4.5), ('2', 2.0), ('0.2', 1.0), ('600', 20.0), ('slow', 3.0)])
def test_the_chevrons_wave_takes_a_watchable_time(tmp_path, monkeypatch, raw, expected):
    config = write_config(tmp_path, monkeypatch, f"""
        [Lights]
        CHEVRONS_WAVE_SECONDS = {raw}
    """)
    assert config.get_chevrons_wave_seconds() == expected


@pytest.mark.parametrize('raw,expected', [('60', 60), ('-5', 0), ('150', 100), ('dim', 100)])
def test_the_chevrons_countdown_level_is_a_percentage(tmp_path, monkeypatch, raw, expected):
    config = write_config(tmp_path, monkeypatch, f"""
        [Lights]
        CHEVRONS_COUNTDOWN_PERCENT = {raw}
    """)
    assert config.get_chevrons_countdown_percent() == expected


@pytest.mark.parametrize('raw,expected', [('400', 400), ('10', 50), ('99999', 2000), ('fast', 200)])
def test_the_chevrons_pwm_frequency_stays_flicker_free(tmp_path, monkeypatch, raw, expected):
    config = write_config(tmp_path, monkeypatch, f"""
        [Lights]
        CHEVRONS_PWM_FREQUENCY = {raw}
    """)
    assert config.get_chevrons_pwm_frequency() == expected


@pytest.mark.parametrize('raw,expected', [('serial', 'serial'), ('Serial', 'serial'), ('gpio', 'gpio'), ('usb', 'gpio')])
def test_the_chevrons_driver_is_one_the_booth_knows(tmp_path, monkeypatch, raw, expected):
    config = write_config(tmp_path, monkeypatch, f"""
        [Lights]
        CHEVRONS_DRIVER = {raw}
    """)
    assert config.get_chevrons_driver() == expected


def test_every_row_of_chevrons_lights_up_unless_switched_off(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Lights]
    """)
    assert config.get_chevrons_rows() == (True, True, True)


def test_a_row_of_chevrons_can_be_switched_off(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Lights]
        CHEVRONS_INNER = True
        CHEVRONS_MIDDLE = False
        CHEVRONS_OUTER = no
    """)
    assert config.get_chevrons_rows() == (True, False, False)


def test_the_chevrons_serial_port_defaults_to_uart3(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Lights]
        CHEVRONS_SERIAL_PORT =
    """)
    assert config.get_chevrons_serial_port() == '/dev/ttyAMA3'


def test_a_percent_sign_typed_in_the_admin_form_is_read_as_typed(tmp_path, monkeypatch):
    """configparser's interpolation turned these into a booth that never started."""
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        ADMIN_PASSWORD = Soirée%2026!x
        [WiFi]
        WIFI_SSID = 100% fun
        WIFI_PASSWORD = 50%off-wifi
        [Print]
        PRINTER = dnp%20ds620
        [Event]
        EVENT_NAME = 100% Lou & Max
        DATE_FORMAT = %d/%m/%Y
    """)
    assert config.get_admin_password() == 'Soirée%2026!x'
    assert config.get_wifi_ssid() == '100% fun'
    assert config.get_wifi_password() == '50%off-wifi'
    assert config.get_printer() == 'dnp%20ds620'
    assert config.get_event_name() == '100% Lou & Max'
    assert config.get_date_format() == '%d/%m/%Y'


BROKEN_FILES = {
    'duplicate': 'EVENT_NAME = a\nEVENT_NAME = b\n',
    'stray_line': 'oops\n',
}


@pytest.mark.parametrize('broken', sorted(BROKEN_FILES))
def test_a_file_configparser_refuses_is_reported_not_raised(tmp_path, monkeypatch, broken):
    """Raised, it stopped the booth before its window drew anything, and
    systemd started it again into the same file, forever."""
    config_path = tmp_path / 'config.ini'
    config_path.write_text(
        '[Global]\nLANGUAGE = fr\nROTATION = 90\n[Event]\n' + BROKEN_FILES[broken], encoding='utf-8')
    monkeypatch.setattr(config_module, 'CONFIG_PATH', config_path)

    config, error = config_module.load_config()

    assert error is not None
    # What the failure is shown in: the operator's language, the right way up.
    assert config.get_language() == 'fr'
    assert config.get_window_rotation() == 90
    assert config_module.window_settings_from_config()[2] == 90


def test_a_file_not_saved_as_utf8_is_reported_not_raised(tmp_path, monkeypatch):
    config_path = tmp_path / 'config.ini'
    config_path.write_bytes('[Global]\nLANGUAGE = fr\n[Event]\nEVENT_NAME = Soirée\n'.encode('cp1252'))
    monkeypatch.setattr(config_module, 'CONFIG_PATH', config_path)

    config, error = config_module.load_config()

    assert isinstance(error, UnicodeError)
    assert config.get_language() == 'fr'


def test_a_missing_file_is_reported_on_the_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, 'CONFIG_PATH', tmp_path / 'absent.ini')

    config, error = config_module.load_config()

    assert isinstance(error, FileNotFoundError)
    assert config.get_camera_backend() == 'auto'


def test_a_readable_file_comes_back_without_an_error(tmp_path, monkeypatch):
    write_config(tmp_path, monkeypatch, """
        [Global]
        LANGUAGE = fr
    """)
    config, error = config_module.load_config()
    assert error is None
    assert config.get_language() == 'fr'


# --- the code of the service screen -----------------------------------------

@pytest.mark.parametrize('written', ['None', 'none', ''])
def test_no_service_code_is_asked_unless_one_is_set(tmp_path, monkeypatch, written):
    config = write_config(tmp_path, monkeypatch, f"""
        [Global]
        SERVICE_PIN = {written}
    """)
    assert config.get_service_pin() is None


def test_a_booth_configured_before_the_code_existed_asks_for_none(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        LANGUAGE = fr
    """)
    assert config.get_service_pin() is None


def test_a_service_code_is_read_as_written(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        SERVICE_PIN = 0482
    """)
    assert config.get_service_pin() == '0482', 'a code is not a number: its leading zero is part of it'


def test_a_code_no_keypad_can_type_is_not_read_as_no_code(tmp_path, monkeypatch):
    """Read as "no code", a mistyped one would open the service screen to every guest."""
    config = write_config(tmp_path, monkeypatch, """
        [Global]
        SERVICE_PIN = secret
    """)
    assert config.get_service_pin() == 'secret'
    assert not config_module.is_valid_service_pin(config.get_service_pin())


@pytest.mark.parametrize('pin, valid', [
    ('4821', True), ('00000000', True),
    ('123', False), ('123456789', False), ('12 34', False), ('12a4', False), ('', False), (None, False),
])
def test_a_service_code_is_four_to_eight_digits(pin, valid):
    assert config_module.is_valid_service_pin(pin) is valid


def test_the_service_screen_closes_itself_no_sooner_than_its_floor(tmp_path, monkeypatch):
    config = write_config(tmp_path, monkeypatch, """
        [Timing]
        SERVICE_IDLE_SECONDS = 1
    """)
    assert config.get_timings()['service_home'] == config_module.TIMING_OPTIONS['service_home'][1]


def test_printing_is_on_unless_switched_off(tmp_path, monkeypatch):
    assert write_config(tmp_path, monkeypatch, '[Print]\nPRINTER = photobooth\n').get_printing() is True
    config = write_config(tmp_path, monkeypatch, '[Print]\nPRINTER = photobooth\nPRINTING = False\n')
    assert config.get_printing() is False
    assert config.get_printer() == 'photobooth', 'switching printing off keeps the queue name'
