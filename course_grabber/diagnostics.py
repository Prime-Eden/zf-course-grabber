"""Optional, local-only browser timings and startup checks."""
import importlib.util
import math
import os
from pathlib import Path
import shutil
import time


def record_browser_timing(stage, start_monotonic, result='ok'):
    """Record a fixed stage without course, page, session or exception data."""
    if stage not in ('queue', 'classes', 'detect_click', 'receipt'):
        return
    if result not in ('ok', 'error', 'cancelled', 'timeout'):
        result = 'error'
    try:
        if __package__:
            from . import auth
        else:
            import auth
        if not auth._RECORD_DIR.is_dir():
            return
        elapsed = time.monotonic() - start_monotonic
        if not math.isfinite(elapsed) or elapsed < 0:
            return
        now_ms = time.time_ns() // 1_000_000
        auth._record_timing('browser_' + stage, now_ms - round(elapsed * 1000),
                            round(elapsed * 1000, 3), result, None)
    except Exception:
        pass  # Recording must never affect a browser action.


def browser_startup_check(session):
    """Inspect local prerequisites only. No browser launch or session validation."""
    try:
        playwright = importlib.util.find_spec('playwright') is not None
    except (ImportError, ValueError):
        playwright = False
    edge = bool(shutil.which('msedge'))
    for variable in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
        root = os.environ.get(variable)
        if root and (Path(root) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe').is_file():
            edge = True
    return dict(session_ready=bool(session.logged_in), playwright=playwright,
                edge=edge)
