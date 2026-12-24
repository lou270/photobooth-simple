"""Overlays shown on top of a screen: the sharing QR code, the question asked
before something is thrown away, and what the service screen asks or shows its
operator - a code, a date and time, a choice, the booth's latest errors, a
test photo."""

import calendar
import io
import math
import threading
import time
from datetime import datetime

from kivy.clock import Clock
from kivy.core.window import Window
from kivy.graphics import Color, Ellipse, Rectangle, RoundedRectangle
from kivy.logger import Logger
from kivy.uix.anchorlayout import AnchorLayout
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.gridlayout import GridLayout
from kivy.uix.image import Image
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.uix.widget import Widget
from kivy.core.image import Image as CoreImage
from kivy.utils import escape_markup, get_hex_from_color

from libs.i18n import t
from libs.kivywidgets import (
    icon_button_label, KivyCamera, make_icon_button, ResizeLabel, RoundedButton, short_side, window_size_registry,
)
from libs.screens.theme import (
    CANCEL_COLOR, CONFIRM_COLOR, HOME_COLOR, ICON_CANCEL, ICON_CONFIRM, ICON_DELETE, ICON_ERASE,
    ICON_MINUS, ICON_PLUS, ICON_TTF, SMALL_FONT, STATUS_WARN_COLOR, STEPPER_COLOR, wh_bind,
)


