"""The service screen's Settings tab: the booth's settings, changed with a finger.

Categories down the left (across the top on a panel stood upright), one row
per setting: a switch, or a value between a minus and a plus. A changed row
says so until it is saved; the footer counts the changes and saves them all at
once, since the booth reads its settings as it starts. What the settings are,
and how a press moves one, is libs/booth_settings.py's; this only draws them.
"""

from kivy.clock import Clock
from kivy.core.text import Label as CoreLabel
from kivy.graphics import Color, Ellipse, RoundedRectangle
from kivy.properties import BooleanProperty
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.label import Label
from kivy.uix.widget import Widget

from libs.booth_settings import TOGGLE
from libs import i18n
from libs.i18n import t
from libs.kivywidgets import icon_button_label, make_icon_button, short_side
from libs.screens.popups import make_text_button
from libs.screens.theme import (
    CONFIRM_COLOR, ICON_BULB, ICON_CAMERA, ICON_GUESTS, ICON_MINUS, ICON_PLUS, ICON_PRINT, ICON_SCREEN, ICON_TTF,
    ROW_DETAIL_FONT, ROW_MUTED_COLOR, ROW_PLATE_COLOR, ROW_TITLE_FONT, STATUS_FAIL_COLOR, STATUS_WARN_COLOR,
    STEPPER_COLOR,
)

CATEGORY_ICONS = {
    'capture': ICON_CAMERA,
    'print': ICON_PRINT,
    'guests': ICON_GUESTS,
    'lights': ICON_BULB,
    'screen': ICON_SCREEN,
}
# Settings drawn as one row, a switch each: the three pairs of chevrons would
# take half the Lights page as rows of their own, and read better side by side.
# (row name, its settings in order, the short caption of each switch).
GROUPED_ROWS = (
    ('chevron_pairs', (('Lights', 'CHEVRONS_INNER'), ('Lights', 'CHEVRONS_MIDDLE'), ('Lights', 'CHEVRONS_OUTER')),
     ('inner', 'middle', 'outer')),
)
ACTIVE_PLATE_COLOR = (1, 1, 1, 0.16)
OFF_TRACK_COLOR = (1, 1, 1, 0.2)
BADGE_PLATE_COLOR = STATUS_WARN_COLOR[:3] + (0.18,)


def _text_width(text, font_size, bold=False):
    measure = CoreLabel(text=text, font_size=font_size, bold=bold)
    measure.refresh()
    return measure.texture.size[0]


class HoldRepeat:
    """A button held keeps pressing: forty taps to the right ISO is how it stays wrong."""

    DELAY_SECONDS = 0.45
    INTERVAL_SECONDS = 0.12

    def __init__(self):
        self._clock = None

    def start(self, press):
        self.stop()
        if not press():
            return

        def again(dt):
            if not press():
                self.stop()
                return False

        def begin(dt):
            self._clock = Clock.schedule_interval(again, self.INTERVAL_SECONDS)

        self._clock = Clock.schedule_once(begin, self.DELAY_SECONDS)

    def stop(self, *args):
        if self._clock is not None:
            Clock.unschedule(self._clock)
            self._clock = None


class Toggle(ButtonBehavior, Widget):
    """A switch: a pill, its knob on the right and green when on.

    The widget is the whole area a finger may land on; the pill drawn in it is
    smaller, as it is on a phone.
    """

    active = BooleanProperty(False)

    def __init__(self, **kwargs):
        super(Toggle, self).__init__(**kwargs)
        with self.canvas:
            self._track_color = Color(*OFF_TRACK_COLOR)
            self._track = RoundedRectangle()
            self._knob_color = Color(1, 1, 1, 1)
            self._knob = Ellipse()
        self.bind(pos=self._draw, size=self._draw, active=self._draw, disabled=self._draw)

    def _draw(self, *args):
        height = short_side(0.054)
        width = height * 1.8
        x = self.right - width
        y = self.y + (self.height - height) / 2.0
        self._track.pos = (x, y)
        self._track.size = (width, height)
        self._track.radius = [height / 2.0]
        self._track_color.rgba = CONFIRM_COLOR if self.active else OFF_TRACK_COLOR
        knob = height * 0.78
        inset = (height - knob) / 2.0
        self._knob.pos = (x + width - inset - knob if self.active else x + inset, y + inset)
        self._knob.size = (knob, knob)
        self._knob_color.rgba = (1, 1, 1, 1) if self.active else (1, 1, 1, 0.75)


