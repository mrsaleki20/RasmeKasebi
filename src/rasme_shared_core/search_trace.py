"""Optional trace of search-box events, for diagnosing problems on one machine.

Off by default. Enabled only by RUN_RASME_WITH_SEARCH_TRACE.bat, which sets
RASME_SEARCH_TRACE=1. The trace holds the text typed in search boxes only and
is written to search_trace_log.txt next to the program (capped in size).
"""
import os
import time

_ENABLED = os.environ.get("RASME_SEARCH_TRACE") == "1"
_PATH = os.path.join(os.getcwd(), "search_trace_log.txt")
_MAX_BYTES = 300000


def enabled():
    return _ENABLED


def trace(message):
    if not _ENABLED:
        return
    try:
        if os.path.exists(_PATH) and os.path.getsize(_PATH) > _MAX_BYTES:
            os.remove(_PATH)
        with open(_PATH, "a", encoding="utf-8") as handle:
            handle.write("{} {}\n".format(time.strftime("%H:%M:%S"), message))
    except Exception:
        pass
