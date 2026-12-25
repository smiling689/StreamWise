#!/usr/bin/env python3
"""Position existing X11 windows by title substring (no xdotool required).

Used by ``scripts/demo_enhanced.sh`` to place the four ffplay windows even when
WSLg/SDL ignores ffplay's ``-left``/``-top`` options.

Example:
    python scripts/demo_layout.py \
        --window "StreamWise - client1:20:60:580:326" \
        --repeat 30 --interval 0.4
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import time
from pathlib import Path

X11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
c_void_p = ctypes.c_void_p
c_ulong = ctypes.c_ulong
c_int = ctypes.c_int
c_uint = ctypes.c_uint
LP_c_ulong = ctypes.POINTER(c_ulong)

X11.XOpenDisplay.argtypes = [ctypes.c_char_p]
X11.XOpenDisplay.restype = c_void_p
X11.XCloseDisplay.argtypes = [c_void_p]
X11.XDefaultRootWindow.argtypes = [c_void_p]
X11.XDefaultRootWindow.restype = c_ulong
X11.XQueryTree.argtypes = [
    c_void_p, c_ulong, LP_c_ulong, LP_c_ulong, ctypes.POINTER(LP_c_ulong), ctypes.POINTER(c_uint)
]
X11.XQueryTree.restype = c_int
X11.XFetchName.argtypes = [c_void_p, c_ulong, ctypes.POINTER(ctypes.c_char_p)]
X11.XFetchName.restype = c_int
X11.XFree.argtypes = [c_void_p]
X11.XGetGeometry.argtypes = [
    c_void_p, c_ulong, LP_c_ulong, ctypes.POINTER(c_int), ctypes.POINTER(c_int),
    ctypes.POINTER(c_uint), ctypes.POINTER(c_uint), ctypes.POINTER(c_uint), ctypes.POINTER(c_uint)
]
X11.XGetGeometry.restype = c_int
X11.XMoveResizeWindow.argtypes = [c_void_p, c_ulong, c_int, c_int, c_uint, c_uint]
X11.XMoveResizeWindow.restype = c_int
X11.XTranslateCoordinates.argtypes = [
    c_void_p, c_ulong, c_ulong, c_int, c_int,
    ctypes.POINTER(c_int), ctypes.POINTER(c_int), LP_c_ulong
]
X11.XTranslateCoordinates.restype = c_int
X11.XFlush.argtypes = [c_void_p]
X11.XFlush.restype = c_int


def window_title(dpy: c_void_p, win: int) -> str:
    name_ptr = ctypes.c_char_p()
    if X11.XFetchName(dpy, win, ctypes.byref(name_ptr)):
        try:
            return (name_ptr.value or b"").decode("utf-8", errors="ignore")
        finally:
            X11.XFree(name_ptr)
    return ""


def window_geometry(dpy: c_void_p, win: int) -> tuple[int, int, int, int]:
    root_ret, x, y, w, h, bw, depth = (
        c_ulong(), c_int(), c_int(), c_uint(), c_uint(), c_uint(), c_uint()
    )
    if not X11.XGetGeometry(
        dpy, win, ctypes.byref(root_ret), ctypes.byref(x), ctypes.byref(y),
        ctypes.byref(w), ctypes.byref(h), ctypes.byref(bw), ctypes.byref(depth)
    ):
        return (0, 0, 0, 0)
    return (x.value, y.value, w.value, h.value)


def parent_window(dpy: c_void_p, win: int) -> int:
    root_ret, parent_ret, children_ptr, nchildren = (
        c_ulong(), c_ulong(), LP_c_ulong(), c_uint()
    )
    if not X11.XQueryTree(
        dpy, win, ctypes.byref(root_ret), ctypes.byref(parent_ret),
        ctypes.byref(children_ptr), ctypes.byref(nchildren)
    ):
        return win
    if children_ptr:
        X11.XFree(children_ptr)
    return int(parent_ret.value) if parent_ret.value else win


def absolute_geometry(dpy: c_void_p, root: int, win: int) -> tuple[int, int, int, int]:
    """Return screen coordinates and size for the WM frame around ``win``."""
    x, y, w, h = window_geometry(dpy, win)
    abs_x, abs_y, child_ret = c_int(), c_int(), c_ulong()
    if X11.XTranslateCoordinates(
        dpy, win, root, 0, 0,
        ctypes.byref(abs_x), ctypes.byref(abs_y), ctypes.byref(child_ret)
    ):
        x, y = abs_x.value, abs_y.value
    return (x, y, w, h)


def collect_windows(dpy: c_void_p, root: int, max_depth: int = 3) -> list[int]:
    found: list[int] = []

    def walk(win: int, depth: int) -> None:
        root_ret, parent_ret, children_ptr, nchildren = (
            c_ulong(), c_ulong(), LP_c_ulong(), c_uint()
        )
        if not X11.XQueryTree(
            dpy, win, ctypes.byref(root_ret), ctypes.byref(parent_ret),
            ctypes.byref(children_ptr), ctypes.byref(nchildren)
        ):
            return
        if nchildren.value:
            try:
                for i in range(nchildren.value):
                    child = int(children_ptr[i])
                    found.append(child)
                    if depth < max_depth:
                        walk(child, depth + 1)
            finally:
                X11.XFree(children_ptr)

    walk(root, 1)
    return found


def parse_window(spec: str) -> tuple[str, int, int, int, int]:
    parts = spec.split(":")
    if len(parts) != 5:
        raise argparse.ArgumentTypeError("expected TITLE_SUBSTRING:X:Y:W:H")
    title, x, y, w, h = parts
    return title, int(x), int(y), int(w), int(h)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", type=parse_window, action="append", required=True)
    parser.add_argument("--repeat", type=int, default=30)
    parser.add_argument("--interval", type=float, default=0.4)
    parser.add_argument("--report", action="store_true")
    parser.add_argument(
        "--comp",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="compensate for WSLg/Windows window decorations (default: auto)",
    )
    args = parser.parse_args()

    dpy = X11.XOpenDisplay(None)
    if not dpy:
        raise SystemExit("cannot open X11 display; check DISPLAY / WSLg")
    root = X11.XDefaultRootWindow(dpy)
    # WSLg adds a Windows frame: moving the X11 frame to (x+32, y+32) with
    # (w-76, h-97) puts the visible frame at (x, y, w, h).
    comp = Path("/mnt/wslg").exists() if args.comp is None else args.comp
    dx, dy, dw, dh = (32, 32, 76, 97) if comp else (0, 0, 0, 0)
    try:
        for attempt in range(args.repeat):
            windows = collect_windows(dpy, root)
            titles = {win: window_title(dpy, win) for win in windows}
            pending = 0
            for title_sub, x, y, w, h in args.window:
                matches = [
                    win for win, name in titles.items()
                    if title_sub.lower() in name.lower()
                ]
                if not matches:
                    pending += 1
                    continue
                # Prefer the top-most/last created matching window, then move
                # its WM frame (its parent), because WSLg reparents SDL windows.
                client_win = matches[-1]
                frame = parent_window(dpy, client_win)
                if frame == root:
                    frame = client_win
                before = absolute_geometry(dpy, root, frame)
                if before != (x, y, w, h):
                    X11.XMoveResizeWindow(
                        dpy, frame,
                        x + dx, y + dy,
                        max(1, w - dw), max(1, h - dh),
                    )
                    X11.XFlush(dpy)
                    if args.report:
                        print(
                            f"placed {title_sub!r} ({titles[client_win]!r}) at "
                            f"{x},{y} {w}x{h}; was {before}",
                            flush=True,
                        )
            if pending == 0 and attempt > 2:
                return
            time.sleep(args.interval)
    finally:
        X11.XCloseDisplay(dpy)


if __name__ == "__main__":
    main()