class QRCodePopup(FloatLayout):
    """Popup overlay to show QR code.

    What goes in the code is decided by the caller, not here: joining the WiFi
    and opening a page are different payloads, and whether a booth hands out
    the first depends on whether a guest network is configured. Codes are cached per
    payload rather than one at a time, because a booth may offer several and
    building one costs a visible fraction of a second on a Pi.
    """

    # Class-level caches, shared across instances and keyed by payload.
    _qr_texture_cache = {}
    _qr_png_cache = {}
    _qr_generating = set()

    @classmethod
    def preload(cls, payload):
        """Build the QR texture on the UI thread if async preload did not finish yet."""
        if payload in cls._qr_texture_cache:
            return

        png = cls._qr_png_cache.get(payload)
        if png is not None:
            started_at = time.monotonic()
            cls._cache_texture_from_png(payload, png)
            Logger.info('QRCodePopup: QR texture cached in %.2fs', time.monotonic() - started_at)
            return

        cls.preload_async(payload)

    @classmethod
    def preload_async(cls, payload):
        """Generate QR PNG in a worker, then create the Kivy texture on the UI thread."""
        if not payload or payload in cls._qr_texture_cache or payload in cls._qr_generating:
            return

        cls._qr_generating.add(payload)

        def generate_png():
            started_at = time.monotonic()
            try:
                png = cls._build_qr_png(payload)
            except Exception as exc:
                cls._qr_generating.discard(payload)
                Logger.error('QRCodePopup: QR async generation failed: %s', exc)
                return

            def cache_on_main(dt):
                cls._qr_png_cache[payload] = png
                cls._cache_texture_from_png(payload, png)
                cls._qr_generating.discard(payload)
                Logger.info('QRCodePopup: QR code generated and cached in %.2fs', time.monotonic() - started_at)

            Clock.schedule_once(cache_on_main, 0)

        threading.Thread(target=generate_png, name='photobooth-qr-preload', daemon=True).start()

    @classmethod
    def _build_qr_png(cls, payload):
        import qrcode

        qr = qrcode.QRCode(
            # fit=True picks the version: a URL does not fit in version 1, which
            # a WiFi payload does, and pinning it would raise on the longer one.
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=10,
            border=4,
        )
        qr.add_data(payload)
        qr.make(fit=True)

        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        return buf.getvalue()

    @classmethod
    def _cache_texture_from_png(cls, payload, png):
        buf = io.BytesIO(png)
        core_image = CoreImage(buf, ext='png')
        cls._qr_texture_cache[payload] = core_image.texture

    @classmethod
    def preload_steps(cls, steps):
        """Warm the cache for every code a popup is about to show."""
        for payload, _caption in steps:
            cls.preload_async(payload)

    # Zeros are slashed in it, and 1, l and I look nothing alike: it is for text
    # that gets copied by hand. Ships with Kivy.
    DETAIL_FONT = 'data/fonts/RobotoMono-Regular.ttf'
    # How often a code still being drawn is looked for.
    CODE_POLL_SECONDS = 0.1

    def __init__(self, steps, on_dismiss=None, title=None, hint='',
                 auto_dismiss_seconds=0, details=(), **kwargs):
        """`steps` is [(payload, caption), ...], shown side by side in order.

        Two of them is the normal case on a booth with a guest network set:
        joining the network and opening the page cannot be one code, and asking
        a guest to type an address in the dark is how a feature goes unused.

        `auto_dismiss_seconds` closes the popup on its own. Screens that time
        out on their own can leave it at zero; the welcome screen cannot, and
        an overlay that swallows every touch is a booth nobody else can use.

        `details` are lines written out under the codes, large enough to be
        copied by hand: a network's name and password, for a laptop.
        """
        super(QRCodePopup, self).__init__(**kwargs)
        self.on_dismiss = on_dismiss
        self.steps = list(steps)
        if title is None:
            title = t('popups.qr.default_title')
        self._close_scheduled = False
        self._auto_dismiss_seconds = auto_dismiss_seconds
        self._auto_dismiss_clock = None
        
        # Semi-transparent overlay
        with self.canvas.before:
            Color(0, 0, 0, 0.8)
            self.bg_rect = Rectangle(pos=self.pos, size=self.size)
        self.bind(pos=self._update_bg, size=self._update_bg)
        
        from kivy.graphics import RoundedRectangle

        # Card uses size_hint so it reflows automatically on Window resize, and
        # takes more of the width on a screen turned upright, where 60% of a
        # narrow side leaves the codes too small to scan comfortably.
        portrait = Window.height > Window.width
        self.card = BoxLayout(
            orientation='vertical',
            size_hint=(0.86 if portrait else 0.6, 0.85),
            pos_hint={'center_x': 0.5, 'center_y': 0.5},
            padding=short_side(0.03),
            spacing=short_side(0.015),
        )
        with self.card.canvas.before:
            Color(1, 1, 1, 1)
            self.card_rect = RoundedRectangle(pos=self.card.pos, size=self.card.size, radius=[short_side(0.022)])
        self.card.bind(pos=self._update_card, size=self._update_card)

        scan_label = ResizeLabel(
            text=title,
            size_hint=(1, 0.1),
            wh_fraction=0.055,
            bold=True,
            color=(0, 0, 0, 1),
            halign='center',
            valign='middle',
        )
        self.card.add_widget(scan_label)

        # The codes fill the remaining space, side by side and in order.
        self.qr_images = []
        # Side by side on a wide screen, stacked on a tall one: two codes in a
        # row of a portrait card end up small and swimming in empty space.
        codes_row = BoxLayout(
            orientation='vertical' if portrait else 'horizontal',
            size_hint=(1, 1),
            spacing=short_side(0.02),
        )
        for payload, caption in self.steps:
            column = BoxLayout(orientation='vertical')
            image = Image(size_hint=(1, 1), fit_mode='contain')
            column.add_widget(image)
            if caption:
                column.add_widget(ResizeLabel(
                    text=caption,
                    size_hint=(1, 0.16),
                    wh_fraction=0.022,
                    bold=True,
                    color=(0, 0, 0, 1),
                    halign='center',
                    valign='middle',
                ))
            codes_row.add_widget(column)
            self.qr_images.append((payload, image))
        self.card.add_widget(codes_row)

        for line in details:
            self.card.add_widget(ResizeLabel(
                text=line,
                size_hint=(1, 0.1),
                wh_fraction=0.04,
                font_name=self.DETAIL_FONT,
                color=(0, 0, 0, 1),
                halign='center',
                valign='middle',
            ))

        hint_label = ResizeLabel(
            text=hint,
            size_hint=(1, 0.08),
            wh_fraction=0.022,
            bold=True,
            color=(0, 0, 0, 1),
            halign='center',
            valign='middle',
        )
        self.card.add_widget(hint_label)

        btn_close = make_icon_button(
            ICON_CANCEL,
            size=0.10,
            pos_hint={'center_x': 0.5, 'center_y': 0.5},
            font=ICON_TTF,
            font_size_fraction=0.055,
            bgcolor=CANCEL_COLOR,
            on_release=self._close
        )
        # Wrap in a fixed-height anchor so the button doesn't stretch
        btn_container = AnchorLayout(
            size_hint=(1, 0.15),
            anchor_x='center',
            anchor_y='center',
        )
        btn_container.add_widget(btn_close)
        self.card.add_widget(btn_container)

        self.add_widget(self.card)
        self._generate_qr_code()
        self._arm_auto_dismiss()

    # --- closing on its own ----------------------------------------------

    def _arm_auto_dismiss(self):
        """Start, or restart, the delay after which the codes close themselves.

        Restarted by every touch: two scans and a phone joining a network take
        longer than any fixed delay should assume, and a touch is what says
        someone is still standing in front of the codes.
        """
        if not self._auto_dismiss_seconds:
            return
        self._cancel_auto_dismiss()
        self._auto_dismiss_clock = Clock.schedule_once(
            self._auto_dismiss_event, self._auto_dismiss_seconds)

    def _cancel_auto_dismiss(self):
        if self._auto_dismiss_clock is not None:
            Clock.unschedule(self._auto_dismiss_clock)
            self._auto_dismiss_clock = None

    def _auto_dismiss_event(self, dt):
        self._auto_dismiss_clock = None
        # Taken off the screen by whoever owns it while the delay ran.
        if self.parent is None:
            return
        Logger.info('QRCodePopup: closing on its own after %ss.', self._auto_dismiss_seconds)
        self._close(None)

    def on_touch_down(self, touch):
        """Nothing under an overlay ever sees a touch, wherever it lands.

        Passing on what the card returned was not enough: a tap that landed on
        the card but on none of its widgets — a code, a caption, the space
        around them — was reported unhandled and went through to the screen
        behind, where the welcome screen reads any touch as "start a session".
        Closing the codes started a photo session.
        """
        self._arm_auto_dismiss()
        super(QRCodePopup, self).on_touch_down(touch)
        return True

    def on_touch_move(self, touch):
        super(QRCodePopup, self).on_touch_move(touch)
        return True

    def on_touch_up(self, touch):
        super(QRCodePopup, self).on_touch_up(touch)
        return True
    
    def _update_bg(self, *args):
        self.bg_rect.pos = self.pos
        self.bg_rect.size = self.size
    
    def _update_card(self, instance, *args):
        self.card_rect.pos = instance.pos
        self.card_rect.size = instance.size
    
    def _generate_qr_code(self):
        """Fill every code this popup shows, from the cache where possible."""
        for payload, image in self.qr_images:
            QRCodePopup.preload(payload)
            texture = QRCodePopup._qr_texture_cache.get(payload)
            if texture is not None:
                image.texture = texture
                Logger.info('QRCodePopup: Using cached QR code')
        self._await_codes()

    def _await_codes(self):
        """Come back for the codes nobody preloaded, which are being drawn meanwhile."""
        if any(payload in QRCodePopup._qr_generating for payload, _image in self.qr_images):
            Clock.schedule_once(self._fill_late_codes, self.CODE_POLL_SECONDS)

    def _fill_late_codes(self, dt):
        if self.parent is None:
            return
        for payload, image in self.qr_images:
            if image.texture is None:
                image.texture = QRCodePopup._qr_texture_cache.get(payload)
        self._await_codes()
    
    def _close(self, obj):
        if self._close_scheduled:
            return
        self._close_scheduled = True
        self._cancel_auto_dismiss()
        if self.on_dismiss:
            Clock.schedule_once(lambda dt: self.on_dismiss(), 0)