class _Plate(FloatLayout):
    """A rounded plate drawn under whatever the row puts on it."""

    def __init__(self, color=ROW_PLATE_COLOR, **kwargs):
        super(_Plate, self).__init__(size_hint=(None, None), **kwargs)
        with self.canvas.before:
            self._plate_color = Color(*color)
            self._plate = RoundedRectangle()
        self.bind(pos=self._draw_plate, size=self._draw_plate)

    def _draw_plate(self, *args):
        self._plate.pos = self.pos
        self._plate.size = self.size
        self._plate.radius = [short_side(0.02)]


class SettingRow(_Plate):
    """One setting: its name and what it does on the left, its control on the right.

    `on_change(setting)` is told after every press that changed the value.
    """

    def __init__(self, setting, on_change, **kwargs):
        super(SettingRow, self).__init__(**kwargs)
        self.setting = setting
        self._on_change = on_change
        self._repeat = HoldRepeat()

        self.title = Label(text=setting.label, bold=True, size_hint=(None, None), halign='left', valign='bottom',
                           shorten=True, shorten_from='right')
        self.hint = Label(size_hint=(None, None), halign='left', valign='top', color=ROW_MUTED_COLOR)
        self.badge = Label(text=t('service.settings.changed'), size_hint=(None, None), halign='center',
                           valign='middle', color=STATUS_WARN_COLOR)
        with self.badge.canvas.before:
            Color(*BADGE_PLATE_COLOR)
            self._badge_plate = RoundedRectangle()
        for widget in (self.title, self.hint):
            self.add_widget(widget)

        if setting.kind == TOGGLE:
            self.toggle = Toggle(size_hint=(None, None), on_release=self._flip)
            self.add_widget(self.toggle)
            self.minus = self.plus = self.value = None
        else:
            self.toggle = None
            self.minus = self._step_button(ICON_MINUS, -1)
            self.plus = self._step_button(ICON_PLUS, +1)
            self.value = Label(bold=True, size_hint=(None, None), halign='center', valign='middle')
            for widget in (self.minus, self.value, self.plus):
                self.add_widget(widget)

        self.bind(pos=self._layout, size=self._layout)
        self.refresh()

    def _step_button(self, icon, direction):
        button = make_icon_button(
            icon,
            size=0.08,
            font=ICON_TTF,
            font_size_fraction=0.038,
            bgcolor=STEPPER_COLOR,
            on_release=self._repeat.stop,
        )
        # On the press, not the release: a held button has to start somewhere.
        icon_button_label(button).bind(on_press=lambda obj: self._repeat.start(lambda: self._step(direction)))
        return button

    def _step(self, direction):
        moved = self.setting.step(direction)
        if moved:
            self._on_change(self.setting)
        return moved and self.setting.can_step(direction)

    def _flip(self, *args):
        self.setting.toggle()
        self._on_change(self.setting)

    def stop(self):
        """Let go of a held button: the row is leaving the screen."""
        self._repeat.stop()

    def refresh(self):
        """Show the setting's value as it is now."""
        setting = self.setting
        note = setting.note()
        self.hint.text = f'{setting.hint}  ·  {note}' if note else setting.hint
        if self.toggle is not None:
            self.toggle.active = setting.on
        else:
            self.value.text = setting.words()
            self.value.color = STATUS_WARN_COLOR if setting.changed else (1, 1, 1, 1)
            for button, direction in ((self.minus, -1), (self.plus, +1)):
                # Dimmed at an end, rather than a press that does nothing.
                button.opacity = 1 if setting.can_step(direction) else 0.35
        if setting.changed and self.badge.parent is None:
            self.add_widget(self.badge)
        elif not setting.changed and self.badge.parent is not None:
            self.remove_widget(self.badge)
        self._layout()

    def _layout(self, *args):
        if not self.width or not self.height:
            return
        pad = short_side(0.024)
        right = self.right - pad

        if self.toggle is not None:
            self.toggle.size = (short_side(0.16), min(self.height, short_side(0.085)))
            self.toggle.pos = (right - self.toggle.width, self.y + (self.height - self.toggle.height) / 2.0)
            control_left = right - short_side(0.105)
        else:
            button = self.plus.width
            # One width for every row, so the minuses line up down the screen;
            # a value too long for it is written smaller rather than cut.
            value_width = short_side(0.24)
            font_size = ROW_TITLE_FONT() * 1.05
            natural = _text_width(self.value.text, font_size, bold=True)
            room = value_width - short_side(0.02)
            self.value.font_size = font_size * max(0.7, min(1.0, room / natural)) if natural else font_size
            middle = self.y + (self.height - button) / 2.0
            self.plus.pos = (right - button, middle)
            self.value.size = (value_width, self.height)
            self.value.text_size = self.value.size
            self.value.pos = (self.plus.x - value_width, self.y)
            self.minus.pos = (self.value.x - button, middle)
            control_left = self.minus.x

        left = self.x + pad
        text_width = max(1, control_left - left - pad)
        self.title.font_size = ROW_TITLE_FONT()
        self.hint.font_size = ROW_DETAIL_FONT()
        title_height = ROW_TITLE_FONT() * 1.2
        line_height = ROW_DETAIL_FONT() * 1.2
        room = self.height - 2 * short_side(0.006) - title_height
        self.hint.max_lines = max(1, int(room / line_height))
        self.hint.text_size = (text_width, None)
        self.hint.texture_update()
        hint_height = min(room, max(line_height, self.hint.texture_size[1]))
        bottom = self.y + (self.height - title_height - hint_height) / 2.0
        self.hint.size = (text_width, hint_height)
        self.hint.text_size = self.hint.size
        self.hint.pos = (left, bottom)

        # The badge right after the title's words, the title giving way to it
        # on a narrow row rather than the two overlapping.
        badge_width = 0
        if self.badge.parent is not None:
            self.badge.font_size = ROW_DETAIL_FONT() * 0.9
            badge_width = _text_width(self.badge.text, self.badge.font_size) + short_side(0.022)
        title_room = max(1, text_width - (badge_width + short_side(0.012) if badge_width else 0))
        title_width = min(title_room, _text_width(self.title.text, self.title.font_size, bold=True) + 2)
        self.title.size = (title_width, title_height)
        self.title.text_size = self.title.size
        self.title.pos = (left, bottom + hint_height)
        if badge_width:
            badge_height = ROW_DETAIL_FONT() * 1.35
            self.badge.size = (badge_width, badge_height)
            self.badge.text_size = self.badge.size
            self.badge.pos = (self.title.right + short_side(0.012),
                              self.title.y + (title_height - badge_height) / 2.0)
            self._badge_plate.pos = self.badge.pos
            self._badge_plate.size = self.badge.size
            self._badge_plate.radius = [badge_height / 2.0]


