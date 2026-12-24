# ==============================================================================
#   ---APPLOG CONSTANTS AND FUNCTIONS---
# ==============================================================================
"""
Shared warning helper for problems Shelfrip can carry on through.

Code that catches an error and keeps going (a failed notification, an
unreadable cache file, a TMDB lookup that timed out) calls warn() instead of
passing silently, so the problem shows in the Shelfrip log with the function
that hit it and the values involved. rip_all sets the log writer at start-up;
until then, warnings go to stderr. This module imports nothing from Shelfrip,
so any module can use it.
"""
from __future__ import annotations

import sys
import threading
from typing import Callable

# ==============================================================================
# region -Fields-
# ==============================================================================
"""
The log writer that warnings go to, and the set of one-time warnings that have
already been written.
"""

# Log Writer Variables
SINK: Callable[[str], None] | None = None  # The function that writes one line to the Shelfrip log.
_SEEN: set[str] = set()  # Keys of once=True warnings already written.
_SEEN_LOCK = threading.Lock()  # Guards _SEEN across threads.

# endregion
# ==============================================================================


# ==============================================================================
# region -Warnings-
# ==============================================================================
"""
Functions that format a warning and hand it to the log writer.
"""


def warn(where: str, what: str, once: bool = False, **values) -> None:
    """Write a warning to the Shelfrip log and carry on.

    Used wherever code catches an error it can recover from, so nothing is
    swallowed silently. The line reads
    "Warning in <where>: <what> (name=value, ...)".

    Args:
        where: The function that hit the problem, as "module.function".
        what: What went wrong, as a short sentence without a full stop.
        once: True writes this warning only the first time it happens, for
            problems that would otherwise repeat on every refresh.
        **values: The values involved. Exceptions are shown with their type.

    Returns:
        None.

    NOTES:
        1. Never pass a secret (webhook URL, API key) as a value.
        2. warn() never raises: if the log writer fails, the line goes to
           stderr instead.
    """
    # region Error Handling
    # Fall Back To Placeholders So A Bad Call Still Produces A Line
    where = str(where or "unknown function")
    what = str(what or "unknown problem")
    # endregion

    # region Exceptions
    # Skip A One-Time Warning That Was Already Written
    if once:
        key = f"{where}|{what}"
        with _SEEN_LOCK:
            if key in _SEEN:
                return
            _SEEN.add(key)
    # endregion

    # region Build The Line
    # Show Exceptions With Their Type So "Timed Out" And "404" Read Differently
    parts = [f"{name}={_show(value)}" for name, value in values.items()]
    line = f"Warning in {where}: {what}" + (f" ({', '.join(parts)})" if parts else "")
    # endregion

    # region Write The Line
    # Use The Shelfrip Log When It Is Set Up, Otherwise Stderr
    try:
        if SINK:
            SINK(line)
            return
    except Exception as exc:
        line += f" [log writer failed: {_show(exc)}]"
    try:
        print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):  # No console when running under pythonw.
        pass
    # endregion


def _show(value) -> str:
    """Return a value as short log text.

    Args:
        value: Any value passed to warn().

    Returns:
        The exception type and message for exceptions, otherwise str(value),
        cut to 300 characters.
    """
    # Exceptions Show Their Type And Message
    if isinstance(value, BaseException):
        text = f"{type(value).__name__}: {value}"
    else:
        text = str(value)
    # Keep One Warning On One Readable Line
    return text if len(text) <= 300 else text[:297] + "..."

# endregion
# ==============================================================================
