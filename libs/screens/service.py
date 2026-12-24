"""The service screen: what state the booth is in, for whoever looks after it.

Reached from the booth itself, by a long press nobody stumbles on and a code
when one is set, because that is where the operator is standing when something
is wrong: with no laptop, and often because the network is the thing that
failed. Its first tab shows one row per part of the booth - what
libs/health.py makes of it - with, on each row, what can be done about it from
here: take a test photo, start the printer's queue again, play the lights. It
holds the few things only someone at the booth can do: set the clock of a
machine that has no internet, restart the application, switch the booth off
properly rather than by its plug. Its second tab changes the settings an
evening calls for at the booth, with a finger (service_settings.py).

Everything asked of the hardware goes through the application and off the UI
thread: a printer that does not answer must not freeze the screen that is there
to say so.
"""

import threading
from datetime import datetime

from kivy.clock import Clock
from kivy.core.text import Label as CoreLabel
from kivy.graphics import Color, RoundedRectangle
from kivy.logger import Logger
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.label import Label
from kivy.uix.widget import Widget

from libs import health
from libs.config import is_valid_service_pin
from libs.i18n import t
from libs.kivywidgets import make_icon_button, short_side
from libs.screens.base import ColorScreen, HomeTimeoutMixin
from libs.screens.names import ScreenNames
from libs.screens.popups import (
    ChoicePopup, ClockPopup, LogPopup, PinPopup, QRCodePopup, PhotoTestPopup, make_text_button,
)
from libs.screens.service_settings import ACTIVE_PLATE_COLOR, BoothSettingsPanel, _text_width
from libs.screens.theme import (
    CANCEL_COLOR, CONFIRM_COLOR, HOME_COLOR, HOME_PROGRESS_COLOR, ICON_HOME, ICON_STATUS_FAIL, ICON_STATUS_OFF,
    ICON_STATUS_OK, ICON_STATUS_WARN, ICON_TTF, ROW_DETAIL_FONT, ROW_MUTED_COLOR, ROW_PLATE_COLOR, ROW_TITLE_FONT,
    SHARE_COLOR, STATUS_FAIL_COLOR, STATUS_OK_COLOR, STATUS_WARN_COLOR, STEPPER_COLOR, Timing, darken_rgba,
)

# The rows, in the order a booth is set up: what takes the photo, what prints
# it, how guests reach it, where it is kept, then the rest.
ROWS = ('camera', 'printer', 'network', 'storage', 'lights', 'system')

# Every button a row may carry, in the order they sit. Which of them a row
# shows at a given moment is libs/health.py's call: Check.actions.
ROW_ACTIONS = {
    'camera': ('test_photo', 'reconnect'),
    'printer': ('retry_printer', 'clear_queue', 'test_page'),
    'network': ('guest_qr', 'debug_wifi'),
    'lights': ('test_lights',),
    'system': ('set_clock',),
}

FACT_SEPARATOR = '  ·  '

STATUS_ICONS = {
    health.OK: ICON_STATUS_OK,
    health.WARN: ICON_STATUS_WARN,
    health.FAIL: ICON_STATUS_FAIL,
    health.OFF: ICON_STATUS_OFF,
}
MUTED_COLOR = ROW_MUTED_COLOR
# What a row says about an action under way: neither a state nor a problem.
NOTE_COLOR = (1, 1, 1, 0.92)
STATUS_COLORS = {
    health.OK: STATUS_OK_COLOR,
    health.WARN: STATUS_WARN_COLOR,
    health.FAIL: STATUS_FAIL_COLOR,
    health.OFF: MUTED_COLOR,
}
# A row that needs someone stands out from across the booth, not only once read.
PLATE_COLOR = ROW_PLATE_COLOR
PLATE_FAIL_COLOR = darken_rgba(CANCEL_COLOR, 0.2)[:3] + (0.6,)


title_font = ROW_TITLE_FONT
detail_font = ROW_DETAIL_FONT


def word_facts(facts):
    """One line out of a check's facts, in the booth's language."""
    line = FACT_SEPARATOR.join(t(f'service.facts.{fact.key}', **fact.params) for fact in facts)
    # Facts are worded to follow one another; only the line starts a sentence.
    return line[:1].upper() + line[1:]