class PairsRow(_Plate):
    """Several switches on one row, each under a short caption: the pairs of chevrons.

    Not called SwitchRow: Kivy styles widgets by class name. Each switch is its
    own setting, saved, counted and reverted like any other.
    """

    def __init__(self, name, settings, captions, on_change, **kwargs):
        super(PairsRow, self).__init__(**kwargs)
        self.settings = tuple(settings)
        self._on_change = on_change
        # In the settings' own language, as their rows are.
        lang = self.settings[0].lang

        def words(part):
            return i18n.translate(lang, f'service.settings.{name}.{part}')

        self.title = Label(text=words('label'), bold=True, size_hint=(None, None),
                           halign='left', valign='bottom', shorten=True, shorten_from='right')
        self.hint = Label(text=words('hint'), size_hint=(None, None), halign='left',
                          valign='top', color=ROW_MUTED_COLOR)
        self.badge = Label(text=t('service.settings.changed'), size_hint=(None, None), halign='center',
                           valign='middle', color=STATUS_WARN_COLOR)
        with self.badge.canvas.before:
            Color(*BADGE_PLATE_COLOR)
            self._badge_plate = RoundedRectangle()
        for widget in (self.title, self.hint):
            self.add_widget(widget)
        self.toggles = []
        self.captions = []
        for setting, caption in zip(self.settings, captions):
            toggle = Toggle(size_hint=(None, None), on_release=lambda obj, s=setting: self._flip(s))
            label = Label(text=words(caption), size_hint=(None, None), halign='center',
                          valign='middle', color=ROW_MUTED_COLOR, shorten=True, shorten_from='right')
            self.toggles.append(toggle)
            self.captions.append(label)
            self.add_widget(toggle)
            self.add_widget(label)
        # The leftmost control, where the title must stop, as on a SettingRow.
        self.toggle = self.toggles[0]
        self.bind(pos=self._layout, size=self._layout)
        self.refresh()

    def _flip(self, setting):
        setting.toggle()
        self._on_change(setting)

    def stop(self):
        pass

    def refresh(self):
        for toggle, label, setting in zip(self.toggles, self.captions, self.settings):
            toggle.active = setting.on
            label.color = STATUS_WARN_COLOR if setting.changed else ROW_MUTED_COLOR
        changed = any(setting.changed for setting in self.settings)
        if changed and self.badge.parent is None:
            self.add_widget(self.badge)
        elif not changed and self.badge.parent is not None:
            self.remove_widget(self.badge)
        self._layout()

    def _layout(self, *args):
        if not self.width or not self.height:
            return
        pad = short_side(0.024)
        right = self.right - pad
        # As wide as a stepper's minus, value and plus, so the controls line up.
        column = short_side(0.4) / len(self.toggles)
        caption_height = ROW_DETAIL_FONT() * 1.3
        toggle_height = min(self.height - caption_height, short_side(0.07))
        block = caption_height + toggle_height
        bottom = self.y + (self.height - block) / 2.0
        for index, (toggle, label) in enumerate(zip(self.toggles, self.captions)):
            left = right - column * (len(self.toggles) - index)
            # The pill drawn at the right of its widget: a widget as wide as the
            # pill and centred puts it in the middle of its column.
            pill = short_side(0.054) * 1.8
            toggle.size = (pill, toggle_height)
            toggle.pos = (left + (column - pill) / 2.0, bottom)
            label.font_size = ROW_DETAIL_FONT() * 0.9
            label.size = (column, caption_height)
            label.text_size = label.size
            label.pos = (left, bottom + toggle_height)
        control_left = right - column * len(self.toggles)

        left = self.x + pad
        text_width = max(1, control_left - left - pad)
        self.title.font_size = ROW_TITLE_FONT()
        self.hint.font_size = ROW_DETAIL_FONT()
        title_height = ROW_TITLE_FONT() * 1.2
        line_height = ROW_DETAIL_FONT() * 1.2
        room = self.height - 2 * short_side(0.006) - title_height
        self.hint.max_lines = max(1, int(room / line_height))
        self.hint.text_size = (text_width, None)
        self.hint.texture_update()
        hint_height = min(room, max(line_height, self.hint.texture_size[1]))
        text_bottom = self.y + (self.height - title_height - hint_height) / 2.0
        self.hint.size = (text_width, hint_height)
        self.hint.text_size = self.hint.size
        self.hint.pos = (left, text_bottom)

        badge_width = 0
        if self.badge.parent is not None:
            self.badge.font_size = ROW_DETAIL_FONT() * 0.9
            badge_width = _text_width(self.badge.text, self.badge.font_size) + short_side(0.022)
        title_room = max(1, text_width - (badge_width + short_side(0.012) if badge_width else 0))
        title_width = min(title_room, _text_width(self.title.text, self.title.font_size, bold=True) + 2)
        self.title.size = (title_width, title_height)
        self.title.text_size = self.title.size
        self.title.pos = (left, text_bottom + hint_height)
        if badge_width:
            badge_height = ROW_DETAIL_FONT() * 1.35
            self.badge.size = (badge_width, badge_height)
            self.badge.text_size = self.badge.size
            self.badge.pos = (self.title.right + short_side(0.012),
                              self.title.y + (title_height - badge_height) / 2.0)
            self._badge_plate.pos = self.badge.pos
            self._badge_plate.size = self.badge.size
            self._badge_plate.radius = [badge_height / 2.0]


