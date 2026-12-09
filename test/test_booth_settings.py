"""The settings the service screen changes with a finger.

A subset of the admin form, stepped rather than typed: each press must land on
a value the form itself would accept, and saving must touch nothing but what
changed - config.ini is edited by hand and by the admin page too.
"""

import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))
from libs import i18n
from libs.booth_settings import CATEGORIES, NONE, STEPPER, TOGGLE, BoothSettings
from libs.webserver import config_form

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = (ROOT / 'config.ini.example').read_text(encoding='utf-8')

ADDRESSES = [('192.168.8.20', '192.168.8.20', 'by cable'), ('10.42.0.1', '10.42.0.1', 'debug hotspot')]
FOUND = {('Remote', 'REMOTE_URL'): ADDRESSES, ('Print', 'PRINTER_MEDIA'): [('4x6', '4x6'), ('4.5x8', '4.5x8')]}


def settings(content=EXAMPLE, lang='en', choices=FOUND):
    return BoothSettings(content, lang, choices)


def test_every_setting_offered_is_a_field_of_the_admin_form():
    fields = {(field['section'], field['option'])
              for section in config_form.CONFIG_FORM_SECTIONS for field in section['fields']}

    for _category, keys in CATEGORIES:
        for key in keys:
            assert key in fields


def test_nothing_offered_needs_a_keyboard():
    for setting in settings():
        assert setting.kind in (TOGGLE, STEPPER)
        assert setting.spec['control'] in ('checkbox', 'number', 'select') or setting.choices is not None


@pytest.mark.parametrize('lang', i18n.AVAILABLE_LANGUAGES)
def test_every_setting_has_a_name_and_a_hint_in_every_language(lang):
    for setting in settings(lang=lang):
        assert not setting.label.startswith('service.'), setting.key
        assert not setting.hint.startswith('service.'), setting.key


def test_values_are_read_as_the_file_holds_them():
    content = EXAMPLE.replace('COUNTDOWN = 5', 'COUNTDOWN = 3')
    countdown = settings(content).get('Capture', 'COUNTDOWN')

    assert countdown.value == countdown.saved == '3'
    assert countdown.words() == '3 s'


def test_an_option_the_file_leaves_out_is_shown_at_what_the_booth_uses():
    printing = settings('[Print]\nPRINTER = photobooth\n').get('Print', 'PRINTING')

    assert printing.on, 'PRINTING is on when config.ini does not say'


def test_a_switch_flips():
    filters = settings().get('Capture', 'FILTERS')
    was = filters.on

    filters.toggle()

    assert filters.on is not was and filters.changed


def test_a_number_steps_by_its_step_and_stops_at_its_bounds():
    countdown = settings().get('Capture', 'COUNTDOWN')
    countdown.value = '1'

    assert countdown.step(-1) and countdown.value == '0'
    assert not countdown.step(-1) and countdown.value == '0'
    assert not countdown.can_step(-1)

    countdown.value = '15'
    assert not countdown.step(+1), 'a countdown nobody waits through is not offered'


def test_percentages_go_by_fives():
    idle = settings().get('Lights', 'CHEVRONS_IDLE_PERCENT')

    idle.step(+1)

    assert idle.value == '35' and idle.words() == '35 %'


def test_a_print_limit_goes_from_unlimited_to_tens_and_back():
    limit = settings().get('Print', 'MAX_PRINTS')
    assert limit.value == NONE and limit.words() == 'Unlimited'

    limit.step(+1)
    assert limit.value == '10'
    limit.step(+1)
    assert limit.value == '20'
    limit.step(-1)
    limit.step(-1)
    assert limit.value == NONE, 'no limit, rather than a limit of no print at all'
    assert not limit.can_step(-1)


def test_a_choice_steps_through_its_list_in_order():
    iso = settings().get('DSLR_Capture', 'ISO')
    assert iso.value == '400'

    iso.step(+1)

    assert iso.value == '800'


def test_leaving_the_camera_as_set_is_a_choice_of_its_own():
    iso = settings().get('DSLR_Capture', 'ISO')
    iso.value = '100'

    iso.step(-1)

    assert iso.value == '' and iso.words() == i18n.translate('en', 'service.settings.unchanged')


def test_an_aperture_reads_as_a_photographer_writes_it():
    assert settings().get('DSLR_Capture', 'APERTURE').words() == 'f/8'


def test_a_value_set_by_hand_stays_where_it_is_and_can_be_stepped_from():
    content = EXAMPLE.replace('SHUTTERSPEED = 1/125', 'SHUTTERSPEED = 1/2000', 1)
    speed = settings(content).get('DSLR_Capture', 'SHUTTERSPEED')

    assert speed.value == '1/2000' and not speed.changed
    assert speed.step(-1)


