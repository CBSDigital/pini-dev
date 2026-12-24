"""Tools for managing deferred evaluation."""

import logging
import time

import maya

from maya import cmds

_LOGGER = logging.getLogger(__name__)


def process_deferred_events(
        max_iterations=1000, stall_time=0.5, catch=False, verbose=True):
    """Wait until all events in evalDeferred list have been processed.

    Args:
        max_iterations (int): number of iterations which make progress
            (ie. change the event list) before fail
        stall_time (float): give up waiting once the event list has been
            unchanged for this many seconds - this catches events which
            processIdleEvents never runs (eg. lowest priority attribute
            editor callbacks which only clear once control returns to
            maya's event loop)
        catch (bool): no error on overflow
        verbose (bool): write to log on execute
    """
    _start = time.time()
    _n_events = 0
    _n_progress = 0
    _events = None
    _prev_events = None
    _stall_start = None

    # Wait for events to process
    _idx = 0
    while True:
        _events = [
            _event for _event in cmds.evalDeferred(list=True)
            if _event != '<internal command>']
        if not _idx and not _events:
            return
        _n_events = max(_n_events, len(_events))
        if not _events:
            break

        # Check for progress - the queue can sit unchanged for a while
        # before it starts to drain, so stall detection is time based.
        # Maya reorders the queue between passes, so compare sorted copies
        # to avoid a reshuffle counting as progress
        _sorted_events = sorted(_events)
        if _sorted_events != _prev_events:
            _prev_events = _sorted_events
            _stall_start = None
            _n_progress += 1
            if _n_progress >= max_iterations:
                _dur = time.time() - _start
                _msg = (
                    f'Failed to process evalDeferred stack {_events} after '
                    f'{_dur:.01f}s')
                if catch:
                    _LOGGER.error(_msg)
                    return
                raise RuntimeError(_msg)
        elif _stall_start is None:
            _stall_start = time.time()
        elif time.time() - _stall_start > stall_time:
            _LOGGER.warning(
                ' - IGNORING STALLED evalDeferred EVENTS %s', _events)
            break

        _LOGGER.debug(' - EVENTS %d %d %s', _idx, len(_events), _events)
        maya.utils.processIdleEvents()
        _idx += 1

    if verbose:
        _LOGGER.info(
            ' - WAITED FOR evalDeferred STACK TO PROCESS (%.01fs - %d events '
            '- %d iterations)',
            time.time() - _start, _n_events, _idx)