class ActionRow(_Plate):
    """A row that does something rather than holding a value: the print count's reset."""

    def __init__(self, title, on_press, button_text, **kwargs):
        super(ActionRow, self).__init__(**kwargs)
        self.title = Label(text=title, bold=True, size_hint=(None, None), halign='left', valign='bottom')
        self.hint = Label(size_hint=(None, None), halign='left', valign='top', color=ROW_MUTED_COLOR)
        self.button = make_text_button(button_text, STEPPER_COLOR, on_press, font=ROW_DETAIL_FONT)
        self.button.size_hint = (None, None)
        for widget in (self.title, self.hint, self.button):
            self.add_widget(widget)
        self.bind(pos=self._layout, size=self._layout)

    def stop(self):
        pass

    def refresh(self):
        self._layout()

    def _layout(self, *args):
        if not self.width or not self.height:
            return
        pad = short_side(0.024)
        button_height = min(self.height - short_side(0.024), short_side(0.08))
        self.button.size = (_text_width(self.button.text, ROW_DETAIL_FONT(), bold=True) + short_side(0.06),
                            button_height)
        self.button.pos = (self.right - pad - self.button.width, self.y + (self.height - button_height) / 2.0)
        left = self.x + pad
        text_width = max(1, self.button.x - left - pad)
        self.title.font_size = ROW_TITLE_FONT()
        self.hint.font_size = ROW_DETAIL_FONT()
        title_height = ROW_TITLE_FONT() * 1.2
        hint_height = ROW_DETAIL_FONT() * 1.2
        bottom = self.y + (self.height - title_height - hint_height) / 2.0
        for label, height, y in ((self.hint, hint_height, bottom), (self.title, title_height, bottom + hint_height)):
            label.size = (text_width, height)
            label.text_size = label.size
            label.pos = (left, y)