class ConfirmPopup(FloatLayout):
    """The question asked before something is destroyed for good.

    Anyone can walk up to the booth, so an action that cannot be undone is never
    one tap away. The photo it is about to remove is shown inside the popup: on a
    wall of similar faces the thumbnail is what tells a guest whether the tap
    landed on their own photo or on the one next to it.
    """

    def __init__(self, title, message, on_confirm, on_dismiss=None,
                 image_source=None, icon=ICON_DELETE, **kwargs):
        super(ConfirmPopup, self).__init__(**kwargs)
        self.on_confirm = on_confirm
        self.on_dismiss = on_dismiss
        self._answered = False

        with self.canvas.before:
            Color(0, 0, 0, 0.8)
            self.bg_rect = Rectangle(pos=self.pos, size=self.size)
        self.bind(pos=self._update_bg, size=self._update_bg)

        from kivy.graphics import RoundedRectangle

        self.card = BoxLayout(
            orientation='vertical',
            size_hint=(0.72, 0.62),
            pos_hint={'center_x': 0.5, 'center_y': 0.5},
            padding=short_side(0.03),
            spacing=short_side(0.018),
        )
        with self.card.canvas.before:
            Color(1, 1, 1, 1)
            self.card_rect = RoundedRectangle(pos=self.card.pos, size=self.card.size, radius=[short_side(0.022)])
        self.card.bind(pos=self._update_card, size=self._update_card)

        if image_source:
            self.card.add_widget(Image(
                source=image_source,
                size_hint=(1, 0.38),
                fit_mode='contain',
            ))
        else:
            self.card.add_widget(ResizeLabel(
                text=icon,
                font_name=ICON_TTF,
                size_hint=(1, 0.38),
                wh_fraction=0.14,
                color=(0, 0, 0, 1),
                halign='center',
                valign='middle',
            ))

        self.card.add_widget(ResizeLabel(
            text=title,
            size_hint=(1, 0.16),
            wh_fraction=0.05,
            bold=True,
            color=(0, 0, 0, 1),
            halign='center',
            valign='middle',
        ))

        message_label = Label(
            text=message,
            size_hint=(1, 0.24),
            font_size=SMALL_FONT(),
            color=(0, 0, 0, 1),
            halign='center',
            valign='middle',
        )
        wh_bind(message_label, 'font_size', SMALL_FONT)
        message_label.bind(size=message_label.setter('text_size'))
        self.card.add_widget(message_label)

        buttons = BoxLayout(
            orientation='horizontal',
            size_hint=(1, 0.22),
            spacing=short_side(0.02),
        )
        # Cancel sits first, under the thumb that is already moving away.
        buttons.add_widget(self._button_container(make_icon_button(
            ICON_CANCEL,
            size=0.11,
            pos_hint={'center_x': 0.5, 'center_y': 0.5},
            font=ICON_TTF,
            font_size_fraction=0.055,
            bgcolor=CANCEL_COLOR,
            on_release=self._cancel,
        )))
        buttons.add_widget(self._button_container(make_icon_button(
            ICON_CONFIRM,
            size=0.11,
            pos_hint={'center_x': 0.5, 'center_y': 0.5},
            font=ICON_TTF,
            font_size_fraction=0.055,
            bgcolor=CONFIRM_COLOR,
            on_release=self._confirm,
        )))
        self.card.add_widget(buttons)

        self.add_widget(self.card)

    @staticmethod
    def _button_container(button):
        container = AnchorLayout(anchor_x='center', anchor_y='center')
        container.add_widget(button)
        return container

    def on_touch_down(self, touch):
        """Swallow every touch, including one on the card that hits no widget.

        Reporting those as unhandled sent them on to the wall of photos behind,
        where the card under the question would have been picked for printing.
        """
        super(ConfirmPopup, self).on_touch_down(touch)
        return True

    def on_touch_move(self, touch):
        super(ConfirmPopup, self).on_touch_move(touch)
        return True

    def on_touch_up(self, touch):
        super(ConfirmPopup, self).on_touch_up(touch)
        return True

    def _update_bg(self, *args):
        self.bg_rect.pos = self.pos
        self.bg_rect.size = self.size

    def _update_card(self, instance, *args):
        self.card_rect.pos = instance.pos
        self.card_rect.size = instance.size

    def _answer(self, obj, confirmed):
        # Both buttons close the popup, so a double tap must not delete twice.
        if self._answered:
            return
        self._answered = True
        if confirmed and self.on_confirm:
            Clock.schedule_once(lambda dt: self.on_confirm(), 0)
        if self.on_dismiss:
            Clock.schedule_once(lambda dt: self.on_dismiss(), 0)

    def _cancel(self, obj):
        self._answer(obj, False)

    def _confirm(self, obj):
        self._answer(obj, True)


