# -*- coding: utf-8 -*-
"""Трансляция экрана Windows на приложение ScreenCastTV."""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import winreg
import zipfile
from ctypes import wintypes
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk, messagebox

STREAM_PORT = 4789
DISCOVERY_PORT = 4791
AUDIO_UDP_PORT = 4792
MEDIA_PORT = 4793
APP_VERSION = 34
MAGIC = "SC01"
MAGIC_PC = "SCPC"
CREATE_NO_WINDOW = 0x08000000
FFMPEG_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
ADB_ZIP = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
APP_DIR = Path(os.environ.get("LOCALAPPDATA", ".")) / "ScreenCastTV"
SETTINGS_FILE = APP_DIR / "settings.json"
SETTINGS_FORMAT = 2
SAVED_TVS_LIMIT = 24
WINDOW_TITLE = f"ScreenCast — трансляция на ТВ — версия {APP_VERSION}"
INSTANCE_MUTEX = "Local\\ScreenCastTV.sender"
TV_PACKAGE = "com.screencast.tv"
TV_ACTIVITY = "com.screencast.tv/.MainActivity"
TV_FOLDERS = {
    "Загрузки": "/sdcard/Download",
    "Фильмы": "/sdcard/Movies",
    "Музыка": "/sdcard/Music",
    "Фото": "/sdcard/Pictures",
}

PREVIEW_WIDTH = 320
PREVIEW_EVERY_S = 4.0
PREVIEW_RETRY_S = 10.0

PRESETS = {
    "Плавное — 1080p 60 кадр/с": (1920, 1080, 60, "12M"),
    "Высокое — 1080p 30 кадр/с": (1920, 1080, 30, "8M"),
    "Среднее — 720p 30 кадр/с": (1280, 720, 30, "4M"),
}


def normalize_tv_ip(value: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    host = text.split()[0].split(":")[0]
    parts = host.split(".")
    if len(parts) != 4:
        return None
    try:
        nums = [int(part) for part in parts]
    except ValueError:
        return None
    if any(num < 0 or num > 255 for num in nums):
        return None
    return host


def list_item_ip(item: str) -> str | None:
    if "—" not in item:
        return normalize_tv_ip(item)
    return normalize_tv_ip(item.split("—")[-1])


def load_settings() -> dict:
    empty: dict = {"last_ip": "", "tvs": [], "share_dir": "", "stay_awake": False}
    if not SETTINGS_FILE.exists():
        return empty
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return empty
    if not isinstance(data, dict):
        return empty
    if int(data.get("format") or 0) < SETTINGS_FORMAT:
        # Старые списки набиты мусором: порт 5555 «отвечал» за всю подсеть.
        return {
            "last_ip": "",
            "tvs": [],
            "share_dir": str(data.get("share_dir") or "").strip(),
            "stay_awake": bool(data.get("stay_awake")),
        }
    tvs = []
    for item in data.get("tvs") or []:
        if not isinstance(item, dict):
            continue
        ip = normalize_tv_ip(str(item.get("ip", "")))
        if not ip:
            continue
        try:
            port = int(item.get("port") or STREAM_PORT)
        except (TypeError, ValueError):
            port = STREAM_PORT
        name = str(item.get("name") or "ТВ").strip() or "ТВ"
        if not is_home_lan_ip(ip):
            continue
        tvs.append({"ip": ip, "name": name, "port": port})
    last_ip = normalize_tv_ip(str(data.get("last_ip") or "")) or ""
    if last_ip and not is_home_lan_ip(last_ip):
        last_ip = tvs[0]["ip"] if tvs else ""
    share_dir = str(data.get("share_dir") or "").strip()
    return {
        "last_ip": last_ip,
        "tvs": tvs,
        "share_dir": share_dir,
        "stay_awake": bool(data.get("stay_awake")),
    }


def write_settings(
    last_ip: str,
    tvs: list[dict],
    share_dir: str = "",
    stay_awake: bool = False,
) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": SETTINGS_FORMAT,
        "last_ip": last_ip,
        "tvs": tvs[:SAVED_TVS_LIMIT],
        "share_dir": share_dir,
        "stay_awake": bool(stay_awake),
    }
    tmp = SETTINGS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)


class SystemStayAwake:
    """Не даёт ПК уснуть, пока ТВ читает файл или пока это включено галочкой.

    SetThreadExecutionState действует только на вызвавший поток и сбрасывается
    вместе с ним, поэтому все переключения уходят в один долгоживущий поток:
    иначе запрет сна умирал бы вместе с обработчиком HTTP-запроса.
    """

    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._streams = 0
        self._pinned = False
        self._changed = threading.Event()
        threading.Thread(target=self._run, name="screencast-awake", daemon=True).start()

    def hold(self) -> None:
        with self._lock:
            self._streams += 1
        self._changed.set()

    def release(self) -> None:
        with self._lock:
            self._streams = max(0, self._streams - 1)
        self._changed.set()

    def pin(self, on: bool) -> None:
        """Держать ПК бодрым постоянно, независимо от трансляции."""
        with self._lock:
            self._pinned = bool(on)
        self._changed.set()

    def _wanted(self) -> bool:
        with self._lock:
            return self._pinned or self._streams > 0

    def _run(self) -> None:
        applied = False
        while True:
            self._changed.wait()
            self._changed.clear()
            want = self._wanted()
            if want == applied:
                continue
            flags = self.ES_CONTINUOUS
            if want:
                flags |= self.ES_SYSTEM_REQUIRED
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(flags)
            except Exception:
                continue
            applied = want


STAY_AWAKE = SystemStayAwake()

AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "ScreenCastTV"


