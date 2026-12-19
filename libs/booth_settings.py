"""The settings an operator changes on the booth itself, with a finger.

A handful of the admin form's (libs/webserver/config_form.py): the ones an
evening calls for while standing at the booth - the exposure once the room's
lights are down, printing switched off when the paper is gone, the address the
QR codes carry on a network found on site. No text is typed: each is a switch,
or a value between a minus and a plus. Texts, passwords and wiring stay with
the admin pages, which have a keyboard.

Nothing here touches Kivy. The form still owns every field: its control, its
bounds, its choices and the text it writes. This module only says which fields
the booth offers, in what order, and how a press of plus or minus moves one.
"""

from collections import namedtuple

from libs import i18n
from libs.webserver import config_form

# What the screen shows, in order: (category, the fields under it).
CATEGORIES = (
    ('capture', (
        ('Capture', 'COUNTDOWN'),
        ('DSLR_Capture', 'ISO'),
        ('DSLR_Capture', 'SHUTTERSPEED'),
        ('DSLR_Capture', 'APERTURE'),
        ('DSLR_Liveview', 'ISO'),
        ('Capture', 'FILTERS'),
    )),
    ('print', (
        ('Print', 'PRINTING'),
        ('Print', 'MAX_COPIES'),
        ('Print', 'MAX_PRINTS'),
        ('Print', 'PRINTER_MEDIA'),
    )),
    ('guests', (
        ('Global', 'SHARE'),
        ('Remote', 'REMOTE_CAPTURE'),
        ('Slideshow', 'SLIDESHOW'),
        ('Remote', 'REMOTE_URL'),
    )),
    ('lights', (
        ('Lights', 'RINGLED'),
        ('Lights', 'CHEVRONS'),
        ('Lights', 'CHEVRONS_INNER'),
        ('Lights', 'CHEVRONS_MIDDLE'),
        ('Lights', 'CHEVRONS_OUTER'),
        ('Lights', 'CHEVRONS_IDLE_PERCENT'),
        ('Lights', 'CHEVRONS_COUNTDOWN_PERCENT'),
    )),
    ('screen', (
        ('Global', 'LANGUAGE'),
        ('Global', 'ROTATION'),
    )),
)

# Where a stepper needs other bounds than the form's own field: a countdown
# nobody waits through, a quota counted in tens rather than one print at a time.
STEPS = {
    ('Capture', 'COUNTDOWN'): {'max': 15},
    ('Print', 'MAX_PRINTS'): {'step': 10, 'max': 5000},
}

# What the booth takes in as soon as it is saved, without a restart: the
# settings an operator tries by hand until the photos look right. The rest is
# read as the booth starts.
LIVE = frozenset((
    ('Capture', 'COUNTDOWN'),
    ('DSLR_Capture', 'ISO'),
    ('DSLR_Capture', 'SHUTTERSPEED'),
    ('DSLR_Capture', 'APERTURE'),
    ('DSLR_Liveview', 'ISO'),
    ('Lights', 'CHEVRONS_INNER'),
    ('Lights', 'CHEVRONS_MIDDLE'),
    ('Lights', 'CHEVRONS_OUTER'),
    ('Lights', 'CHEVRONS_IDLE_PERCENT'),
    ('Lights', 'CHEVRONS_COUNTDOWN_PERCENT'),
))

# The fields the form takes as free text and the booth as a choice among what
# it found: `choices` given to BoothSettings carries their lists.
FOUND_ON_SITE = (('Print', 'PRINTER_MEDIA'), ('Remote', 'REMOTE_URL'))

TOGGLE, STEPPER = 'toggle', 'stepper'
NONE = 'None'

# `note` goes beside the field's hint while the choice is the one shown: which
# cable an address is on, say.
Choice = namedtuple('Choice', 'value label note', defaults=('',))


def _fields():
    return {(field['section'], field['option']): field
            for section in config_form.CONFIG_FORM_SECTIONS for field in section['fields']}