# --- what the service screen asks ---------------------------------------------

# The lettering on a white card.
CARD_TEXT_COLOR = (0.1, 0.1, 0.1, 1)
CARD_HINT_COLOR = (0.42, 0.42, 0.42, 1)
CARD_ERROR_COLOR = (0.66, 0.16, 0.13, 1)


def card_font():
    return short_side(0.034)


def card_title_font():
    return short_side(0.048)


def make_text_button(text, color, on_release, font=SMALL_FONT):
    """A rounded button that says what it does, for actions an icon cannot name."""
    button = RoundedButton(
        text=text,
        background_color=color,
        font_size=font(),
        bold=True,
        halign='center',
        valign='middle',
    )
    wh_bind(button, 'font_size', font)
    button.bind(size=button.setter('text_size'))
    button.bind(on_release=on_release)
    return button


def card_label(text='', font=card_font, color=CARD_TEXT_COLOR, bold=False, **kwargs):
    """Text on a card, wrapped to the width it is given."""
    label = Label(text=text, font_size=font(), color=color, bold=bold,
                  halign='center', valign='middle', **kwargs)
    wh_bind(label, 'font_size', font)
    label.bind(size=label.setter('text_size'))
    return label


class Overlay(FloatLayout):
    """Something drawn over the whole screen, taking every touch while it is up.

    `auto_dismiss_seconds` closes it on its own, for the screen that never
    leaves by itself: see QRCodePopup, whose reasons are the same.
    """

    VEIL_COLOR = (0, 0, 0, 0.8)

    def __init__(self, on_dismiss=None, auto_dismiss_seconds=0, **kwargs):
        super(Overlay, self).__init__(**kwargs)
        self.on_dismiss = on_dismiss
        self._closed = False
        self._auto_dismiss_seconds = auto_dismiss_seconds
        self._auto_dismiss_clock = None

        with self.canvas.before:
            Color(*self.VEIL_COLOR)
            self._veil = Rectangle(pos=self.pos, size=self.size)
        self.bind(pos=self._update_veil, size=self._update_veil)
        self._arm_auto_dismiss()

    def _update_veil(self, *args):
        self._veil.pos = self.pos
        self._veil.size = self.size

    # --- closing --------------------------------------------------------------

    def close(self, *args):
        """Ask whoever put the overlay up to take it down, once."""
        if self._closed:
            return
        self._closed = True
        self._cancel_auto_dismiss()
        if self.on_dismiss:
            Clock.schedule_once(lambda dt: self.on_dismiss(), 0)

    def _arm_auto_dismiss(self):
        if not self._auto_dismiss_seconds:
            return
        self._cancel_auto_dismiss()
        self._auto_dismiss_clock = Clock.schedule_once(self._auto_dismiss_event, self._auto_dismiss_seconds)

    def _cancel_auto_dismiss(self):
        if self._auto_dismiss_clock is not None:
            Clock.unschedule(self._auto_dismiss_clock)
            self._auto_dismiss_clock = None

    def _auto_dismiss_event(self, dt):
        self._auto_dismiss_clock = None
        if self.parent is not None:
            self.close()

    def release(self):
        """Stop whatever the overlay left running. Called by the screen taking it
        down, which may be leaving without the overlay having been closed."""
        self._cancel_auto_dismiss()

    # --- touches --------------------------------------------------------------

    def on_touch_down(self, touch):
        """Nothing under the overlay sees a touch: see QRCodePopup.on_touch_down."""
        self._arm_auto_dismiss()
        super(Overlay, self).on_touch_down(touch)
        return True

    def on_touch_move(self, touch):
        super(Overlay, self).on_touch_move(touch)
        return True

    def on_touch_up(self, touch):
        super(Overlay, self).on_touch_up(touch)
        return True


class CardPopup(Overlay):
    """A white card over the darkened screen.

    The card is measured against the short side, like everything else, and
    never wider or taller than the window: the same card fits a panel lying
    flat and one stood upright.
    """

    # Fractions of the short side.
    CARD_SIZE = (1.0, 0.7)

    def __init__(self, **kwargs):
        super(CardPopup, self).__init__(**kwargs)

        self.card = BoxLayout(
            orientation='vertical',
            size_hint=(None, None),
            pos_hint={'center_x': 0.5, 'center_y': 0.5},
            padding=short_side(0.035),
            spacing=short_side(0.018),
        )
        with self.card.canvas.before:
            Color(1, 1, 1, 1)
            self._plate = RoundedRectangle(pos=self.card.pos, size=self.card.size, radius=[short_side(0.022)])
        self.card.bind(pos=self._update_plate, size=self._update_plate)
        self._size_card()
        window_size_registry.add(self, lambda popup: popup._size_card())
        self.add_widget(self.card)

    def _size_card(self):
        width, height = self.CARD_SIZE
        self.card.size = (min(short_side(width), Window.width * 0.94),
                          min(short_side(height), Window.height * 0.94))

    def _update_plate(self, *args):
        self._plate.pos = self.card.pos
        self._plate.size = self.card.size