def autostart_command() -> str:
    """Строка запуска для автозагрузки: сразу в трей, чтобы окно не мешало входу в систему."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --tray'
    runner = Path(sys.executable).with_name("pythonw.exe")
    if not runner.exists():
        runner = Path(sys.executable)
    return f'"{runner}" "{Path(__file__).resolve()}" --tray'


def autostart_value() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
            value, _ = winreg.QueryValueEx(key, AUTOSTART_NAME)
    except OSError:
        return ""
    return str(value).strip()


def set_autostart(on: bool) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
        if on:
            winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, autostart_command())
            return
        try:
            winreg.DeleteValue(key, AUTOSTART_NAME)
        except FileNotFoundError:
            pass

_LRESULT = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_WM_TRAY = 0x8001
_WM_COMMAND = 0x0111
_WM_DESTROY = 0x0002
_WM_LBUTTONUP = 0x0202
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205
_ID_OPEN = 1001
_ID_FIND = 1002
_ID_QUIT = 1003


def _smooth(edge: float) -> float:
    edge = max(0.0, min(1.0, edge))
    return edge * edge * (3.0 - 2.0 * edge)


def _round_rect_cover(px: float, py: float, x0: float, y0: float, x1: float, y1: float, radius: float) -> float:
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    half_w = (x1 - x0) * 0.5
    half_h = (y1 - y0) * 0.5
    dx = abs(px - cx) - half_w + radius
    dy = abs(py - cy) - half_h + radius
    outside = math.hypot(max(dx, 0.0), max(dy, 0.0))
    inside = min(max(dx, dy), 0.0)
    return _smooth(0.65 - (outside + inside - radius))


def _disk_cover(px: float, py: float, cx: float, cy: float, radius: float) -> float:
    return _smooth(radius + 0.55 - math.hypot(px - cx, py - cy))


def _ring_cover(px: float, py: float, cx: float, cy: float, radius: float, width: float, a0: float, a1: float) -> float:
    dx = px - cx
    dy = cy - py
    dist = math.hypot(dx, dy)
    if dist < 0.001:
        return 0.0
    ang = math.degrees(math.atan2(dy, dx))
    span = (a1 - a0) % 360.0
    delta = (ang - a0) % 360.0
    if delta > span:
        return 0.0
    radial = _smooth(width * 0.5 + 0.55 - abs(dist - radius))
    cap = min(delta, span - delta, 8.0) / 1.2
    return radial * _smooth(cap)


def paint_app_icon(size: int = 64) -> bytes:
    """Синий значок с символом трансляции. Пиксели — BGRA с заранее умноженной альфой."""
    straight = [(0, 0, 0, 0)] * (size * size)

    def blend(x: int, y: int, red: int, green: int, blue: int, alpha: float) -> None:
        if alpha <= 0.004 or not (0 <= x < size and 0 <= y < size):
            return
        index = y * size + x
        dr, dg, db, da = straight[index]
        src_a = max(0.0, min(1.0, alpha))
        dst_a = da / 255.0
        out_a = src_a + dst_a * (1.0 - src_a)
        if out_a <= 0.001:
            return
        straight[index] = (
            int((red * src_a + dr * dst_a * (1.0 - src_a)) / out_a),
            int((green * src_a + dg * dst_a * (1.0 - src_a)) / out_a),
            int((blue * src_a + db * dst_a * (1.0 - src_a)) / out_a),
            int(out_a * 255),
        )

    def stamp(cover, red: int, green: int, blue: int) -> None:
        for y in range(size):
            for x in range(size):
                amount = 0.0
                for sy in (0.25, 0.75):
                    for sx in (0.25, 0.75):
                        amount += cover(x + sx, y + sy)
                blend(x, y, red, green, blue, amount / 4.0)

    margin = size * 0.06
    radius = size * 0.28
    stamp(
        lambda px, py: _round_rect_cover(px, py, margin, margin, size - margin, size - margin, radius),
        91,
        140,
        255,
    )
    gloss = size * 0.14
    stamp(
        lambda px, py: _round_rect_cover(
            px, py, margin + size * 0.08, margin + size * 0.07, size - margin - size * 0.08, margin + gloss, gloss * 0.45
        ) * 0.28,
        255,
        255,
        255,
    )
    origin_x = size * 0.34
    origin_y = size * 0.66
    stroke = max(1.6, size * 0.075)
    stamp(lambda px, py: _disk_cover(px, py, origin_x, origin_y, stroke * 0.72), 255, 255, 255)
    stamp(
        lambda px, py: _ring_cover(px, py, origin_x, origin_y, size * 0.22, stroke, 18, 72),
        255,
        255,
        255,
    )
    stamp(
        lambda px, py: _ring_cover(px, py, origin_x, origin_y, size * 0.40, stroke, 18, 72),
        255,
        255,
        255,
    )
    raw = bytearray(size * size * 4)
    for index, (red, green, blue, alpha) in enumerate(straight):
        scale = alpha / 255.0
        raw[index * 4] = int(blue * scale)
        raw[index * 4 + 1] = int(green * scale)
        raw[index * 4 + 2] = int(red * scale)
        raw[index * 4 + 3] = alpha
    return bytes(raw)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


def app_icon_handle(size: int = 64) -> int:
    """Свой значок для трея. 0, если Windows не принял картинку."""
    user32 = ctypes.windll.user32
    gdi = ctypes.windll.gdi32
    pixels = paint_app_icon(size)
    header = _BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    header.biWidth = size
    header.biHeight = -size
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = 0
    bits = ctypes.c_void_p()
    gdi.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi.CreateDIBSection.restype = wintypes.HBITMAP
    color = gdi.CreateDIBSection(None, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    if not color or not bits:
        return 0
    ctypes.memmove(bits, pixels, len(pixels))
    gdi.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    gdi.CreateBitmap.restype = wintypes.HBITMAP
    mask = gdi.CreateBitmap(size, size, 1, 1, None)
    info = _ICONINFO()
    info.fIcon = True
    info.xHotspot = 0
    info.yHotspot = 0
    info.hbmColor = color
    info.hbmMask = mask
    user32.CreateIconIndirect.argtypes = [ctypes.POINTER(_ICONINFO)]
    user32.CreateIconIndirect.restype = wintypes.HICON
    gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    icon = user32.CreateIconIndirect(ctypes.byref(info)) or 0
    gdi.DeleteObject(color)
    if mask:
        gdi.DeleteObject(mask)
    return int(icon)


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_ubyte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class TrayIcon:
    """Иконка в трее без лишних библиотек."""

    def __init__(self, on_open, on_find, on_quit) -> None:
        self.on_open = on_open
        self.on_find = on_find
        self.on_quit = on_quit
        self._hwnd = None
        self._icon = None
        self._nid = None
        self.ok = False
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="screencast-tray", daemon=True)
        self._wndproc = _WNDPROC(self._wnd_proc)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(3)

    def stop(self) -> None:
        hwnd = self._hwnd
        if hwnd:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
        self._thread.join(timeout=2)

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32
        try:
            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = _LRESULT
            user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
            user32.RegisterClassW.restype = wintypes.ATOM
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ]
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
            user32.LoadIconW.restype = wintypes.HICON
            user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            user32.GetMessageW.restype = ctypes.c_int
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
            shell32.Shell_NotifyIconW.restype = wintypes.BOOL
            class_name = "ScreenCastTVTray"
            wc = _WNDCLASSW()
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = kernel32.GetModuleHandleW(None)
            wc.lpszClassName = class_name
            if not user32.RegisterClassW(ctypes.byref(wc)) and kernel32.GetLastError() != 1410:
                return
            hwnd = user32.CreateWindowExW(
                0, class_name, "ScreenCastTVTray", 0, 0, 0, 0, 0, None, None, wc.hInstance, None
            )
            if not hwnd:
                return
            self._hwnd = hwnd
            self._icon = app_icon_handle(64) or user32.LoadIconW(None, ctypes.cast(32512, wintypes.LPCWSTR))
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = 0x00000001 | 0x00000002 | 0x00000004 | 0x00000080
            nid.uCallbackMessage = _WM_TRAY
            nid.hIcon = self._icon
            nid.szTip = "ScreenCastTV"
            added = bool(shell32.Shell_NotifyIconW(0, ctypes.byref(nid)))
            if not added:
                nid.cbSize = _NOTIFYICONDATAW.guidItem.offset
                added = bool(shell32.Shell_NotifyIconW(0, ctypes.byref(nid)))
            if not added:
                return
            nid.uVersion = 4
            shell32.Shell_NotifyIconW(4, ctypes.byref(nid))
            self._nid = nid
            self.ok = True
            self._ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            shell32.Shell_NotifyIconW(2, ctypes.byref(nid))
        finally:
            self._ready.set()

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == _WM_TRAY:
            click = int(lparam) & 0xFFFF
            if click in (_WM_LBUTTONUP, _WM_LBUTTONDBLCLK):
                self.on_open()
            elif click == _WM_RBUTTONUP:
                self._popup()
            return 0
        if msg == _WM_COMMAND:
            cmd = int(wparam) & 0xFFFF
            if cmd == _ID_OPEN:
                self.on_open()
            elif cmd == _ID_FIND:
                self.on_find()
            elif cmd == _ID_QUIT:
                self.on_quit()
            return 0
        if msg == _WM_DESTROY:
            ctypes.windll.user32.PostQuitMessage(0)
            return 0
        return ctypes.windll.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _popup(self) -> None:
        user32 = ctypes.windll.user32
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = wintypes.BOOL
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, 0, _ID_OPEN, "Открыть")
        user32.AppendMenuW(menu, 0, _ID_FIND, "Найти ТВ")
        user32.AppendMenuW(menu, 0x0800, 0, None)
        user32.AppendMenuW(menu, 0, _ID_QUIT, "Выход")
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self._hwnd)
        user32.TrackPopupMenu(menu, 0, pt.x, pt.y, 0, self._hwnd, None)
        user32.DestroyMenu(menu)


def activate_existing_instance() -> bool:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX)
    if not handle:
        return False
    activate_existing_instance._handle = handle
    if kernel32.GetLastError() != 183:
        return False
    user32 = ctypes.windll.user32
    for _ in range(6):
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if hwnd:
            user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
            return True
        time.sleep(0.15)
    return True


def parse_drop_paths(root: tk.Misc, data) -> list[str]:
    if not data:
        return []
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8", errors="replace")
    text = str(data).strip()
    if not text:
        return []
    try:
        parts = root.tk.splitlist(text)
    except Exception:
        parts = [text]
    return [part.strip() for part in parts if part.strip()]


def collect_copy_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        candidates: list[Path] = []
        if path.is_file():
            candidates.append(path)
        elif path.is_dir():
            nested = [
                child
                for child in path.rglob("*")
                if child.is_file() and not child.name.startswith(".")
            ]
            candidates.extend(sorted(nested)[:100])
        for item in candidates:
            key = str(item.resolve()) if item.exists() else str(item)
            if key not in seen:
                seen.add(key)
                files.append(item)
    return files


def create_root() -> tk.Tk:
    try:
        from tkinterdnd2 import TkinterDnD

        return TkinterDnD.Tk()
    except Exception:
        return tk.Tk()


def bundle_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def primary_screen_size() -> tuple[int, int]:
    import ctypes

    user32 = ctypes.windll.user32
    user32.SetProcessDPIAware()
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def find_ffmpeg() -> Path | None:
    bundled = APP_DIR / "ffmpeg" / "bin" / "ffmpeg.exe"
    if bundled.exists():
        return bundled
    for child in (APP_DIR / "ffmpeg").rglob("ffmpeg.exe") if (APP_DIR / "ffmpeg").exists() else []:
        return child
    which = shutil.which("ffmpeg")
    return Path(which) if which else None


def download_ffmpeg(log) -> Path:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = APP_DIR / "ffmpeg.zip"
    log("Скачиваю FFmpeg (один раз, ~80 МБ)…")

    def hook(block, block_size, total):
        if total > 0 and block % 40 == 0:
            pct = min(100, int(block * block_size * 100 / total))
            log(f"Загрузка FFmpeg: {pct}%")

    urllib.request.urlretrieve(FFMPEG_ZIP, zip_path, hook)
    dest = APP_DIR / "ffmpeg"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    log("Распаковываю FFmpeg…")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(dest)
    zip_path.unlink(missing_ok=True)
    found = next(dest.rglob("ffmpeg.exe"))
    log(f"FFmpeg готов: {found}")
    return found


def find_apk() -> Path | None:
    here = app_dir()
    bundled = bundle_dir()
    found: list[Path] = []
    seen: set[str] = set()
    for candidate in (
        bundled / "ScreenCastTV.apk",
        here / "ScreenCastTV.apk",
        here.parent / "сборки" / "ScreenCastTV.apk",
        here.parent / "сборки" / "Windows" / "ScreenCastTV.apk",
        here.parent / "ScreenCastTV.apk",
        APP_DIR / "ScreenCastTV.apk",
        here.parent / "app" / "build" / "outputs" / "apk" / "release" / "app-release.apk",
        here.parent / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk",
    ):
        if not candidate.is_file():
            continue
        key = str(candidate.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        found.append(candidate)
    if not found:
        return None
    return max(found, key=lambda path: apk_version_code(path) or 0)


def find_adb() -> Path | None:
    bundled = APP_DIR / "platform-tools" / "adb.exe"
    return bundled if bundled.is_file() else None


def download_adb(log) -> Path:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = APP_DIR / "platform-tools.zip"
    log("Скачиваю ADB (один раз)…")

    def hook(block, block_size, total):
        if total > 0 and block % 40 == 0:
            pct = min(100, int(block * block_size * 100 / total))
            log(f"Загрузка ADB: {pct}%")

    urllib.request.urlretrieve(ADB_ZIP, zip_path, hook)
    dest = APP_DIR / "platform-tools"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    log("Распаковываю ADB…")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(APP_DIR)
    zip_path.unlink(missing_ok=True)
    found = next((APP_DIR / "platform-tools").rglob("adb.exe"))
    log(f"ADB готов: {found}")
    return found


def format_mb(num: float) -> str:
    return f"{num / (1024 * 1024):.1f} МБ"


def format_bytes(num: int) -> str:
    if num < 1024:
        return f"{num} Б"
    kb = num / 1024
    if kb < 1024:
        return f"{kb:.0f} КБ"
    mb = kb / 1024
    if mb < 1024:
        return f"{mb:.1f} МБ"
    gb = mb / 1024
    if gb < 1024:
        return f"{gb:.1f} ГБ"
    return f"{gb / 1024:.2f} ТБ"


def parse_size_token(token: str) -> int | None:
    text = token.strip().upper().replace(",", ".")
    if text.isdigit():
        return int(text)
    match = re.fullmatch(r"([0-9]*\.?[0-9]+)([KMGTPE])I?B?", text)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2)
    mult = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4, "P": 1024**5, "E": 1024**6}
    return int(value * mult[unit])


def parse_df_output(text: str) -> tuple[int, int] | None:
    best: tuple[int, int, int] | None = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("filesystem"):
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        mount = parts[-1].lower()
        nums: list[int] = []
        humans: list[int] = []
        for part in parts[1:]:
            if part.endswith("%"):
                continue
            if part.isdigit():
                nums.append(int(part))
            else:
                parsed = parse_size_token(part)
                if parsed is not None:
                    humans.append(parsed)
        free_b = total_b = None
        if len(nums) >= 3:
            total, _used, free = nums[0], nums[1], nums[2]
            if total >= 10_000:
                total_b, free_b = total * 1024, free * 1024
            else:
                total_b, free_b = total, free
        elif len(humans) >= 3:
            total_b, _used, free_b = humans[0], humans[1], humans[2]
        elif len(humans) >= 2:
            total_b, free_b = humans[0], humans[-1]
        if free_b is None or total_b is None or total_b <= 0:
            continue
        score = 0
        if "emulated" in mount or "sdcard" in mount or mount.rstrip("/").endswith("data"):
            score = 2
        elif "data" in mount:
            score = 1
        cand = (score, free_b, total_b)
        if best is None or cand[0] > best[0]:
            best = cand
    if best is None:
        return None
    return best[1], best[2]


def read_tv_space(ip: str) -> tuple[int, int] | None:
    adb = find_adb()
    if adb is None:
        return None
    serial = tv_serial(ip)
    adb_run(adb, ["connect", serial], timeout=8)
    state = adb_run(adb, ["-s", serial, "get-state"], timeout=8)
    if "device" not in (state.stdout or "").lower():
        return None
    for args in (
        ["-s", serial, "shell", "df", "-P", "/sdcard"],
        ["-s", serial, "shell", "df", "/sdcard"],
        ["-s", serial, "shell", "df", "/storage/emulated/0"],
        ["-s", serial, "shell", "df", "/data"],
    ):
        try:
            result = adb_run(adb, args, timeout=12)
        except Exception:
            continue
        parsed = parse_df_output((result.stdout or "") + (result.stderr or ""))
        if parsed:
            return parsed
    return None


class ProgressReader:
    def __init__(self, path: Path, on_progress) -> None:
        self._fh = path.open("rb")
        self._on_progress = on_progress
        self._sent = 0
        self._total = path.stat().st_size
        self._last = 0.0

    def read(self, size: int = -1) -> bytes:
        chunk = self._fh.read(256 * 1024 if size is None or size < 0 else size)
        self._sent += len(chunk)
        now = time.monotonic()
        if chunk and now - self._last >= 0.2:
            self._last = now
            self._on_progress(self._sent, self._total)
        if not chunk:
            self._on_progress(self._sent, self._total)
        return chunk

    def close(self) -> None:
        self._fh.close()


def watch_remote_progress(
    adb: Path,
    serial: str,
    remote: str,
    total: int,
    stop: threading.Event,
    on_progress,
) -> None:
    while not stop.wait(0.4):
        size = remote_file_size(adb, serial, remote) or 0
        on_progress(min(size, total), total)


def adb_run(adb: Path, args: list[str], timeout: int = 90) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(adb), *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def tv_serial(ip: str) -> str:
    return ip if ":" in ip else f"{ip}:5555"


def plain_tv_name(name: str) -> str:
    """SSDP присылает технический баннер вместо имени — человеку он ничего не говорит."""
    text = (name or "").strip()
    if not text:
        return ""
    banner = ("/" in text) or ("upnp" in text.lower()) or ("sdk" in text.lower())
    return "" if banner else text


def tv_model_name(ip: str) -> str:
    """Настоящее имя телевизора по ADB, например MiTV-MOOQ1."""
    ready = adb_ready(ip)
    if ready is None:
        return ""
    out = adb_run(ready[0], ["-s", ready[1], "shell", "getprop", "ro.product.model"], timeout=6)
    return (out.stdout or "").strip().splitlines()[0].strip() if (out.stdout or "").strip() else ""


def adb_ready(ip: str) -> tuple[Path, str] | None:
    adb = find_adb()
    if adb is None:
        return None
    serial = tv_serial(ip)
    state = adb_run(adb, ["-s", serial, "get-state"], timeout=5)
    if "device" in (state.stdout or "").lower():
        return adb, serial
    host = ip.split(":")[0]
    if not adb_alive(host, 5555, 0.7):
        return None
    # Зависшее offline-подключение не даёт подключиться заново, пока его не сбросить.
    adb_run(adb, ["disconnect", serial], timeout=5)
    adb_run(adb, ["connect", serial], timeout=8)
    state = adb_run(adb, ["-s", serial, "get-state"], timeout=5)
    if "device" in (state.stdout or "").lower():
        return adb, serial
    return None


def capture_tv_screen(ip: str) -> bytes | None:
    """Кадр экрана ТВ через ADB. Работает даже когда наше приложение на ТВ закрыто."""
    ready = adb_ready(ip)
    if ready is None:
        return None
    adb, serial = ready
    try:
        shot = subprocess.run(
            [str(adb), "-s", serial, "exec-out", "screencap", "-p"],
            capture_output=True,
            timeout=12,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        return None
    data = shot.stdout or b""
    if shot.returncode != 0:
        return None
    # Оболочка некоторых ТВ (Xiaomi) печатает служебные строки перед картинкой.
    idx = data.find(b"\x89PNG\r\n\x1a\n")
    if idx < 0:
        return None
    return data[idx:]


def ensure_tv_adb(ip: str, log) -> tuple[Path, str] | None:
    ready = adb_ready(ip)
    if ready is not None:
        return ready
    adb = find_adb()
    if adb is None:
        try:
            adb = download_adb(log)
        except Exception as e:
            log(f"Не удалось получить ADB: {e}")
            return None
    host = ip.split(":")[0]
    serial = tv_serial(ip)
    if not adb_alive(host, 5555, 1.0):
        log(
            f"ADB на {host}:5555 не отвечает. На телевизоре: "
            "Параметры → Для разработчиков → Отладка по сети."
        )
        return None
    adb_run(adb, ["start-server"], timeout=15)
    log(f"ADB: {adb}")
    for _ in range(6):
        conn = adb_run(adb, ["connect", serial], timeout=10)
        text = ((conn.stdout or "") + (conn.stderr or "")).lower()
        msg = (conn.stdout or conn.stderr or "").strip()
        if msg:
            log(msg)
        if "unauthorized" in text or "failed to authenticate" in text:
            log("На ТВ нажмите «Разрешить» в запросе отладки.")
            time.sleep(2)
            continue
        if "unable to connect" in text or "refused" in text or "cannot connect" in text:
            log(f"ADB не открылся на {serial}. Проверьте «Отладка по сети».")
            return None
        state = adb_run(adb, ["-s", serial, "get-state"], timeout=8)
        if "device" in (state.stdout or "").lower():
            log(f"ТВ подключён по ADB: {serial}")
            return adb, serial
        time.sleep(1)
    log("ADB не подтверждён. На ТВ должен быть диалог «Разрешить отладку».")
    return None


def grant_tv_permissions(adb: Path, serial: str, log) -> None:
    """Без «доступа ко всем файлам» Android 11+ не даёт приложению стирать чужие файлы."""
    appop = adb_run(
        adb,
        ["-s", serial, "shell", "appops", "set", TV_PACKAGE, "MANAGE_EXTERNAL_STORAGE", "allow"],
        timeout=15,
    )
    out = ((appop.stdout or "") + (appop.stderr or "")).strip()
    if appop.returncode == 0 and not out:
        log("ТВ: разрешил удаление файлов из приложения.")
    elif out:
        log(f"ТВ: доступ ко всем файлам — {out}")
    for name in (
        "READ_MEDIA_VIDEO",
        "READ_MEDIA_AUDIO",
        "READ_MEDIA_IMAGES",
        "READ_EXTERNAL_STORAGE",
        "WRITE_EXTERNAL_STORAGE",
    ):
        adb_run(
            adb,
            ["-s", serial, "shell", "pm", "grant", TV_PACKAGE, f"android.permission.{name}"],
            timeout=15,
        )


_ANDROID_VERSION_CODE = 0x0101021B


def _axml_utf8_len(data: bytes, pos: int) -> tuple[int, int]:
    value = data[pos]
    pos += 1
    if value & 0x80:
        value = ((value & 0x7F) << 8) | data[pos]
        pos += 1
    return value, pos


def _axml_strings(chunk: bytes) -> list[str]:
    if len(chunk) < 28 or struct.unpack_from("<H", chunk, 0)[0] != 0x0001:
        return []
    _ctype, header_size, _size = struct.unpack_from("<HHI", chunk, 0)
    count, _styles, flags, strings_start, _styles_start = struct.unpack_from("<5I", chunk, 8)
    offsets = struct.unpack_from(f"<{count}I", chunk, header_size)
    utf8 = bool(flags & (1 << 8))
    strings: list[str] = []
    for offset in offsets:
        pos = strings_start + offset
        if pos >= len(chunk):
            strings.append("")
            continue
        if utf8:
            _chars, pos = _axml_utf8_len(chunk, pos)
            byte_len, pos = _axml_utf8_len(chunk, pos)
            strings.append(chunk[pos:pos + byte_len].decode("utf-8", "replace"))
            continue
        char_len = struct.unpack_from("<H", chunk, pos)[0]
        pos += 2
        if char_len & 0x8000:
            char_len = ((char_len & 0x7FFF) << 16) | struct.unpack_from("<H", chunk, pos)[0]
            pos += 2
        strings.append(chunk[pos:pos + char_len * 2].decode("utf-16-le", "replace"))
    return strings


def apk_version_code(path: Path) -> int | None:
    """versionCode из AndroidManifest внутри APK."""
    try:
        with zipfile.ZipFile(path) as bundle:
            manifest = bundle.read("AndroidManifest.xml")
    except Exception:
        return None
    if len(manifest) < 8 or struct.unpack_from("<H", manifest, 0)[0] != 0x0003:
        return None
    _ctype, header_size, file_size = struct.unpack_from("<HHI", manifest, 0)
    strings: list[str] = []
    name_index: int | None = None
    pos = header_size
    limit = min(len(manifest), file_size)
    while pos + 8 <= limit:
        ctype, cheader, csize = struct.unpack_from("<HHI", manifest, pos)
        if csize < 8 or pos + csize > limit:
            break
        chunk = manifest[pos:pos + csize]
        if ctype == 0x0001:
            strings = _axml_strings(chunk)
            for index, name in enumerate(strings):
                if name == "versionCode":
                    name_index = index
                    break
        elif ctype == 0x0180 and name_index is None:
            count = (csize - cheader) // 4
            ids = struct.unpack_from(f"<{count}I", chunk, cheader)
            for index, resource_id in enumerate(ids):
                if resource_id == _ANDROID_VERSION_CODE:
                    name_index = index
                    break
        elif ctype == 0x0102 and name_index is not None and len(chunk) >= 36:
            _ns, _el, attr_start, attr_size, attr_count = struct.unpack_from("<IIHHH", chunk, 16)
            if attr_size >= 20 and attr_count > 0:
                base = cheader + attr_start
                for attr in range(attr_count):
                    at = base + attr * attr_size
                    if at + 20 > len(chunk):
                        break
                    _ans, attr_name, _raw, _vsize, _res0, data_type, data = struct.unpack_from(
                        "<IIIHBBI", chunk, at
                    )
                    if attr_name == name_index and data_type in (0x10, 0x11):
                        return int(data)
        pos += csize
    return None


def tv_version_code(adb: Path, serial: str) -> int | None:
    result = adb_run(adb, ["-s", serial, "shell", "dumpsys", "package", TV_PACKAGE], timeout=20)
    text = (result.stdout or "") + "\n" + (result.stderr or "")
    if "Unable to find package" in text or TV_PACKAGE not in text:
        return None
    match = re.search(r"versionCode=(\d+)", text)
    if match is None:
        return None
    return int(match.group(1))


def install_app_on_tv(ip: str, log) -> bool:
    apk = find_apk()
    if apk is None:
        log("APK не найден — положите ScreenCastTV.apk рядом с программой.")
        return False
    ready = ensure_tv_adb(ip, log)
    if ready is None:
        return False
    adb, serial = ready
    log(f"Ставлю приложение на ТВ {serial}…")
    log(f"APK: {apk}")
    inst = adb_run(adb, ["-s", serial, "install", "-r", "-t", str(apk)], timeout=120)
    out = ((inst.stdout or "") + (inst.stderr or "")).strip()
    log(out or "adb install")
    ok = inst.returncode == 0 and "success" in out.lower()
    if not ok:
        return False
    try:
        grant_tv_permissions(adb, serial, log)
    except Exception as e:
        log(f"Права на ТВ: {e}")
    launch = adb_run(
        adb,
        ["-s", serial, "shell", "am", "start", "-n", TV_ACTIVITY],
        timeout=20,
    )
    log((launch.stdout or launch.stderr or "запускаю приложение").strip())
    time.sleep(2.5)
    return True


def shell_quote(path: str) -> str:
    return "'" + path.replace("'", "'\\''") + "'"


def safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w.\-]+", "_", name, flags=re.UNICODE)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    return cleaned or "file"


def remote_file_size(adb: Path, serial: str, remote: str) -> int | None:
    q = shell_quote(remote)
    for cmd in (
        ["-s", serial, "shell", f"stat -c %s {q}"],
        ["-s", serial, "shell", f"wc -c < {q}"],
    ):
        r = adb_run(adb, cmd, timeout=20)
        text = (r.stdout or "").strip().split()
        if text and text[-1].isdigit():
            return int(text[-1])
    return None


def push_one_file(adb: Path, serial: str, src: Path, remote_dir: str, log, on_progress=None) -> str | None:
    """Копирует файл на ТВ. Возвращает итоговый путь или None."""
    size = src.stat().st_size
    size_mb = size / (1024 * 1024)
    timeout = max(180, int(size_mb * 12) + 90)
    wanted = f"{remote_dir}/{src.name}"
    transport = f"{remote_dir}/{safe_filename(src.name)}"
    progress = on_progress or (lambda *_: None)
    adb_run(adb, ["-s", serial, "shell", f"mkdir -p {shell_quote(remote_dir)}"], timeout=15)

    def reconnect() -> None:
        adb_run(adb, ["disconnect", serial], timeout=10)
        time.sleep(1)
        adb_run(adb, ["connect", serial], timeout=15)
        time.sleep(1)

    def run_push() -> tuple[int, str]:
        stop = threading.Event()
        watcher = threading.Thread(
            target=watch_remote_progress,
            args=(adb, serial, transport, size, stop, progress),
            daemon=True,
        )
        watcher.start()
        proc = subprocess.Popen(
            [str(adb), "-s", serial, "push", str(src), transport],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
        finally:
            stop.set()
            watcher.join(timeout=1.5)
        return proc.returncode or 0, ((stdout or "") + (stderr or "")).strip()

    for attempt in range(1, 4):
        log(f"Попытка {attempt}/3: {src.name} → {transport}")
        progress(0, size)
        reconnect()
        code, out = run_push()
        if out:
            log(out)
        remote_size = remote_file_size(adb, serial, transport)
        push_ok = (
            code == 0
            and "protocol failure" not in out.lower()
            and (remote_size is None or remote_size == size)
        )
        if push_ok:
            progress(size, size)
            break
        log("Сбой ADB, пробую ещё раз…")
        adb_run(adb, ["-s", serial, "shell", f"rm -f {shell_quote(transport)}"], timeout=15)
        if attempt < 3:
            continue
        log("Пробую медленный способ через shell…")
        reconnect()
        reader = ProgressReader(src, progress)
        try:
            cat = subprocess.run(
                [str(adb), "-s", serial, "shell", f"cat > {shell_quote(transport)}"],
                stdin=reader,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
        finally:
            reader.close()
        cat_out = ((cat.stdout or b"") + (cat.stderr or b"")).decode("utf-8", errors="replace").strip()
        if cat_out:
            log(cat_out)
        remote_size = remote_file_size(adb, serial, transport)
        if cat.returncode != 0 or (remote_size is not None and remote_size != size):
            return None
        progress(size, size)
        break
    else:
        return None

    if transport != wanted:
        mv = adb_run(
            adb,
            ["-s", serial, "shell", f"mv -f {shell_quote(transport)} {shell_quote(wanted)}"],
            timeout=30,
        )
        if mv.returncode == 0:
            return wanted
        log("Имя с пробелами ТВ не принял — оставил безопасное имя.")
        return transport
    return transport


def folder_for_file(path: Path, chosen: str) -> str:
    if chosen in TV_FOLDERS:
        return TV_FOLDERS[chosen]
    suffix = path.suffix.lower()
    if suffix in {".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".m3u8"}:
        return TV_FOLDERS["Фильмы"]
    if suffix in {".mp3", ".flac", ".aac", ".wav", ".m4a", ".ogg"}:
        return TV_FOLDERS["Музыка"]
    if suffix in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}:
        return TV_FOLDERS["Фото"]
    return TV_FOLDERS["Загрузки"]


def push_files_to_tv(ip: str, files: list[Path], dest_label: str, log, on_progress=None) -> int:
    ready = ensure_tv_adb(ip, log)
    if ready is None:
        return 0
    adb, serial = ready
    try:
        grant_tv_permissions(adb, serial, log)
    except Exception as e:
        log(f"Права на ТВ: {e}")
    for folder in TV_FOLDERS.values():
        adb_run(adb, ["-s", serial, "shell", "mkdir", "-p", folder], timeout=15)
    real_files = []
    for src in files:
        if src.is_file():
            real_files.append(src)
        else:
            log(f"Нет файла: {src}")
    grand_total = sum(src.stat().st_size for src in real_files)
    done_before = 0
    ok = 0
    for index, src in enumerate(real_files, start=1):
        remote_dir = folder_for_file(src, dest_label)
        size_mb = src.stat().st_size / (1024 * 1024)
        log(f"Копирую {src.name} ({size_mb:.1f} МБ) → {remote_dir}")

        def file_progress(sent: int, total: int, index: int = index, done_before: int = done_before) -> None:
            if on_progress:
                on_progress(index, len(real_files), sent, total, done_before + sent, grand_total)

        remote = push_one_file(adb, serial, src, remote_dir, log, on_progress=file_progress)
        if remote is None:
            log(f"Не скопировался: {src.name}")
            done_before += src.stat().st_size
            continue
        log(f"Готово: {remote}")
        adb_run(
            adb,
            ["-s", serial, "shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", f"file://{remote}"],
            timeout=15,
        )
        done_before += src.stat().st_size
        if on_progress:
            on_progress(index, len(real_files), src.stat().st_size, src.stat().st_size, done_before, grand_total)
        ok += 1
    return ok


VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".m4v", ".3gp"}
AUDIO_EXTS = {
    ".mp3", ".flac", ".aac", ".wav", ".m4a", ".ogg", ".wma",
    ".ac3", ".eac3", ".dts", ".mka", ".opus",
}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/x-m4v",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
    ".mov": "video/quicktime",
    ".ts": "video/mp2t",
    ".3gp": "video/3gpp",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".wma": "audio/x-ms-wma",
    ".ac3": "audio/ac3",
    ".eac3": "audio/eac3",
    ".dts": "audio/vnd.dts",
    ".mka": "audio/x-matroska",
    ".opus": "audio/opus",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


def media_kind(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in VIDEO_EXTS:
        return "video"
    if suffix in AUDIO_EXTS:
        return "audio"
    if suffix in IMAGE_EXTS:
        return "image"
    return None


def media_key(path: Path) -> str:
    raw = str(path).lower().encode("utf-8", errors="replace")
    return hashlib.sha1(raw).hexdigest()[:16]


def scan_playable(folder: Path, limit: int = 800) -> list[Path]:
    """Фильмы и музыка. Фото не отдаём — на ТВ их отсекает тумблер."""
    allowed = VIDEO_EXTS | AUDIO_EXTS
    found: list[Path] = []
    for root, dirs, names in os.walk(folder):
        dirs[:] = [item for item in dirs if not item.startswith(".")][:40]
        for name in names:
            if name.startswith("."):
                continue
            lower = name.lower()
            if lower.endswith((".crdownload", ".part", ".tmp", ".download", ".!qb", ".aria2")):
                continue
            path = Path(root) / name
            if path.suffix.lower() not in allowed:
                continue
            found.append(path)
            if len(found) >= limit:
                return found
    return found


def local_ip_for(target: str) -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((target, 9))
        return sock.getsockname()[0]
    except Exception:
        return ""
    finally:
        sock.close()


def tcp_open(host: str, port: int, timeout: float = 0.25) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


_ADB_CNXN = 0x4E584E43
_ADB_AUTH = 0x48545541
_ADB_HELLO = b"host::screencasttv\x00"


def _adb_message(command: int, arg0: int, arg1: int, payload: bytes) -> bytes:
    checksum = sum(payload) & 0xFFFFFFFF
    header = struct.pack(
        "<6I", command, arg0, arg1, len(payload), checksum, command ^ 0xFFFFFFFF
    )
    return header + payload


def _recv_exact(sock: socket.socket, size: int) -> bytes | None:
    data = b""
    while len(data) < size:
        try:
            part = sock.recv(size - len(data))
        except OSError:
            return None
        if not part:
            return None
        data += part
    return data


def adb_alive(host: str, port: int = 5555, timeout: float = 0.7) -> bool:
    """Настоящий ADB, а не просто «открытый» порт.

    Антивирусы, VPN и Docker-прокси на Windows отвечают на connect за любой адрес
    подсети, поэтому проверки порта недостаточно — нужен ADB-хендшейк. Эхо-прокси
    отсекаем тем, что устройство обязано вернуть свой баннер, а не наш запрос.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        sock.sendall(_adb_message(_ADB_CNXN, 0x01000000, 256 * 1024, _ADB_HELLO))
        header = _recv_exact(sock, 24)
        if header is None:
            return False
        command, _, _, length, _, magic = struct.unpack("<6I", header)
        if magic != (command ^ 0xFFFFFFFF):
            return False
        if command == _ADB_AUTH:
            return True
        if command != _ADB_CNXN:
            return False
        banner = _recv_exact(sock, length) if 0 < length <= 4096 else b""
        return bool(banner) and banner != _ADB_HELLO and b"::" in banner
    except OSError:
        return False
    finally:
        sock.close()


