"""A new orientation of the screen, on trial until someone says it is right.

ROTATION is the one setting the booth's service screen offers that can leave
the booth hard to use: a quarter turn the wrong way and every word is on its
side, the button to undo it included. So the orientation it was before is
kept here when the service screen saves a new one; the booth, once restarted
into it, asks whether to keep it, and goes back to the old one by itself when
nobody answers.

A file rather than memory: the question is asked by the next run of the
application, after the restart the new orientation needs.
"""

import logging
from pathlib import Path

Logger = logging.getLogger('kivy.photobooth')

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MARKER = PROJECT_ROOT / '.rotation_trial'

# Long enough to read the question, short enough that a booth nobody can
# read any more is back the right way up before anyone reaches for a laptop.
SECONDS = 20


def begin(previous, marker=None):
    """Put the orientation just saved on trial; `previous` is the one to go back to."""
    Path(marker or MARKER).write_text(str(previous), encoding='utf-8')
    Logger.info('RotationTrial: new orientation on trial, back to %s unless kept', previous)


def pending(marker=None):
    """The orientation to go back to, or None when nothing is on trial."""
    try:
        text = Path(marker or MARKER).read_text(encoding='utf-8').strip()
    except OSError:
        return None
    return text or None


def end(marker=None):
    """Nothing on trial any more: kept, or gone back."""
    try:
        Path(marker or MARKER).unlink()
    except FileNotFoundError:
        pass