class ServiceRow(FloatLayout):
    """One part of the booth: how it is doing, in a line, and what can be done about it.

    Laid out in pixels from its own size rather than by nested layouts: the
    icon, the two lines and the buttons have to stay aligned from one row to
    the next whatever each row has to say.

    `actions` is [(key, text, on_release)], every button the row may ever
    carry; show() says which of them the state calls for.
    """

    def __init__(self, title, actions=(), **kwargs):
        super(ServiceRow, self).__init__(size_hint=(None, None), **kwargs)
        self.status = None
        self.offered = ()
        self._text = ''
        self._note = None

        with self.canvas.before:
            self._plate_color = Color(*PLATE_COLOR)
            self._plate = RoundedRectangle()

        self.icon = Label(font_name=ICON_TTF, size_hint=(None, None), halign='center', valign='middle')
        self.title = Label(text=title, bold=True, size_hint=(None, None), halign='left', valign='bottom')
        # Wrapped rather than shortened: what is wrong with the booth is the
        # one text here that must not end in an ellipsis.
        self.detail = Label(size_hint=(None, None), halign='left', valign='top')
        for widget in (self.icon, self.title, self.detail):
            self.add_widget(widget)

        self._buttons = {}
        for key, text, on_release in actions:
            button = make_text_button(text, STEPPER_COLOR, on_release, font=detail_font)
            button.size_hint = (None, None)
            self._buttons[key] = button

        self.bind(pos=self._layout, size=self._layout)
        self.show(health.OFF, t('service.checking'))

    @property
    def buttons(self):
        """The buttons on the row right now, left to right."""
        return [self._buttons[key] for key in self.offered]

    def show(self, status, text, actions=None):
        """`actions` names the buttons this state calls for; None leaves them as they are."""
        self.status = status
        self._text = text
        if actions is not None:
            self._offer(actions)
        self._render()

    def _offer(self, keys):
        offered = tuple(key for key in self._buttons if key in keys)
        if offered == self.offered:
            return
        for key, button in self._buttons.items():
            if key in offered and button.parent is None:
                self.add_widget(button)
            elif key not in offered and button.parent is not None:
                self.remove_widget(button)
        self.offered = offered

    def show_note(self, text, status=None):
        """Say what an action is doing, or did, in place of the state, until clear_note().

        `status` is health.OK for one that went through, health.FAIL for one
        that did not, None while it is under way.
        """
        self._note = (text, status)
        self._render()

    def clear_note(self):
        self._note = None
        self._render()

    def set_busy(self, busy):
        """No second press while an action of this row is under way."""
        for button in self._buttons.values():
            button.disabled = busy

    def _render(self):
        color = STATUS_COLORS[self.status]
        self.icon.text = STATUS_ICONS[self.status]
        self.icon.color = color
        self._plate_color.rgba = PLATE_FAIL_COLOR if self.status == health.FAIL else PLATE_COLOR
        if self._note is not None:
            text, outcome = self._note
            self.detail.text = text
            self.detail.color = {health.OK: STATUS_OK_COLOR, health.FAIL: STATUS_FAIL_COLOR}.get(outcome, NOTE_COLOR)
        else:
            self.detail.text = self._text
            # Green says nothing an operator needs to read twice: a line is
            # only coloured when it asks for something.
            self.detail.color = color if self.status in (health.WARN, health.FAIL) else MUTED_COLOR
        # A longer line may need a second one, and the block is centred again.
        self._layout()

    def _layout(self, *args):
        if not self.width or not self.height:
            return
        self._plate.pos = self.pos
        self._plate.size = self.size
        self._plate.radius = [short_side(0.02)]

        pad = short_side(0.024)
        icon = min(self.height - pad, short_side(0.062))
        self.icon.size = (icon, icon)
        self.icon.font_size = icon
        self.icon.pos = (self.x + pad, self.y + (self.height - icon) / 2.0)

        # Buttons from the right edge inwards, each as wide as its words.
        right = self.right - pad
        button_height = min(self.height - short_side(0.024), short_side(0.085))
        for button in reversed(self.buttons):
            measure = CoreLabel(text=button.text, font_size=detail_font(), bold=True)
            measure.refresh()
            button.size = (measure.texture.size[0] + short_side(0.06), button_height)
            button.pos = (right - button.width, self.y + (self.height - button_height) / 2.0)
            right = button.x - short_side(0.014)

        left = self.icon.right + pad * 0.8
        text_width = max(1, right - left - (pad * 0.4 if self.offered else 0))
        title_height = title_font() * 1.18
        self.title.font_size = title_font()
        self.detail.font_size = detail_font()

        # As many lines as the row has room for: one on the panel lying flat,
        # two when a problem needs them, more on a panel stood upright.
        line_height = detail_font() * 1.18
        room = self.height - 2 * short_side(0.004) - title_height
        self.detail.max_lines = max(1, int(room / line_height))
        self.detail.text_size = (text_width, None)
        self.detail.texture_update()
        detail_height = min(room, max(line_height, self.detail.texture_size[1]))

        # The two lines as one block, centred in the row.
        block = title_height + detail_height
        bottom = self.y + (self.height - block) / 2.0
        self.detail.size = (text_width, detail_height)
        self.detail.text_size = (text_width, detail_height)
        self.detail.pos = (left, bottom)
        self.title.size = (text_width, title_height)
        self.title.text_size = self.title.size
        self.title.pos = (left, bottom + detail_height)