class ChoicePopup(CardPopup):
    """A question, and the answers as buttons that say what they do.

    ConfirmPopup asks with a tick and a cross, which is enough for "delete this
    photo?". Switching the booth off, starting it again or leaving it alone are
    three answers, and none of them is a tick.

    `choices` is [(text, colour, on_choose)], drawn left to right; an answer
    whose on_choose is None only closes the question. An answer that takes time
    calls show_working(), then show_error() if it did not go through.
    """

    CARD_SIZE = (1.15, 0.6)

    def __init__(self, title, message, choices, **kwargs):
        super(ChoicePopup, self).__init__(**kwargs)

        self.card.add_widget(card_label(title, font=card_title_font, bold=True, size_hint=(1, 0.22)))
        self.message = card_label(message, color=CARD_HINT_COLOR, size_hint=(1, 0.3))
        self.card.add_widget(self.message)
        self.status = card_label('', size_hint=(1, 0.2))
        self.card.add_widget(self.status)

        self.buttons = []
        row = BoxLayout(orientation='horizontal', size_hint=(1, 0.28), spacing=short_side(0.025))
        for text, color, on_choose in choices:
            button = make_text_button(text, color, lambda obj, on_choose=on_choose: self._choose(on_choose))
            self.buttons.append(button)
            row.add_widget(button)
        self.card.add_widget(row)

    def _choose(self, on_choose):
        if on_choose is None:
            self.close()
        else:
            on_choose(self)

    def show_working(self, text):
        """Say what is being done, and take no further answer meanwhile."""
        self.status.color = CARD_TEXT_COLOR
        self.status.text = text
        for button in self.buttons:
            button.disabled = True

    def show_error(self, text):
        self.status.color = CARD_ERROR_COLOR
        self.status.text = text
        for button in self.buttons:
            button.disabled = False


class PinDots(Widget):
    """One dot per digit typed, and nothing to say how many are expected."""

    def __init__(self, slots, **kwargs):
        super(PinDots, self).__init__(**kwargs)
        self.slots = slots
        self.filled = 0
        self.bind(pos=self._draw, size=self._draw)

    def set_filled(self, count):
        self.filled = count
        self._draw()

    def _draw(self, *args):
        self.canvas.clear()
        dot = min(self.height * 0.5, short_side(0.03))
        step = dot * 2.1
        left = self.x + (self.width - (self.slots - 1) * step - dot) / 2.0
        bottom = self.y + (self.height - dot) / 2.0
        with self.canvas:
            for index in range(self.slots):
                Color(*(CARD_TEXT_COLOR if index < self.filled else (0, 0, 0, 0.12)))
                Ellipse(pos=(left + index * step, bottom), size=(dot, dot))


class PinPopup(CardPopup):
    """The keypad asked before the service screen opens.

    A keypad because the booth has no keyboard, and digits only for the same
    reason. `check(digits)` is the application's: it returns (accepted, seconds
    to wait), and is where wrong tries are counted, so closing the keypad and
    opening it again does not give them back.

    `usable` is False when config.ini holds a code no keypad can type: the
    keypad then says so rather than refuse every code without a reason.
    """

    CARD_SIZE = (0.62, 0.94)
    MAX_DIGITS = 8
    KEY_SIZE = 0.115

    def __init__(self, check, on_accepted, usable=True, **kwargs):
        super(PinPopup, self).__init__(**kwargs)
        self._check = check
        self._on_accepted = on_accepted
        self._usable = usable
        self._digits = ''
        self.card.spacing = short_side(0.01)

        self.card.add_widget(card_label(t('service.pin.title'), font=card_title_font, bold=True,
                                        size_hint=(1, None), height=short_side(0.07)))
        self.dots = PinDots(self.MAX_DIGITS, size_hint=(1, None), height=short_side(0.05))
        self.card.add_widget(self.dots)
        self.message = card_label('', font=lambda: short_side(0.028), color=CARD_ERROR_COLOR,
                                  size_hint=(1, None), height=short_side(0.075))
        self.card.add_widget(self.message)

        self.keys = GridLayout(cols=3, size_hint=(None, None), spacing=short_side(0.016))
        self.keys.bind(minimum_size=self.keys.setter('size'))
        for digit in '123456789':
            self.keys.add_widget(self._key(digit, STEPPER_COLOR, lambda obj, digit=digit: self._press(digit)))
        self.keys.add_widget(self._key(ICON_ERASE, HOME_COLOR, self._erase, icon=True))
        self.keys.add_widget(self._key('0', STEPPER_COLOR, lambda obj: self._press('0')))
        self.keys.add_widget(self._key(ICON_CONFIRM, CONFIRM_COLOR, self._submit, icon=True))

        keypad = AnchorLayout(anchor_x='center', anchor_y='center')
        keypad.add_widget(self.keys)
        self.card.add_widget(keypad)

        close_row = AnchorLayout(anchor_x='center', anchor_y='center', size_hint=(1, None), height=short_side(0.085))
        close_row.add_widget(make_icon_button(
            ICON_CANCEL,
            size=0.075,
            font=ICON_TTF,
            font_size_fraction=0.04,
            bgcolor=CANCEL_COLOR,
            on_release=self.close,
        ))
        self.card.add_widget(close_row)

        if not usable:
            self.message.text = t('service.pin.invalid')

    def _key(self, text, color, on_release, icon=False):
        return make_icon_button(
            text,
            size=self.KEY_SIZE,
            font=ICON_TTF if icon else 'Roboto',
            font_size_fraction=0.055,
            bgcolor=color,
            on_release=on_release,
        )

    def _press(self, digit):
        if not self._usable or len(self._digits) >= self.MAX_DIGITS:
            return
        self._digits += digit
        self.message.text = ''
        self.dots.set_filled(len(self._digits))

    def _erase(self, obj=None):
        if not self._usable:
            return
        self._digits = self._digits[:-1]
        self.dots.set_filled(len(self._digits))

    def _submit(self, obj=None):
        if not self._usable or not self._digits:
            return
        accepted, wait = self._check(self._digits)
        self._digits = ''
        self.dots.set_filled(0)
        if accepted:
            self._cancel_auto_dismiss()
            self._on_accepted()
        elif wait:
            self.message.text = t('service.pin.locked', minutes=max(1, math.ceil(wait / 60.0)))
        else:
            self.message.text = t('service.pin.wrong')


