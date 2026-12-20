"""The same booth on a screen turned upright.

A panel mounted on its side gives Kivy a window whose tall side is the height,
and every distance measured against that side came out almost twice too big:
inflated gaps, cards that no longer fitted, buttons that changed shape. The
convention is that distances come from the shortest side, and these hold the
screens to it.
"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault('KIVY_NO_ARGS', '1')
os.environ.setdefault('KIVY_GL_BACKEND', 'mock')

sys.path.append(str(Path(__file__).resolve().parents[1]))

from libs import kivywidgets
from libs.kivywidgets import short_side
from libs.screens import remote_gallery, select_format
from libs.screens.remote_gallery import RemoteGalleryScreen
from libs.screens.select_format import SelectFormatScreen

LANDSCAPE = (1920, 1080)
PORTRAIT = (1080, 1920)


@pytest.fixture
def screen_size(monkeypatch):
    """Put every module that measures the window on the same fake panel."""
    def use(size):
        window = SimpleNamespace(size=size, width=size[0], height=size[1])
        for module in (kivywidgets, remote_gallery, select_format):
            monkeypatch.setattr(module, 'Window', window, raising=False)
        return window
    return use


def test_a_distance_is_the_same_lying_flat_or_standing_up(screen_size):
    screen_size(LANDSCAPE)
    flat = short_side(0.02)
    screen_size(PORTRAIT)

    assert short_side(0.02) == flat


# --- what the screens make of a tall window --------------------------------

def test_the_queue_of_waiting_photos_fits_either_way(screen_size):
    for size in (LANDSCAPE, PORTRAIT):
        window = screen_size(size)
        width, height, cols = RemoteGalleryScreen._card_size(None)

        assert cols * width <= window.width, size
        assert height <= window.height * 0.86, size


class Choosing:
    """Just enough of the format screen to ask it for a card size."""

    MAX_CARD_WIDTH_FRACTION = SelectFormatScreen.MAX_CARD_WIDTH_FRACTION
    HOME_BAR_FRACTION = SelectFormatScreen.HOME_BAR_FRACTION
    _calculate_card_size = SelectFormatScreen._calculate_card_size

    def __init__(self, count):
        self.format_cards = [None] * count


def test_a_format_card_is_seen_whole_either_way(screen_size):
    for size in (LANDSCAPE, PORTRAIT):
        window = screen_size(size)
        width, height, _cols = Choosing(3)._calculate_card_size()

        assert width < window.width, size
        assert height <= window.height * (1 - SelectFormatScreen.HOME_BAR_FRACTION), size


def test_the_formats_slide_on_a_single_row(screen_size):
    screen_size(LANDSCAPE)

    _width, _height, cols = Choosing(5)._calculate_card_size()

    assert cols == 5


def test_a_card_keeps_its_size_however_many_templates(screen_size):
    """Adding a template adds a card to the slider, it does not shrink the others."""
    for size in (LANDSCAPE, PORTRAIT):
        screen_size(size)
        sizes = {Choosing(n)._calculate_card_size()[:2] for n in (1, 3, 4, 8)}

        assert len(sizes) == 1, size


def test_a_tall_screen_shows_the_next_card_peeking_in(screen_size):
    """A card as wide as the screen would hide that there is more to swipe."""
    window = screen_size(PORTRAIT)

    width, _height, _cols = Choosing(3)._calculate_card_size()

    assert width <= window.width * 0.75
