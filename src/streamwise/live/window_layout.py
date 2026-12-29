"""Place WSLg/X11 ffplay windows by title for the live demo.

WSLg/SDL ignores ffplay's ``-left``/``-top`` and puts new windows near the centre; this
helper finds the four player windows through ``libX11`` (no xdotool/sudo needed) and
moves their WM frames to the requested positions.  It is only used by the live launcher
when ``--player ffplay`` is selected.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

WSLG_DECORATION_WIDTH = 76
WSLG_DECORATION_HEIGHT = 97
WSLG_OFFSET_X = 32
WSLG_OFFSET_Y = 32


def is_wslg() -> bool:
    """Whether WSLg's Windows-side window decorations are present."""
    return Path("/mnt/wslg").exists()


@dataclass(frozen=True, slots=True)
class WindowSpec:
    title: str
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class _X11:
    lib: ctypes.CDLL

    def __post_init__(self) -> None:
        lx = self.lib
        c_void_p = ctypes.c_void_p
        c_ulong = ctypes.c_ulong
        c_int = ctypes.c_int
        c_uint = ctypes.c_uint
        lp_ulong = ctypes.POINTER(c_ulong)
        lx.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lx.XOpenDisplay.restype = c_void_p
        lx.XCloseDisplay.argtypes = [c_void_p]
        lx.XDefaultRootWindow.argtypes = [c_void_p]
        lx.XDefaultRootWindow.restype = c_ulong
        lx.XDisplayWidth.argtypes = [c_void_p, c_int]
        lx.XDisplayWidth.restype = c_int
        lx.XDisplayHeight.argtypes = [c_void_p, c_int]
        lx.XDisplayHeight.restype = c_int
        lx.XQueryTree.argtypes = [
            c_void_p,
            c_ulong,
            lp_ulong,
            lp_ulong,
            ctypes.POINTER(lp_ulong),
            ctypes.POINTER(c_uint),
        ]
        lx.XQueryTree.restype = c_int
        lx.XFetchName.argtypes = [c_void_p, c_ulong, ctypes.POINTER(ctypes.c_char_p)]
        lx.XFetchName.restype = c_int
        lx.XFree.argtypes = [c_void_p]
        lx.XGetGeometry.argtypes = [
            c_void_p,
            c_ulong,
            lp_ulong,
            ctypes.POINTER(c_int),
            ctypes.POINTER(c_int),
            ctypes.POINTER(c_uint),
            ctypes.POINTER(c_uint),
            ctypes.POINTER(c_uint),
            ctypes.POINTER(c_uint),
        ]
        lx.XGetGeometry.restype = c_int
        lx.XMoveResizeWindow.argtypes = [c_void_p, c_ulong, c_int, c_int, c_uint, c_uint]
        lx.XMoveResizeWindow.restype = c_int
        lx.XTranslateCoordinates.argtypes = [
            c_void_p,
            c_ulong,
            c_ulong,
            c_int,
            c_int,
            ctypes.POINTER(c_int),
            ctypes.POINTER(c_int),
            lp_ulong,
        ]
        lx.XTranslateCoordinates.restype = c_int
        lx.XFlush.argtypes = [c_void_p]
        lx.XFlush.restype = c_int


def _load_x11() -> _X11 | None:
    name = ctypes.util.find_library("X11") or "libX11.so.6"
    try:
        return _X11(ctypes.CDLL(name))
    except OSError:
        return None


def display_size() -> tuple[int, int] | None:
    """Return the X11 screen ``(width, height)`` in pixels, if available."""
    x11 = _load_x11()
    if x11 is None:
        return None
    dpy = x11.lib.XOpenDisplay(None)
    if not dpy:
        return None
    try:
        width = int(x11.lib.XDisplayWidth(dpy, 0))
        height = int(x11.lib.XDisplayHeight(dpy, 0))
    finally:
        x11.lib.XCloseDisplay(dpy)
    return (width, height) if width > 0 and height > 0 else None


