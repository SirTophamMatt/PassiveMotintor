# Passive Monitor — Copyright (c) 2026 SirTophamMatt. All rights reserved.
"""One result for every viewer.

Callbacks on a timer run once per open tab. Anything whose answer is the same
for all of them should be computed once per tick, not once per tab, so a room
full of screens costs the server what one does.
"""
import functools
import threading
import time


_all = []


def reset_all():
    """Forget every shared result (tests)."""
    for wrapper in _all:
        wrapper.reset()


def shared(seconds):
    """Cache a function's result, per arguments, for `seconds`. The lock means
    tabs asking together wait for one computation instead of each starting it.
    Treat the result as read-only: every caller gets the same object. Arguments
    must be hashable and few (a flag, a theme), since nothing is evicted."""
    def decorate(fn):
        lock = threading.Lock()
        cache = {}

        @functools.wraps(fn)
        def wrapper(*args):
            with lock:
                hit = cache.get(args)
                if hit is None or time.monotonic() - hit[0] >= seconds:
                    value = fn(*args)
                    # Stamped when it finished: a result slower to make than
                    # `seconds` must still serve the tabs that waited for it.
                    hit = cache[args] = (time.monotonic(), value)
                return hit[1]

        def reset():
            with lock:
                cache.clear()
        wrapper.reset = reset
        _all.append(wrapper)
        return wrapper
    return decorate