class CategoryButton(ButtonBehavior, _Plate):
    """One category of settings: its icon and its name; the one shown is lit."""

    def __init__(self, category, **kwargs):
        super(CategoryButton, self).__init__(color=(0, 0, 0, 0), **kwargs)
        self.category = category
        self.icon = Label(text=CATEGORY_ICONS[category], font_name=ICON_TTF, size_hint=(None, None),
                          halign='center', valign='middle')
        self.label = Label(text=t(f'service.settings.categories.{category}'), size_hint=(None, None),
                           halign='left', valign='middle', shorten=True, shorten_from='right')
        self.add_widget(self.icon)
        self.add_widget(self.label)
        self.stacked = False
        self.bind(pos=self._layout, size=self._layout)
        self.set_active(False)

    def set_active(self, active):
        self.active = active
        self._plate_color.rgba = ACTIVE_PLATE_COLOR if active else (0, 0, 0, 0)
        color = (1, 1, 1, 1) if active else ROW_MUTED_COLOR
        self.icon.color = self.label.color = color
        self.label.bold = active

    def _layout(self, *args):
        if not self.width or not self.height:
            return
        if self.stacked:
            # Across the top of a panel stood upright: the icon over its name.
            icon = short_side(0.045)
            self.label.font_size = short_side(0.025)
            label_height = self.label.font_size * 1.3
            block = icon + label_height
            bottom = self.y + (self.height - block) / 2.0
            self.icon.font_size = icon
            self.icon.size = (self.width, icon)
            self.icon.pos = (self.x, bottom + label_height)
            self.label.halign = 'center'
            self.label.size = (self.width - short_side(0.01), label_height)
            self.label.pos = (self.x + short_side(0.005), bottom)
        else:
            pad = short_side(0.02)
            icon = short_side(0.045)
            self.icon.font_size = icon
            self.icon.size = (icon, self.height)
            self.icon.pos = (self.x + pad, self.y)
            self.label.font_size = short_side(0.03)
            self.label.halign = 'left'
            self.label.size = (max(1, self.right - self.icon.right - 1.6 * pad), self.height)
            self.label.pos = (self.icon.right + pad * 0.6, self.y)
        self.label.text_size = self.label.size
        self.icon.text_size = self.icon.size