def is_home_lan_ip(ip: str) -> bool:
    """Обычный домашний Wi‑Fi/LAN. Не Docker, не WSL, не Hyper-V, не эмулятор."""
    host = normalize_tv_ip(ip)
    if not host:
        return False
    if host.startswith("10.0.2."):
        return False  # стандартная внутренняя сеть эмулятора Android (QEMU)
    if host.startswith("192.168."):
        third = int(host.split(".")[2])
        return third not in (56, 137)
    return host.startswith("10.")


def local_ipv4s() -> list[str]:
    found: list[str] = []
    for target in ("8.8.8.8", "1.1.1.1"):
        ip = local_ip_for(target)
        if ip and ip not in found and not ip.startswith("127."):
            found.append(ip)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in found:
                found.append(ip)
    except OSError:
        pass
    return [ip for ip in found if not ip.startswith("169.254.") and is_home_lan_ip(ip)]


def subnet_hosts(ip: str) -> list[str]:
    parts = ip.split(".")
    if len(parts) != 4:
        return []
    prefix = ".".join(parts[:3])
    try:
        mine = int(parts[3])
    except ValueError:
        return []
    return [f"{prefix}.{i}" for i in range(1, 255) if i != mine]


_TV_HINTS = (
    "tv", "android", "google", "bravia", "webos", "tizen", "roku",
    "chromecast", "dlnadoc", "smart", "firetv", "xiaomi", "sony",
    "samsung", "philips", "hisense", "media renderer", "mediarenderer",
)


