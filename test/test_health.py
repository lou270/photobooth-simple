"""What the service screen says about the booth, judged from what was observed.

Each check takes plain values, so everything an operator can be told is
reachable here without a camera, a printer or a Raspberry Pi. The cases are
the ones the booth has actually been found in.
"""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))
from libs import health, i18n
from libs.health import FAIL, OFF, OK, WARN

ROOT = Path(__file__).resolve().parents[1]


def keys(check):
    return [fact.key for fact in check.facts]


# --- camera --------------------------------------------------------------------

def test_a_dslr_says_which_body_it_is_and_how_it_is_set():
    check = health.check_camera({
        'backend': 'gphoto2', 'responding': True, 'model': 'Canon EOS 1100D',
        'mode': 'Manual', 'battery': '75%', 'ignored_settings': (),
    })

    assert check.status == OK
    assert keys(check) == ['camera.model', 'camera.dial', 'camera.battery']
    assert check.facts[0].params == {'model': 'Canon EOS 1100D'}


@pytest.mark.parametrize('ignored, fact', [
    (('SHUTTERSPEED', 'APERTURE'), 'camera.dial_ignores_both'),
    (('SHUTTERSPEED',), 'camera.dial_ignores_shutter'),
    (('APERTURE',), 'camera.dial_ignores_aperture'),
])
def test_a_dial_that_ignores_the_configured_exposure_is_a_warning(ignored, fact):
    """The body takes the photo at whatever it chose, and only the log said so."""
    check = health.check_camera({'backend': 'gphoto2', 'model': 'Canon EOS 1100D', 'mode': 'P',
                                 'ignored_settings': ignored})

    assert check.status == WARN
    assert keys(check)[0] == fact, 'what needs doing opens the line'
    assert check.facts[0].params == {'mode': 'P'}


def test_a_body_that_stopped_answering_is_a_failure():
    check = health.check_camera({'backend': 'gphoto2', 'responding': False})

    assert check.status == FAIL
    assert keys(check)[0] == 'camera.silent'


@pytest.mark.parametrize('level', ['25%', '0%', 'Low'])
def test_a_low_battery_is_worth_changing_before_the_evening(level):
    check = health.check_camera({'backend': 'gphoto2', 'model': 'Canon EOS 1100D', 'battery': level})

    assert check.status == WARN
    assert 'camera.battery_low' in keys(check)


def test_a_simulated_camera_is_never_fine_on_a_booth():
    check = health.check_camera({'backend': 'fake', 'responding': True})

    assert check.status == WARN
    assert keys(check) == ['camera.fake'], 'said once, not also as the name of the camera'


def test_a_hybrid_booth_names_the_camera_showing_the_preview():
    check = health.check_camera({'backend': 'gphoto2', 'model': 'Canon EOS 1100D'}, {'backend': 'picamera2'})

    assert 'camera.preview.picamera2' in keys(check)


def test_no_camera_at_all_is_a_failure():
    assert health.check_camera(None).status == FAIL


# --- printer -------------------------------------------------------------------

def test_a_booth_without_a_printer_is_not_missing_one():
    check = health.check_printer(None)

    assert check.status == OFF
    assert keys(check) == ['printer.disabled']


@pytest.mark.parametrize('problem', ['paper', 'ribbon', 'jam', 'cover', 'stopped', 'unavailable'])
def test_whatever_stops_the_printer_is_named(problem):
    check = health.check_printer('photobooth', {'name': 'photobooth', 'problem': problem, 'queued': 2})

    assert check.status == FAIL
    assert keys(check)[:2] == [f'printer.problem.{problem}', 'printer.queued_many']


def test_a_queue_paused_by_hand_says_so_rather_than_out_of_paper():
    """The booth leaves such a queue alone: the operator must know it is theirs to start."""
    check = health.check_printer('photobooth', {'name': 'photobooth', 'problem': 'stopped', 'paused': True})

    assert keys(check)[0] == 'printer.problem.paused'