class ClockPopup(CardPopup):
    """The date and the time, each part between a plus and a minus.

    Five numbers and ten buttons, because there is no keyboard to type a date
    on. A button held keeps stepping: fifty-nine taps to reach the right minute
    is how a clock stays wrong.

    `on_set(moment)` is given the datetime chosen, seconds at zero. Setting the
    host's clock takes a moment and can be refused: the caller answers with
    show_working(), then closes the popup or calls show_error().
    """

    CARD_SIZE = (1.3, 0.86)
    FIELDS = ('day', 'month', 'year', 'hour', 'minute')
    YEARS = (2024, 2099)
    # A hold starts repeating after the first delay, then at the second pace.
    REPEAT_DELAY_SECONDS = 0.45
    REPEAT_INTERVAL_SECONDS = 0.09
    STEP_SIZE = 0.095

    def __init__(self, moment, on_set, **kwargs):
        super(ClockPopup, self).__init__(**kwargs)
        self._on_set = on_set
        self._repeat_clock = None
        self.values = {
            'day': moment.day, 'month': moment.month, 'year': min(self.YEARS[1], max(self.YEARS[0], moment.year)),
            'hour': moment.hour, 'minute': moment.minute,
        }
        self.value_labels = {}
        self.step_buttons = []

        self.card.add_widget(card_label(t('service.clock.title'), font=card_title_font, bold=True,
                                        size_hint=(1, None), height=short_side(0.07)))

        wheels = BoxLayout(orientation='horizontal', spacing=short_side(0.012))
        for field in self.FIELDS:
            if field == 'hour':
                # Air between the date and the time: five numbers in a row
                # read as one long one.
                wheels.add_widget(Widget(size_hint=(0.25, 1)))
            wheel = self._wheel(field)
            # Four digits where the others have two.
            wheel.size_hint_x = 1.45 if field == 'year' else 1
            wheels.add_widget(wheel)
        self.card.add_widget(wheels)

        self.status = card_label('', font=lambda: short_side(0.028), size_hint=(1, None), height=short_side(0.07))
        self.card.add_widget(self.status)

        actions = BoxLayout(orientation='horizontal', size_hint=(1, None), height=short_side(0.1),
                            spacing=short_side(0.025))
        self.btn_cancel = make_text_button(t('service.clock.cancel'), STEPPER_COLOR, self.close)
        self.btn_set = make_text_button(t('service.clock.set'), CONFIRM_COLOR, self._set)
        actions.add_widget(self.btn_cancel)
        actions.add_widget(self.btn_set)
        self.card.add_widget(actions)
        self._show_values()

    def _wheel(self, field):
        wheel = BoxLayout(orientation='vertical', spacing=short_side(0.008))
        wheel.add_widget(card_label(t(f'service.clock.{field}'), font=lambda: short_side(0.026),
                                    color=CARD_HINT_COLOR, size_hint=(1, 0.16)))
        wheel.add_widget(self._step_button(field, +1, ICON_PLUS))
        # A plain label, not card_label: a number is never broken over two
        # lines, however narrow the card gets on a panel stood upright.
        value = Label(text='', font_size=short_side(0.075), bold=True, color=CARD_TEXT_COLOR, size_hint=(1, 0.3))
        wh_bind(value, 'font_size', lambda: short_side(0.075))
        self.value_labels[field] = value
        wheel.add_widget(value)
        wheel.add_widget(self._step_button(field, -1, ICON_MINUS))
        return wheel

    def _step_button(self, field, step, icon):
        button = make_icon_button(
            icon,
            size=self.STEP_SIZE,
            pos_hint={'center_x': 0.5, 'center_y': 0.5},
            font=ICON_TTF,
            font_size_fraction=0.045,
            bgcolor=STEPPER_COLOR,
            on_release=self._stop_repeat,
        )
        # On the press, not the release: a held button has to start somewhere.
        icon_button_label(button).bind(on_press=lambda obj: self._start_repeat(field, step))
        self.step_buttons.append(button)
        holder = AnchorLayout(anchor_x='center', anchor_y='center', size_hint=(1, 0.27))
        holder.add_widget(button)
        return holder

    # --- stepping -------------------------------------------------------------

    def _start_repeat(self, field, step):
        self._stop_repeat()
        self.step(field, step)

        def repeat(dt):
            self.step(field, step)

        def begin(dt):
            self._repeat_clock = Clock.schedule_interval(repeat, self.REPEAT_INTERVAL_SECONDS)

        self._repeat_clock = Clock.schedule_once(begin, self.REPEAT_DELAY_SECONDS)

    def _stop_repeat(self, *args):
        if self._repeat_clock is not None:
            Clock.unschedule(self._repeat_clock)
            self._repeat_clock = None

    def step(self, field, step):
        """Move one part by one, going round at its ends; the year stops at them."""
        values = self.values
        if field == 'year':
            values['year'] = min(self.YEARS[1], max(self.YEARS[0], values['year'] + step))
        elif field == 'month':
            values['month'] = (values['month'] - 1 + step) % 12 + 1
        elif field == 'day':
            values['day'] = (values['day'] - 1 + step) % self._days_in_month() + 1
        elif field == 'hour':
            values['hour'] = (values['hour'] + step) % 24
        else:
            values['minute'] = (values['minute'] + step) % 60
        # The 31st does not follow into a month of thirty days.
        values['day'] = min(values['day'], self._days_in_month())
        self.status.text = ''
        self._show_values()

    def _days_in_month(self):
        return calendar.monthrange(self.values['year'], self.values['month'])[1]

    def _show_values(self):
        for field, label in self.value_labels.items():
            label.text = str(self.values[field]) if field == 'year' else f'{self.values[field]:02d}'

    def chosen(self):
        values = self.values
        return datetime(values['year'], values['month'], values['day'], values['hour'], values['minute'])

    # --- setting --------------------------------------------------------------

    def _set(self, obj=None):
        self._on_set(self.chosen())

    def close(self, *args):
        self._stop_repeat()
        super(ClockPopup, self).close()

    def release(self):
        self._stop_repeat()
        super(ClockPopup, self).release()

    def _set_enabled(self, enabled):
        for button in (self.btn_cancel, self.btn_set):
            button.disabled = not enabled
        for button in self.step_buttons:
            icon_button_label(button).disabled = not enabled

    def show_working(self, text):
        self._stop_repeat()
        self.status.color = CARD_TEXT_COLOR
        self.status.text = text
        self._set_enabled(False)

    def show_error(self, text):
        self.status.color = CARD_ERROR_COLOR
        self.status.text = text
        self._set_enabled(True)


