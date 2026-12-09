"""The warnings and errors the service screen shows: kept as they are logged.

Kivy's log file carries no time, and reading it takes a laptop. The operator
standing at a booth that just failed needs the last lines that went wrong, and
when.
"""

import logging
import sys
import traceback
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
from libs import problem_log
from libs.problem_log import ProblemLog, summarise


def logger_with(log, name='kivy.test_problem_log'):
    logger = logging.getLogger(name)
    logger.handlers = [log]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    return logger


def test_warnings_and_errors_are_kept_and_the_rest_is_not():
    log = ProblemLog()
    logger = logger_with(log)

    logger.info('Preview at 15 fps')
    logger.warning('CupsPrinter: queue stuck')
    logger.error('ProcessRunner: shot failed: %s', '[-7] I/O problem')

    assert [(entry.level, entry.text) for entry in log.recent()] == [
        ('ERROR', 'ProcessRunner: shot failed: [-7] I/O problem'),
        ('WARNING', 'CupsPrinter: queue stuck'),
    ]


def test_the_latest_comes_first_and_carries_its_time():
    log = ProblemLog()
    logger = logger_with(log)

    logger.warning('first')
    logger.warning('second')

    latest, earlier = log.recent()
    assert (latest.text, earlier.text) == ('second', 'first')
    assert latest.time >= earlier.time > 0


def test_only_so_many_are_asked_for():
    log = ProblemLog()
    logger = logger_with(log)
    for number in range(10):
        logger.warning('problem %s', number)

    assert [entry.text for entry in log.recent(3)] == ['problem 9', 'problem 8', 'problem 7']


def test_an_evening_of_the_same_warning_does_not_grow_without_end():
    log = ProblemLog(capacity=5)
    logger = logger_with(log)
    for number in range(50):
        logger.warning('problem %s', number)

    assert [entry.text for entry in log.recent()] == [f'problem {number}' for number in range(49, 44, -1)]


def test_a_traceback_is_shown_by_the_line_that_names_what_went_wrong():
    try:
        raise RuntimeError('the camera went away')
    except RuntimeError:
        logged = traceback.format_exc()

    assert summarise(logged) == 'RuntimeError: the camera went away'


def test_a_message_of_several_lines_is_shown_by_its_first():
    assert summarise('Printer stopped\nreason: media-empty\n') == 'Printer stopped'


def test_a_dump_is_cut_to_a_line_that_can_be_read():
    line = summarise('x' * 2000)

    assert len(line) == problem_log.MAX_LINE_LENGTH and line.endswith('…')


def test_an_empty_message_is_not_a_problem_worth_a_line():
    log = ProblemLog()
    logger_with(log).warning('   ')

    assert log.recent() == []


def test_a_record_whose_arguments_do_not_fit_is_still_kept():
    """Logging must never be what raises."""
    log = ProblemLog()

    logger_with(log).warning('disk at %d%%', 'ninety')

    assert [entry.text for entry in log.recent()] == ['disk at %d%%']


def test_the_booth_keeps_one_log_under_the_name_everything_logs_under(monkeypatch):
    monkeypatch.setattr(problem_log, '_installed', None)
    kivy = logging.getLogger(problem_log.LOGGER_NAME)
    before = list(kivy.handlers)
    try:
        log = problem_log.install()
        assert problem_log.install() is log
        assert kivy.handlers.count(log) == 1

        logging.getLogger('kivy.photobooth').warning('Led: ring light unavailable')

        assert problem_log.recent(1)[0].text == 'Led: ring light unavailable'
    finally:
        kivy.handlers = before


def test_nothing_is_reported_before_the_log_is_installed(monkeypatch):
    monkeypatch.setattr(problem_log, '_installed', None)

    assert problem_log.recent() == []