def test_a_queue_cups_does_not_have_is_named_as_such():
    check = health.check_printer('photobooth', None, missing='no_queue')

    assert check.status == FAIL
    assert keys(check) == ['printer.missing.no_queue']
    assert check.facts[0].params == {'name': 'photobooth'}


def test_a_working_printer_counts_the_evening():
    prints = {'enabled': True, 'max_prints': 300, 'prints': 212, 'remaining': 88, 'reached': False}
    check = health.check_printer('photobooth', {'name': 'photobooth', 'problem': None, 'queued': 1}, prints=prints)

    assert check.status == OK
    assert keys(check) == ['printer.ready', 'printer.queued_one', 'printer.prints_of']
    assert check.facts[2].params == {'count': 212, 'max': 300}


def test_a_spent_quota_is_a_warning_on_a_printer_that_works():
    prints = {'enabled': True, 'max_prints': 300, 'prints': 300, 'remaining': 0, 'reached': True}
    check = health.check_printer('photobooth', {'name': 'photobooth', 'problem': None}, prints=prints)

    assert check.status == WARN
    assert keys(check)[0] == 'printer.quota_reached'


def test_a_ribbon_nearly_used_up_is_said_before_it_runs_out():
    check = health.check_printer('photobooth', {'name': 'photobooth', 'problem': None, 'supply_percent': 6})

    assert check.status == WARN
    assert keys(check)[0] == 'printer.supply_low'


# --- network -------------------------------------------------------------------

CABLE = [('eth0', '192.168.8.20')]
CABLE_AND_HOTSPOT = [('eth0', '192.168.8.20'), ('wlan0', '10.42.0.1')]
HOTSPOT_ONLY = [('wlan0', '10.42.0.1')]


def test_the_address_the_codes_carry_is_shown_with_how_it_is_reached():
    check = health.check_network('http://192.168.8.20/', CABLE_AND_HOTSPOT, web_running=True, guests_need_it=True)

    assert check.status == OK
    assert keys(check) == ['network.address_cable', 'network.hotspot', 'network.web_ok']
    assert check.facts[0].params == {'address': '192.168.8.20'}


def test_a_port_other_than_80_is_part_of_the_address():
    check = health.check_network('http://192.168.8.20:8080/', CABLE, web_running=True)

    assert check.facts[0].params == {'address': '192.168.8.20:8080'}


def test_codes_pointing_at_the_operators_hotspot_lead_guests_nowhere():
    """The cable to the guests' router came out: the derived address is the hotspot's."""
    check = health.check_network('http://10.42.0.1/', HOTSPOT_ONLY, web_running=True, guests_need_it=True)

    assert check.status == FAIL
    assert keys(check)[0] == 'network.only_hotspot'


def test_the_hotspot_alone_is_fine_for_a_booth_guests_do_not_reach():
    check = health.check_network('http://10.42.0.1/', HOTSPOT_ONLY, web_running=True, guests_need_it=False)

    assert check.status == OK


@pytest.mark.parametrize('guests_need_it, status', [(True, FAIL), (False, WARN)])
def test_no_network_matters_as_much_as_guests_depend_on_it(guests_need_it, status):
    check = health.check_network('http://127.0.0.1/', [], web_running=True, guests_need_it=guests_need_it)

    assert check.status == status
    assert keys(check)[0] == 'network.no_address'


def test_an_address_set_by_hand_is_not_judged_against_the_booths_own():
    """REMOTE_URL may name a router that forwards to the booth."""
    check = health.check_network('http://booth.example/', CABLE, web_running=True, guests_need_it=True, fixed=True)

    assert check.status == OK
    assert keys(check)[0] == 'network.address_fixed'


