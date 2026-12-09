"""The booth's latest warnings and errors, kept in memory for the service screen.

The log files hold everything, and reading them takes a laptop and the admin
pages. What the operator standing at the booth needs is narrower: what went
wrong lately, and when. Kivy's log file carries no time at all, so the lines
are kept here as they are logged, each with the moment it was.

Only this run's: what an earlier run left is in its file, under /admin/logs.

Nothing here touches Kivy beyond the name of its logger, which every module of
the booth logs under.
"""

import logging
from collections import deque, namedtuple

Entry = namedtuple('Entry', 'time level text')

# Enough for an evening's worth of a printer out of paper every thirty seconds
# not to push the one line that matters out.
CAPACITY = 300
# A line is read on a 7" screen: past this, it is a dump, not a message.
MAX_LINE_LENGTH = 300

LOGGER_NAME = 'kivy'


def summarise(message):
    """The one line worth showing of a logged message, or '' for none.

    A traceback is logged as one record of many lines, and its last line is
    the one that names what went wrong; anything else says it in its first.
    """
    lines = [line.strip() for line in str(message).splitlines() if line.strip()]
    if not lines:
        return ''
    line = lines[-1] if lines[0].startswith('Traceback') else lines[0]
    if len(line) > MAX_LINE_LENGTH:
        line = line[:MAX_LINE_LENGTH - 1].rstrip() + '…'
    return line


class ProblemLog(logging.Handler):
    """Keeps the last warnings and errors logged, newest last."""

    def __init__(self, capacity=CAPACITY):
        super(ProblemLog, self).__init__(level=logging.WARNING)
        self._entries = deque(maxlen=capacity)

    def emit(self, record):
        try:
            line = summarise(record.getMessage())
        except Exception:
            # A record whose arguments do not fit its format still happened.
            line = summarise(record.msg)
        if line:
            self._entries.append(Entry(record.created, record.levelname, line))

    def recent(self, limit=None):
        """The latest entries, newest first."""
        self.acquire()
        try:
            entries = list(self._entries)
        finally:
            self.release()
        entries.reverse()
        return entries if limit is None else entries[:limit]


_installed = None


def install():
    """Start keeping the booth's warnings and errors; the same log every time it is asked."""
    global _installed
    if _installed is None:
        _installed = ProblemLog()
        logging.getLogger(LOGGER_NAME).addHandler(_installed)
    return _installed


def recent(limit=None):
    """What install() has kept so far, newest first; nothing before it is called."""
    return _installed.recent(limit) if _installed is not None else []