def _ssdp_headers(text: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in text.splitlines()[1:]:
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        headers[key.strip().lower()] = value.strip()
    return headers


def _ssdp_name(headers: dict[str, str]) -> str:
    raw = headers.get("server") or headers.get("st") or "ТВ"
    name = re.sub(r"UPnP/\d+(\.\d+)?", "", raw, flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" /-")
    return (name[:48] if name else "ТВ")


def _ssdp_is_tv(headers: dict[str, str], raw: str) -> bool:
    blob = (" ".join(headers.values()) + " " + raw).lower()
    return any(hint in blob for hint in _TV_HINTS)


def _ssdp_payload(st: str) -> bytes:
    return (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        "MAN: \"ssdp:discover\"\r\n"
        "MX: 2\r\n"
        f"ST: {st}\r\n"
        "\r\n"
    ).encode("ascii")


def ssdp_discover(seconds: float = 2.0) -> dict[str, str]:
    found: dict[str, str] = {}
    locals_ = local_ipv4s() or [""]
    deadline = time.time() + seconds
    sockets: list[socket.socket] = []
    try:
        for local in locals_:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.settimeout(0.3)
            try:
                if local:
                    sock.bind((local, 0))
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            except OSError:
                sock.close()
                continue
            sockets.append(sock)
            for st in ("ssdp:all", "upnp:rootdevice", "urn:schemas-upnp-org:device:MediaRenderer:1"):
                try:
                    sock.sendto(_ssdp_payload(st), ("239.255.255.250", 1900))
                except OSError:
                    pass
        while time.time() < deadline and sockets:
            for sock in sockets:
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    continue
                ip = normalize_tv_ip(addr[0])
                if not ip or not is_home_lan_ip(ip):
                    continue
                text = data.decode("utf-8", errors="ignore")
                headers = _ssdp_headers(text)
                if not _ssdp_is_tv(headers, text):
                    continue
                found[ip] = _ssdp_name(headers)
    finally:
        for sock in sockets:
            sock.close()
    return found


SCAN_SANE_LIMIT = 12


def scan_adb_hosts(timeout: float = 0.7) -> tuple[set[str], bool]:
    """Ищет в подсети устройства с ADB. Второе значение — «сеть врёт про порты»."""
    hosts: list[str] = []
    seen: set[str] = set()
    for ip in local_ipv4s():
        if not is_home_lan_ip(ip):
            continue
        for host in subnet_hosts(ip):
            if host not in seen:
                seen.add(host)
                hosts.append(host)
    found: set[str] = set()
    if not hosts:
        return found, False
    with ThreadPoolExecutor(max_workers=96) as pool:
        futs = {pool.submit(adb_alive, host, 5555, timeout): host for host in hosts}
        for fut in as_completed(futs):
            if fut.result():
                found.add(futs[fut])
    if len(found) > SCAN_SANE_LIMIT:
        return set(), True
    return found, False


_MATROSKA_SUFFIXES = {".mkv", ".mka", ".mks", ".mk3d", ".webm"}
_HEADER_PATCHES: dict[tuple[str, int, int], tuple[int, bytes] | None] = {}
_HEADER_PATCH_LOCK = threading.Lock()
_NEED_MORE = object()


def matroska_header_patch(path: Path) -> tuple[int, bytes] | None:
    """Правка начала MKV: в первый SeekHead добавляется прямая ссылка на Cues.

    Старые сборки оставляют в начале только ссылку на второй SeekHead в конце файла.
    Media3 до кластеров тот хвост не открывает, помечает ролик как неперематываемый,
    и любой seek уходит в ноль. Размер файла и смещения кластеров не меняются.
    """
    try:
        if path.suffix.lower() not in _MATROSKA_SUFFIXES:
            return None
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    with _HEADER_PATCH_LOCK:
        if key in _HEADER_PATCHES:
            return _HEADER_PATCHES[key]
    try:
        patch = _matroska_cues_patch(path, stat.st_size)
    except OSError:
        return None
    except Exception:
        patch = None
    with _HEADER_PATCH_LOCK:
        if len(_HEADER_PATCHES) > 128:
            _HEADER_PATCHES.clear()
        _HEADER_PATCHES[key] = patch
    return patch


def _matroska_cues_patch(path: Path, file_size: int) -> tuple[int, bytes] | None:
    if file_size < 64:
        return None
    with path.open("rb") as handle:
        blob = bytearray()
        plan: object = _NEED_MORE
        while plan is _NEED_MORE:
            if len(blob) >= file_size or len(blob) >= 4 * 1024 * 1024:
                return None
            chunk = handle.read(min(64 * 1024, file_size - len(blob)))
            if not chunk:
                return None
            blob.extend(chunk)
            plan = _plan_header_patch(blob, file_size)
        if plan is None:
            return None
        region_at, region_end, entries, chains, segment_data = plan
        cues_rel = _resolve_cues_offset(handle, file_size, segment_data, chains)
        if cues_rel is None:
            return None
        cues_abs = segment_data + cues_rel
        if region_at <= cues_abs < region_end:
            return None
        if not _is_cues_element(handle, cues_abs, file_size):
            return None
        length = region_end - region_at
        patched = _fit_seek_head(_entries_with_cues(entries, cues_rel), length)
        if patched is None:
            patched = _fit_seek_head([(0x1C53BB6B, cues_rel)], length)
        if patched is None or not _patch_checks_out(blob, region_at, region_end, patched, cues_rel):
            return None
        return region_at, patched


def _plan_header_patch(blob: bytearray, file_size: int):
    if len(blob) < 32:
        return _NEED_MORE
    pos = 0
    segment = None
    while pos + 4 <= len(blob):
        element = _element_at(blob, pos)
        if element is None:
            return _NEED_MORE
        eid, _start, data, end, unknown = element
        if eid == 0x1A45DFA3:
            if unknown or end > file_size:
                return None
            if end > len(blob):
                return _NEED_MORE
            kind = _doctype(blob, data, end)
            if kind is not None and kind not in {"matroska", "webm"}:
                return None
            pos = end
            continue
        if eid == 0x18538067:
            segment = element
            break
        if unknown or end > file_size:
            return None
        if end > len(blob):
            return _NEED_MORE
        pos = end
    if segment is None:
        return _NEED_MORE if len(blob) < file_size else None
    _eid, _start, segment_data, segment_end, segment_unknown = segment
    if segment_unknown:
        segment_end = file_size
    elif segment_end > file_size:
        return None
    pos = segment_data
    region_at = None
    region_end = None
    entries = None
    chains: list[int] = []
    while pos < segment_end:
        element = _element_at(blob, pos)
        if element is None:
            return _NEED_MORE
        eid, start, data, end, unknown = element
        if unknown or end > file_size:
            return None
        if eid == 0x1C53BB6B:
            return None
        if eid == 0x1F43B675:
            if region_at is None or start != region_end:
                return None
            break
        if eid == 0x114D9B74:
            if end > len(blob):
                return _NEED_MORE
            parsed = _parse_seek_body(blob, data, end)
            if parsed is None:
                return None
            if any(seek_id == 0x1C53BB6B for seek_id, _pos in parsed):
                return None
            chains.extend(rel for seek_id, rel in parsed if seek_id == 0x114D9B74)
            if region_at is None:
                region_at = start
                region_end = end
                entries = parsed
            else:
                break
            pos = end
            continue
        if region_at is not None and eid == 0xEC and start == region_end:
            if end - region_at > 8192:
                break
            if end > len(blob):
                return _NEED_MORE
            region_end = end
            pos = end
            continue
        if region_at is not None:
            if start != region_end:
                return None
            break
        if end > len(blob):
            return _NEED_MORE
        pos = end
    else:
        if region_at is None or segment_end > len(blob):
            return None
    if region_at is None or region_end is None or not entries or not chains:
        return None
    if region_end > len(blob):
        return _NEED_MORE
    return region_at, region_end, entries, chains, segment_data


def _doctype(blob: bytearray, start: int, end: int) -> str | None:
    pos = start
    while pos + 2 <= end:
        element = _element_at(blob, pos)
        if element is None or element[4] or element[3] > end:
            return None
        if element[0] == 0x4282:
            return bytes(blob[element[2]:element[3]]).decode("ascii", "replace").strip("\x00").lower()
        pos = element[3]
    return None


def _resolve_cues_offset(handle, file_size: int, segment_data: int, seeds: list[int]) -> int | None:
    seen: set[int] = set()
    pending = list(seeds)
    while pending and len(seen) < 8:
        rel = pending.pop(0)
        if rel in seen or rel < 0:
            continue
        seen.add(rel)
        absolute = segment_data + rel
        found = _read_master_body(handle, absolute, file_size)
        if found is None:
            if _is_cues_element(handle, absolute, file_size):
                return rel
            continue
        eid, payload = found
        if eid == 0x1C53BB6B:
            return rel
        if eid != 0x114D9B74:
            continue
        parsed = _parse_seek_body(payload, 0, len(payload))
        if parsed is None:
            continue
        for seek_id, pos in parsed:
            if seek_id == 0x1C53BB6B:
                return pos
            if seek_id == 0x114D9B74 and pos not in seen:
                pending.append(pos)
    return None


def _is_cues_element(handle, absolute: int, file_size: int) -> bool:
    if absolute < 0 or absolute + 5 >= file_size:
        return False
    handle.seek(absolute)
    element = _element_at(handle.read(12), 0)
    if element is None:
        return False
    eid, start, data, end, unknown = element
    if eid != 0x1C53BB6B or start != 0 or unknown or end <= data:
        return False
    return absolute + end <= file_size and end - data <= 64 * 1024 * 1024


def _read_master_body(handle, absolute: int, file_size: int) -> tuple[int, bytes] | None:
    if absolute < 0 or absolute + 2 >= file_size:
        return None
    handle.seek(absolute)
    header = handle.read(12)
    element = _element_at(header, 0)
    if element is None:
        return None
    eid, start, data, end, unknown = element
    if start != 0 or unknown or end > 1_000_000 or absolute + end > file_size or end < data:
        return None
    if len(header) >= end:
        raw = header[:end]
    else:
        handle.seek(absolute)
        raw = handle.read(end)
    if len(raw) != end:
        return None
    return eid, raw[data:end]


def _entries_with_cues(entries: list[tuple[int, int]], cues_rel: int) -> list[tuple[int, int]]:
    kept = [(eid, pos) for eid, pos in entries if eid != 0x114D9B74]
    if any(eid == 0x1C53BB6B for eid, _pos in kept):
        return kept
    return kept + [(0x1C53BB6B, cues_rel)]


def _patch_checks_out(blob: bytearray, region_at: int, region_end: int, patched: bytes, cues_rel: int) -> bool:
    if len(patched) != region_end - region_at or region_at < 0 or region_end > len(blob):
        return False
    merged = bytearray(blob[:region_end])
    merged[region_at:region_end] = patched
    element = _element_at(merged, region_at)
    if element is None or element[0] != 0x114D9B74 or element[1] != region_at or element[4]:
        return False
    if element[3] > region_end:
        return False
    parsed = _parse_seek_body(merged, element[2], element[3])
    if not parsed or not any(eid == 0x1C53BB6B and pos == cues_rel for eid, pos in parsed):
        return False
    pos = element[3]
    while pos < region_end:
        void = _element_at(merged, pos)
        if void is None or void[0] != 0xEC or void[4] or void[3] > region_end:
            return False
        pos = void[3]
    return pos == region_end


def _fit_seek_head(entries: list[tuple[int, int]], region: int) -> bytes | None:
    if not entries or region < 8:
        return None
    for extra in range(4):
        try:
            parts = [
                _encode_seek(eid, pos, extra if index == len(entries) - 1 else 0)
                for index, (eid, pos) in enumerate(entries)
            ]
            head = _encode_element(0x114D9B74, b"".join(parts))
        except ValueError:
            return None
        if len(head) > region:
            return None
        void = _encode_void(region - len(head))
        if void is not None and len(head) + len(void) == region:
            return head + void
    return None


def _encode_seek(eid: int, position: int, extra_zeros: int) -> bytes:
    body = _encode_element(0x53AB, _encode_id(eid)) + _encode_element(
        0x53AC, _encode_uint(position, extra_zeros)
    )
    return _encode_element(0x4DBB, body)


def _encode_element(eid: int, payload: bytes) -> bytes:
    return _encode_id(eid) + _encode_vint(len(payload)) + payload


def _encode_id(eid: int) -> bytes:
    width = 1
    while eid >= (1 << (8 * width)):
        width += 1
        if width > 4:
            raise ValueError(eid)
    return eid.to_bytes(width, "big")


def _encode_uint(value: int, extra_zeros: int = 0) -> bytes:
    if value < 0:
        raise ValueError(value)
    width = max(1, (value.bit_length() + 7) // 8) + extra_zeros
    if width > 8:
        raise ValueError(value)
    return value.to_bytes(width, "big")


def _encode_vint(value: int) -> bytes:
    if value < 0:
        raise ValueError(value)
    for width in range(1, 9):
        if value < (1 << (7 * width)) - 1:
            return (value | (1 << (7 * width))).to_bytes(width, "big")
    raise ValueError(value)


def _encode_void(total: int) -> bytes | None:
    if total == 0:
        return b""
    for width in range(1, 9):
        payload = total - 1 - width
        if payload < 0:
            continue
        try:
            vint = _encode_vint(payload)
        except ValueError:
            continue
        if len(vint) == width:
            return bytes((0xEC,)) + vint + bytes(payload)
    return None


def _parse_seek_body(buf, start: int, end: int) -> list[tuple[int, int]] | None:
    entries: list[tuple[int, int]] = []
    pos = start
    while pos + 2 <= end:
        element = _element_at(buf, pos)
        if element is None or element[4] or element[3] > end:
            return None
        if element[0] == 0x4DBB:
            one = _parse_one_seek(buf, element[2], element[3])
            if one is None:
                return None
            entries.append(one)
        pos = element[3]
    if pos != end:
        return None
    return entries


def _parse_one_seek(buf, start: int, end: int) -> tuple[int, int] | None:
    seek_id = None
    seek_pos = None
    pos = start
    while pos + 2 <= end:
        element = _element_at(buf, pos)
        if element is None or element[4] or element[3] > end:
            return None
        if element[0] == 0x53AB:
            raw = bytes(buf[element[2]:element[3]])
            if not 1 <= len(raw) <= 4:
                return None
            seek_id = int.from_bytes(raw, "big")
        elif element[0] == 0x53AC:
            raw = bytes(buf[element[2]:element[3]])
            if not 1 <= len(raw) <= 8:
                return None
            seek_pos = int.from_bytes(raw, "big")
        pos = element[3]
    if seek_id is None or seek_pos is None or pos != end:
        return None
    return seek_id, seek_pos


def _element_at(buf, pos: int):
    if pos < 0 or pos >= len(buf):
        return None
    ident = _read_id(buf, pos)
    if ident is None:
        return None
    eid, id_len = ident
    size = _read_vint(buf, pos + id_len)
    if size is None:
        return None
    value, size_len, unknown = size
    data = pos + id_len + size_len
    end = data if unknown else data + value
    return eid, pos, data, end, unknown


def _read_id(buf, pos: int):
    if pos >= len(buf):
        return None
    first = buf[pos]
    if first == 0:
        return None
    width = 1
    mask = 0x80
    while first & mask == 0:
        width += 1
        mask >>= 1
        if width > 4:
            return None
    if pos + width > len(buf):
        return None
    value = 0
    for index in range(width):
        value = (value << 8) | buf[pos + index]
    return value, width


def _read_vint(buf, pos: int):
    if pos >= len(buf):
        return None
    first = buf[pos]
    if first == 0:
        return None
    width = 1
    mask = 0x80
    while first & mask == 0:
        width += 1
        mask >>= 1
        if width > 8:
            return None
    if pos + width > len(buf):
        return None
    value = buf[pos] & ((1 << (8 - width)) - 1)
    for index in range(1, width):
        value = (value << 8) | buf[pos + index]
    unknown = value == (1 << (7 * width)) - 1
    return value, width, unknown


def _stream_range(handle, out, start: int, length: int, patch: tuple[int, bytes] | None) -> None:
    handle.seek(start)
    left = length
    pos = start
    patch_at = -1
    patch_end = -1
    patch_bytes = b""
    if patch:
        patch_at, patch_bytes = patch
        patch_end = patch_at + len(patch_bytes)
    while left > 0:
        chunk = handle.read(min(256 * 1024, left))
        if not chunk:
            break
        if patch_at >= 0 and pos < patch_end and pos + len(chunk) > patch_at:
            buf = bytearray(chunk)
            lo = max(pos, patch_at)
            hi = min(pos + len(chunk), patch_end)
            buf[lo - pos:hi - pos] = patch_bytes[lo - patch_at:hi - patch_at]
            chunk = bytes(buf)
        out.write(chunk)
        left -= len(chunk)
        pos += len(chunk)


def parse_byte_range(header: str, size: int) -> tuple[int, int] | None:
    text = (header or "").strip().lower()
    if not text.startswith("bytes="):
        return None
    spec = text[len("bytes="):].split(",")[0].strip()
    if "-" not in spec:
        return None
    first, _, last = spec.partition("-")
    try:
        if not first:
            tail = int(last)
            if tail <= 0:
                return None
            return max(0, size - tail), size - 1
        start = int(first)
        end = int(last) if last else size - 1
    except ValueError:
        return None
    if start < 0 or start >= size:
        return None
    return start, min(end, size - 1)


class MediaLibrary:
    """Файлы, которые ТВ может смотреть по сети, без копирования."""

    def __init__(self, on_change=None) -> None:
        self.lock = threading.Lock()
        self.folder: Path | None = None
        self.items: dict[str, Path] = {}
        self.extra: dict[str, Path] = {}
        self.on_change = on_change
        self.serving = 0
        self.last_serve = 0.0
        self._next_busy_scan = 0.0
        self._stop = threading.Event()
        threading.Thread(target=self._watch, name="screencast-lib", daemon=True).start()

    def set_folder(self, folder: Path | None) -> int:
        found = self._scan(folder)
        with self.lock:
            self.folder = folder
            self.items = found
            return len(found)

    def _scan(self, folder: Path | None) -> dict[str, Path]:
        found: dict[str, Path] = {}
        if folder and folder.is_dir():
            for path in scan_playable(folder):
                found[media_key(path)] = path
        return found

    def _watch(self) -> None:
        while not self._stop.wait(4.0):
            with self.lock:
                folder = self.folder
                busy = self.serving > 0 or time.time() - self.last_serve < 20.0
                wait_busy = self._next_busy_scan
            if folder is None:
                continue
            # Пока фильм открыт, полный обход реже, но новый файл всё равно появляется.
            if busy and time.time() < wait_busy:
                continue
            found = self._scan(folder)
            if busy:
                with self.lock:
                    self._next_busy_scan = time.time() + 12.0
            with self.lock:
                if self.folder != folder:
                    continue
                changed = found != self.items
                self.items = found
                count = len(found)
            if changed and self.on_change:
                try:
                    self.on_change(count)
                except Exception:
                    pass

    def rescan(self) -> int:
        return self.set_folder(self.folder)

    def share_file(self, path: Path) -> str:
        key = media_key(path)
        with self.lock:
            self.extra[key] = path
        return key + path.suffix.lower()

    def resolve(self, request: str) -> Path | None:
        key = request.split(".")[0].strip()
        with self.lock:
            return self.items.get(key) or self.extra.get(key)

    def begin_serve(self) -> None:
        with self.lock:
            self.serving += 1

    def end_serve(self) -> None:
        with self.lock:
            self.serving = max(0, self.serving - 1)
            self.last_serve = time.time()

    def listing(self) -> list[dict]:
        with self.lock:
            merged = dict(self.items)
            for key, path in self.extra.items():
                merged.setdefault(key, path)
        root = self.folder
        result = []
        for key, path in merged.items():
            try:
                size = path.stat().st_size
            except OSError:
                continue
            folder = str(path.parent)
            if root is not None:
                try:
                    folder = str(path.parent.relative_to(root)).replace("\\", "/")
                    if folder == ".":
                        folder = ""
                except ValueError:
                    pass
            result.append({
                "id": key + path.suffix.lower(),
                "name": path.name,
                "size": size,
                "kind": media_kind(path) or "other",
                "dir": folder,
            })
        result.sort(key=lambda item: (item["dir"].lower(), item["name"].lower()))
        return result


SOFT_VIDEO_EXTS = {".avi", ".divx", ".xvid", ".wmv", ".asf", ".flv"}
# Эти кодеки телевизор играет своим аппаратным декодером. Остальное — Xvid и похожие.
HARD_VIDEO_CODECS = {"h264", "avc", "hevc", "h265", "av1", "vp9", "vp8", "mpeg2video", "mjpeg"}


def video_codec(ffmpeg: Path, path: Path) -> str:
    probe = ffmpeg.with_name("ffprobe.exe")
    tool = probe if probe.is_file() else ffmpeg
    if tool == probe:
        cmd = [
            str(probe), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path),
        ]
    else:
        cmd = [str(ffmpeg), "-hide_banner", "-i", str(path)]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if tool == probe:
        return (result.stdout or "").strip().splitlines()[0].strip().lower() if result.stdout else ""
    for line in (result.stderr or "").splitlines():
        if "Video:" in line:
            part = line.split("Video:", 1)[1].strip()
            return part.split()[0].strip().lower().rstrip(",")
    return ""


def media_duration(ffmpeg: Path, path: Path) -> float:
    probe = ffmpeg.with_name("ffprobe.exe")
    if not probe.is_file():
        return 0.0
    try:
        result = subprocess.run(
            [
                str(probe), "-v", "error", "-show_entries", "format=duration",
                "-of", "csv=p=0", str(path),
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
        return max(0.0, float((result.stdout or "").strip() or 0))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return 0.0


class TranscodeHub:
    """Xvid и прочий MPEG-4 Part 2 отдаём как H.264 HLS. H.264/H.265 не трогаем."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.codecs: dict[tuple, str] = {}
        self.jobs: dict[str, HlsJob] = {}

    def codec_of(self, path: Path, ffmpeg: Path) -> str:
        try:
            stat = path.stat()
        except OSError:
            return ""
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        with self.lock:
            cached = self.codecs.get(key)
        if cached is not None:
            return cached
        name = video_codec(ffmpeg, path)
        with self.lock:
            self.codecs[key] = name
        return name

    def needs_fix(self, path: Path, ffmpeg: Path | None) -> bool:
        if ffmpeg is None or not ffmpeg.is_file():
            return False
        if path.suffix.lower() not in SOFT_VIDEO_EXTS:
            return False
        codec = self.codec_of(path, ffmpeg)
        if not codec:
            return False
        return codec not in HARD_VIDEO_CODECS

    def ready(self, path: Path) -> bool:
        folder = self._folder(path)
        playlist = folder / "index.m3u8"
        if not playlist.is_file():
            return False
        try:
            return "EXT-X-ENDLIST" in playlist.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False

    def job_for(self, path: Path, ffmpeg: Path, notify, library=None) -> "HlsJob":
        folder = self._folder(path)
        with self.lock:
            job = self.jobs.get(str(folder))
            if job is None:
                job = HlsJob(path, folder, ffmpeg, notify, library)
                self.jobs[str(folder)] = job
        job.ensure()
        return job

    def stop_all(self) -> None:
        with self.lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            job.stop()

    def _folder(self, path: Path) -> Path:
        try:
            stat = path.stat()
            token = f"{media_key(path)}-{stat.st_size}-{int(stat.st_mtime)}"
        except OSError:
            token = media_key(path)
        return APP_DIR / "transcode" / token


class HlsJob:
    def __init__(self, source: Path, folder: Path, ffmpeg: Path, notify, library=None) -> None:
        self.source = source
        self.folder = folder
        self.ffmpeg = ffmpeg
        self.notify = notify
        self.library = library
        self.ready = threading.Event()
        self.done = False
        self.error = ""
        self.duration = 0.0
        self.proc: subprocess.Popen | None = None
        self._start_lock = threading.Lock()
        self._started = False
        self._stopped = False

    def ensure(self) -> None:
        with self._start_lock:
            if self._started:
                return
            self._started = True
        threading.Thread(target=self._run, name="screencast-hls", daemon=True).start()

    def wait_playlist(self, timeout: float = 25.0) -> bool:
        playlist = self.folder / "index.m3u8"
        deadline = time.time() + timeout
        while time.time() < deadline:
            if playlist.is_file() and playlist.stat().st_size > 0:
                return True
            if self.ready.is_set() and self.error:
                return False
            time.sleep(0.1)
        return playlist.is_file()

    def wait_segment(self, name: str, timeout: float = 20.0) -> Path | None:
        target = self.folder / name
        deadline = time.time() + timeout
        while time.time() < deadline:
            if target.is_file() and target.stat().st_size > 0:
                return target
            proc = self.proc
            if self.done or (proc is not None and proc.poll() is not None and not target.is_file()):
                return target if target.is_file() else None
            time.sleep(0.1)
        return target if target.is_file() else None

    def encoded_seconds(self) -> float:
        try:
            text = (self.folder / "index.m3u8").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return 0.0
        total = 0.0
        for line in text.splitlines():
            if not line.startswith("#EXTINF:"):
                continue
            try:
                total += float(line.split(":", 1)[1].split(",", 1)[0])
            except ValueError:
                pass
        return total

    def percent(self) -> int:
        if self.done:
            return 100
        encoded = self.encoded_seconds()
        try:
            text = (self.folder / "index.m3u8").read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if "EXT-X-ENDLIST" in text:
            return 100
        if self.duration <= 1 or encoded <= 0:
            return 0
        return min(99, int(encoded * 100 / self.duration))

    def stop(self) -> None:
        self._stopped = True
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _run(self) -> None:
        if self.library is not None:
            self.library.begin_serve()
        try:
            self._encode()
        finally:
            if self.library is not None:
                self.library.end_serve()

    def _encode(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.duration = media_duration(self.ffmpeg, self.source)
        playlist = self.folder / "index.m3u8"
        if playlist.is_file() and "EXT-X-ENDLIST" in playlist.read_text(encoding="utf-8", errors="replace"):
            self.done = True
            self.ready.set()
            return
        if self.notify:
            self.notify(f"Перекодирую в H.264: {self.source.name}")
        for encoder, audio in (("h264_mf", "copy"), ("h264_mf", "aac"), ("libx264", "aac")):
            if self._stopped:
                return
            self._clear_partial()
            if self._attempt(encoder, audio):
                self.ready.set()
                if self.done and self.notify:
                    self.notify(f"H.264 готов: {self.source.name}")
                return
        self.error = "перекодирование не удалось"
        self.ready.set()
        if self.notify and not self._stopped:
            self.notify(f"Не удалось перекодировать {self.source.name}")

    def _clear_partial(self) -> None:
        if not self.folder.exists():
            return
        for item in self.folder.glob("*"):
            try:
                item.unlink()
            except OSError:
                pass

    def _attempt(self, encoder: str, audio: str) -> bool:
        playlist = self.folder / "index.m3u8"
        cmd = [
            str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(self.source),
            "-map", "0:v:0",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
            "-c:v", encoder,
        ]
        if encoder == "libx264":
            cmd += ["-preset", "veryfast", "-crf", "23"]
        else:
            cmd += ["-b:v", "2000k"]
        if audio == "copy":
            cmd += ["-map", "0:a", "-c:a", "copy"]
        else:
            cmd += ["-map", "0:a:0", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k"]
        cmd += [
            "-f", "hls", "-hls_time", "4", "-hls_list_size", "0", "-hls_playlist_type", "event",
            "-hls_flags", "independent_segments",
            "-hls_segment_filename", str(self.folder / "seg%05d.ts"),
            str(playlist),
        ]
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError:
            return False
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if playlist.is_file() and playlist.stat().st_size > 0:
                self.ready.set()
                self.proc.wait()
                try:
                    text = playlist.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = ""
                self.done = self.proc.returncode == 0 and "EXT-X-ENDLIST" in text
                return True
            if self.proc.poll() is not None:
                return False
            time.sleep(0.1)
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            if proc is not None:
                proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
        return False


# Сырой AC3/DTS телевизор в плеере не декодирует, хотя тот же AC3 внутри MKV играет.
VOICE_EXTS = {".ac3", ".eac3", ".dts", ".mka", ".wma", ".opus"}


class VoiceHub:
    """Внешнюю озвучку один раз перегоняем в стерео AAC и кладём в кэш."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[str, VoiceJob] = {}

    def needs_fix(self, path: Path) -> bool:
        return path.suffix.lower() in VOICE_EXTS

    def ready(self, path: Path) -> bool:
        return self._done_mark(path).is_file()

    def job_for(self, path: Path, ffmpeg: Path, notify, library=None) -> "VoiceJob":
        folder = self._folder(path)
        with self.lock:
            job = self.jobs.get(str(folder))
            if job is None or (job.done and job.error):
                job = VoiceJob(path, folder, ffmpeg, notify, library)
                self.jobs[str(folder)] = job
        job.ensure()
        return job

    def stop_all(self) -> None:
        with self.lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            job.stop()

    def _folder(self, path: Path) -> Path:
        try:
            stat = path.stat()
            token = f"{media_key(path)}-{stat.st_size}-{int(stat.st_mtime)}"
        except OSError:
            token = media_key(path)
        return APP_DIR / "transcode" / f"voice-{token}"

    def _done_mark(self, path: Path) -> Path:
        return self._folder(path) / "done"


class VoiceJob:
    def __init__(self, source: Path, folder: Path, ffmpeg: Path, notify, library=None) -> None:
        self.source = source
        self.folder = folder
        self.ffmpeg = ffmpeg
        self.notify = notify
        self.library = library
        self.outfile = folder / "audio.m4a"
        self.ready = threading.Event()
        self.done = False
        self.error = ""
        self.duration = 0.0
        self.encoded = 0.0
        self.proc: subprocess.Popen | None = None
        self._start_lock = threading.Lock()
        self._started = False
        self._stopped = False

    def ensure(self) -> None:
        with self._start_lock:
            if self._started:
                return
            self._started = True
        threading.Thread(target=self._run, name="screencast-voice", daemon=True).start()

    def percent(self) -> int:
        if self.done and not self.error:
            return 100
        if self.duration <= 1 or self.encoded <= 0:
            return 0
        return min(99, int(self.encoded * 100 / self.duration))

    def stop(self) -> None:
        self._stopped = True
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _run(self) -> None:
        if self.library is not None:
            self.library.begin_serve()
        try:
            self._encode()
        finally:
            if self.library is not None:
                self.library.end_serve()

    def _encode(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        marker = self.folder / "done"
        if marker.is_file() and self.outfile.is_file() and self.outfile.stat().st_size > 0:
            self.done = True
            self.ready.set()
            return
        for stale in (self.outfile, marker):
            try:
                stale.unlink()
            except OSError:
                pass
        self.duration = media_duration(self.ffmpeg, self.source)
        if self.notify:
            self.notify(f"Готовлю озвучку: {self.source.name}")
        cmd = [
            str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(self.source),
            "-vn", "-c:a", "aac", "-aac_coder", "fast",
            "-ac", "2", "-ar", "48000", "-b:a", "160k",
            "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats",
            str(self.outfile),
        ]
        log_path = self.folder / "ffmpeg.log"
        try:
            log_file = log_path.open("w", encoding="utf-8", errors="replace")
        except OSError:
            log_file = subprocess.DEVNULL
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=log_file,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError:
            self.error = "перекодирование не удалось"
            self.done = True
            self.ready.set()
            if log_file is not subprocess.DEVNULL:
                log_file.close()
            return
        stdout = self.proc.stdout
        if stdout is not None:
            for raw in stdout:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("out_time_us="):
                    try:
                        self.encoded = int(line.split("=", 1)[1]) / 1_000_000
                    except ValueError:
                        pass
                if self._stopped:
                    break
        code = self.proc.wait()
        if log_file is not subprocess.DEVNULL:
            log_file.close()
        if self._stopped:
            self.ready.set()
            return
        if code == 0 and self.outfile.is_file() and self.outfile.stat().st_size > 0:
            try:
                marker.write_text("ok", encoding="utf-8")
            except OSError:
                pass
            self.done = True
            if self.notify:
                self.notify(f"Озвучка готова: {self.source.name}")
        else:
            self.error = "перекодирование не удалось"
            self.done = True
            try:
                self.outfile.unlink()
            except OSError:
                pass
            if self.notify:
                self.notify(f"Не удалось подготовить озвучку {self.source.name}")
        self.ready.set()


def media_port_taken() -> bool:
    """На Windows два процесса могут сесть на один порт, и ТВ возьмёт файлы у случайного."""
    try:
        with socket.create_connection(("127.0.0.1", MEDIA_PORT), timeout=0.4):
            return True
    except OSError:
        return False


class MediaHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    library: MediaLibrary
    pc_name: str
    notify = None  # (text) -> None

    def handle_error(self, request, client_address) -> None:
        error = sys.exc_info()[1]
        quiet = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)
        if isinstance(error, quiet):
            return  # плеер обрывает соединение при каждой перемотке
        super().handle_error(request, client_address)


class MediaRequestHandler(BaseHTTPRequestHandler):
    server_version = "ScreenCastTV"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args) -> None:  # без шума в консоли
        pass

    def do_HEAD(self) -> None:
        self.handle_request(head_only=True)

    def do_GET(self) -> None:
        self.handle_request(head_only=False)

    def handle_request(self, head_only: bool) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        server: MediaHttpServer = self.server  # type: ignore[assignment]
        if path in ("/", "/ping"):
            self.send_json({"name": server.pc_name, "ok": True}, head_only)
        elif path == "/list":
            self.send_json({"name": server.pc_name, "files": server.library.listing()}, head_only)
        elif path.startswith("/playinfo/"):
            self.send_playinfo(path[len("/playinfo/"):], head_only)
        elif path.startswith("/voiceinfo/"):
            self.send_voiceinfo(path[len("/voiceinfo/"):], head_only)
        elif path.startswith("/voice/"):
            self.send_voice(path[len("/voice/"):], head_only)
        elif path.startswith("/play/"):
            self.send_hls(path[len("/play/"):], head_only)
        elif path.startswith("/file/"):
            self.send_media(path[len("/file/"):], head_only)
        elif path.startswith("/rt/"):
            self.handle_rt(path, urllib.parse.parse_qs(parsed.query), head_only)
        else:
            self.send_error(404)

    def handle_rt(self, path: str, params: dict, head_only: bool) -> None:
        server: MediaHttpServer = self.server  # type: ignore[assignment]

        def one(name: str) -> str:
            return (params.get(name) or [""])[0].strip()

        def tell(text: str) -> None:
            if callable(server.notify):
                server.notify(text)

        try:
            if path == "/rt/grab":
                url = one("url")
                if not RT_DL_PATTERN.match(url):
                    self.send_json({"ok": False, "error": "непохоже на ссылку dl.php"}, head_only)
                    return
                raw = fetch_torrent_bytes(url, one("cookie"), one("ua"))
                title = one("title") or ("rutracker-" + url.rsplit("=", 1)[-1])
                saved = save_torrent_file(title, raw)
                opened = open_in_torrent_client(str(saved))
                tell(
                    f"RuTracker: {saved.name} — "
                    + ("отдал торрент-клиенту" if opened else f"клиента нет, файл: {saved}")
                )
                if opened:
                    self.send_json({"ok": True}, head_only)
                else:
                    self.send_json(
                        {"ok": False, "error": "на компьютере нет торрент-клиента"}, head_only
                    )
            elif path == "/rt/magnet":
                uri = one("uri")
                if not uri.startswith("magnet:?"):
                    self.send_json({"ok": False, "error": "это не magnet-ссылка"}, head_only)
                    return
                opened = open_in_torrent_client(uri)
                tell(
                    "RuTracker: magnet-ссылка "
                    + ("отдана торрент-клиенту" if opened else "не открылась: нет клиента")
                )
                if opened:
                    self.send_json({"ok": True}, head_only)
                else:
                    self.send_json(
                        {"ok": False, "error": "на компьютере нет торрент-клиента"}, head_only
                    )
            else:
                self.send_error(404)
        except RuTrackerError as error:
            self.send_json({"ok": False, "error": str(error)}, head_only)
        except Exception as error:
            self.send_json({"ok": False, "error": f"{type(error).__name__}: {error}"}, head_only)

    def send_json(self, payload: dict, head_only: bool) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def send_playinfo(self, request: str, head_only: bool) -> None:
        server: MediaHttpServer = self.server  # type: ignore[assignment]
        target = server.library.resolve(urllib.parse.unquote(request))
        ffmpeg = find_ffmpeg()
        hub: TranscodeHub = server.transcodes
        fix = target is not None and target.is_file() and hub.needs_fix(target, ffmpeg)
        ready = bool(fix and target is not None and hub.ready(target))
        progress = 100 if ready or not fix else 0
        error = ""
        buffered = 0.0
        if fix and target is not None and ffmpeg is not None and not ready:
            job = hub.job_for(target, ffmpeg, server.notify, server.library)
            ready = hub.ready(target) or job.done
            progress = 100 if ready else job.percent()
            error = "" if ready else job.error
            buffered = job.encoded_seconds()
        self.send_json(
            {
                "fix": fix,
                "ready": ready,
                "progress": progress,
                "buffered": round(buffered, 3),
                "error": error,
            },
            head_only,
        )

    def send_voiceinfo(self, request: str, head_only: bool) -> None:
        server: MediaHttpServer = self.server  # type: ignore[assignment]
        target = server.library.resolve(urllib.parse.unquote(request))
        ffmpeg = find_ffmpeg()
        hub: VoiceHub = server.voices
        if target is None or not target.is_file() or not hub.needs_fix(target):
            self.send_json({"fix": False, "ready": False, "progress": 0, "error": ""}, head_only)
            return
        if ffmpeg is None or not ffmpeg.is_file():
            self.send_json(
                {"fix": True, "ready": False, "progress": 0, "error": "нет ffmpeg"},
                head_only,
            )
            return
        if hub.ready(target):
            self.send_json({"fix": True, "ready": True, "progress": 100, "error": ""}, head_only)
            return
        job = hub.job_for(target, ffmpeg, server.notify, server.library)
        ready = hub.ready(target)
        error = "" if ready else job.error
        self.send_json(
            {
                "fix": True,
                "ready": ready,
                "progress": 100 if ready else job.percent(),
                "error": error,
            },
            head_only,
        )

    def send_voice(self, request: str, head_only: bool) -> None:
        server: MediaHttpServer = self.server  # type: ignore[assignment]
        rest = urllib.parse.unquote(request).lstrip("/")
        file_id, _, name = rest.partition("/")
        target = server.library.resolve(file_id)
        if target is None or not target.is_file() or name != "audio.m4a":
            self.send_error(404)
            return
        if not server.voices.ready(target):
            self.send_error(404)
            return
        self._send_path(server.voices._folder(target) / "audio.m4a", "audio/mp4", head_only, server)

    def send_hls(self, request: str, head_only: bool) -> None:
        server: MediaHttpServer = self.server  # type: ignore[assignment]
        rest = urllib.parse.unquote(request).lstrip("/")
        file_id, _, name = rest.partition("/")
        target = server.library.resolve(file_id)
        ffmpeg = find_ffmpeg()
        if target is None or not target.is_file() or ffmpeg is None or not name:
            self.send_error(404)
            return
        if name != "index.m3u8" and not re.fullmatch(r"seg\d+\.ts", name):
            self.send_error(404)
            return
        job = server.transcodes.job_for(target, ffmpeg, server.notify, server.library)
        if name == "index.m3u8":
            if not job.wait_playlist():
                self.send_error(503, "transcode")
                return
            body = self._read_playlist(job.folder / "index.m3u8")
            if body is None:
                self.send_error(503, "transcode")
                return
            self._send_bytes(body, "application/vnd.apple.mpegurl", head_only)
            return
        segment = job.wait_segment(name)
        if segment is None:
            self.send_error(404)
            return
        self._send_path(segment, "video/mp2t", head_only, server)

    def _read_playlist(self, playlist: Path) -> bytes | None:
        raw = b""
        for _ in range(8):
            try:
                raw = playlist.read_bytes()
                break
            except OSError:
                time.sleep(0.05)
        else:
            return None
        lines = []
        for line in raw.decode("utf-8", "replace").splitlines():
            text = line.strip()
            if text and not text.startswith("#"):
                lines.append(Path(text).name)
            else:
                lines.append(line)
        return ("\n".join(lines) + "\n").encode("utf-8")

    def _send_bytes(self, body: bytes, content_type: str, head_only: bool) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(body)
            except OSError:
                pass

    def _send_path(self, path: Path, content_type: str, head_only: bool, server: MediaHttpServer) -> None:
        try:
            size = path.stat().st_size
        except OSError:
            self.send_error(404)
            return
        start, end = 0, max(size - 1, 0)
        status = 200
        if self.headers.get("Range"):
            span = parse_byte_range(self.headers.get("Range", ""), size)
            if span is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = span
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if head_only:
            return
        server.library.begin_serve()
        try:
            patch = matroska_header_patch(path)
            with path.open("rb") as handle:
                _stream_range(handle, self.wfile, start, length, patch)
        except OSError:
            pass
        finally:
            server.library.end_serve()

    def send_media(self, request: str, head_only: bool) -> None:
        server: MediaHttpServer = self.server  # type: ignore[assignment]
        target = server.library.resolve(urllib.parse.unquote(request))
        if target is None or not target.is_file():
            self.send_error(404)
            return
        size = target.stat().st_size
        status = 200
        start, end = 0, max(size - 1, 0)
        if self.headers.get("Range"):
            span = parse_byte_range(self.headers.get("Range", ""), size)
            if span is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = span
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", MEDIA_TYPES.get(target.suffix.lower(), "application/octet-stream"))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        server.library.begin_serve()
        try:
            if head_only:
                return
            STAY_AWAKE.hold()
            try:
                patch = matroska_header_patch(target)
                with target.open("rb") as handle:
                    _stream_range(handle, self.wfile, start, length, patch)
            except OSError:
                pass  # плеер часто обрывает соединение при перемотке
            finally:
                STAY_AWAKE.release()
        finally:
            server.library.end_serve()


RT_DL_PATTERN = re.compile(r"^https://rutracker\.(org|net)/forum/dl\.php\?t=\d+$")
PROXY_PORT = 4794


class TvProxy:
    """Прокси для браузера на ТВ: сайты открываются через интернет (и VPN) компьютера.

    Понимает CONNECT для https и простую пересылку для http. Пускает только
    устройства из домашней сети, наружу ходит лишь на порты 80 и 443.
    """

    def __init__(self, notify=None) -> None:
        self._server: socket.socket | None = None
        self._notify = notify

    def start(self) -> int | None:
        if self._server is not None:
            return PROXY_PORT
        try:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("", PROXY_PORT))
            server.listen(40)
        except OSError:
            return None
        self._server = server
        threading.Thread(target=self._accept_loop, name="tv-proxy", daemon=True).start()
        return PROXY_PORT

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            try:
                server.close()
            except OSError:
                pass

    def _accept_loop(self) -> None:
        while True:
            server = self._server
            if server is None:
                return
            try:
                client, addr = server.accept()
            except OSError:
                return
            peer = addr[0]
            if not (peer.startswith("127.") or is_home_lan_ip(peer)):
                client.close()
                continue
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        try:
            client.settimeout(20)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = client.recv(8192)
                if not chunk or len(head) > 65536:
                    client.close()
                    return
                head += chunk
            first = head.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
            parts = first.split(" ")
            if len(parts) < 3:
                client.close()
                return
            method, target = parts[0].upper(), parts[1]
            if method == "CONNECT":
                host, _, port_text = target.partition(":")
                port = int(port_text or "443")
                if port not in (80, 443):
                    client.close()
                    return
                remote = socket.create_connection((host, port), timeout=20)
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                url = urllib.parse.urlparse(target)
                if not url.hostname or (url.port or 80) not in (80, 443):
                    client.close()
                    return
                remote = socket.create_connection((url.hostname, url.port or 80), timeout=20)
                remote.sendall(head)
            self._pipe(client, remote)
        except Exception:
            try:
                client.close()
            except OSError:
                pass

    def _pipe(self, left: socket.socket, right: socket.socket) -> None:
        def one_way(src: socket.socket, dst: socket.socket) -> None:
            try:
                src.settimeout(300)
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except Exception:
                pass
            finally:
                for sock in (src, dst):
                    try:
                        sock.close()
                    except OSError:
                        pass

        threading.Thread(target=one_way, args=(left, right), daemon=True).start()
        one_way(right, left)


class RuTrackerError(Exception):
    pass


def save_torrent_file(name_hint: str, raw: bytes) -> Path:
    folder = APP_DIR / "torrents"
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-zА-Яа-яё._ -]", "_", name_hint).strip() or "rutracker"
    path = folder / f"{safe}.torrent"
    path.write_bytes(raw)
    return path