class LogPopup(CardPopup):
    """The booth's latest warnings and errors, newest first, each with its time.

    `entries` are libs/problem_log.py's: (time, level, text). What went wrong
    is read where it went wrong, by someone with no laptop; the whole log
    stays under /admin/logs.
    """

    # Tall on a panel stood upright: a list is worth every line it can show.
    CARD_SIZE = (1.62, 1.5)
    ERROR_LEVELS = ('ERROR', 'CRITICAL')

    def __init__(self, entries, **kwargs):
        super(LogPopup, self).__init__(**kwargs)
        self.card.spacing = short_side(0.01)
        self.card.add_widget(card_label(t('service.log.title'), font=card_title_font, bold=True,
                                        size_hint=(1, None), height=short_side(0.06)))
        self.card.add_widget(card_label(t('service.log.subtitle'), font=self.line_font, color=CARD_HINT_COLOR,
                                        size_hint=(1, None), height=short_side(0.05)))

        self.lines = []
        if entries:
            self.card.add_widget(self._list(entries))
        else:
            self.card.add_widget(card_label(t('service.log.empty'), color=CARD_HINT_COLOR))

        actions = AnchorLayout(anchor_x='center', anchor_y='center', size_hint=(1, None), height=short_side(0.095))
        close = make_text_button(t('service.log.close'), STEPPER_COLOR, self.close)
        close.size_hint = (None, 1)
        close.width = short_side(0.36)
        wh_bind(close, 'width', lambda: short_side(0.36))
        actions.add_widget(close)
        self.card.add_widget(actions)

    @staticmethod
    def line_font():
        return short_side(0.027)

    def _list(self, entries):
        column = GridLayout(cols=1, size_hint_y=None, spacing=short_side(0.012),
                            padding=(0, short_side(0.006), short_side(0.02), short_side(0.006)))
        column.bind(minimum_height=column.setter('height'))
        time_color = get_hex_from_color(CARD_HINT_COLOR)
        for entry in entries:
            is_error = entry.level in self.ERROR_LEVELS
            moment = datetime.fromtimestamp(entry.time).strftime('%H:%M:%S')
            line = Label(
                text=f'[color={time_color}]{moment}[/color]   {escape_markup(entry.text)}',
                markup=True,
                font_size=self.line_font(),
                color=CARD_ERROR_COLOR if is_error else CARD_TEXT_COLOR,
                halign='left',
                valign='top',
                size_hint_y=None,
            )
            wh_bind(line, 'font_size', self.line_font)
            # As tall as its words once wrapped to the card's width.
            line.bind(width=lambda label, width: setattr(label, 'text_size', (width, None)),
                      texture_size=lambda label, size: setattr(label, 'height', size[1]))
            self.lines.append(line)
            column.add_widget(line)

        scroll = ScrollView(do_scroll_x=False, bar_width=short_side(0.008), scroll_type=['bars', 'content'],
                            bar_color=(0, 0, 0, 0.45), bar_inactive_color=(0, 0, 0, 0.2))
        scroll.add_widget(column)
        return scroll