class ServiceDoor:
    """The way into the service screen from another screen: the code first, when one is set.

    Kept by the screen that offers the way in - the welcome screen's corner,
    the error screen's button - so that screen can take the keypad down when it
    leaves, and knows while it is up.

    `back` returns (screen, kwargs) for where closing the service screen leads:
    a booth in maintenance goes back to its error, not to a welcome screen that
    would let a guest walk into the same wall.
    """

    # The keypad sits on screens that wait for a guest and must not be left up
    # for the next one. Not a setting: every key gives the delay back.
    KEYPAD_IDLE_SECONDS = 20

    def __init__(self, screen, back=None, on_keypad_closed=None, app=None, enter=None):
        self.screen = screen
        # The screen's own application, unless it has none to hand: the
        # loading screen, which exists before the others.
        self.app = app or screen.app
        self.popup = None
        self._back = back
        self._on_keypad_closed = on_keypad_closed
        # How the service screen is shown, when not by the screen manager:
        # see PhotoboothApp._open_service_from_failure.
        self._enter_callback = enter

    @property
    def is_open(self):
        return self.popup is not None

    def open(self, *args):
        app = self.app
        if self.popup is not None:
            return
        if not app.SERVICE_PIN:
            self._enter()
            return
        Logger.info('ServiceDoor: asking for the service code.')
        self.popup = PinPopup(
            check=app.check_service_pin,
            on_accepted=self._enter,
            usable=is_valid_service_pin(app.SERVICE_PIN),
            on_dismiss=self.close,
            auto_dismiss_seconds=self.KEYPAD_IDLE_SECONDS,
        )
        self.screen.add_widget(self.popup)

    def close(self):
        popup, self.popup = self.popup, None
        if popup is None:
            return
        if popup.parent is not None:
            popup.parent.remove_widget(popup)
        if self._on_keypad_closed is not None:
            self._on_keypad_closed()

    def _enter(self):
        self.close()
        if self._enter_callback is not None:
            self._enter_callback()
            return
        back = self._back() if self._back is not None else None
        self.app.transition_to(ScreenNames.SERVICE, back=back)


class LongPressCorner(Widget):
    """A patch of screen that answers a finger held on it, and nothing shorter.

    How the operator reaches the service screen from the welcome screen without
    a button a guest would press. A touch released early is handed to `on_tap`:
    on a screen where any touch starts a session, a corner that swallowed taps
    would be the one place the booth ignores people.
    """

    def __init__(self, seconds, on_long_press, on_tap=None, **kwargs):
        super(LongPressCorner, self).__init__(size_hint=(None, None), **kwargs)
        self.seconds = seconds
        self._on_long_press = on_long_press
        self._on_tap = on_tap
        self._clock = None

    def on_touch_down(self, touch):
        if not self.collide_point(*touch.pos):
            return False
        touch.grab(self)
        self._cancel()
        self._clock = Clock.schedule_once(self._fire, self.seconds)
        return True

    def on_touch_move(self, touch):
        if touch.grab_current is not self:
            return False
        if not self.collide_point(*touch.pos):
            # Slid away: neither a press held nor a tap.
            self._cancel()
            touch.ungrab(self)
        return True

    def on_touch_up(self, touch):
        if touch.grab_current is not self:
            return False
        touch.ungrab(self)
        if self._clock is not None:
            self._cancel()
            if self._on_tap is not None:
                self._on_tap()
        return True

    def _fire(self, dt):
        self._clock = None
        self._on_long_press()

    def _cancel(self):
        if self._clock is not None:
            Clock.unschedule(self._clock)
            self._clock = None