class Setting:
    """One field as the booth shows it: a value, and how a press changes it.

    `value` is the text config.ini would hold: 'True', '5', '1/125', 'None'.
    `saved` is what the file holds now; the two differ while a change waits to
    be saved.
    """

    def __init__(self, spec, stored, lang, choices=None):
        self.spec = spec
        self.key = (spec['section'], spec['option'])
        self.lang = lang
        self.kind = TOGGLE if spec['control'] == 'checkbox' else STEPPER
        self.label = i18n.translate(lang, self._text_key('label'))
        self.hint = i18n.translate(lang, self._text_key('hint'))
        self._bounds = dict(spec, **STEPS.get(self.key, {}))
        self.choices = None
        if self.kind == STEPPER and 'number_type' not in spec:
            self.choices = self._build_choices(choices)
        self.saved = self.value = self._canonical(stored)
        if self.choices is not None and self.value not in [choice.value for choice in self.choices]:
            # Set by hand, or by a newer version: it stays where it is, and
            # can be stepped away from, rather than vanish on the next save.
            self.choices.append(Choice(self.value, self.value))

    def _text_key(self, part):
        return f'service.settings.fields.{self.key[0]}.{self.key[1]}.{part}'

    # --- the value as text ----------------------------------------------------

    def _canonical(self, stored):
        text = '' if stored is None else str(stored).strip()
        if self.kind == TOGGLE:
            return 'True' if text.lower() in config_form.TRUE_VALUES else 'False'
        number_type = self.spec.get('number_type')
        if number_type == 'optional_int':
            return self._bounded(text) if text and text.upper() != 'NONE' else NONE
        if number_type:
            return self._bounded(text)
        if self.spec.get('none_means_empty') and (not text or text.upper() == 'NONE'):
            return NONE
        return text

    def _bounded(self, text):
        """A number within the field's bounds, as text; its default when it is not one."""
        try:
            number = int(float(text))
        except ValueError:
            number = int(float(self.spec['default']))
        low, high = self._bounds.get('min'), self._bounds.get('max')
        if low is not None:
            number = max(int(low), number)
        if high is not None:
            number = min(int(high), number)
        return str(number)

    def _build_choices(self, found):
        option = self.key[1]
        if self.key in FOUND_ON_SITE:
            absent = 'web.config.value.automatic' if option == 'REMOTE_URL' else 'web.config.value.unknown'
            label = i18n.translate(self.lang, absent)
            return [Choice(NONE, label[:1].upper() + label[1:])] + [Choice(*choice) for choice in found or ()]

        choices = []
        for value, key in self.spec.get('choices', ()):
            if value == '':
                label = i18n.translate(self.lang, 'service.settings.unchanged')
            elif option == 'APERTURE':
                label = f'f/{value}'
            elif option == 'ROTATION':
                label = f'{value}°'
            else:
                label = config_form.choice_label(key, value, self.lang)
            choices.append(Choice(value, label))
        return choices

    # --- what the screen reads ------------------------------------------------

    @property
    def changed(self):
        return self.value != self.saved

    @property
    def live(self):
        """Taken in by the booth as soon as it is saved: see LIVE."""
        return self.key in LIVE

    @property
    def on(self):
        return self.value == 'True'

    def _choice(self):
        return next(choice for choice in self.choices if choice.value == self.value)

    def words(self):
        """The value as shown between the minus and the plus."""
        if self.kind == TOGGLE:
            return i18n.translate(self.lang, 'web.config.value.on' if self.on else 'web.config.value.off')
        if self.choices is not None:
            return self._choice().label
        if self.value == NONE:
            return i18n.translate(self.lang, 'web.config.value.unlimited')
        unit = self.spec.get('unit')
        return f'{self.value} {i18n.translate(self.lang, "web.config.units." + unit)}' if unit else self.value

    def note(self):
        """What the value shown adds to the field's hint, or ''."""
        return self._choice().note if self.choices is not None else ''

    # --- what a press does ----------------------------------------------------

    def toggle(self):
        self.value = 'False' if self.on else 'True'

    def _stepped(self, direction):
        if self.choices is not None:
            values = [choice.value for choice in self.choices]
            index = values.index(self.value) + direction
            return values[index] if 0 <= index < len(values) else self.value

        step = int(self._bounds.get('step', 1))
        low = int(self._bounds.get('min', 0))
        high = self._bounds.get('max')
        if self.spec.get('number_type') == 'optional_int':
            # Under the first step there is no limit at all, rather than a
            # quota of zero: switching printing off is another switch.
            if self.value == NONE:
                return str(max(low, step)) if direction > 0 else NONE
            number = int(self.value) + direction * step
            if number < max(low, step):
                return NONE
        else:
            number = max(low, int(self.value) + direction * step)
        if high is not None:
            number = min(int(high), number)
        return str(number)

    def can_step(self, direction):
        return self._stepped(direction) != self.value

    def step(self, direction):
        """One press of plus (+1) or minus (-1); False at an end."""
        value = self._stepped(direction)
        moved = value != self.value
        self.value = value
        return moved

    def revert(self):
        self.value = self.saved

    def to_write(self, current):
        """The text for config.ini, through the form's own check of it."""
        if self.kind == TOGGLE:
            submitted = self.on
        else:
            submitted = '' if self.value == NONE else self.value
        return config_form.coerce_value(self.spec, submitted, current, self.lang)


class BoothSettings:
    """The booth's settings as config.ini holds them, and the changes waiting to be saved.

    `content` is the file's text. `choices` gives, for the fields found on
    site, their [(value, label, note)]: the addresses the booth has, the media
    its printer takes.
    """

    def __init__(self, content, lang=i18n.DEFAULT_LANGUAGE, choices=None):
        parser = config_form.load_parser(content)
        fields = _fields()
        choices = choices or {}
        self.lang = lang
        self.categories = []
        for category, keys in CATEGORIES:
            settings = []
            for key in keys:
                spec = fields[key]
                section, option = key
                stored = parser.get(section, option) if parser.has_option(section, option) else spec.get('default', '')
                settings.append(Setting(spec, stored, lang, choices.get(key)))
            self.categories.append((category, settings))

    def __iter__(self):
        for _category, settings in self.categories:
            yield from settings

    def get(self, section, option):
        return next(setting for setting in self if setting.key == (section, option))

    def changed(self):
        return [setting for setting in self if setting.changed]

    def needs_restart(self):
        """Whether a change waiting can only be taken in by starting the booth again."""
        return any(not setting.live for setting in self.changed())

    def live_values(self, saved=False):
        """{key: value} of the settings the booth takes in live, as shown or as saved."""
        return {setting.key: setting.saved if saved else setting.value for setting in self if setting.live}

    def revert(self):
        for setting in self:
            setting.revert()

    def apply_to(self, content):
        """`content` with the waiting changes written in, and nothing else touched.

        Given the file as it is when saving rather than as it was when the
        screen opened: what the admin page saved in between is kept.
        """
        parser = config_form.load_parser(content)
        updates = {}
        for setting in self.changed():
            section, option = setting.key
            updates[setting.key] = setting.to_write(parser.get(section, option, fallback=''))
        return config_form.apply_updates(content, updates)

    def mark_saved(self):
        for setting in self:
            setting.saved = setting.value