def left_half_layout(
    screen_width: int,
    screen_height: int,
    *,
    frame_width: int | None = None,
    frame_height: int | None = None,
    compensate_wslg: bool | None = None,
    left_fraction: float = 0.70,
    margin: int = 0,
    gap_x: int | None = None,
    gap_y: int | None = None,
) -> tuple[int, int, list[int], list[int]]:
    """Auto layout: four 16:9 video frames joined in a 2x2 grid on the left 70%.

    By default the four visible frames touch edge-to-edge with no gaps and span the whole
    left 70% width (browser dashboard on the right 30%).  Returns
    ``(visible_width, visible_height, x_positions, y_positions)``; positions are ordered
    row-major (top-left, top-right, bottom-left, bottom-right).
    """
    if not 0.1 <= left_fraction <= 1.0:
        raise ValueError("left_fraction must be between 0.1 and 1.0")
    comp = is_wslg() if compensate_wslg is None else compensate_wslg
    deco_w = WSLG_DECORATION_WIDTH if comp else 0
    deco_h = WSLG_DECORATION_HEIGHT if comp else 0
    left_w = max(320, round(screen_width * left_fraction))
    if gap_x is None:
        gap_x = 0
    if gap_y is None:
        gap_y = 0
    max_frame_w = max(200, (left_w - 2 * margin - gap_x) // 2)
    width = max_frame_w if frame_width is None else max(120, min(frame_width, max_frame_w))
    if frame_height is None:
        content_w = max(1, width - deco_w)
        height = round(content_w * 9 / 16) + deco_h
    else:
        height = max(120, frame_height)
    total_w = 2 * width + gap_x
    x1 = max(margin, (left_w - total_w) // 2)
    x2 = x1 + width + gap_x
    total_h = 2 * height + gap_y
    y1 = max(0, (screen_height - total_h) // 2)
    y2 = y1 + height + gap_y
    return width, height, [x1, x2, x1, x2], [y1, y1, y2, y2]


def left_video_layout(
    screen_width: int,
    screen_height: int,
    *,
    frame_width: int | None = None,
    frame_height: int | None = None,
    compensate_wslg: bool | None = None,
    left_fraction: float = 0.5,
) -> tuple[int, int, int, int]:
    """Auto layout for a single video on the left part of the screen.

    Defaults to the left half (16:9 preserved), leaving the right half for the
    dashboard.  Returns ``(visible_width, visible_height, x, y)``.
    """
    if not 0.1 <= left_fraction <= 1.0:
        raise ValueError("left_fraction must be between 0.1 and 1.0")
    comp = is_wslg() if compensate_wslg is None else compensate_wslg
    deco_w = WSLG_DECORATION_WIDTH if comp else 0
    deco_h = WSLG_DECORATION_HEIGHT if comp else 0
    left_w = max(320, round(screen_width * left_fraction))
    width = left_w if frame_width is None else max(120, min(frame_width, left_w))
    if frame_height is None:
        content_w = max(1, width - deco_w)
        height = round(content_w * 9 / 16) + deco_h
    else:
        height = max(120, frame_height)
    x = max(0, (left_w - width) // 2)
    y = max(0, (screen_height - height) // 2)
    return width, height, x, y


def _window_title(lib: ctypes.CDLL, dpy: int, win: int) -> str:
    name_ptr = ctypes.c_char_p()
    if lib.XFetchName(dpy, win, ctypes.byref(name_ptr)):
        try:
            return (name_ptr.value or b"").decode("utf-8", errors="ignore")
        finally:
            lib.XFree(name_ptr)
    return ""


def _raw_geometry(lib: ctypes.CDLL, dpy: int, win: int) -> tuple[int, int, int, int]:
    root = ctypes.c_ulong()
    x = ctypes.c_int()
    y = ctypes.c_int()
    w = ctypes.c_uint()
    h = ctypes.c_uint()
    bw = ctypes.c_uint()
    depth = ctypes.c_uint()
    if not lib.XGetGeometry(
        dpy,
        win,
        ctypes.byref(root),
        ctypes.byref(x),
        ctypes.byref(y),
        ctypes.byref(w),
        ctypes.byref(h),
        ctypes.byref(bw),
        ctypes.byref(depth),
    ):
        return (0, 0, 0, 0)
    return (x.value, y.value, w.value, h.value)


def _parent(lib: ctypes.CDLL, dpy: int, win: int) -> int:
    root = ctypes.c_ulong()
    parent = ctypes.c_ulong()
    children = ctypes.POINTER(ctypes.c_ulong)()
    nchildren = ctypes.c_uint()
    if not lib.XQueryTree(
        dpy,
        win,
        ctypes.byref(root),
        ctypes.byref(parent),
        ctypes.byref(children),
        ctypes.byref(nchildren),
    ):
        return win
    if children:
        lib.XFree(children)
    return int(parent.value) if parent.value else win


def _absolute_geometry(
    lib: ctypes.CDLL, dpy: int, root: int, win: int
) -> tuple[int, int, int, int]:
    x, y, w, h = _raw_geometry(lib, dpy, win)
    abs_x = ctypes.c_int()
    abs_y = ctypes.c_int()
    child = ctypes.c_ulong()
    if lib.XTranslateCoordinates(
        dpy, win, root, 0, 0, ctypes.byref(abs_x), ctypes.byref(abs_y), ctypes.byref(child)
    ):
        x, y = abs_x.value, abs_y.value
    return (x, y, w, h)


def _collect(lib: ctypes.CDLL, dpy: int, root: int, max_depth: int = 3) -> list[int]:
    found: list[int] = []

    def walk(win: int, depth: int) -> None:
        root_ret = ctypes.c_ulong()
        parent_ret = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        nchildren = ctypes.c_uint()
        if not lib.XQueryTree(
            dpy,
            win,
            ctypes.byref(root_ret),
            ctypes.byref(parent_ret),
            ctypes.byref(children),
            ctypes.byref(nchildren),
        ):
            return
        if nchildren.value:
            try:
                for i in range(nchildren.value):
                    child = int(children[i])
                    found.append(child)
                    if depth < max_depth:
                        walk(child, depth + 1)
            finally:
                lib.XFree(children)

    walk(root, 1)
    return found


def place_windows(
    specs: Iterable[WindowSpec],
    *,
    repeat: int = 80,
    interval: float = 0.25,
    stop_event: threading.Event | None = None,
    report: Callable[[str], None] | None = None,
    compensate_wslg: bool | None = None,
    watch: bool = False,
) -> bool:
    """Move matching windows into place; return True once all have been placed.

    With ``watch=True`` (requires ``stop_event``) keep polling after placement and
    move the windows back if the window manager re-centres them (WSLg/SDL does this
    asynchronously when the first video frame arrives).  Safe to call from a
    background thread.  It opens its own X11 display connection.
    """
    targets = list(specs)
    if not targets:
        return True
    if watch and stop_event is None:
        raise ValueError("watch=True requires stop_event")
    x11 = _load_x11()
    if x11 is None:
        if report:
            report("libX11 not found; cannot position video windows")
        return False
    dpy = x11.lib.XOpenDisplay(None)
    if not dpy:
        if report:
            report("cannot open X11 display; check DISPLAY/WSLg")
        return False
    root = x11.lib.XDefaultRootWindow(dpy)
    comp = is_wslg() if compensate_wslg is None else compensate_wslg
    dx, dy = (WSLG_OFFSET_X, WSLG_OFFSET_Y) if comp else (0, 0)
    dw, dh = (WSLG_DECORATION_WIDTH, WSLG_DECORATION_HEIGHT) if comp else (0, 0)
    placed: dict[str, bool] = {spec.title: False for spec in targets}
    stable: dict[str, int] = {spec.title: 0 for spec in targets}
    stable_needed = 8  # keep checking ~2 s so an async WM recenter cannot undo us
    try:
        attempt = 0
        while watch or attempt < max(1, repeat):
            attempt += 1
            if stop_event is not None and stop_event.is_set():
                return all(placed.values())
            windows = _collect(x11.lib, dpy, root)
            titles = {win: _window_title(x11.lib, dpy, win) for win in windows}
            for spec in targets:
                matches = [
                    win for win, name in titles.items() if spec.title.lower() in name.lower()
                ]
                if not matches:
                    stable[spec.title] = 0
                    continue
                client = matches[-1]
                frame = _parent(x11.lib, dpy, client)
                if frame == root:
                    frame = client
                geom = _absolute_geometry(x11.lib, dpy, root, frame)
                wanted_frame = (spec.x, spec.y, spec.width, spec.height)
                if geom != wanted_frame:
                    x11.lib.XMoveResizeWindow(
                        dpy,
                        frame,
                        spec.x + dx,
                        spec.y + dy,
                        max(1, spec.width - dw),
                        max(1, spec.height - dh),
                    )
                    x11.lib.XFlush(dpy)
                    placed[spec.title] = True
                    stable[spec.title] = 0
                    if report:
                        report(
                            f"placed {spec.title!r} at {spec.x},{spec.y} "
                            f"{spec.width}x{spec.height} (was {geom})"
                        )
                elif not placed[spec.title]:
                    placed[spec.title] = True
                    stable[spec.title] = 0
                else:
                    stable[spec.title] += 1
            if (
                not watch
                and all(placed.values())
                and all(v >= stable_needed for v in stable.values())
            ):
                return True
            time.sleep(interval)
        return all(placed.values())
    finally:
        x11.lib.XCloseDisplay(dpy)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--window",
        action="append",
        default=[],
        metavar="TITLE:X:Y:W:H",
        help="window title substring and target visible frame geometry",
    )
    parser.add_argument("--repeat", type=int, default=80)
    parser.add_argument("--interval", type=float, default=0.25)
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--no-compensate", action="store_true")
    args = parser.parse_args(argv)
    specs: list[WindowSpec] = []
    for raw in args.window:
        parts = raw.rsplit(":", 4)
        if len(parts) != 5:
            parser.error(f"bad --window {raw!r}; expected TITLE:X:Y:W:H")
        try:
            x, y, w, h = (int(p) for p in parts[1:])
        except ValueError as exc:
            parser.error(str(exc))
        specs.append(WindowSpec(parts[0], x, y, w, h))
    ok = place_windows(
        specs,
        repeat=args.repeat,
        interval=args.interval,
        report=print if args.report else None,
        compensate_wslg=False if args.no_compensate else None,
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