def open_in_torrent_client(target: str) -> bool:
    """Отдаёт .torrent или magnet-ссылку клиенту по умолчанию (qBittorrent и т.п.)."""
    try:
        os.startfile(target)
        return True
    except OSError:
        return False


def fetch_torrent_bytes(url: str, cookie: str, agent: str) -> bytes:
    """Качает dl.php тем же «лицом», что и браузер на ТВ: его куки и User-Agent."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": agent or "Mozilla/5.0",
            "Cookie": cookie,
            "Referer": url.split("/forum/")[0] + "/forum/index.php",
        },
    )
    try:
        try:
            reply = urllib.request.urlopen(request, timeout=25)
        except urllib.error.URLError as error:
            if "CERTIFICATE_VERIFY_FAILED" not in str(error):
                raise
            # VPN или прокси подменяет сертификат — иначе до трекера не добраться.
            reply = urllib.request.urlopen(
                request, timeout=25, context=ssl._create_unverified_context()
            )
        with reply:
            raw = reply.read()
    except Exception as error:
        raise RuTrackerError(f"не удалось скачать: {error}") from error
    if not raw.startswith(b"d") or b"announce" not in raw[:600]:
        raise RuTrackerError("трекер не отдал торрент (сессия истекла — войдите на ТВ заново)")
    return raw


class MediaService:
    """HTTP-раздача файлов плюс объявление компьютера в сети."""

    def __init__(self, library: MediaLibrary, pc_name: str, targets, notify=None) -> None:
        self.library = library
        self.pc_name = pc_name
        self.targets = targets
        self.notify = notify
        self.httpd: MediaHttpServer | None = None
        self.stop_event = threading.Event()

    @property
    def running(self) -> bool:
        return self.httpd is not None

    def start(self) -> int | None:
        if self.httpd is not None:
            return MEDIA_PORT
        if media_port_taken():
            return None
        try:
            httpd = MediaHttpServer(("", MEDIA_PORT), MediaRequestHandler)
        except OSError:
            return None
        httpd.library = self.library
        httpd.pc_name = self.pc_name
        httpd.notify = self.notify
        httpd.transcodes = TranscodeHub()
        httpd.voices = VoiceHub()
        self.httpd = httpd
        self.stop_event.clear()
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        threading.Thread(target=self._announce_loop, daemon=True).start()
        return MEDIA_PORT

    def stop(self) -> None:
        self.stop_event.set()
        httpd, self.httpd = self.httpd, None
        if httpd is not None:
            hub = getattr(httpd, "transcodes", None)
            if hub is not None:
                hub.stop_all()
            voices = getattr(httpd, "voices", None)
            if voices is not None:
                voices.stop_all()
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    def _announce_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        while not self.stop_event.is_set():
            self._announce_once(sock)
            self.stop_event.wait(60.0)
        sock.close()

    def announce_now(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        try:
            self._announce_once(sock)
        finally:
            sock.close()

    def _announce_once(self, sock: socket.socket) -> None:
        for host in list(self.targets() or []):
            self._send(sock, host, local_ip_for(host))
        self._send(sock, "255.255.255.255", local_ip_for("8.8.8.8"))

    def _send(self, sock: socket.socket, host: str, source_ip: str) -> None:
        if not source_ip:
            return
        payload = f"{MAGIC_PC}|{source_ip}|{MEDIA_PORT}|{self.pc_name}".encode("utf-8")
        try:
            sock.sendto(payload, (host, DISCOVERY_PORT))
        except OSError:
            pass


def open_on_tv(ip: str, url: str, title: str, pc_ip: str, log, size: int = 0) -> bool:
    """Просит ТВ открыть файл прямо сейчас."""
    ready = ensure_tv_adb(ip, log)
    if ready is None:
        return False
    adb, serial = ready
    result = adb_run(
        adb,
        [
            "-s", serial, "shell", "am", "start",
            "-n", TV_ACTIVITY,
            "--es", "sc_play_url", url,
            "--es", "sc_play_title", title,
            "--el", "sc_play_size", str(max(size, 0)),
            "--es", "sc_pc_host", pc_ip,
            "--ei", "sc_pc_port", str(MEDIA_PORT),
        ],
        timeout=25,
    )
    out = ((result.stdout or "") + (result.stderr or "")).strip()
    if out:
        log(out)
    return result.returncode == 0 and "error" not in out.lower()


def start_cast_on_tv(ip: str, log) -> bool:
    """Открывает приложение и включает приём трансляции экрана."""
    ready = adb_ready(ip) or ensure_tv_adb(ip, log)
    if ready is None:
        return False
    adb, serial = ready
    result = adb_run(
        adb,
        [
            "-s", serial, "shell", "am", "start",
            "-n", TV_ACTIVITY,
            "-f", "0x24000000",
            "--ez", "sc_start_cast", "true",
        ],
        timeout=20,
    )
    out = ((result.stdout or "") + (result.stderr or "")).strip()
    if out:
        log(out)
    for _ in range(24):
        if tcp_open(ip, STREAM_PORT, 0.35):
            log("ТВ ждёт трансляцию экрана.")
            return True
        time.sleep(0.25)
    return False


def run_ffmpeg_info(ffmpeg: Path, args: list[str]) -> str:
    r = subprocess.run(
        [str(ffmpeg), "-hide_banner", *args],
        capture_output=True,
        text=True,
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    return (r.stderr or "") + (r.stdout or "")


def working_encoders(ffmpeg: Path) -> list[str]:
    """Проверяем кодеки коротким тестом — nvenc/amf часто есть в списке, но не открываются."""
    ok: list[str] = []
    for name in ("h264_mf", "libx264", "h264_nvenc", "h264_amf", "h264_qsv"):
        r = subprocess.run(
            [
                str(ffmpeg),
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=640x360:r=30",
                "-t",
                "0.2",
                "-c:v",
                name,
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
        )
        if r.returncode == 0:
            ok.append(name)
    return ok or ["libx264"]


def letterbox_filter(width: int, height: int) -> str:
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:"
        f"force_divisible_by=2:flags=fast_bilinear,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p,"
        f"setpts=PTS-STARTPTS"
    )


def find_loopback():
    import soundcard as sc

    speaker = sc.default_speaker()
    for candidate in (getattr(speaker, "id", None), speaker.name, str(speaker.name)):
        if not candidate:
            continue
        try:
            mic = sc.get_microphone(id=candidate, include_loopback=True)
            if mic is not None:
                return speaker, mic
        except Exception:
            continue
    for mic in sc.all_microphones(include_loopback=True):
        if speaker.name and speaker.name in str(mic.name):
            return speaker, mic
    raise RuntimeError("Не найден loopback звука Windows")


def pump_loopback(stop: threading.Event, log) -> None:
    import numpy as np

    # COM на этом потоке инициализирует сам soundcard при импорте.
    # Повторный CoInitializeEx даёт S_FALSE, и библиотека из-за этого
    # бросает ошибку — захват звука падает, а ffmpeg так и ждёт пакеты.
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dest = ("127.0.0.1", AUDIO_UDP_PORT)
    try:
        speaker, mic = find_loopback()
        log(f"Звук: loopback «{speaker.name}» → udp {AUDIO_UDP_PORT}")
        # 480 кадров = 1920 байт, меньше лимита UDP, без обрезки пакетов.
        with mic.recorder(samplerate=48000, channels=2, blocksize=480) as rec:
            while not stop.is_set():
                frames = rec.record(numframes=480)
                pcm = (np.clip(frames, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                try:
                    sock.sendto(pcm, dest)
                except OSError:
                    break
    except Exception as e:
        log(f"Захват звука упал: {e}")
    finally:
        sock.close()


def encoder_args(name: str, fps: int, bitrate: str) -> list[str]:
    gop = str(fps)
    buf = bitrate.replace("M", "") + "M"
    if name == "h264_mf":
        return [
            "-c:v", "h264_mf",
            "-b:v", bitrate,
            "-maxrate", bitrate,
        ]
    if name == "h264_nvenc":
        return [
            "-c:v", "h264_nvenc",
            "-preset", "p1",
            "-tune", "ll",
            "-rc", "cbr",
            "-b:v", bitrate,
            "-maxrate", bitrate,
            "-bufsize", buf,
            "-profile:v", "main",
            "-g", gop,
            "-bf", "0",
            "-pix_fmt", "yuv420p",
        ]
    if name == "h264_amf":
        return [
            "-c:v", "h264_amf",
            "-quality", "speed",
            "-rc", "cbr",
            "-b:v", bitrate,
            "-maxrate", bitrate,
            "-g", gop,
            "-bf", "0",
            "-pix_fmt", "yuv420p",
        ]
    if name == "h264_qsv":
        return [
            "-c:v", "h264_qsv",
            "-preset", "veryfast",
            "-b:v", bitrate,
            "-maxrate", bitrate,
            "-g", gop,
            "-bf", "0",
            "-pix_fmt", "yuv420p",
        ]
    return [
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-profile:v", "main",
        "-x264-params", "repeat-headers=1:scenecut=0",
        "-b:v", bitrate,
        "-maxrate", bitrate,
        "-bufsize", buf,
        "-g", gop,
        "-bf", "0",
        "-pix_fmt", "yuv420p",
    ]


def build_cmd(
    ffmpeg: Path,
    ip: str,
    width: int,
    height: int,
    fps: int,
    bitrate: str,
    encoder: str,
    with_audio: bool,
) -> list[str]:
    screen_w, screen_h = primary_screen_size()
    queue = "4096" if fps >= 50 else "1024"
    cmd = [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel", "info",
        "-nostdin",
        "-fflags", "nobuffer+genpts",
        "-flags", "low_delay",
        "-thread_queue_size", queue,
        "-use_wallclock_as_timestamps", "1",
        "-f", "gdigrab",
        "-framerate", str(fps),
        "-offset_x", "0",
        "-offset_y", "0",
        "-video_size", f"{screen_w}x{screen_h}",
        "-draw_mouse", "1",
        "-i", "desktop",
    ]
    if with_audio:
        cmd += [
            "-thread_queue_size", queue,
            "-f", "s16le",
            "-ar", "48000",
            "-ac", "2",
            "-i", f"udp://127.0.0.1:{AUDIO_UDP_PORT}?listen=1&overrun_nonfatal=1&fifo_size=32768&pkt_size=65536",
        ]
    cmd += [
        "-vf", letterbox_filter(width, height),
        *encoder_args(encoder, fps, bitrate),
    ]
    if with_audio:
        cmd += [
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:a", "aac",
            "-profile:a", "aac_low",
            "-b:a", "160k",
            "-ac", "2",
            "-ar", "48000",
            "-af", "aresample=async=1:first_pts=0",
        ]
    else:
        cmd += ["-an"]
    cmd += [
        "-f", "mpegts",
        "-muxdelay", "0",
        "-muxpreload", "0",
        "-flush_packets", "1",
        "-mpegts_flags", "+resend_headers",
        f"tcp://{ip}:{STREAM_PORT}?tcp_nodelay=1",
    ]
    return cmd


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(WINDOW_TITLE)
        self.root.geometry("880x920")
        self.root.minsize(720, 560)
        self.root.resizable(True, True)
        self.process: subprocess.Popen | None = None
        self.audio_stop = threading.Event()
        self._ff_log: list[str] = []
        self._ff_lock = threading.Lock()
        self.running = False
        self.copying = False
        self._tv_free: int | None = None
        self._space_busy = False
        self._space_job: str | None = None
        self.tvs: dict[str, dict] = {}
        self.last_ip = ""
        self.share_dir = ""
        self.stay_awake = False
        self._syncing_list = False
        self._finding = False
        self._starting = False
        self._connecting = False
        self.linked_ip = ""
        self._encoders: list[str] | None = None
        self._seen_online: set[str] = set()
        self._in_tray = False
        self._preview_ip = ""
        self._preview_kick = threading.Event()
        self._preview_image: tk.PhotoImage | None = None
        self.tray = TrayIcon(
            on_open=lambda: self.root.after(0, self.show_from_tray),
            on_find=lambda: self.root.after(0, self.find_tvs),
            on_quit=lambda: self.root.after(0, self.quit_app),
        )
        self.ffmpeg: Path | None = find_ffmpeg()
        self._load_saved_tvs()
        self.library = MediaLibrary(on_change=lambda count: self.root.after(0, self._on_library_change, count))
        self.media = MediaService(
            self.library,
            socket.gethostname(),
            self.tv_targets,
            notify=self.append,
        )
        self.tv_proxy = TvProxy(notify=self.append)

        bg = "#0d1117"
        fg = "#e6edf3"
        muted = "#8b9cb3"
        accent = "#5b8cff"
        root.configure(bg=bg)
        self._apply_window_icon()
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg, foreground=fg, font=("Segoe UI", 10))
        style.configure("Title.TLabel", background=bg, foreground=fg, font=("Segoe UI Semibold", 16))
        style.configure("Muted.TLabel", background=bg, foreground=muted, font=("Segoe UI", 9))
        style.configure("Link.TLabel", background=bg, foreground="#3fb950", font=("Segoe UI Semibold", 13))
        style.configure("LinkOff.TLabel", background=bg, foreground="#d29922", font=("Segoe UI Semibold", 13))
        style.configure("TButton", font=("Segoe UI", 10))
        style.configure("TCheckbutton", background=bg, foreground=fg, font=("Segoe UI", 10))
        style.configure("TCombobox", font=("Segoe UI", 10))
        style.configure("TEntry", font=("Segoe UI", 11))
        style.configure(
            "Copy.Horizontal.TProgressbar",
            troughcolor="#161b22",
            background=accent,
            bordercolor="#30363d",
            lightcolor=accent,
            darkcolor=accent,
        )

        shell = ttk.Frame(root)
        shell.pack(fill=tk.BOTH, expand=True)
        self._scroll = tk.Canvas(shell, bg=bg, highlightthickness=0, borderwidth=0)
        scroll_bar = ttk.Scrollbar(shell, orient=tk.VERTICAL, command=self._scroll.yview)
        self._scroll.configure(yscrollcommand=scroll_bar.set)
        scroll_bar.pack(side=tk.RIGHT, fill=tk.Y)
        self._scroll.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        pad = ttk.Frame(self._scroll)
        self._pad = pad
        self._pad_id = self._scroll.create_window((0, 0), window=pad, anchor="nw")
        pad.bind("<Configure>", lambda _e: self._sync_scroll())
        self._scroll.bind("<Configure>", self._on_window_stretch)
        self.root.bind("<MouseWheel>", self._on_mousewheel)

        inner = ttk.Frame(pad)
        inner.pack(fill=tk.BOTH, expand=True, padx=18, pady=16)

        title_row = tk.Frame(inner, bg=bg)
        title_row.pack(fill=tk.X)
        tk.Label(
            title_row,
            text="Трансляция экрана на ТВ",
            bg=bg,
            fg="#ffffff",
            font=("Segoe UI Semibold", 16),
        ).pack(side=tk.LEFT)
        tk.Label(
            title_row,
            text=f"версия {APP_VERSION}",
            bg=bg,
            fg="#ffffff",
            font=("Segoe UI Semibold", 16),
        ).pack(side=tk.RIGHT)
        ttk.Label(
            inner,
            text="Если на ТВ ещё нет приложения — программа поставит его сама (нужна отладка по сети).",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(4, 14))

        tv_head = ttk.Frame(inner)
        tv_head.pack(fill=tk.X)
        ttk.Label(tv_head, text="Телевизоры").pack(side=tk.LEFT)
        self.show_offline_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            tv_head,
            text="Показать не в сети",
            variable=self.show_offline_var,
            command=self.refresh_label,
        ).pack(side=tk.RIGHT)
        ttk.Label(
            inner,
            text="Сначала «Найти ТВ» — программа ищет его в сети даже без установленного приложения.",
            style="Muted.TLabel",
        ).pack(anchor="w")
        self.link_var = tk.StringVar(value="Ищу телевизор…")
        self.link_label = ttk.Label(inner, textvariable=self.link_var, style="LinkOff.TLabel")
        self.link_label.pack(anchor="w", pady=(6, 2))
        tv_row = ttk.Frame(inner)
        tv_row.pack(fill=tk.BOTH, expand=True, pady=(4, 10))
        self.listbox = tk.Listbox(
            tv_row,
            height=8,
            bg="#161b22",
            fg=fg,
            selectbackground=accent,
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground="#30363d",
            font=("Segoe UI", 11),
        )
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.listbox.bind("<<ListboxSelect>>", self.on_tv_selected)
        preview_box = ttk.Frame(tv_row)
        preview_box.pack(side=tk.RIGHT, anchor="n", padx=(10, 0))
        self._preview_blank = tk.PhotoImage(width=PREVIEW_WIDTH, height=PREVIEW_WIDTH * 9 // 16)
        self.preview_label = tk.Label(
            preview_box,
            image=self._preview_blank,
            bg="#161b22",
            bd=0,
            highlightthickness=1,
            highlightbackground="#30363d",
            cursor="hand2",
        )
        self.preview_label.pack()
        self.preview_label.bind("<Button-1>", lambda _e: self._preview_kick.set())
        self.preview_var = tk.StringVar(value="Экран ТВ появится здесь")
        ttk.Label(preview_box, textvariable=self.preview_var, style="Muted.TLabel").pack(anchor="w", pady=(4, 0))

        row = ttk.Frame(inner)
        row.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(row, text="IP вручную:").pack(side=tk.LEFT)
        self.ip_var = tk.StringVar(value=self.last_ip)
        ttk.Entry(row, textvariable=self.ip_var, width=22).pack(side=tk.LEFT, padx=8, fill=tk.X, expand=True)
        ttk.Button(row, text="Запомнить", command=self.save_typed_ip).pack(side=tk.LEFT)
        ttk.Label(row, text="Папка на ТВ:").pack(side=tk.LEFT, padx=(16, 0))
        self.folder_var = tk.StringVar(value="Загрузки")
        ttk.Combobox(
            row,
            textvariable=self.folder_var,
            values=list(TV_FOLDERS.keys()),
            state="readonly",
            width=12,
        ).pack(side=tk.LEFT, padx=8)

        self.drop_hint = tk.Label(
            inner,
            text="Перетащите файлы сюда — скопируются на ТВ  ·  или кнопка «Скопировать файл»",
            bg="#161b22",
            fg=muted,
            font=("Segoe UI", 10),
            pady=12,
            highlightthickness=1,
            highlightbackground="#30363d",
        )
        self.drop_hint.pack(fill=tk.X, pady=(0, 4))
        self.space_var = tk.StringVar(value="Место на ТВ: —")
        ttk.Label(inner, textvariable=self.space_var, style="Muted.TLabel").pack(anchor="w", pady=(0, 10))

        ttk.Label(inner, text="Смотреть с компьютера без копирования").pack(anchor="w")
        share_row = ttk.Frame(inner)
        share_row.pack(fill=tk.X, pady=(4, 2))
        ttk.Button(share_row, text="Папка с фильмами", command=self.pick_share_dir).pack(side=tk.LEFT)
        ttk.Button(share_row, text="Смотреть на ТВ", command=self.pick_and_open_on_tv).pack(side=tk.LEFT, padx=8)
        ttk.Button(share_row, text="Обновить папку", command=self.rescan_share_dir).pack(side=tk.LEFT)
        self.share_var = tk.StringVar(value="Папка не выбрана")
        ttk.Label(inner, textvariable=self.share_var, style="Muted.TLabel").pack(anchor="w", pady=(0, 10))

        ttk.Label(inner, text="Качество").pack(anchor="w")
        self.preset_var = tk.StringVar(value="Плавное — 1080p 60 кадр/с")
        ttk.Combobox(
            inner,
            textvariable=self.preset_var,
            values=list(PRESETS.keys()),
            state="readonly",
        ).pack(fill=tk.X, pady=(4, 10))

        self.audio_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(inner, text="Звук компьютера на ТВ", variable=self.audio_var).pack(anchor="w")
        self.install_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            inner,
            text="Обновить приложение на ТВ, если версия другая",
            variable=self.install_var,
        ).pack(anchor="w")
        self.autostart_var = tk.BooleanVar(value=bool(autostart_value()))
        ttk.Checkbutton(
            inner,
            text="Запускать при старте компьютера (сразу в трей)",
            variable=self.autostart_var,
            command=self.apply_autostart,
        ).pack(anchor="w")
        self.awake_var = tk.BooleanVar(value=self.stay_awake)
        ttk.Checkbutton(
            inner,
            text="Не давать компьютеру уходить в спящий режим",
            variable=self.awake_var,
            command=self.apply_stay_awake,
        ).pack(anchor="w")
        btns = ttk.Frame(inner)
        btns.pack(fill=tk.X, pady=12)
        self.start_btn = ttk.Button(btns, text="Подключить ТВ", command=self.connect_tv)
        self.start_btn.pack(side=tk.LEFT)
        self.cast_btn = ttk.Button(btns, text="Трансляция", command=self.toggle_cast)
        self.cast_btn.pack(side=tk.LEFT, padx=8)
        ttk.Button(btns, text="Найти ТВ", command=self.find_tvs).pack(side=tk.LEFT, padx=8)
        self.push_btn = ttk.Button(btns, text="Скопировать файл на ТВ", command=self.pick_and_push)
        self.push_btn.pack(side=tk.LEFT, padx=8)
        ttk.Button(btns, text="Забыть ТВ", command=self.forget_selected).pack(side=tk.LEFT, padx=8)

        self.status_var = tk.StringVar(value="Ожидание телевизора…")
        ttk.Label(inner, textvariable=self.status_var).pack(anchor="w", pady=(0, 4))
        self.progress_var = tk.DoubleVar(value=0)
        self.progress_text = tk.StringVar(value="")
        self.progress_bar = ttk.Progressbar(
            inner,
            variable=self.progress_var,
            maximum=100,
            style="Copy.Horizontal.TProgressbar",
        )
        self.progress_bar.pack(fill=tk.X, pady=(0, 2))
        ttk.Label(inner, textvariable=self.progress_text, style="Muted.TLabel").pack(anchor="w", pady=(0, 6))

        self.log = tk.Text(
            inner,
            height=8,
            bg="#161b22",
            fg="#9cdcfe",
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground="#30363d",
            font=("Consolas", 9),
        )
        self.log.pack(fill=tk.BOTH, expand=True)
        self.log.configure(state=tk.DISABLED)
        self.root.after(0, self._fit_window)

        self.refresh_label()
        threading.Thread(target=self.discovery_loop, daemon=True).start()
        threading.Thread(target=self._preview_loop, daemon=True).start()
        self.tray.start()
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.root.bind("<Unmap>", self._on_unmap)
        self.root.after(200, self._enable_file_drop)
        self.root.after(300, self.apply_share_dir)
        self.root.after(500, self.start_media_service)
        self.root.after(800, self.refresh_tv_space)
        self.root.after(700, self.find_tvs)
        args = sys.argv[1:]
        # В трей только по явному --tray (автозапуск). Обычный запуск оставляет
        # окно на экране: галка звука и остальные настройки должны быть видны.
        if "--tray" in args and "--show" not in args:
            self.root.after(450, self.hide_to_tray)
        self.refresh_autostart()
        self._tick_tv_space()
        self.ip_var.trace_add("write", lambda *_: self.schedule_tv_space())
        if self.ffmpeg:
            self.append(f"FFmpeg: {self.ffmpeg}")
        else:
            self.append("FFmpeg не найден — скачаю при первом запуске трансляции.")
        apk = find_apk()
        if apk:
            self.append(f"APK внутри: {apk.name}")
        else:
            self.append("APK не найден — положите ScreenCastTV.apk рядом с программой.")
        if getattr(sys, "frozen", False):
            self.append("Запуск из одного файла ScreenCastTV.exe")
        if self.tvs:
            self.append("Сохранённые ТВ: " + ", ".join(sorted(self.tvs)))
        if self.tray.ok:
            self.append("Закрытие окна прячет программу в трей. Выход — правый клик по иконке ScreenCastTV.")
        else:
            self.append("Иконка в трее не создалась. Закрытие окна завершает программу.")

    def _apply_window_icon(self) -> None:
        size = 64
        raw = paint_app_icon(size)
        image = tk.PhotoImage(width=size, height=size)
        hidden: list[tuple[int, int]] = []
        for y in range(size):
            row = []
            for x in range(size):
                offset = (y * size + x) * 4
                blue, green, red, alpha = raw[offset:offset + 4]
                if alpha < 24:
                    row.append("#000000")
                    hidden.append((x, y))
                    continue
                scale = 255 / alpha
                row.append(f"#{min(255, int(red * scale)):02x}{min(255, int(green * scale)):02x}{min(255, int(blue * scale)):02x}")
            image.put("{" + " ".join(row) + "}", to=(0, y))
        for x, y in hidden:
            image.tk.call(image.name, "transparency", "set", x, y, True)
        self._window_icon = image
        try:
            self.root.iconphoto(True, image)
        except tk.TclError:
            pass

    def _fit_window(self) -> None:
        self.root.update_idletasks()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        need_w = max(self._pad.winfo_reqwidth() + 36, 860)
        need_h = max(self._pad.winfo_reqheight() + 48, 860)
        width = min(need_w, max(800, screen_w - 60))
        height = min(need_h, max(700, screen_h - 80))
        self.root.geometry(f"{width}x{height}")
        self._on_window_stretch()

    def _sync_scroll(self) -> None:
        self._scroll.configure(scrollregion=self._scroll.bbox("all"))

    def _on_window_stretch(self, _event=None) -> None:
        width = max(self._scroll.winfo_width(), 1)
        height = max(self._scroll.winfo_height(), 1)
        needed = max(self._pad.winfo_reqheight(), 1)
        self._scroll.itemconfigure(self._pad_id, width=width, height=max(needed, height))
        self._sync_scroll()

    def _on_mousewheel(self, event) -> None:
        widget = self.root.winfo_containing(event.x_root, event.y_root)
        if widget in (self.log, self.listbox):
            return
        self._scroll.yview_scroll(int(-event.delta / 120), "units")

    def append(self, line: str) -> None:
        def _():
            self.log.configure(state=tk.NORMAL)
            self.log.insert(tk.END, line + "\n")
            self.log.see(tk.END)
            self.log.configure(state=tk.DISABLED)

        self.root.after(0, _)

    def _load_saved_tvs(self) -> None:
        settings = load_settings()
        self.last_ip = settings["last_ip"]
        self.share_dir = settings.get("share_dir") or ""
        self.stay_awake = bool(settings.get("stay_awake"))
        STAY_AWAKE.pin(self.stay_awake)
        for item in settings["tvs"]:
            if not is_home_lan_ip(item["ip"]):
                continue
            self.tvs[item["ip"]] = {
                "name": plain_tv_name(item["name"]) or "ТВ",
                "port": item["port"],
                "seen": 0.0,
                "saved": True,
            }
        if self.drop_virtual_tvs():
            self._save_settings()

    def drop_virtual_tvs(self) -> int:
        gone = [ip for ip in self.tvs if not is_home_lan_ip(ip)]
        for ip in gone:
            self.tvs.pop(ip, None)
            self._seen_online.discard(ip)
        if self.last_ip and not is_home_lan_ip(self.last_ip):
            self.last_ip = next(iter(self.tvs), "")
        return len(gone)

    def _save_settings(self) -> None:
        tvs = [
            {"ip": ip, "name": info["name"], "port": info["port"]}
            for ip, info in sorted(self.tvs.items())
            if info.get("saved")
        ]
        write_settings(self.last_ip, tvs, self.share_dir, self.stay_awake)

    def apply_autostart(self) -> None:
        on = bool(self.autostart_var.get())
        try:
            set_autostart(on)
        except OSError as exc:
            self.autostart_var.set(not on)
            self.append(f"Не вышло изменить автозапуск: {exc}")
            return
        self.append(
            "Автозапуск включён — программа поднимется вместе с Windows."
            if on
            else "Автозапуск выключен."
        )

    def apply_stay_awake(self) -> None:
        self.stay_awake = bool(self.awake_var.get())
        STAY_AWAKE.pin(self.stay_awake)
        self._save_settings()
        self.append(
            "Компьютер не будет засыпать, пока программа запущена."
            if self.stay_awake
            else "Сон компьютера снова разрешён (кроме моментов, когда ТВ читает файл)."
        )

    def refresh_autostart(self) -> None:
        """Программу могли перенести — обновляем путь, чтобы автозапуск не бил в пустоту."""
        current = autostart_value()
        if not current:
            return
        wanted = autostart_command()
        if current == wanted:
            return
        try:
            set_autostart(True)
        except OSError:
            return
        self.append("Автозапуск переписан на новый путь программы.")

    def remember_tv(self, ip: str, name: str | None = None, port: int | None = None) -> str | None:
        host = normalize_tv_ip(ip)
        if not host or not is_home_lan_ip(host):
            return None
        prev = self.tvs.get(host, {})
        self.tvs[host] = {
            "name": (name or prev.get("name") or "ТВ").strip() or "ТВ",
            "port": int(port or prev.get("port") or STREAM_PORT),
            "seen": float(prev.get("seen") or 0.0),
            "saved": True,
            "adb": bool(prev.get("adb")),
        }
        self.last_ip = host
        self._save_settings()
        return host

    def save_typed_ip(self) -> None:
        host = self.remember_tv(self.ip_var.get())
        if not host:
            messagebox.showwarning("IP", "Введите адрес вида 192.168.1.10")
            return
        self.ip_var.set(host)
        self.refresh_label()
        self.append(f"Запомнил ТВ: {host}")
        self.refresh_tv_space()

    def forget_selected(self) -> None:
        ip = None
        if self.listbox.curselection():
            ip = list_item_ip(self.listbox.get(self.listbox.curselection()[0]))
        if not ip:
            ip = normalize_tv_ip(self.ip_var.get())
        if not ip or ip not in self.tvs:
            messagebox.showinfo("ТВ", "Выберите телевизор в списке.")
            return
        name = self.tvs[ip]["name"]
        self.tvs.pop(ip, None)
        self._seen_online.discard(ip)
        if self.last_ip == ip:
            self.last_ip = next(iter(self.tvs), "")
            self.ip_var.set(self.last_ip)
        self._save_settings()
        self.refresh_label()
        self.append(f"Забыл ТВ: {name} ({ip})")
        self.refresh_tv_space()

    def on_tv_selected(self, _event=None) -> None:
        if self._syncing_list or not self.listbox.curselection():
            return
        ip = list_item_ip(self.listbox.get(self.listbox.curselection()[0]))
        if ip:
            self.ip_var.set(ip)
            self._preview_ip = ip
            self._preview_kick.set()
            self.refresh_tv_space()

    def schedule_tv_space(self) -> None:
        if self._space_job is not None:
            try:
                self.root.after_cancel(self._space_job)
            except Exception:
                pass
        self._space_job = self.root.after(700, self.refresh_tv_space)

    def _tick_tv_space(self) -> None:
        self.refresh_tv_space()
        self.root.after(25000, self._tick_tv_space)

    def refresh_tv_space(self) -> None:
        self._space_job = None
        if self.copying or self._space_busy:
            return
        ip = self.selected_ip()
        if not ip:
            self._tv_free = None
            self.space_var.set("Место на ТВ: укажите IP")
            return
        self._space_busy = True
        threading.Thread(target=self._load_tv_space, args=(ip,), daemon=True).start()

    def _load_tv_space(self, ip: str) -> None:
        try:
            space = read_tv_space(ip)
        except Exception:
            space = None

        def apply() -> None:
            self._space_busy = False
            if self.selected_ip() != ip:
                return
            if space is None:
                self._tv_free = None
                self.space_var.set("Место на ТВ: нет связи (нужна отладка по сети)")
                return
            free, total = space
            self._tv_free = free
            pct = int(free * 100 / total) if total else 0
            self.space_var.set(
                f"На ТВ свободно {format_bytes(free)} из {format_bytes(total)} ({pct}%)"
            )

        self.root.after(0, apply)

    def find_tvs(self) -> None:
        if self._finding:
            return
        self._finding = True
        self.link_var.set("Ищу телевизор в сети…")
        self.link_label.configure(style="LinkOff.TLabel")
        self.media.announce_now()
        self.append("Ищу ТВ: SSDP и порт отладки 5555…")
        threading.Thread(target=self._find_tvs_worker, daemon=True).start()

    def _find_tvs_worker(self) -> None:
        faked = False
        models: dict[str, str] = {}
        try:
            ssdp = ssdp_discover(2.0)
            adb_ips, faked = scan_adb_hosts()
            for ip in list(self.tvs):
                if is_home_lan_ip(ip) and adb_alive(ip, 5555, 0.7):
                    adb_ips.add(ip)
            for ip in adb_ips:
                model = tv_model_name(ip)
                if model:
                    models[ip] = model
        except Exception as exc:
            self.root.after(0, lambda: self.append(f"Поиск ТВ не удался: {exc}"))
            ssdp, adb_ips = {}, set()
        self.root.after(0, lambda: self._apply_scan(ssdp, adb_ips, faked, models))

    def _apply_scan(
        self,
        ssdp: dict[str, str],
        adb_ips: set[str],
        faked: bool = False,
        models: dict[str, str] | None = None,
    ) -> None:
        now = time.time()
        models = models or {}
        dropped = self.drop_virtual_tvs()
        found_ips = {ip for ip in set(ssdp) | set(adb_ips) if is_home_lan_ip(ip)}
        added = 0
        if dropped:
            self.append(f"Убрал левые адреса не из домашней сети: {dropped}")
        if faked:
            self.append(
                "Сканирование подсети пропущено: антивирус или VPN отвечает за все адреса. "
                "ТВ найдётся по маячку приложения — откройте его на телевизоре."
            )
        for ip in sorted(found_ips):
            prev = self.tvs.get(ip, {})
            name = (
                models.get(ip)
                or plain_tv_name(prev.get("name") or "")
                or plain_tv_name(ssdp.get(ip) or "")
                or "ТВ"
            )
            via = []
            if ip in ssdp:
                via.append("SSDP")
            if ip in adb_ips:
                via.append("ADB")
            self.tvs[ip] = {
                "name": name,
                "port": int(prev.get("port") or STREAM_PORT),
                "seen": now,
                "saved": True,
                "adb": ip in adb_ips,
            }
            self.last_ip = self.last_ip or ip
            if not self.ip_var.get().strip():
                self.ip_var.set(ip)
            if ip not in self._seen_online:
                self._seen_online.add(ip)
                self.append(f"Нашёл ТВ: {name} ({ip}) — {', '.join(via) or 'сеть'}")
                added += 1
            elif via:
                self.append(f"ТВ в сети: {name} ({ip}) — {', '.join(via)}")
        if not found_ips:
            already = [
                ip
                for ip, info in self.tvs.items()
                if float(info.get("seen") or 0) and now - float(info["seen"]) <= 8
            ]
            if already:
                self.append("Новых адресов нет — ТВ уже виден по маячку приложения.")
            else:
                self.append(
                    "Никого не нашёл. Введите IP вручную или включите на ТВ "
                    "«Отладка по сети» и нажмите «Найти ТВ» ещё раз."
                )
        elif added == 0 and found_ips:
            pass
        self._finding = False
        self._save_settings()
        self.refresh_label()
        self.refresh_tv_space()
        self._preview_kick.set()

    def refresh_label(self) -> None:
        now = time.time()
        expired = [
            ip
            for ip, info in self.tvs.items()
            if not info.get("saved") and now - float(info.get("seen") or 0) > 6
        ]
        for ip in expired:
            self.tvs.pop(ip, None)
            self._seen_online.discard(ip)
        selected = None
        if self.listbox.curselection():
            selected = list_item_ip(self.listbox.get(self.listbox.curselection()[0]))
        if not selected:
            selected = normalize_tv_ip(self.ip_var.get()) or self.last_ip
        self._syncing_list = True
        try:
            self.listbox.delete(0, tk.END)
            show_offline = bool(self.show_offline_var.get())
            for ip, info in sorted(self.tvs.items()):
                online = float(info.get("seen") or 0) and now - float(info["seen"]) <= 8
                if online:
                    mark = "   ●  в сети"
                    if info.get("adb"):
                        mark += "  ·  ADB"
                else:
                    self._seen_online.discard(ip)
                    if not show_offline:
                        continue
                    mark = "   ○  не в сети"
                self.listbox.insert(tk.END, f"{info['name']}  —  {ip}{mark}")
            if selected:
                for i, item in enumerate(self.listbox.get(0, tk.END)):
                    if list_item_ip(item) == selected:
                        self.listbox.selection_set(i)
                        break
            elif self.listbox.size() == 1:
                self.listbox.selection_set(0)
        finally:
            self._syncing_list = False
        if self.copying:
            return
        self._update_link_status(now)

    def _update_link_status(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._preview_ip = normalize_tv_ip(self.ip_var.get()) or self.last_ip or ""
        if self._finding:
            self.link_var.set("Ищу телевизор в сети…")
            self.link_label.configure(style="LinkOff.TLabel")
            if not self.running and not self.linked_ip:
                self.status_var.set("Ищу телевизор в сети…")
            self._sync_connect_button(now)
            return
        online = [
            (ip, info)
            for ip, info in self.tvs.items()
            if float(info.get("seen") or 0) and now - float(info["seen"]) <= 8
        ]
        if online:
            chosen_ip = normalize_tv_ip(self.ip_var.get()) or self.last_ip
            pick = next(((ip, info) for ip, info in online if ip == chosen_ip), online[0])
            ip, info = pick
            extra = "  ·  ADB открыт" if info.get("adb") else ""
            self.link_var.set(f"ТВ подключён: {info['name']}   {ip}{extra}")
            self.link_label.configure(style="Link.TLabel")
            if not self.running and not self.linked_ip:
                self.status_var.set(f"ТВ подключён: {info['name']} ({ip})")
        elif self.tvs:
            self.link_var.set("ТВ запомнен, но сейчас не в сети. Нажмите «Найти ТВ».")
            self.link_label.configure(style="LinkOff.TLabel")
            if not self.running and not self.linked_ip:
                self.status_var.set(f"Запомнены адреса: {len(self.tvs)}. Сейчас ТВ не видно.")
        elif not self.running and not self.linked_ip:
            self.link_var.set("ТВ ещё не найден. Нажмите «Найти ТВ» или введите IP.")
            self.link_label.configure(style="LinkOff.TLabel")
            self.status_var.set("ТВ не найден. Нажмите «Найти ТВ» или введите IP.")
        self._sync_connect_button(now)

    def _tv_online(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return any(
            float(info.get("seen") or 0) and now - float(info["seen"]) <= 8
            for info in self.tvs.values()
        )

    def _sync_connect_button(self, now: float | None = None) -> None:
        if self._connecting:
            self.start_btn.configure(text="Подключаю…", state=tk.DISABLED)
        else:
            self.start_btn.configure(text="Подключить ТВ", state=tk.NORMAL)
        if self.running:
            self.cast_btn.configure(text="Остановить трансляцию", state=tk.NORMAL)
        elif self._starting:
            self.cast_btn.configure(text="Запускаю…", state=tk.DISABLED)
        else:
            self.cast_btn.configure(text="Трансляция", state=tk.NORMAL)

    def _preview_loop(self) -> None:
        """Раз в несколько секунд тянет кадр с ТВ; спит, пока окно спрятано в трей."""
        while True:
            delay = PREVIEW_RETRY_S
            try:
                ip = self._preview_ip
                if ip and not self._in_tray:
                    png = capture_tv_screen(ip)
                    self.root.after(0, self._show_preview, ip, png)
                    if png is not None:
                        delay = PREVIEW_EVERY_S
            except Exception:
                pass
            self._preview_kick.wait(delay)
            self._preview_kick.clear()

    def _show_preview(self, ip: str, png: bytes | None) -> None:
        if png is None:
            if self._preview_image is None:
                self.preview_var.set(f"Нет связи с {ip}: ТВ выключен или выключена отладка по сети")
            else:
                self.preview_var.set(f"ТВ {ip} не отвечает — кадр старый")
            return
        try:
            frame = tk.PhotoImage(data=png)
        except tk.TclError:
            self.preview_var.set("Кадр с ТВ не прочитался")
            return
        factor = max(1, round(frame.width() / PREVIEW_WIDTH))
        small = frame.subsample(factor, factor) if factor > 1 else frame
        self._preview_image = small
        self.preview_label.configure(image=small)
        self.preview_var.set(f"Экран ТВ {ip} · {time.strftime('%H:%M:%S')}")

    def discovery_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", DISCOVERY_PORT))
        sock.settimeout(1.0)
        while True:
            try:
                data, addr = sock.recvfrom(1024)
                text = data.decode("utf-8", errors="ignore")
                if not text.startswith(MAGIC + "|"):
                    continue
                parts = text.split("|")
                if len(parts) < 4:
                    continue
                ip = normalize_tv_ip(parts[1].strip() or addr[0])
                if not ip or not is_home_lan_ip(ip):
                    continue
                port = int(parts[2])
                name = parts[3].strip() or "Android TV"
                prev = self.tvs.get(ip, {})
                changed = (
                    not prev.get("saved")
                    or prev.get("name") != name
                    or prev.get("port") != port
                )
                self.tvs[ip] = {
                    "name": name,
                    "port": port,
                    "seen": time.time(),
                    "saved": True,
                    "adb": bool(prev.get("adb")),
                }
                if ip not in self._seen_online:
                    self._seen_online.add(ip)
                    self.root.after(0, lambda n=name, h=ip: self.append(f"ТВ в сети: {n} ({h})"))
                if not self.ip_var.get().strip():
                    self.root.after(0, lambda v=ip: self.ip_var.set(v))
                if changed:
                    self.last_ip = self.last_ip or ip
                    self.root.after(0, self._save_settings)
                self.root.after(0, self.refresh_label)
            except socket.timeout:
                self.root.after(0, self.refresh_label)
            except Exception:
                time.sleep(1)

    def selected_ip(self) -> str | None:
        typed = normalize_tv_ip(self.ip_var.get())
        if typed:
            return typed
        if self.listbox.curselection():
            item = self.listbox.get(self.listbox.curselection()[0])
            found = list_item_ip(item)
            if found:
                return found
        if self.last_ip:
            return self.last_ip
        if self.tvs:
            return next(iter(self.tvs))
        return None

    def use_selected_ip(self) -> str | None:
        ip = self.selected_ip()
        if not ip:
            return None
        self.remember_tv(ip)
        self.root.after(0, lambda: self.ip_var.set(ip))
        self.root.after(0, self.refresh_label)
        return ip

    def tv_targets(self) -> list[str]:
        hosts = list(self.tvs.keys())
        var = getattr(self, "ip_var", None)
        typed = normalize_tv_ip(var.get()) if var is not None else None
        if typed and typed not in hosts:
            hosts.append(typed)
        return hosts

    def start_media_service(self) -> None:
        if self.tv_proxy.start() is None:
            self.append(f"Порт {PROXY_PORT} занят — RuTracker на ТВ пойдёт напрямую, без VPN компьютера.")
        if self.media.start() is None:
            self.append(f"Порт {MEDIA_PORT} занят — просмотр по сети не заработает.")
            return
        self.append(
            f"Файлы отдаются телевизору на порту {MEDIA_PORT}. "
            "Если Windows спросит про доступ в сеть — разрешите."
        )

    def pick_share_dir(self) -> None:
        folder = filedialog.askdirectory(title="Папка с фильмами для просмотра по сети")
        if not folder:
            return
        self.share_dir = folder
        self._save_settings()
        self.apply_share_dir()

    def rescan_share_dir(self) -> None:
        if not self.share_dir:
            self.pick_share_dir()
            return
        self.apply_share_dir()

    def apply_share_dir(self) -> None:
        folder = Path(self.share_dir) if self.share_dir else None
        if folder is not None and not folder.is_dir():
            self.share_var.set(f"Папка исчезла: {folder}")
            self.library.set_folder(None)
            return
        count = self.library.set_folder(folder)
        if folder is None:
            self.share_var.set("Папка не выбрана — на ТВ список будет пустым")
            return
        videos = sum(1 for item in self.library.listing() if item["kind"] == "video")
        audio = count - videos
        self.share_var.set(f"{folder}  ·  видео: {videos}  ·  аудио: {audio}")
        self.append(f"Смотреть по сети можно: {folder} (видео: {videos}, аудио: {audio})")

    def _on_library_change(self, count: int) -> None:
        folder = Path(self.share_dir) if self.share_dir else None
        if folder is None:
            return
        videos = sum(1 for item in self.library.listing() if item["kind"] == "video")
        audio = max(0, count - videos)
        self.share_var.set(f"{folder}  ·  видео: {videos}  ·  аудио: {audio}")
        self.append(f"Папка с фильмами обновилась (видео: {videos})")

    def pick_and_open_on_tv(self) -> None:
        path = filedialog.askopenfilename(title="Что показать на телевизоре")
        if path:
            self.open_file_on_tv(Path(path))

    def open_file_on_tv(self, file: Path) -> None:
        if media_kind(file) is None:
            messagebox.showinfo("Просмотр", "Это не видео, музыка и не фото.")
            return
        ip = self.use_selected_ip()
        if not ip:
            messagebox.showwarning("Нет ТВ", "Введите IP телевизора или дождитесь его в списке.")
            return
        if not self.media.running and self.media.start() is None:
            messagebox.showerror("Просмотр", f"Порт {MEDIA_PORT} занят другой программой.")
            return
        pc_ip = local_ip_for(ip)
        if not pc_ip:
            messagebox.showerror("Просмотр", "Не вижу своей сети. Проверьте подключение.")
            return
        file_id = self.library.share_file(file)
        url = f"http://{pc_ip}:{MEDIA_PORT}/file/{file_id}"
        self.status_var.set(f"Открываю на ТВ: {file.name}")
        self.append(f"Смотреть на ТВ: {file.name}")
        threading.Thread(
            target=self._open_on_tv,
            args=(ip, url, file.name, file.stat().st_size),
            daemon=True,
        ).start()

    def _open_on_tv(self, ip: str, url: str, title: str, size: int) -> None:
        pc_ip = local_ip_for(ip)
        ok = open_on_tv(ip, url, title, pc_ip, self.append, size=size)

        def done() -> None:
            if ok:
                self.status_var.set(f"На ТВ играет: {title}")
            else:
                self.status_var.set("ТВ не открыл файл")
                messagebox.showerror(
                    "Просмотр",
                    "Телевизор не ответил. Проверьте отладку по сети и что приложение установлено.",
                )

        self.root.after(0, done)

    def pick_and_push(self) -> None:
        if self.copying:
            return
        paths = filedialog.askopenfilenames(title="Файлы для копирования на ТВ")
        if not paths:
            return
        self.start_copy([Path(p) for p in paths])

    def on_files_dropped(self, paths: list[str]) -> None:
        try:
            files = collect_copy_files(paths)
            if not files:
                messagebox.showinfo("Копирование", "Перетащите файлы, а не пустую папку.")
                return
            names = ", ".join(item.name for item in files[:8])
            if len(files) > 8:
                names += f" и ещё {len(files) - 8}"
            self.append(f"Перетащили: {names}")
            self.start_copy(files)
        except Exception as e:
            self.append(f"Перетаскивание: {e}")
            messagebox.showerror("Копирование", str(e))

    def start_copy(self, files: list[Path]) -> None:
        if self.copying:
            messagebox.showinfo("Копирование", "Дождитесь окончания текущего копирования.")
            return
        ip = self.use_selected_ip()
        if not ip:
            messagebox.showwarning("Нет ТВ", "Введите IP телевизора или дождитесь его в списке.")
            return
        dest = self.folder_var.get()
        need = sum(item.stat().st_size for item in files if item.is_file())
        if self._tv_free is not None and need > self._tv_free:
            missing = format_bytes(need - self._tv_free)
            if not messagebox.askyesno(
                "Мало места",
                f"Файлы занимают {format_bytes(need)}, на ТВ свободно {format_bytes(self._tv_free)}.\n"
                f"Не хватает {missing}. Всё равно копировать?",
            ):
                return
        self.copying = True
        self.push_btn.configure(state=tk.DISABLED)
        self.progress_var.set(0)
        self.progress_text.set("Подключаюсь к ТВ…")
        self.status_var.set(f"Копирую на {ip}…")
        threading.Thread(target=self._push_files, args=(ip, files, dest), daemon=True).start()

    def _on_tk_drop(self, event) -> None:
        self._set_drop_highlight(False)
        try:
            paths = parse_drop_paths(self.root, getattr(event, "data", ""))
            self.on_files_dropped(paths)
        except Exception as e:
            self.append(f"Перетаскивание: {e}")

    def _set_drop_highlight(self, active: bool) -> None:
        if active:
            self.drop_hint.configure(bg="#1f3b5c", highlightbackground="#5b8cff")
        else:
            self.drop_hint.configure(bg="#161b22", highlightbackground="#30363d")

    def _enable_file_drop(self) -> None:
        try:
            from tkinterdnd2 import DND_FILES
        except Exception:
            self.append("Перетаскивание недоступно. Закройте окно и запустите start.bat ещё раз.")
            return
        if not hasattr(self.root, "drop_target_register"):
            self.append("Перетаскивание недоступно — нужен пакет tkinterdnd2.")
            return
        widgets = [self.root, self._scroll, self._pad, self.drop_hint, self.log, self.listbox]
        for widget in widgets:
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self._on_tk_drop)
                widget.dnd_bind("<<DropEnter>>", lambda _e: self._set_drop_highlight(True))
                widget.dnd_bind("<<DropLeave>>", lambda _e: self._set_drop_highlight(False))
            except Exception:
                continue
        self.append("Можно перетаскивать файлы в окно — они скопируются на ТВ.")

    def _on_copy_progress(
        self,
        index: int,
        count: int,
        sent: int,
        total: int,
        overall_sent: int,
        overall_total: int,
    ) -> None:
        file_pct = int(sent * 100 / total) if total else 0
        overall_pct = int(overall_sent * 100 / overall_total) if overall_total else file_pct
        if count > 1:
            text = (
                f"{index}/{count} · {file_pct}% · {format_mb(sent)} / {format_mb(total)}"
                f"   всего {overall_pct}%"
            )
        else:
            text = f"{file_pct}% · {format_mb(sent)} / {format_mb(total)}"

        def apply() -> None:
            self.progress_var.set(overall_pct)
            self.progress_text.set(text)
            self.status_var.set(f"Копирую {index}/{count}…")

        self.root.after(0, apply)

    def _push_files(self, ip: str, files: list[Path], dest: str) -> None:
        try:
            copied = push_files_to_tv(ip, files, dest, self.append, on_progress=self._on_copy_progress)
            if copied:
                self.append(f"Готово: {copied} из {len(files)}. На ТВ: {TV_FOLDERS.get(dest, dest)}")
                self.root.after(0, lambda: self.status_var.set(f"Скопировано файлов: {copied}"))
                self.root.after(0, lambda: messagebox.showinfo(
                    "Скопировано",
                    f"На ТВ лежит {copied} файл(ов) в папке «{dest}».",
                ))
            else:
                self.root.after(0, lambda: self.status_var.set("Не удалось скопировать"))
                self.root.after(0, lambda: messagebox.showerror(
                    "Ошибка",
                    "Файл не скопировался. Проверьте IP и отладку по сети на ТВ.",
                ))
        except Exception as e:
            self.append(f"Копирование: {e}")
            self.root.after(0, lambda: messagebox.showerror("Ошибка", str(e)))
        finally:
            def done() -> None:
                self.copying = False
                self.push_btn.configure(state=tk.NORMAL)
                self.progress_var.set(0)
                self.progress_text.set("")
                self.refresh_tv_space()

            self.root.after(0, done)

    def connect_tv(self) -> None:
        if self._connecting:
            return
        self._connecting = True
        self.start_btn.configure(text="Подключаю…", state=tk.DISABLED)
        threading.Thread(target=self._connect_tv, daemon=True).start()

    def _connect_tv(self) -> None:
        ip = self.use_selected_ip()
        if not ip:
            self._connecting = False
            self.root.after(0, self._sync_connect_button)
            self.root.after(0, lambda: messagebox.showwarning(
                "Нет ТВ",
                "Откройте приложение на телевизоре или введите IP с экрана ТВ.",
            ))
            return
        try:
            if self.install_var.get():
                try:
                    installed = self._install_if_needed(ip)
                except Exception as e:
                    installed = False
                    self.append(f"Установка: {e}")
                if not installed:
                    self.append("Установка не вышла. Соединение всё равно отмечаю.")
            self.linked_ip = ip
            self.append(f"Соединение с {ip}")
            self.root.after(0, lambda: self.status_var.set(f"Соединение с {ip}"))
        finally:
            self._connecting = False
            self.root.after(0, self._sync_connect_button)

    def toggle_cast(self) -> None:
        if self.running:
            self.stop_stream()
            return
        if self._starting:
            return
        self._starting = True
        self.cast_btn.configure(text="Запускаю…", state=tk.DISABLED)
        threading.Thread(target=self.start_stream, daemon=True).start()

    def toggle(self) -> None:
        self.toggle_cast()

    def _install_if_needed(self, ip: str) -> bool:
        apk = find_apk()
        local = apk_version_code(apk) if apk is not None else None
        ready = adb_ready(ip) or ensure_tv_adb(ip, self.append)
        remote = tv_version_code(*ready) if ready is not None else None
        if local is not None and remote == local:
            self.append(f"На ТВ уже версия {local} — установку пропускаю.")
            if ready is not None:
                try:
                    grant_tv_permissions(*ready, self.append)
                except Exception as e:
                    self.append(f"Права на ТВ: {e}")
            return True
        if local is not None and remote is not None:
            self.append(f"На ТВ версия {remote}, ставим {local}.")
        elif local is not None:
            self.append(f"На ТВ приложения нет — ставим версию {local}.")
        else:
            self.append("Версию APK прочитать не удалось — ставлю приложение.")
        self.root.after(0, lambda: self.status_var.set(f"Ставлю приложение на {ip}…"))
        return install_app_on_tv(ip, self.append)

    def start_stream(self) -> None:
        ip = self.use_selected_ip()
        if not ip:
            self._starting = False
            self.root.after(0, self._sync_connect_button)
            self.root.after(0, lambda: messagebox.showwarning(
                "Нет ТВ",
                "Откройте приложение на телевизоре или введите IP с экрана ТВ.",
            ))
            return
        self.running = True
        self.linked_ip = ip
        self.root.after(0, self._sync_connect_button)
        self.root.after(0, lambda: self.status_var.set(f"Соединение с {ip}"))
        try:
            if self.install_var.get():
                try:
                    installed = self._install_if_needed(ip)
                except Exception as e:
                    installed = False
                    self.append(f"Установка: {e}")
                if not installed:
                    self.append("Установка не вышла — пробую транслировать, если приложение уже есть.")
            if not tcp_open(ip, STREAM_PORT, 0.4):
                self.append("ТВ в сети, но не ждёт экран. Включаю приём трансляции…")
                if not start_cast_on_tv(ip, self.append):
                    self.append("На ТВ не открылся приём. Нажмите «Начать трансляцию» на телевизоре.")
                    self.root.after(0, lambda: messagebox.showwarning(
                        "Трансляция",
                        "Телевизор найден, но не ждёт экран компьютера.\n"
                        "На ТВ откройте приложение и нажмите «Начать трансляцию».",
                    ))
                    return
            if self.ffmpeg is None:
                self.ffmpeg = download_ffmpeg(self.append)
            ffmpeg = self.ffmpeg
            width, height, fps, bitrate = PRESETS[self.preset_var.get()]
            screen_w, screen_h = primary_screen_size()
            self.append(f"Экран: {screen_w}x{screen_h}, на ТВ: {width}x{height} без растяжения")
            with_audio = bool(self.audio_var.get())
            if with_audio:
                try:
                    speaker, _mic = find_loopback()
                    self.append(f"Звук будет с «{speaker.name}»")
                except Exception as e:
                    self.append(f"Звук недоступен ({e}) — только картинка.")
                    with_audio = False
            if not self._encoders:
                self._encoders = working_encoders(ffmpeg)
            encoders = self._encoders
            self.append("Рабочие кодеки: " + ", ".join(encoders))
            attempts: list[tuple[str, bool]] = [(enc, with_audio) for enc in encoders]
            if with_audio:
                attempts += [(encoders[0], False)]
            started = False
            pending = list(attempts)
            resets = 0
            while pending and self.running:
                encoder, audio_on = pending.pop(0)
                cmd = build_cmd(ffmpeg, ip, width, height, fps, bitrate, encoder, audio_on)
                label = encoder + (" + звук" if audio_on else " без звука")
                self.append("Запуск: " + label)
                with self._ff_lock:
                    self._ff_log = []
                self.audio_stop.clear()
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    creationflags=CREATE_NO_WINDOW,
                )
                self.process = proc
                threading.Thread(target=self.pump_stderr, args=(proc,), daemon=True).start()
                if audio_on:
                    threading.Thread(
                        target=pump_loopback,
                        args=(self.audio_stop, self.append),
                        daemon=True,
                    ).start()
                deadline = time.time() + (8.0 if fps >= 50 else 5.0)
                while time.time() < deadline and self.running:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.15)
                if proc.poll() is None:
                    started = True
                    if not audio_on:
                        self.append("Внимание: звук не удалось включить, только картинка.")
                    self.root.after(0, lambda: self.status_var.set(f"Соединение с {ip}"))
                    proc.wait()
                    if self.running:
                        self.append("FFmpeg завершился, останавливаю.")
                    break
                self.audio_stop.set()
                time.sleep(0.3)
                if audio_on and resets < 2 and self._ffmpeg_output_reset():
                    resets += 1
                    pending.insert(0, (encoder, audio_on))
                    self.append("ТВ оборвал соединение, ещё раз пробую со звуком…")
                    continue
                self.append(f"{label} не запустился, пробую другой вариант…")
            if not started and self.running:
                self.append("Не удалось начать трансляцию. Проверьте, что приложение на ТВ открыто.")
                self.root.after(0, lambda: messagebox.showerror(
                    "Ошибка",
                    "Не удалось подключиться. Откройте приложение на ТВ и проверьте Wi‑Fi.",
                ))
        except Exception as e:
            self.append(f"Ошибка: {e}")
            self.root.after(0, lambda: messagebox.showerror("Ошибка", str(e)))
        finally:
            self.running = False
            self._starting = False
            self.process = None
            self.append("Трансляция остановлена")
            self.root.after(0, self._sync_connect_button)
            self.root.after(0, self._restore_link_status)

    def _ffmpeg_output_reset(self) -> bool:
        with self._ff_lock:
            text = "\n".join(self._ff_log).lower()
        return any(part in text for part in (
            "connection reset",
            "broken pipe",
            "error writing",
            "connection refused",
            "error muxing a packet",
        ))

    def pump_stderr(self, proc: subprocess.Popen) -> None:
        if proc.stderr is None:
            return
        for raw in proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip() if isinstance(raw, bytes) else str(raw).strip()
            if not line:
                continue
            with self._ff_lock:
                self._ff_log.append(line)
                if len(self._ff_log) > 30:
                    del self._ff_log[:-30]
            self.append(line)

    def stop_stream(self) -> None:
        self.running = False
        self._starting = False
        self.audio_stop.set()
        proc = self.process
        self.process = None
        if proc and proc.poll() is None:
            threading.Thread(target=self._kill_process, args=(proc,), daemon=True).start()
        self._sync_connect_button()
        self.append("Трансляция остановлена")
        self._restore_link_status()

    def _restore_link_status(self) -> None:
        if self.linked_ip:
            self.status_var.set(f"Соединение с {self.linked_ip}")
        else:
            self.status_var.set("Трансляция остановлена")

    def _kill_process(self, proc: subprocess.Popen) -> None:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def hide_to_tray(self) -> None:
        self.remember_tv(self.ip_var.get() or self.last_ip)
        if not self.tray.ok:
            self.quit_app()
            return
        self._in_tray = True
        self.root.withdraw()

    def show_from_tray(self) -> None:
        self._in_tray = False
        self._preview_kick.set()
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _on_unmap(self, event) -> None:
        if event.widget is self.root and self.root.state() == "iconic":
            self.hide_to_tray()

    def quit_app(self) -> None:
        self.remember_tv(self.ip_var.get() or self.last_ip)
        self.stop_stream()
        self.media.stop()
        self.tray.stop()
        self.root.destroy()

    def on_close(self) -> None:
        self.hide_to_tray()


def main() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    if activate_existing_instance():
        return
    root = create_root()
    app = App(root)
    args = sys.argv[1:]
    if "--ip" in args:
        idx = args.index("--ip")
        if idx + 1 < len(args):
            host = app.remember_tv(args[idx + 1])
            app.ip_var.set(host or args[idx + 1])
            app.refresh_label()
    if "--60" in args:
        app.preset_var.set("Плавное — 1080p 60 кадр/с")
    if "--start" in args:
        root.after(600, app.toggle)
    root.mainloop()


if __name__ == "__main__":
    main()