@pytest.mark.parametrize('guests_need_it, status', [(True, FAIL), (False, WARN)])
def test_pages_kept_on_the_booth_itself_are_named_as_a_setting_not_a_missing_network(guests_need_it, status):
    """WEB_HOST = 127.0.0.1 is a choice: "no network" would send the operator after a cable."""
    check = health.check_network('http://127.0.0.1/', CABLE, web_running=True,
                                 guests_need_it=guests_need_it, local_only=True)

    assert check.status == status
    assert keys(check) == ['network.web_local_only']


def test_a_web_server_that_is_down_is_a_failure():
    check = health.check_network('http://192.168.8.20/', CABLE, web_running=False)

    assert check.status == FAIL
    assert 'network.web_down' in keys(check)


# --- storage -------------------------------------------------------------------

def usage(free, used):
    return {'free_gb': free, 'total_gb': 64.0, 'used_percent': used}


def test_plenty_of_room_is_counted_in_whole_gigabytes():
    check = health.check_storage(usage(41.3, 35.0), 2.0, 90.0, sessions=126, usb_export=True, usb_drives=0)

    assert check.status == OK
    assert keys(check) == ['storage.free', 'storage.sessions_many', 'storage.usb_absent']
    assert check.facts[0].params == {'free': '41'}


def test_storage_is_full_exactly_when_the_booth_refuses_a_session():
    """The same two thresholds as SessionStorage.is_disk_space_critical()."""
    assert health.check_storage(usage(1.5, 50.0), 2.0, 90.0).status == FAIL
    assert health.check_storage(usage(30.0, 91.0), 2.0, 90.0).status == FAIL


def test_storage_running_low_warns_before_it_stops_the_booth():
    check = health.check_storage(usage(3.1, 60.0), 2.0, 90.0)

    assert check.status == WARN
    assert check.facts[0].params == {'free': '3.1'}


@pytest.mark.parametrize('sessions, fact', [(0, 'storage.sessions_none'), (1, 'storage.sessions_one'),
                                             (2, 'storage.sessions_many')])
def test_sessions_are_counted_in_words_that_agree(sessions, fact):
    assert fact in keys(health.check_storage(usage(41.0, 35.0), 2.0, 90.0, sessions=sessions))


def test_a_booth_that_does_not_export_says_nothing_about_usb_drives():
    assert not any('usb' in key for key in keys(health.check_storage(usage(41.0, 35.0), 2.0, 90.0)))


# --- lights --------------------------------------------------------------------

RING = {'enabled': True, 'active': True, 'pixels': 12}
NO_RING = {'enabled': False, 'active': False}
CHEVRONS = {'enabled': True, 'active': True, 'driver': 'serial', 'port': '/dev/ttyAMA3', 'failing': False}
NO_CHEVRONS = {'enabled': False, 'active': False}


def test_lights_switched_off_in_the_configuration_are_not_broken():
    assert health.check_lights(NO_RING, NO_CHEVRONS).status == OFF


def test_working_lights_say_what_drives_them():
    check = health.check_lights(RING, CHEVRONS)

    assert check.status == OK
    assert keys(check) == ['lights.ring', 'lights.chevrons_serial']


def test_a_ring_asked_for_and_not_driven_says_why():
    """create_led() degrades to a ring that does nothing, so nothing else shows it."""
    check = health.check_lights({'enabled': True, 'active': False, 'problem': 'no_spi_device'}, NO_CHEVRONS)

    assert check.status == FAIL
    assert keys(check) == ['lights.ring_missing.no_spi_device']


def test_an_rp2040_unplugged_during_the_evening_is_a_failure():
    check = health.check_lights(NO_RING, dict(CHEVRONS, failing=True))

    assert check.status == FAIL
    assert check.facts[0] == health.Fact('lights.chevrons_silent', {'port': '/dev/ttyAMA3'})


def test_one_part_switched_off_is_simply_not_mentioned():
    assert keys(health.check_lights(RING, NO_CHEVRONS)) == ['lights.ring']