class PhotoTestPopup(Overlay):
    """The camera's live image over the whole screen, and a photo taken on demand.

    How an operator checks the framing and the exposure without walking a
    session through: nothing here is saved among the guests' photos. The
    application takes the photo (`app.take_test_photo`), under the same
    timeout as a guest's and with the same lights.
    """

    # Opaque: a photo is judged against black, not against the screen behind.
    VEIL_COLOR = (0.04, 0.05, 0.06, 1)
    BAR_HEIGHT = 0.15

    def __init__(self, app, **kwargs):
        super(PhotoTestPopup, self).__init__(**kwargs)
        self.app = app
        self.state = None
        self._released = False

        self.stage = AnchorLayout(anchor_x='center', anchor_y='center', size_hint=(None, None))
        self.add_widget(self.stage)
        self.camera = KivyCamera(app=app, fps=app.devices.get_preview_fps(), fit_mode='contain')
        self.photo = Image(fit_mode='contain', nocache=True)

        self.status = Label(halign='left', valign='middle', size_hint=(None, None), color=(1, 1, 1, 0.82),
                            font_size=card_font())
        wh_bind(self.status, 'font_size', card_font)
        self.add_widget(self.status)

        self.btn_close = make_text_button(t('service.test_photo.close'), STEPPER_COLOR, self.close)
        self.btn_shoot = make_text_button(t('service.test_photo.shoot'), CONFIRM_COLOR, self._shoot_or_resume)
        for button in (self.btn_close, self.btn_shoot):
            button.size_hint = (None, None)
            self.add_widget(button)

        self.bind(pos=self._layout, size=self._layout)
        window_size_registry.add(self, lambda popup: popup._layout())
        self._show_preview()

    def _layout(self, *args):
        width, height = self.size
        if not width or not height:
            return
        margin = short_side(0.03)
        button_height = short_side(0.095)
        row = short_side(self.BAR_HEIGHT)
        # On a panel stood upright the words go above the buttons: beside
        # them, there is room for three of them a line.
        stacked = width < short_side(1.4)
        bar = row + (short_side(0.09) if stacked else 0)
        self.stage.pos = (self.x, self.y + bar)
        self.stage.size = (width, height - bar)

        y = self.y + (row - button_height) / 2.0
        right = self.right - margin
        for button, button_width in ((self.btn_shoot, short_side(0.36)), (self.btn_close, short_side(0.26))):
            button.size = (button_width, button_height)
            button.pos = (right - button_width, y)
            right = button.x - short_side(0.02)
        if stacked:
            self.status.pos = (self.x + margin, self.y + row - short_side(0.01))
            self.status.size = (width - 2 * margin, bar - row)
        else:
            self.status.pos = (self.x + margin, self.y)
            self.status.size = (max(1, right - self.x - margin), bar)
        self.status.text_size = self.status.size

    def _stage(self, widget):
        """Show the live image or the photo taken, whichever `widget` is."""
        for other in (self.camera, self.photo):
            if other is not widget and other.parent is not None:
                self.stage.remove_widget(other)
        if widget.parent is None:
            self.stage.add_widget(widget)

    def _say(self, text, problem=False):
        self.status.text = text
        self.status.color = STATUS_WARN_COLOR if problem else (1, 1, 1, 0.82)

    def _set_busy(self, busy):
        self.btn_shoot.disabled = busy
        self.btn_close.disabled = busy

    def _show_preview(self):
        self.state = 'preview'
        self._stage(self.camera)
        self.app.wake_camera_preview()
        self.camera.start(self.app.get_format_aspect_ratio(0, 0))
        self.btn_shoot.text = t('service.test_photo.shoot')
        self._say(t('service.test_photo.preview'))
        self._set_busy(False)

    def _shoot_or_resume(self, obj=None):
        if self.state == 'preview':
            self._shoot()
        elif self.state in ('photo', 'failed'):
            self._show_preview()

    def _shoot(self):
        self.state = 'shooting'
        self._say(t('service.test_photo.shooting'))
        self._set_busy(True)
        self.app.take_test_photo(self._photo_taken)

    def _photo_taken(self, path):
        if self._released:
            return
        self.camera.stop()
        self._set_busy(False)
        self.btn_shoot.text = t('service.test_photo.again')
        if path is None:
            self.state = 'failed'
            self._say(t('service.test_photo.failed'), problem=True)
            return
        self.state = 'photo'
        self.photo.source = path
        # The same file every time: without this the first photo is the one
        # shown for every one after it.
        self.photo.reload()
        self._stage(self.photo)
        self._say(t('service.test_photo.taken', time=datetime.now().strftime('%H:%M:%S')))

    def close(self, *args):
        # Not while the camera is taking the photo: the buttons are off, and
        # the application is about to answer.
        if self.state == 'shooting':
            return
        super(PhotoTestPopup, self).close()

    def release(self):
        self._released = True
        self.camera.stop()
        super(PhotoTestPopup, self).release()