class BoothSettingsPanel(FloatLayout):
    """Not called SettingsPanel: Kivy styles widgets by class name, and its own
    settings panel's rule would be applied to this one.

    +--------------+---------------------------------+
    | (o) Capture  | Countdown          (-) 5 s (+)  |
    |     Printing | Photo ISO [changed] (-) 800 (+) |
    |     Guests   | ...                              |
    +--------------+---------------------------------+
    | 2 changes          [Cancel] [Save and restart]  |
    +-------------------------------------------------+

    `on_save()` and `on_reset_prints()` are the screen's: saving restarts the
    booth unless it took every change in at once, and the print count is reset
    only once asked twice. `on_test_photo()` takes a photo with the exposure
    shown, saved or not; `on_cancel()` is told when the changes are dropped.
    """

    def __init__(self, on_save, on_reset_prints, on_test_photo=None, on_cancel=None, **kwargs):
        super(BoothSettingsPanel, self).__init__(**kwargs)
        self._on_save = on_save
        self._on_reset_prints = on_reset_prints
        self._on_cancel = on_cancel
        self.settings = None
        self.category = None
        self.rows = []
        self._rows_by_category = {}
        self._print_count = ''
        self._area = (0, 0, 1, 1)

        self.buttons = {}
        for category in CATEGORY_ICONS:
            button = CategoryButton(category, on_release=lambda obj: self.show_category(obj.category))
            self.buttons[category] = button
            self.add_widget(button)

        self.message = Label(size_hint=(None, None), halign='center', valign='middle', color=ROW_MUTED_COLOR)
        self.status = Label(size_hint=(None, None), halign='left', valign='middle', color=ROW_MUTED_COLOR)
        self.btn_cancel = make_text_button(t('service.settings.cancel'), STEPPER_COLOR, self.cancel)
        self.btn_test_photo = make_text_button(t('service.actions.test_photo'), STEPPER_COLOR,
                                               lambda obj: on_test_photo() if on_test_photo else None)
        self.btn_save = make_text_button(t('service.settings.save'), CONFIRM_COLOR, lambda obj: self._on_save())
        self.footer_buttons = (self.btn_cancel, self.btn_test_photo, self.btn_save)
        for widget in (self.status,) + self.footer_buttons:
            widget.size_hint = (None, None)
            self.add_widget(widget)
        self._footer = None
        self._arranged = None

    # --- what it shows --------------------------------------------------------

    def load(self, settings):
        """Show `settings`, or say they could not be read when it is None."""
        for row in self.rows:
            row.stop()
        self.settings = settings
        self._rows_by_category = {}
        self.show_category(self.category or 'capture')

    def set_print_count(self, text):
        self._print_count = text
        for rows in self._rows_by_category.values():
            for row in rows:
                if isinstance(row, ActionRow):
                    row.hint.text = text

    def _rows_for(self, category):
        rows = self._rows_by_category.get(category)
        if rows is not None:
            return rows
        rows = []
        for name, settings in self.settings.categories:
            if name != category:
                continue
            by_key = {setting.key: setting for setting in settings}
            grouped = {}
            for row_name, keys, captions in GROUPED_ROWS:
                if all(key in by_key for key in keys):
                    for key in keys:
                        grouped[key] = (row_name, keys, captions)
            for setting in settings:
                group = grouped.get(setting.key)
                if group is not None:
                    row_name, keys, captions = group
                    if setting.key == keys[0]:
                        rows.append(PairsRow(row_name, [by_key[key] for key in keys], captions, self._changed))
                    continue
                rows.append(SettingRow(setting, self._changed))
                if setting.key == ('Print', 'MAX_PRINTS'):
                    counter = ActionRow(t('service.settings.print_count.label'), lambda obj: self._on_reset_prints(),
                                        t('service.settings.print_count.reset'))
                    counter.hint.text = self._print_count
                    rows.append(counter)
        self._rows_by_category[category] = rows
        return rows

    def show_category(self, category):
        for row in self.rows:
            row.stop()
            if row.parent is not None:
                self.remove_widget(row)
        if self.message.parent is not None:
            self.remove_widget(self.message)
        self.category = category
        for name, button in self.buttons.items():
            button.set_active(name == category)
        if self.settings is None:
            self.rows = []
            self.message.text = t('service.settings.unreadable')
            self.add_widget(self.message)
        else:
            self.rows = self._rows_for(category)
            for row in self.rows:
                self.add_widget(row)
        self._show_count()
        self._layout_rows()

    def _changed(self, setting):
        for row in self.rows:
            if getattr(row, 'setting', None) is setting or setting in getattr(row, 'settings', ()):
                row.refresh()
        self._show_count()

    def _show_count(self, *args):
        count = len(self.settings.changed()) if self.settings is not None else 0
        if count == 0:
            text = t('service.settings.no_change')
        elif count == 1:
            text = t('service.settings.one_change')
        else:
            text = t('service.settings.many_changes', count=count)
        self.say(text)
        for button in (self.btn_cancel, self.btn_save):
            button.disabled = count == 0
            button.opacity = 1 if count else 0.45
        # What saving will do, said on the button: the exposure, the chevrons
        # and the countdown are taken in at once, the rest at a restart.
        restart = self.settings is not None and self.settings.needs_restart()
        text = t('service.settings.save' if restart else 'service.settings.save_live')
        if self.btn_save.text != text:
            self.btn_save.text = text
            self._relayout_footer()

    def offer_test_photo(self, offered):
        """Show the test photo button only where there is a camera to take one."""
        if offered and self.btn_test_photo.parent is None:
            self.add_widget(self.btn_test_photo)
        elif not offered and self.btn_test_photo.parent is not None:
            self.remove_widget(self.btn_test_photo)
        self._relayout_footer()

    def saved(self):
        """Saved and taken in without a restart: the rows lose their badges."""
        for rows in self._rows_by_category.values():
            for row in rows:
                row.refresh()
        self.set_saving(False)
        self._show_count()

    def say(self, text, problem=False):
        """The footer's words: the changes waiting, or what became of saving them."""
        self.status.text = text
        self.status.color = STATUS_FAIL_COLOR if problem else ROW_MUTED_COLOR

    def cancel(self, *args):
        if self.settings is None:
            return
        self.settings.revert()
        for rows in self._rows_by_category.values():
            for row in rows:
                row.refresh()
        self._show_count()
        if self._on_cancel is not None:
            self._on_cancel()

    def set_saving(self, saving):
        for button in self.footer_buttons:
            button.disabled = saving

    def stop(self):
        for row in self.rows:
            row.stop()

    # --- layout ---------------------------------------------------------------

    def arrange(self, x, y, width, height, footer):
        """Lay the panel out over (x, y, width, height), its own footer `footer` high at the bottom."""
        self._arranged = (x, y, width, height, footer)
        side = short_side()
        margin = side * 0.03
        gap = side * 0.01
        portrait = width < height
        top = y + height

        if portrait:
            strip = side * 0.12
            count = len(self.buttons)
            button_width = (width - 2 * margin - (count - 1) * gap) / count
            for index, button in enumerate(self.buttons.values()):
                button.stacked = True
                button.size = (button_width, strip)
                button.pos = (x + margin + index * (button_width + gap), top - strip)
                button._layout()
            rows_left, rows_top = x + margin, top - strip - gap * 2
        else:
            column = side * 0.29
            button_height = side * 0.1
            for index, button in enumerate(self.buttons.values()):
                button.stacked = False
                button.size = (column, button_height)
                button.pos = (x + margin, top - (index + 1) * button_height - index * gap)
                button._layout()
            rows_left, rows_top = x + margin + column + gap * 2, top

        self._footer = (x, y, width, footer, margin)
        line = self._layout_footer(*self._footer)
        self._area = (rows_left, y + footer + line, x + width - margin - rows_left, rows_top - y - footer - line)
        self._layout_rows()

    def _relayout_footer(self):
        # All of it again: words that move above the buttons take room from the rows.
        if self._arranged is not None:
            self.arrange(*self._arranged)

    def _layout_rows(self):
        left, bottom, width, height = self._area
        gap = short_side(0.01)
        slots = 6
        # Past a height a row is only air: on a panel stood upright they sit
        # under the categories rather than spread down the screen.
        row_height = min((height - gap * (slots - 1)) / slots, short_side(0.15))
        top = bottom + height
        for row in self.rows:
            row.size = (width, row_height)
            row.pos = (left, top - row_height)
            top -= row_height + gap
        self.message.size = (width, height)
        self.message.text_size = (width * 0.8, None)
        self.message.font_size = ROW_TITLE_FONT()
        self.message.pos = (left, bottom)

    def _layout_footer(self, x, y, width, footer, margin):
        """The buttons on the right and the words on the left; returns the height
        taken above the footer, for the words when the buttons need its width."""
        side = short_side()
        gap = side * 0.02
        button_height = side * 0.092
        font_size = side * 0.03
        buttons = [button for button in self.footer_buttons if button.parent is not None]
        widths = [_text_width(button.text, font_size, bold=True) + side * 0.09 for button in buttons]
        room = width - 2 * margin
        self.status.font_size = ROW_DETAIL_FONT()
        stacked = sum(widths) + len(buttons) * gap + side * 0.3 > room
        if stacked:
            # A panel stood upright: equal buttons across the footer, their
            # words on two lines where they have to be, and the count above.
            share = (room - (len(buttons) - 1) * gap) / len(buttons)
            widths = [share] * len(buttons)
        right = x + width - margin
        for button, button_width in reversed(list(zip(buttons, widths))):
            button.font_size = font_size
            button.size = (button_width, button_height)
            button.pos = (right - button_width, y + (footer - button_height) / 2.0)
            right = button.x - gap
        if stacked:
            line = self.status.font_size * 2
            self.status.size = (room, line)
            self.status.pos = (x + margin, y + footer - side * 0.01)
        else:
            line = 0
            self.status.size = (max(1, right - x - margin), footer)
            self.status.pos = (x + margin, y)
        self.status.text_size = self.status.size
        return line