# --- system --------------------------------------------------------------------

def test_a_clock_never_checked_is_a_warning():
    """No time server on a travel router, and a Pi keeps no clock while unplugged."""
    check = health.check_system('1.2', clock_synchronized=False)

    assert check.status == WARN
    assert keys(check)[0] == 'system.clock_unchecked'


def test_a_clock_set_by_hand_is_fine_for_the_evening():
    check = health.check_system('1.2', clock_synchronized=False, clock_set_by_hand=True)

    assert check.status == OK
    assert 'system.clock_set_by_hand' in keys(check)


def test_a_machine_that_cannot_say_whether_its_clock_is_synchronised_does_not_warn():
    """A development machine without timedatectl is not a booth with a wrong clock."""
    assert health.check_system('1.2', clock_synchronized=None).status == OK


def test_a_pi_under_voltage_is_a_failure_and_one_that_was_is_a_warning():
    assert health.check_system('1.2', throttled=0x50005).status == FAIL
    assert health.check_system('1.2', throttled=0x50000).status == WARN
    assert health.check_system('1.2', throttled=0x0).status == OK


def test_a_booth_running_hot_says_how_hot():
    check = health.check_system('1.2', temperature=81.4)

    assert check.status == WARN
    assert health.Fact('system.hot', {'degrees': 81}) in check.facts


def test_the_booth_is_as_well_as_its_worst_row():
    rows = [health.check_printer(None), health.check_system('1.2'), health.check_camera(None)]

    assert health.worst(rows) == FAIL


# --- every fact has words ------------------------------------------------------

def fact_keys_in_the_code():
    """Every key libs/health.py can produce, read out of its source.

    Written out, or built from the values a part can report: those are listed
    here once, so a new one without words fails this rather than showing up as
    a raw key on the booth.
    """
    source = (ROOT / 'libs' / 'health.py').read_text(encoding='utf-8')
    found = set(re.findall(r"'((?:camera|printer|network|storage|lights|system)\.[a-z_.]+)'", source))
    found.discard('camera.backend.')
    found.update(f'camera.backend.{name}' for name in ('gphoto2', 'picamera2', 'opencv', 'unknown'))
    # Only a Pi camera or a webcam ever shows the preview for another camera.
    found.update(f'camera.preview.{name}' for name in ('picamera2', 'opencv', 'unknown'))
    found.update(f'printer.missing.{name}' for name in ('no_cups', 'unreachable', 'no_queue', 'not_at_start', 'not_opened', 'unknown'))
    found.update(f'printer.problem.{name}' for name in ('paper', 'ribbon', 'jam', 'cover', 'stopped', 'unavailable', 'paused'))
    found.update(f'network.address_{kind}' for kind in ('cable', 'wifi'))
    found.update(f'lights.ring_missing.{name}' for name in ('no_spidev', 'no_spi_device', 'unknown'))
    found.update(f'lights.chevrons_missing.{name}' for name in ('no_pyserial', 'no_port', 'no_gpiozero', 'unknown'))
    found.update(f'lights.chevrons_{driver}' for driver in ('gpio', 'serial'))
    found.add('unreadable')
    return sorted(found)


@pytest.mark.parametrize('lang', i18n.AVAILABLE_LANGUAGES)
def test_every_fact_is_worded_in_every_language(lang):
    words = json.loads((ROOT / 'locales' / f'{lang}.json').read_text(encoding='utf-8'))['service']['facts']
    missing = []
    for key in fact_keys_in_the_code():
        node = words
        for part in key.split('.'):
            node = node.get(part) if isinstance(node, dict) else None
        if not isinstance(node, str) or not node:
            missing.append(key)

    assert missing == []