class ServiceScreen(HomeTimeoutMixin, ColorScreen):
    """
    +------------------------------------+
    | [State] Settings   08/12 21:42  (H)|
    | (v) Camera    Canon EOS 1100D ...  |
    | (x) Printer   Out of paper ...     |
    | (v) Network   192.168.8.20 ...     |
    | ...                                |
    | [Admin QR] [Log]  [Restart] [Off]  |
    +------------------------------------+
    """

    HOME_TIMEOUT_SECONDS = Timing('service_home')
    # CUPS and the camera are asked each time: often enough to see a refilled
    # printer come back, not so often that the camera is kept busy.
    REFRESH_SECONDS = 5
    # How long a row keeps saying how an action went before it says how the
    # part is doing again.
    NOTE_SECONDS = 6

    def __init__(self, app, **kwargs):
        Logger.info('ServiceScreen: __init__().')
        super(ServiceScreen, self).__init__(**kwargs)
        self.app = app
        self._init_home_timeout()
        self._back = None
        self._refreshing = False
        self._refresh_clock = None
        self._tick_clock = None
        self._note_clocks = {}
        self.popup = None

        self.layout = FloatLayout()

        # Two tabs: how the booth is doing, and its settings.
        self.tabs = {}
        for name in ('state', 'settings'):
            tab = make_text_button(t(f'service.tabs.{name}'), (0, 0, 0, 0), lambda obj, name=name: self.show_tab(name))
            tab.size_hint = (None, None)
            self.tabs[name] = tab
            self.layout.add_widget(tab)
        self.tab = None

        # The date as the photos will carry it: it is the one thing on this
        # screen an operator checks against their own watch.
        self.lbl_clock = Label(size_hint=(None, None), halign='right', valign='middle', color=MUTED_COLOR)
        self.layout.add_widget(self.lbl_clock)

        self.btn_home = make_icon_button(
            ICON_HOME,
            size=0.1,
            pos_hint={},
            font=ICON_TTF,
            font_size_fraction=0.05,
            bgcolor=HOME_COLOR,
            progress=True,
            progress_color=HOME_PROGRESS_COLOR,
            progress_line_width_fraction=0.04,
            on_release=self.home_event,
        )
        self.layout.add_widget(self.btn_home)

        handlers = {
            'test_photo': self.test_photo_event,
            'reconnect': self.reconnect_event,
            'retry_printer': self.retry_printer_event,
            'clear_queue': self.clear_queue_event,
            'test_page': self.test_page_event,
            'guest_qr': self.guest_qr_event,
            'debug_wifi': self.debug_wifi_event,
            'test_lights': self.test_lights_event,
            'set_clock': self.clock_event,
        }
        # The state tab, drawn in the screen's own coordinates.
        self.state_view = FloatLayout()
        self.rows = {}
        for key in ROWS:
            actions = [(action, t(f'service.actions.{action}'), handlers[action])
                       for action in ROW_ACTIONS.get(key, ())]
            row = ServiceRow(t(f'service.rows.{key}'), actions=actions)
            self.rows[key] = row
            self.state_view.add_widget(row)

        self.btn_admin_qr = make_text_button(t('service.actions.admin_qr'), SHARE_COLOR, self.admin_qr_event)
        self.btn_log = make_text_button(t('service.actions.log'), STEPPER_COLOR, self.log_event)
        self.btn_restart = make_text_button(t('service.actions.restart_app'), HOME_COLOR, self.restart_event)
        self.btn_power = make_text_button(t('service.actions.power'), CANCEL_COLOR, self.power_event)
        # Left to right: what only shows something, then what leaves the booth.
        self.footer = (self.btn_admin_qr, self.btn_log, self.btn_restart, self.btn_power)
        for button in self.footer:
            button.size_hint = (None, None)
            self.state_view.add_widget(button)

        self.settings_view = BoothSettingsPanel(on_save=self._save_settings, on_reset_prints=self.reset_prints_event,
                                                on_test_photo=self.try_exposure_event, on_cancel=self._untry_exposure)
        self._settings_loaded = False
        # An exposure tried with a test photo and not saved yet: put back as
        # saved when the changes are cancelled or the screen is left.
        self._exposure_tried = False

        self.add_widget(self.layout)
        self.show_tab('state')
        self.layout.bind(size=self._layout)
        Clock.schedule_once(self._layout, 0)

    # --- layout ---------------------------------------------------------------

    def _layout(self, *args):
        width, height = self.layout.size
        if not width or not height:
            return
        side = min(width, height)
        margin = side * 0.03
        gap = side * 0.01
        header = side * 0.13
        footer = side * 0.125
        self.state_view.size = (width, height)

        home = self.btn_home.width
        self.btn_home.pos = (width - margin - home, height - header + (header - home) / 2.0)
        tab_height = side * 0.085
        x = margin
        for tab in self.tabs.values():
            tab.font_size = side * 0.04
            tab.size = (_text_width(tab.text, tab.font_size, bold=True) + side * 0.07, tab_height)
            tab.pos = (x, height - header + (header - tab_height) / 2.0)
            x = tab.right + side * 0.012
        self.lbl_clock.font_size = side * 0.036
        clock_right = self.btn_home.x - margin
        self.lbl_clock.size = (width * 0.45, header)
        self.lbl_clock.text_size = self.lbl_clock.size
        self.lbl_clock.pos = (clock_right - self.lbl_clock.width, height - header)

        # The rows share what is between the header and the footer, up to a
        # height past which a row is only air: on a panel stood upright they
        # then sit under the header rather than spread down the screen.
        room = height - header - footer
        row_height = min((room - gap * (len(ROWS) - 1)) / len(ROWS), side * 0.24)
        top = height - header
        for key in ROWS:
            row = self.rows[key]
            row.size = (width - 2 * margin, row_height)
            row.pos = (margin, top - row_height)
            top -= row_height + gap

        self._layout_footer(width, side, margin, footer)
        self.settings_view.arrange(0, 0, width, height - header, footer)

    def _layout_footer(self, width, side, margin, footer):
        gap = side * 0.02
        button_height = side * 0.092
        y = (footer - button_height) / 2.0
        font_size = side * 0.03
        widths = []
        for button in self.footer:
            button.font_size = font_size
            measure = CoreLabel(text=button.text, font_size=font_size, bold=True)
            measure.refresh()
            widths.append(measure.texture.size[0] + side * 0.09)

        count = len(self.footer)
        if sum(widths) + count * gap <= width - 2 * margin:
            # What leaves the booth on the right, under the thumb that came for
            # it; what only shows something on the left.
            x = margin
            for button, button_width in zip(self.footer[:2], widths[:2]):
                button.size = (button_width, button_height)
                button.pos = (x, y)
                x += button_width + gap
            x = width - margin
            for button, button_width in reversed(list(zip(self.footer[2:], widths[2:]))):
                button.size = (button_width, button_height)
                x -= button_width
                button.pos = (x, y)
                x -= gap
        else:
            # A panel stood upright: equal buttons, their words on two lines
            # where they have to be.
            button_width = (width - 2 * margin - (count - 1) * gap) / count
            for index, button in enumerate(self.footer):
                button.size = (button_width, button_height)
                button.pos = (margin + index * (button_width + gap), y)

    # --- the tabs -------------------------------------------------------------

    def show_tab(self, name):
        """Show how the booth is doing ('state') or its settings ('settings')."""
        views = {'state': self.state_view, 'settings': self.settings_view}
        for tab_name, view in views.items():
            if tab_name != name and view.parent is not None:
                self.layout.remove_widget(view)
        if views[name].parent is None:
            self.layout.add_widget(views[name], index=len(self.layout.children))
        self.tab = name
        for tab_name, tab in self.tabs.items():
            active = tab_name == name
            tab.background_color = ACTIVE_PLATE_COLOR if active else (0, 0, 0, 0)
            tab.color = (1, 1, 1, 1) if active else MUTED_COLOR
        if name == 'settings' and not self._settings_loaded:
            self._load_settings()
        if name != 'settings':
            self.settings_view.stop()

    def _load_settings(self):
        """Read the settings as config.ini holds them now: the admin page may have changed it."""
        self._settings_loaded = True
        try:
            settings = self.app.get_booth_settings()
        except Exception as exc:
            Logger.error('ServiceScreen: could not read the settings: %s', exc)
            settings = None
        self.settings_view.load(settings)
        self.settings_view.offer_test_photo(self.app.can_take_test_photo())
        self._show_print_count()

    def _show_print_count(self):
        try:
            info = self.app.get_print_limit_info()
        except Exception as exc:
            Logger.warning('ServiceScreen: could not read the print count: %s', exc)
            return
        if info.get('enabled'):
            text = t('service.settings.print_count.of', count=info['prints'], max=info['max_prints'])
        else:
            text = t('service.settings.print_count.count', count=info.get('prints', 0))
        self.settings_view.set_print_count(text)

    def _save_settings(self):
        """Write the changes to config.ini, then restart unless the booth took them all in at once."""
        panel = self.settings_view
        panel.set_saving(True)
        panel.say(t('service.settings.saving'))
        try:
            restart = self.app.save_booth_settings(panel.settings)
        except Exception as exc:
            Logger.error('ServiceScreen: could not save the settings: %s', exc)
            panel.set_saving(False)
            panel.say(t('service.settings.save_failed'), problem=True)
            return
        # Saved: whatever was tried is what the booth now has.
        self._exposure_tried = False
        if not restart:
            panel.saved()
            panel.say(t('service.settings.applied'))
            return
        panel.say(t('service.settings.restarting'))
        # Nothing to walk away from: the application is about to stop.
        self._stop_home_timeout()
        self.app.request_restart()

    def try_exposure_event(self):
        """A test photo with the exposure shown, saved or not: how one is found by trying."""
        Logger.info('ServiceScreen: try_exposure_event().')
        settings = self.settings_view.settings
        if settings is not None and any(setting.live and setting.changed for setting in settings):
            self.app.apply_live_settings(settings.live_values())
            self._exposure_tried = True
        self.test_photo_event(None)

    def _untry_exposure(self):
        """Back to the exposure config.ini holds, after one tried and not kept."""
        settings = self.settings_view.settings
        if self._exposure_tried and settings is not None:
            self.app.apply_live_settings(settings.live_values(saved=True))
        self._exposure_tried = False

    def reset_prints_event(self):
        Logger.info('ServiceScreen: reset_prints_event().')

        def reset():
            try:
                self.app.reset_print_counter()
            except Exception as exc:
                Logger.error('ServiceScreen: could not reset the print count: %s', exc)
            self._show_print_count()

        self._confirm('reset_prints', reset)

    # --- life of the screen ---------------------------------------------------

    def on_entry(self, kwargs={}):
        Logger.info('ServiceScreen: on_entry().')
        self._back = kwargs.get('back')
        # The state first, and the settings read again on the way in: the
        # admin page may have changed config.ini since.
        self._settings_loaded = False
        self.show_tab('state')
        for row in self.rows.values():
            row.clear_note()
            row.set_busy(False)
            row.show(health.OFF, t('service.checking'))
        self._update_clock()
        self._tick_clock = Clock.schedule_interval(self._update_clock, 1)
        self._refresh()
        self._refresh_clock = Clock.schedule_interval(self._refresh, self.REFRESH_SECONDS)
        self._start_home_timeout()
        # Drawn ahead, like the welcome screen's codes: built on demand, a
        # code would come up blank the first time it is asked for.
        QRCodePopup.preload_steps(self._admin_invitation()[0])
        QRCodePopup.preload_steps(self._guest_invitation()[0])

    def _admin_invitation(self):
        """(steps, title, hint) for the codes that lead a phone to the admin pages."""
        steps, title, hint = self.app.get_qr_invitation(
            self.app.get_public_url('/admin'), title_key='service.admin_qr.title')
        if not self.app.is_web_server_running():
            hint = t('service.admin_qr.not_running')
        elif not self.app.is_admin_enabled():
            hint = t('service.admin_qr.closed')
        return steps, title, hint

    def _guest_invitation(self):
        """(steps, title, hint) for the codes guests are shown: the evening's gallery."""
        return self.app.get_qr_invitation(self.app.get_public_url('/'))

    def on_exit(self, kwargs={}):
        Logger.info('ServiceScreen: on_exit().')
        self._stop_home_timeout()
        for name in ('_tick_clock', '_refresh_clock'):
            clock = getattr(self, name)
            if clock is not None:
                Clock.unschedule(clock)
                setattr(self, name, None)
        for clock in self._note_clocks.values():
            Clock.unschedule(clock)
        self._note_clocks = {}
        self.settings_view.stop()
        self._untry_exposure()
        self._close_popup()

    def on_touch_down(self, touch):
        # Someone is here: the walk-away delay starts over, popup or not.
        if self._home_timeout_clock is not None:
            self._start_home_timeout()
        return super(ServiceScreen, self).on_touch_down(touch)

    def _leave(self):
        self._stop_home_timeout()
        if callable(self._back):
            # Shown outside the screen manager, by whoever knows how to put
            # back what was there.
            self._back()
            return
        screen, kwargs = self._back or (ScreenNames.START, {})
        self.app.transition_to(screen, **kwargs)

    def home_event(self, obj):
        Logger.info('ServiceScreen: home_event().')
        self._leave()

    def _home_timeout_event(self, dt):
        Logger.info('ServiceScreen: nobody here, closing.')
        self._leave()

    def on_keyboard_action(self):
        return False

    # --- the rows -------------------------------------------------------------

    def _update_clock(self, *args):
        self.lbl_clock.text = datetime.now().strftime(f'{self.app.DATE_FORMAT}   %H:%M')

    def _refresh(self, *args):
        """Ask how the booth is doing, off the UI thread: CUPS and the camera take their time."""
        if self._refreshing:
            return
        self._refreshing = True

        def ask():
            try:
                checks = self.app.get_health_report()
            except Exception as exc:
                Logger.error('ServiceScreen: could not read the state of the booth: %s', exc)
                checks = None
            Clock.schedule_once(lambda dt: self._show_report(checks), 0)

        threading.Thread(target=ask, name='photobooth-health', daemon=True).start()

    def _show_report(self, checks):
        self._refreshing = False
        for check in checks or ():
            row = self.rows.get(check.key)
            if row is not None:
                row.show(check.status, word_facts(check.facts), actions=check.actions)

    # --- popups ---------------------------------------------------------------

    def _open_popup(self, popup):
        self._close_popup()
        self.popup = popup
        self.add_widget(popup)

    def _close_popup(self):
        popup, self.popup = self.popup, None
        if popup is None:
            return
        # Whatever it left running: a held button, the camera's live image.
        release = getattr(popup, 'release', None)
        if release is not None:
            release()
        if popup.parent is not None:
            self.remove_widget(popup)

    # --- what the rows' buttons do --------------------------------------------

    def _say(self, row_key, text, outcome=None):
        """Put a note on a row; one that tells how an action went leaves by itself."""
        clock = self._note_clocks.pop(row_key, None)
        if clock is not None:
            Clock.unschedule(clock)
        row = self.rows[row_key]
        row.show_note(text, outcome)
        if outcome is not None:
            self._note_clocks[row_key] = Clock.schedule_once(lambda dt: row.clear_note(), self.NOTE_SECONDS)

    def _act(self, row_key, working, start, outcome):
        """Run one of the application's actions for a row, and say how it went.

        `start(on_done)` begins it; `outcome(ok, value)` words what on_done
        was given, as (text, went through).
        """
        row = self.rows[row_key]
        row.set_busy(True)
        self._say(row_key, working)

        def done(ok, value=None):
            row.set_busy(False)
            text, went_through = outcome(ok, value)
            self._say(row_key, text, health.OK if went_through else health.FAIL)
            self._refresh()

        start(done)

    def _confirm(self, name, on_confirm, color=CANCEL_COLOR):
        """Ask before an action that costs something: the words are under service.<name>."""
        self._open_popup(ChoicePopup(
            t(f'service.{name}.title'),
            t(f'service.{name}.message'),
            [
                (t(f'service.{name}.cancel'), STEPPER_COLOR, None),
                (t(f'service.{name}.confirm'), color, lambda popup: (self._close_popup(), on_confirm())),
            ],
            on_dismiss=self._close_popup,
        ))

    def test_photo_event(self, obj):
        Logger.info('ServiceScreen: test_photo_event().')
        self._open_popup(PhotoTestPopup(self.app, on_dismiss=self._close_popup))

    def reconnect_event(self, obj):
        Logger.info('ServiceScreen: reconnect_event().')

        def outcome(ok, reconnected):
            if not ok:
                return t('service.notes.reconnect_failed'), False
            if not reconnected:
                # The camera would not be let go of: the application restarts.
                return t('service.notes.reconnect_restarts'), False
            return t('service.notes.reconnected'), True

        self._act('camera', t('service.notes.reconnecting'), self.app.reconnect_camera, outcome)

    def retry_printer_event(self, obj):
        Logger.info('ServiceScreen: retry_printer_event().')
        self._act('printer', t('service.notes.retrying'), self.app.retry_printer,
                  lambda ok, value: (t('service.notes.retried' if ok else 'service.notes.retry_failed'), ok))

    def clear_queue_event(self, obj):
        Logger.info('ServiceScreen: clear_queue_event().')

        def outcome(ok, counts):
            if not ok:
                return t('service.notes.clear_failed'), False
            cancelled, refused = counts
            if refused:
                return t('service.notes.clear_refused', count=refused), False
            if cancelled == 1:
                return t('service.notes.cleared_one'), True
            return t('service.notes.cleared_many', count=cancelled), True

        self._confirm('clear_queue', lambda: self._act(
            'printer', t('service.notes.clearing'), self.app.clear_print_queue, outcome))

    def test_page_event(self, obj):
        Logger.info('ServiceScreen: test_page_event().')
        self._confirm('test_page', lambda: self._act(
            'printer', t('service.notes.sending_test_page'), self.app.print_test_page,
            lambda ok, value: (t('service.notes.test_page_sent' if ok else 'service.notes.test_page_failed'), ok),
        ), color=CONFIRM_COLOR)

    def test_lights_event(self, obj):
        Logger.info('ServiceScreen: test_lights_event().')
        self._act('lights', t('service.notes.testing_lights'), self.app.test_lights,
                  lambda ok, value: (t('service.notes.lights_tested' if ok else 'service.notes.lights_failed'), ok))

    def guest_qr_event(self, obj):
        Logger.info('ServiceScreen: guest_qr_event().')
        steps, title, hint = self._guest_invitation()
        self._open_popup(QRCodePopup(steps, on_dismiss=self._close_popup, title=title, hint=hint))

    def debug_wifi_event(self, obj):
        """Show the operator's own network: its name, its password, and the code that joins it."""
        Logger.info('ServiceScreen: debug_wifi_event().')
        row = self.rows['network']
        row.set_busy(True)
        self._say('network', t('service.notes.reading_wifi'))

        def done(ok, value=None):
            if self._refresh_clock is None:
                # The screen was left meanwhile: a password does not come up after that.
                return
            row.set_busy(False)
            if not ok:
                self._say('network', t('service.notes.wifi_unreadable'), health.FAIL)
                return
            row.clear_note()
            ssid, password = value
            steps, title, hint = self.app.get_debug_hotspot_invitation(ssid, password)
            self._open_popup(QRCodePopup(
                steps, on_dismiss=self._close_popup, title=title, hint=hint,
                details=(t('service.debug_wifi.name', name=ssid),
                         t('service.debug_wifi.password', password=password)),
            ))

        self.app.read_debug_hotspot(done)

    def log_event(self, obj):
        Logger.info('ServiceScreen: log_event().')
        self._open_popup(LogPopup(self.app.get_recent_problems(), on_dismiss=self._close_popup))

    def admin_qr_event(self, obj):
        Logger.info('ServiceScreen: admin_qr_event().')
        steps, title, hint = self._admin_invitation()
        self._open_popup(QRCodePopup(steps, on_dismiss=self._close_popup, title=title, hint=hint))

    def clock_event(self, obj):
        Logger.info('ServiceScreen: clock_event().')
        self._open_popup(ClockPopup(datetime.now(), on_set=self._set_clock, on_dismiss=self._close_popup))

    def _set_clock(self, moment):
        popup = self.popup
        popup.show_working(t('service.clock.working'))

        def done(result):
            if result.ok:
                if self.popup is popup:
                    self._close_popup()
                self._update_clock()
                self._refresh()
            else:
                popup.show_error(t(f'service.clock.failed.{result.reason}'))

        self.app.set_system_clock(moment, done)

    def restart_event(self, obj):
        Logger.info('ServiceScreen: restart_event().')
        self._open_popup(ChoicePopup(
            t('service.restart.title'),
            t('service.restart.message'),
            [
                (t('service.restart.cancel'), STEPPER_COLOR, None),
                (t('service.restart.confirm'), HOME_COLOR, lambda popup: self.app.request_restart()),
            ],
            on_dismiss=self._close_popup,
        ))

    def power_event(self, obj):
        Logger.info('ServiceScreen: power_event().')
        self._open_popup(ChoicePopup(
            t('service.power.title'),
            t('service.power.message'),
            [
                (t('service.power.cancel'), STEPPER_COLOR, None),
                (t('service.power.reboot'), HOME_COLOR, lambda popup: self._leave_the_machine(popup, 'reboot')),
                (t('service.power.off'), CANCEL_COLOR, lambda popup: self._leave_the_machine(popup, 'off')),
            ],
            on_dismiss=self._close_popup,
        ))

    def _leave_the_machine(self, popup, how):
        popup.show_working(t(f'service.power.working_{how}'))
        # The machine is going down: nothing to walk away from any more, and
        # the welcome screen must not come back for a few seconds first.
        self._stop_home_timeout()

        def done(result):
            if not result.ok:
                popup.show_error(t(f'service.power.failed.{result.reason}'))
                if self.popup is popup:
                    self._start_home_timeout()

        if how == 'reboot':
            self.app.reboot_machine(done)
        else:
            self.app.power_off_machine(done)
