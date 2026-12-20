"""Choosing a print format before the first shot."""

from kivy.core.window import Window
from kivy.graphics import Color
from kivy.logger import Logger
from kivy.uix.anchorlayout import AnchorLayout
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.image import Image
from kivy.uix.label import Label

from libs.i18n import t
from libs.kivywidgets import FeedbackButtonBehavior, hex_to_rgba, make_icon_button, ResizeLabel, short_side
from libs.screens.names import ScreenNames
from libs.screens.theme import (
    BORDER_THINKNESS, HOME_COLOR, HOME_PROGRESS_COLOR, ICON_HOME, ICON_TTF,
    SMALL_FONT, Timing, wh_bind,
)
from libs.screens.base import ColorScreen, HomeTimeoutMixin


class SelectFormatScreen(HomeTimeoutMixin, ColorScreen):
    """
    +---------------------+
    | [home]              |
    |  [card] [card] [ca|  <- one row, swiped sideways
    +---------------------+

    The cards always have the same size, taken from the screen's height and
    not from how many templates there are: adding a template adds a card to
    the slider instead of shrinking all the others. When they do not all fit,
    the last visible card is cut by the screen edge, which tells a guest there
    is more to see by swiping.
    """

    HOME_TIMEOUT_SECONDS = Timing('select_format_home')

    # The band the home button lives in. Kept out of the cards' reach: a guest
    # who touched the booth by mistake used to have no way out of this screen,
    # and a way out that overlaps the first card is not one.
    HOME_BAR_FRACTION = 0.16

    # Card width cap as a window fraction. On an upright screen the height
    # alone would make a card as wide as the screen: capped, the next card
    # peeks in from the edge and the slider shows it can be swiped.
    MAX_CARD_WIDTH_FRACTION = 0.72

    def __init__(self, app, **kwargs):
        Logger.info('SelectFormatScreen: __init__().')
        super(SelectFormatScreen, self).__init__(**kwargs)
        self.app = app
        self._init_home_timeout()

        # The slider: a single row of cards in a horizontal scroll view.
        from kivy.uix.gridlayout import GridLayout
        from kivy.uix.scrollview import ScrollView

        self.scroll_view = ScrollView(
            size_hint=(1, 1 - self.HOME_BAR_FRACTION),
            pos_hint={'x': 0, 'y': 0},
            do_scroll_x=True,
            do_scroll_y=False,
            bar_width=short_side(0.008),
            bar_color=(1, 1, 1, 0.6),
            bar_inactive_color=(1, 1, 1, 0.25),
            scroll_type=['content'],
        )

        self.cards_grid = GridLayout(
            rows=1,
            spacing=short_side(0.033),
            padding=short_side(0.022),
            size_hint=(None, None),
        )
        self.cards_grid.bind(minimum_height=self.cards_grid.setter('height'))
        self.cards_grid.bind(minimum_width=self.cards_grid.setter('width'))

        # The container is as wide as the row, or as the screen when the row is
        # narrower, so a few cards stay centred. Filling the viewport instead
        # (the default) made it never wider than the scroll view, which then
        # had nothing to scroll.
        grid_container = AnchorLayout(
            anchor_x='center',
            anchor_y='center',
            size_hint=(None, 1),
        )

        def fit_container(*_args):
            grid_container.width = max(self.scroll_view.width, self.cards_grid.width)

        self.scroll_view.bind(width=fit_container)
        self.cards_grid.bind(width=fit_container)
        grid_container.add_widget(self.cards_grid)
        self.scroll_view.add_widget(grid_container)

        # A guest browsing the slider is not a guest who walked away.
        self.scroll_view.bind(scroll_x=self._on_slide)

        self.format_cards = []
        self._build_cards()

        self.add_widget(self.scroll_view)

        self.btn_home = make_icon_button(
            ICON_HOME,
            size=0.12,
            pos_hint={'x': 0.03, 'top': 0.97},
            font=ICON_TTF,
            font_size_fraction=0.06,
            bgcolor=HOME_COLOR,
            progress=True,
            progress_color=HOME_PROGRESS_COLOR,
            progress_line_width_fraction=0.028,
            on_release=self.home_event,
        )
        self.add_widget(self.btn_home)

        # Bind to window resize events
        Window.bind(on_resize=self._on_window_resize)
        
        # Initial card size calculation
        self._update_card_sizes()

    def _build_cards(self):
        # All of them. The slider scrolls past what fits, so a fourth template
        # is reachable rather than silently missing.
        for format_idx in range(len(self.app.print_formats)):
            card = self._create_format_card(format_idx)
            self.cards_grid.add_widget(card)
            self.format_cards.append(card)

    def rebuild_cards(self):
        """Show the app's current templates, after the editor changed them."""
        self.cards_grid.clear_widgets()
        self.format_cards = []
        self._build_cards()
        self._update_card_sizes()

    def _calculate_card_size(self):
        """Card size for the slider: as tall as the band below the home button.

        Depends on the window only, never on the number of templates, so every
        card keeps the same size however many there are. Returns
        (width, height, cols), cols being the number of cards in the row.
        """
        padding = short_side(0.022)
        border = 2 * BORDER_THINKNESS

        # Height first (aspect ratio 1:1.5), then the width cap that keeps the
        # next card peeking in on an upright screen.
        card_height = Window.height * (1 - self.HOME_BAR_FRACTION) - (2 * padding) - border
        card_width = card_height / 1.5
        max_width = Window.width * self.MAX_CARD_WIDTH_FRACTION
        if card_width > max_width:
            card_width = max_width
            card_height = card_width * 1.5

        return (card_width, card_height, max(1, len(self.format_cards)))

    def _update_card_sizes(self):
        """Update all card sizes based on current window size."""
        card_width, card_height, _cols = self._calculate_card_size()

        self.cards_grid.rows = 1
        self.cards_grid.spacing = short_side(0.033)
        self.cards_grid.row_default_height = card_height
        self.cards_grid.row_force_default = True

        for card in self.format_cards:
            card.size = (card_width, card_height)

    def _on_slide(self, _instance, _value):
        # Only while the countdown runs, i.e. while the screen is shown.
        if self._home_timeout_clock is not None:
            self._start_home_timeout()

    def _on_window_resize(self, instance, width, height):
        """Handle window resize events."""
        self._update_card_sizes()

    def _create_format_card(self, format_idx):
        """Create a card for a specific format."""
        format_template = self.app.print_formats[format_idx]
        preview_path = format_template.get_preview()
        
        # Create clickable card combining ButtonBehavior and BoxLayout
        from kivy.graphics import RoundedRectangle
        
        class ClickableCard(FeedbackButtonBehavior, BoxLayout):
            pass
        
        # Initial size will be updated by _update_card_sizes
        card = ClickableCard(
            orientation='vertical',
            size_hint=(None, None),
            size=self._calculate_card_size()[:2],
            padding=short_side(0.022),
            spacing=short_side(0.011),
        )
        
        # Draw rounded card background using canvas
        with card.canvas.before:
            Color(*hex_to_rgba('#3d4f5c'))
            card_bg = RoundedRectangle(
                pos=card.pos,
                size=card.size,
                radius=[short_side(0.022),]
            )
        
        # Bind to update background when card size/pos changes
        def update_card_bg(instance, value):
            card_bg.pos = instance.pos
            card_bg.size = instance.size
        card.bind(pos=update_card_bg, size=update_card_bg)
        
        # Preview container with rounded corners and image
        preview_container = AnchorLayout(
            size_hint=(1, 0.75),
            anchor_x='center',
            anchor_y='center',
            padding=short_side(0.022),
        )
        
        # Draw rounded preview background
        with preview_container.canvas.before:
            Color(*hex_to_rgba('#4a5c6a'))
            preview_bg = RoundedRectangle(
                pos=preview_container.pos,
                size=preview_container.size,
                radius=[short_side(0.017),]
            )
        
        # Bind to update preview background
        def update_preview_bg(instance, value):
            preview_bg.pos = instance.pos
            preview_bg.size = instance.size
        preview_container.bind(pos=update_preview_bg, size=update_preview_bg)
        
        preview_image = Image(
            source=preview_path,
            size_hint=(None, None),
            fit_mode='contain',
        )
        
        # Update image size to fit within container
        def update_image_size(instance, *args):
            if preview_container.width <= short_side(0.044) or preview_container.height <= short_side(0.044):
                return
            max_width = preview_container.width - short_side(0.044)
            max_height = preview_container.height - short_side(0.044)
            preview_image.size = (max_width, max_height)
        
        preview_container.bind(size=update_image_size)
        preview_image.bind(texture=update_image_size)
        
        preview_container.add_widget(preview_image)
        card.add_widget(preview_container)
        
        # Format name
        name_label = Label(
            text=format_template.get_name(),
            size_hint=(1, 0.15),
            font_size=SMALL_FONT(),
            halign='center',
            valign='middle',
            bold=True,
        )
        wh_bind(name_label, 'font_size', SMALL_FONT)
        name_label.bind(size=name_label.setter('text_size'))
        card.add_widget(name_label)
        
        # Number of photos
        num_photos = format_template.get_photos_required()
        photo_count_key = 'select_format.photo_count_plural' if num_photos > 1 else 'select_format.photo_count_singular'
        photos_label = ResizeLabel(
            text=t(photo_count_key, count=num_photos),
            size_hint=(1, 0.1),
            wh_fraction=0.018,
            halign='center',
            valign='middle',
        )
        card.add_widget(photos_label)
        
        # Bind click event
        card.format_idx = format_idx
        card.bind(on_release=self.on_format_selected)
        
        return card
    
    def on_entry(self, kwargs={}):
        Logger.info('SelectFormatScreen: on_entry().')
        # OPTIMIZED: Previews are now cached in templates, no need to reload
        # Previously: reloaded all previews on every entry (slow)
        # Now: previews are generated once and cached in TemplateCollage
        # Back to the first template, wherever the previous guest left it.
        self.scroll_view.scroll_x = 0
        self.app.ringled.start_rainbow()
        self._start_home_timeout()

    def on_exit(self, kwargs={}):
        Logger.info('SelectFormatScreen: on_exit().')
        self._stop_home_timeout()
        self.app.ringled.clear()

    def on_format_selected(self, obj):
        format_idx = obj.format_idx
        Logger.info(f'SelectFormatScreen: on_format_selected({format_idx}).')
        self._start_format(format_idx)

    def _start_format(self, format_idx):
        self._stop_home_timeout()
        self.app.transition_to(ScreenNames.COUNTDOWN, shot=0, format=format_idx)

    def on_keyboard_action(self):
        Logger.info('SelectFormatScreen: on_keyboard_action().')
        self._start_format(0)
        return True