def test_the_two_languages_word_the_same_service_screen():
    def flat(node, prefix=''):
        for key, value in node.items():
            if isinstance(value, dict):
                yield from flat(value, f'{prefix}{key}.')
            else:
                yield f'{prefix}{key}'

    catalogs = [
        set(flat(json.loads((ROOT / 'locales' / f'{lang}.json').read_text(encoding='utf-8'))['service']))
        for lang in i18n.AVAILABLE_LANGUAGES
    ]

    assert catalogs[0] == catalogs[1]


# --- what can be done about it -------------------------------------------------

def test_a_camera_that_answers_can_be_tried_and_reconnected():
    check = health.check_camera({'backend': 'gphoto2', 'responding': True, 'model': 'Canon EOS 1100D'})

    assert check.actions == ('test_photo', 'reconnect')


def test_a_camera_that_stopped_answering_is_only_worth_reconnecting():
    """A test photo of a body that is gone would only time out."""
    check = health.check_camera({'backend': 'gphoto2', 'responding': False})

    assert check.actions == ('reconnect',)


def test_no_camera_at_all_offers_nothing():
    assert health.check_camera(None).actions == ()


@pytest.mark.parametrize('info, actions', [
    # Stuck with photos in it: try again, or give up on them.
    ({'problem': 'paper', 'queued': 2}, ('retry_printer', 'clear_queue')),
    # Stopped with nothing waiting: nothing to throw away.
    ({'problem': 'stopped', 'queued': 0}, ('retry_printer',)),
    ({'paused': True, 'problem': 'stopped', 'queued': 0}, ('retry_printer',)),
    # Printing: the sheets can still be called off.
    ({'problem': None, 'queued': 1}, ('clear_queue',)),
    # Idle and fine: the one state a sheet is worth spending to prove it.
    ({'problem': None, 'queued': 0}, ('test_page',)),
])
def test_the_printer_offers_the_remedy_its_state_calls_for(info, actions):
    assert health.check_printer('photobooth', info).actions == actions


def test_a_printer_the_booth_does_not_have_offers_nothing():
    assert health.check_printer(None).actions == ()
    assert health.check_printer('photobooth', None, missing='no_queue').actions == ()


def test_the_guests_code_is_shown_once_the_pages_answer():
    addresses = [('eth0', '192.168.8.20')]

    assert health.check_network('http://192.168.8.20/', addresses, web_running=True).actions == ('guest_qr',)
    assert health.check_network('http://192.168.8.20/', addresses, web_running=False).actions == ()


def test_the_debug_wifi_is_shown_while_the_hotspot_is_up():
    """With or without the web pages: joining it is how one finds out why they are down."""
    url = 'http://192.168.8.20/'

    assert 'debug_wifi' in health.check_network(url, CABLE_AND_HOTSPOT, web_running=True).actions
    assert health.check_network(url, CABLE_AND_HOTSPOT, web_running=False).actions == ('debug_wifi',)
    assert 'debug_wifi' not in health.check_network(url, CABLE, web_running=True).actions


def test_only_lights_that_are_driven_can_be_tested():
    assert health.check_lights(RING, NO_CHEVRONS).actions == ('test_lights',)
    assert health.check_lights(NO_RING, CHEVRONS).actions == ('test_lights',)
    assert health.check_lights(NO_RING, NO_CHEVRONS).actions == ()
    assert health.check_lights({'enabled': True, 'active': False}, NO_CHEVRONS).actions == ()


def test_the_clock_can_always_be_set():
    assert health.check_system('1.2').actions == ('set_clock',)


def test_storage_has_nothing_to_press():
    assert health.check_storage(usage(40, 20), 2.0, 90.0).actions == ()


def test_a_check_built_without_actions_has_none():
    """The application builds one by hand for a row it could not read."""
    assert health.Check('printer', WARN, ()).actions == ()


def test_printing_switched_off_is_not_a_missing_printer():
    check = health.check_printer('photobooth', switched_off=True)

    assert check.status == OFF
    assert keys(check) == ['printer.switched_off']
    assert check.actions == ()