def test_the_qr_address_is_chosen_among_the_booths_own():
    url = settings().get('Remote', 'REMOTE_URL')
    assert url.value == NONE and url.words() == 'Automatic'

    url.step(+1)

    assert url.value == '192.168.8.20'
    assert url.note() == 'by cable', 'which cable the address is on goes beside the hint'


def test_an_address_written_by_hand_is_kept_among_them():
    content = EXAMPLE.replace('REMOTE_URL = None', 'REMOTE_URL = photobooth.local:8080')
    url = settings(content).get('Remote', 'REMOTE_URL')

    assert url.words() == 'photobooth.local:8080'


def test_the_paper_is_chosen_among_what_the_printer_takes():
    media = settings().get('Print', 'PRINTER_MEDIA')
    assert media.value == NONE

    media.step(+1)

    assert media.value == '4x6'


def test_a_booth_without_a_printer_still_offers_unknown_paper():
    media = settings(choices={}).get('Print', 'PRINTER_MEDIA')

    assert [choice.value for choice in media.choices] == [NONE]


def test_cancelling_puts_every_value_back():
    booth = settings()
    booth.get('Capture', 'COUNTDOWN').step(+1)
    booth.get('Capture', 'FILTERS').toggle()
    assert len(booth.changed()) == 2

    booth.revert()

    assert booth.changed() == []


def test_saving_writes_only_what_changed_and_keeps_the_comments():
    booth = settings()
    booth.get('Capture', 'COUNTDOWN').step(+1)
    booth.get('DSLR_Capture', 'ISO').step(+1)

    written = booth.apply_to(EXAMPLE)

    changed = [line for old, line in zip(EXAMPLE.splitlines(), written.splitlines()) if old != line]
    assert changed == ['COUNTDOWN = 6', 'ISO = 800']
    assert len(written.splitlines()) == len(EXAMPLE.splitlines())


def test_saving_onto_the_file_as_it_is_now_keeps_what_the_admin_page_saved_meanwhile():
    booth = settings()
    booth.get('Capture', 'COUNTDOWN').step(+1)
    meanwhile = EXAMPLE.replace('WELCOME_TITLE =', 'WELCOME_TITLE = Lou & Max', 1)

    written = booth.apply_to(meanwhile)

    assert 'WELCOME_TITLE = Lou & Max' in written
    assert 'COUNTDOWN = 6' in written


@pytest.mark.parametrize('section, option, steps, line', [
    ('Print', 'MAX_PRINTS', 1, 'MAX_PRINTS = 10'),
    ('Remote', 'REMOTE_URL', 1, 'REMOTE_URL = 192.168.8.20'),
    ('Print', 'PRINTER_MEDIA', 2, 'PRINTER_MEDIA = 4.5x8'),
    ('Global', 'ROTATION', 1, 'ROTATION = 90'),
])
def test_each_kind_of_value_is_written_as_config_ini_takes_it(section, option, steps, line):
    booth = settings()
    for _ in range(steps):
        booth.get(section, option).step(+1)

    assert line in booth.apply_to(EXAMPLE).splitlines()


def test_a_value_stepped_back_to_unlimited_is_written_as_none():
    content = EXAMPLE.replace('MAX_PRINTS = None', 'MAX_PRINTS = 10')
    booth = settings(content)
    booth.get('Print', 'MAX_PRINTS').step(-1)

    assert 'MAX_PRINTS = None' in booth.apply_to(content).splitlines()


def test_a_switch_is_written_the_way_the_admin_page_writes_it():
    booth = settings()
    booth.get('Print', 'PRINTING').toggle()

    assert 'PRINTING = False' in booth.apply_to(EXAMPLE).splitlines()


def test_once_saved_nothing_is_waiting_any_more():
    booth = settings()
    booth.get('Capture', 'COUNTDOWN').step(+1)

    booth.mark_saved()

    assert booth.changed() == []
    assert booth.apply_to(EXAMPLE) == EXAMPLE


# --- taken in without a restart ------------------------------------------------

def test_the_exposure_the_chevrons_and_the_countdown_need_no_restart():
    booth = settings()
    booth.get('DSLR_Capture', 'ISO').step(+1)
    booth.get('Lights', 'CHEVRONS_IDLE_PERCENT').step(+1)
    booth.get('Capture', 'COUNTDOWN').step(+1)

    assert not booth.needs_restart()


def test_anything_else_does():
    booth = settings()
    booth.get('DSLR_Capture', 'ISO').step(+1)
    booth.get('Global', 'SHARE').toggle()

    assert booth.needs_restart()


def test_the_live_values_are_the_ones_shown_or_the_ones_saved():
    booth = settings()
    booth.get('DSLR_Capture', 'ISO').step(+1)

    assert booth.live_values()[('DSLR_Capture', 'ISO')] == '800'
    assert booth.live_values(saved=True)[('DSLR_Capture', 'ISO')] == '400'
    assert ('Global', 'SHARE') not in booth.live_values()
