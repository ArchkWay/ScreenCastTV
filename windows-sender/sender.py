# -*- coding: utf-8 -*-
"""Трансляция экрана Windows на приложение ScreenCastTV."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk, messagebox

STREAM_PORT = 4789
DISCOVERY_PORT = 4791
AUDIO_UDP_PORT = 4792
MEDIA_PORT = 4793
MAGIC = "SC01"
MAGIC_PC = "SCPC"
CREATE_NO_WINDOW = 0x08000000
FFMPEG_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
ADB_ZIP = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
APP_DIR = Path(os.environ.get("LOCALAPPDATA", ".")) / "ScreenCastTV"
SETTINGS_FILE = APP_DIR / "settings.json"
TV_PACKAGE = "com.screencast.tv"
TV_ACTIVITY = "com.screencast.tv/.MainActivity"
TV_FOLDERS = {
    "Загрузки": "/sdcard/Download",
    "Фильмы": "/sdcard/Movies",
    "Музыка": "/sdcard/Music",
    "Фото": "/sdcard/Pictures",
}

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
    empty: dict = {"last_ip": "", "tvs": [], "share_dir": ""}
    if not SETTINGS_FILE.exists():
        return empty
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return empty
    if not isinstance(data, dict):
        return empty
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
        tvs.append({"ip": ip, "name": name, "port": port})
    last_ip = normalize_tv_ip(str(data.get("last_ip") or "")) or ""
    share_dir = str(data.get("share_dir") or "").strip()
    return {"last_ip": last_ip, "tvs": tvs, "share_dir": share_dir}


def write_settings(last_ip: str, tvs: list[dict], share_dir: str = "") -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"last_ip": last_ip, "tvs": tvs, "share_dir": share_dir}
    tmp = SETTINGS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)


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
        if candidate.is_file():
            return candidate
    return None


def find_adb() -> Path | None:
    bundled = APP_DIR / "platform-tools" / "adb.exe"
    if bundled.is_file():
        return bundled
    which = shutil.which("adb")
    if which:
        return Path(which)
    sdk = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
    if sdk.is_file():
        return sdk
    return None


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


def ensure_tv_adb(ip: str, log) -> tuple[Path, str] | None:
    adb = find_adb()
    if adb is None:
        try:
            adb = download_adb(log)
        except Exception as e:
            log(f"Не удалось получить ADB: {e}")
            return None
    serial = tv_serial(ip)
    for _ in range(8):
        conn = adb_run(adb, ["connect", serial], timeout=15)
        text = ((conn.stdout or "") + (conn.stderr or "")).lower()
        msg = (conn.stdout or conn.stderr or "").strip()
        if msg:
            log(msg)
        if "unauthorized" in text or "failed to authenticate" in text:
            log("На ТВ появится запрос «Разрешить отладку» — нажмите Разрешить.")
            time.sleep(2)
            continue
        state = adb_run(adb, ["-s", serial, "get-state"], timeout=10)
        if "device" in (state.stdout or "").lower():
            return adb, serial
        time.sleep(2)
    log("ТВ не пускает ADB. Включите «Отладка по сети» в настройках для разработчиков.")
    return None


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
AUDIO_EXTS = {".mp3", ".flac", ".aac", ".wav", ".m4a", ".ogg", ".wma"}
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

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.folder: Path | None = None
        self.items: dict[str, Path] = {}
        self.extra: dict[str, Path] = {}

    def set_folder(self, folder: Path | None) -> int:
        found: dict[str, Path] = {}
        if folder and folder.is_dir():
            for path in scan_playable(folder):
                found[media_key(path)] = path
        with self.lock:
            self.folder = folder
            self.items = found
            return len(found)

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

    def listing(self) -> list[dict]:
        with self.lock:
            merged = dict(self.items)
            for key, path in self.extra.items():
                merged.setdefault(key, path)
        result = []
        for key, path in merged.items():
            try:
                size = path.stat().st_size
            except OSError:
                continue
            result.append({
                "id": key + path.suffix.lower(),
                "name": path.name,
                "size": size,
                "kind": media_kind(path) or "other",
            })
        result.sort(key=lambda item: item["name"].lower())
        return result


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
        path = urllib.parse.urlparse(self.path).path
        server: MediaHttpServer = self.server  # type: ignore[assignment]
        if path in ("/", "/ping"):
            self.send_json({"name": server.pc_name, "ok": True}, head_only)
        elif path == "/list":
            self.send_json({"name": server.pc_name, "files": server.library.listing()}, head_only)
        elif path.startswith("/file/"):
            self.send_media(path[len("/file/"):], head_only)
        else:
            self.send_error(404)

    def send_json(self, payload: dict, head_only: bool) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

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
        if head_only:
            return
        try:
            with target.open("rb") as handle:
                handle.seek(start)
                left = length
                while left > 0:
                    chunk = handle.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except OSError:
            pass  # плеер часто обрывает соединение при перемотке


class MediaService:
    """HTTP-раздача файлов плюс объявление компьютера в сети."""

    def __init__(self, library: MediaLibrary, pc_name: str, targets) -> None:
        self.library = library
        self.pc_name = pc_name
        self.targets = targets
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
        self.httpd = httpd
        self.stop_event.clear()
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        threading.Thread(target=self._announce_loop, daemon=True).start()
        return MEDIA_PORT

    def stop(self) -> None:
        self.stop_event.set()
        httpd, self.httpd = self.httpd, None
        if httpd is not None:
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    def _announce_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        while not self.stop_event.is_set():
            hosts = list(self.targets() or [])
            for host in hosts:
                self._send(sock, host, local_ip_for(host))
            self._send(sock, "255.255.255.255", local_ip_for("8.8.8.8"))
            self.stop_event.wait(2.0)
        sock.close()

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
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p"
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

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dest = ("127.0.0.1", AUDIO_UDP_PORT)
    try:
        speaker, mic = find_loopback()
        log(f"Звук: loopback «{speaker.name}» → udp {AUDIO_UDP_PORT}")
        with mic.recorder(samplerate=48000, channels=2, blocksize=1024) as rec:
            while not stop.is_set():
                frames = rec.record(numframes=1024)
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
            "-use_wallclock_as_timestamps", "1",
            "-f", "s16le",
            "-ar", "48000",
            "-ac", "2",
            "-i", f"udp://127.0.0.1:{AUDIO_UDP_PORT}?listen=1&overrun_nonfatal=1&fifo_size=5000000",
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
            "-b:a", "192k",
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
        f"tcp://{ip}:{STREAM_PORT}?tcp_nodelay=1",
    ]
    return cmd


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("ScreenCast — трансляция на ТВ")
        self.root.geometry("880x920")
        self.root.minsize(720, 560)
        self.root.resizable(True, True)
        self.process: subprocess.Popen | None = None
        self.audio_stop = threading.Event()
        self.running = False
        self.copying = False
        self._tv_free: int | None = None
        self._space_busy = False
        self._space_job: str | None = None
        self.tvs: dict[str, dict] = {}
        self.last_ip = ""
        self.share_dir = ""
        self._syncing_list = False
        self.ffmpeg: Path | None = find_ffmpeg()
        self._load_saved_tvs()
        self.library = MediaLibrary()
        self.media = MediaService(self.library, socket.gethostname(), self.tv_targets)

        bg = "#0d1117"
        fg = "#e6edf3"
        muted = "#8b9cb3"
        accent = "#5b8cff"
        root.configure(bg=bg)
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg, foreground=fg, font=("Segoe UI", 10))
        style.configure("Title.TLabel", background=bg, foreground=fg, font=("Segoe UI Semibold", 16))
        style.configure("Muted.TLabel", background=bg, foreground=muted, font=("Segoe UI", 9))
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

        ttk.Label(inner, text="Трансляция экрана на ТВ", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            inner,
            text="Если на ТВ ещё нет приложения — программа поставит его сама (нужна отладка по сети).",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(4, 14))

        ttk.Label(inner, text="Телевизоры").pack(anchor="w")
        ttk.Label(
            inner,
            text="Адреса запоминаются. Если ТВ сейчас не в сети — подключитесь по сохранённому IP.",
            style="Muted.TLabel",
        ).pack(anchor="w")
        self.listbox = tk.Listbox(
            inner,
            height=5,
            bg="#161b22",
            fg=fg,
            selectbackground=accent,
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground="#30363d",
            font=("Segoe UI", 11),
        )
        self.listbox.pack(fill=tk.BOTH, expand=True, pady=(4, 10))
        self.listbox.bind("<<ListboxSelect>>", self.on_tv_selected)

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
            text="Поставить приложение на ТВ перед трансляцией",
            variable=self.install_var,
        ).pack(anchor="w")
        ttk.Label(
            inner,
            text="Широкий монитор не растягивается: на ТВ будут чёрные полосы сверху и снизу.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(4, 0))

        btns = ttk.Frame(inner)
        btns.pack(fill=tk.X, pady=12)
        self.start_btn = ttk.Button(btns, text="Подключить ТВ", command=self.toggle)
        self.start_btn.pack(side=tk.LEFT)
        ttk.Button(btns, text="Обновить список ТВ", command=self.refresh_label).pack(side=tk.LEFT, padx=8)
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
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(200, self._enable_file_drop)
        self.root.after(300, self.apply_share_dir)
        self.root.after(500, self.start_media_service)
        self.root.after(800, self.refresh_tv_space)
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
        for item in settings["tvs"]:
            self.tvs[item["ip"]] = {
                "name": item["name"],
                "port": item["port"],
                "seen": 0.0,
                "saved": True,
            }

    def _save_settings(self) -> None:
        tvs = [
            {"ip": ip, "name": info["name"], "port": info["port"]}
            for ip, info in sorted(self.tvs.items())
            if info.get("saved")
        ]
        write_settings(self.last_ip, tvs, self.share_dir)

    def remember_tv(self, ip: str, name: str | None = None, port: int | None = None) -> str | None:
        host = normalize_tv_ip(ip)
        if not host:
            return None
        prev = self.tvs.get(host, {})
        self.tvs[host] = {
            "name": (name or prev.get("name") or "ТВ").strip() or "ТВ",
            "port": int(port or prev.get("port") or STREAM_PORT),
            "seen": float(prev.get("seen") or 0.0),
            "saved": True,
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

    def refresh_label(self) -> None:
        now = time.time()
        expired = [
            ip
            for ip, info in self.tvs.items()
            if not info.get("saved") and now - float(info.get("seen") or 0) > 6
        ]
        for ip in expired:
            self.tvs.pop(ip, None)
        selected = None
        if self.listbox.curselection():
            selected = list_item_ip(self.listbox.get(self.listbox.curselection()[0]))
        if not selected:
            selected = normalize_tv_ip(self.ip_var.get()) or self.last_ip
        self._syncing_list = True
        try:
            self.listbox.delete(0, tk.END)
            for ip, info in sorted(self.tvs.items()):
                online = float(info.get("seen") or 0) and now - float(info["seen"]) <= 8
                mark = "  ·  онлайн" if online else ""
                self.listbox.insert(tk.END, f"{info['name']}  —  {ip}:{info['port']}{mark}")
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
        online_count = sum(
            1
            for info in self.tvs.values()
            if float(info.get("seen") or 0) and now - float(info["seen"]) <= 8
        )
        if online_count:
            self.status_var.set(f"В сети: {online_count} из {len(self.tvs)}")
        elif self.tvs:
            self.status_var.set(f"Сохранены адреса: {len(self.tvs)}. Сейчас ТВ в сети не видно.")
        elif not self.running:
            self.status_var.set("ТВ не найден. Введите IP или откройте приложение на телевизоре.")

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
                if not ip:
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
                }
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

    def toggle(self) -> None:
        if self.running:
            self.stop_stream()
        else:
            threading.Thread(target=self.start_stream, daemon=True).start()

    def start_stream(self) -> None:
        ip = self.use_selected_ip()
        if not ip:
            self.root.after(0, lambda: messagebox.showwarning(
                "Нет ТВ",
                "Откройте приложение на телевизоре или введите IP с экрана ТВ.",
            ))
            return
        self.running = True
        self.root.after(0, lambda: self.start_btn.configure(text="Остановить"))
        self.root.after(0, lambda: self.status_var.set(f"Подключаюсь к {ip}…"))
        try:
            if self.install_var.get():
                self.root.after(0, lambda: self.status_var.set(f"Ставлю приложение на {ip}…"))
                try:
                    installed = install_app_on_tv(ip, self.append)
                except Exception as e:
                    installed = False
                    self.append(f"Установка: {e}")
                if not installed:
                    self.append("Установка не вышла — пробую транслировать, если приложение уже есть.")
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
            encoders = working_encoders(ffmpeg)
            self.append("Рабочие кодеки: " + ", ".join(encoders))
            attempts: list[tuple[str, bool]] = [(enc, with_audio) for enc in encoders]
            if with_audio:
                attempts += [(encoders[0], False)]
            started = False
            for encoder, audio_on in attempts:
                if not self.running:
                    return
                cmd = build_cmd(ffmpeg, ip, width, height, fps, bitrate, encoder, audio_on)
                label = encoder + (" + звук" if audio_on else " без звука")
                self.append("Запуск: " + label)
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
                    self.root.after(0, lambda: self.status_var.set(f"Трансляция на {ip}"))
                    proc.wait()
                    if self.running:
                        self.append("FFmpeg завершился, останавливаю.")
                    break
                self.audio_stop.set()
                time.sleep(0.3)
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
            self.process = None
            self.root.after(0, lambda: self.start_btn.configure(text="Подключить ТВ"))
            self.root.after(0, lambda: self.status_var.set("Трансляция остановлена"))

    def pump_stderr(self, proc: subprocess.Popen) -> None:
        if proc.stderr is None:
            return
        for raw in proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip() if isinstance(raw, bytes) else str(raw).strip()
            if line:
                self.append(line)

    def stop_stream(self) -> None:
        self.running = False
        self.audio_stop.set()
        proc = self.process
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.start_btn.configure(text="Подключить ТВ")
        self.status_var.set("Трансляция остановлена")

    def on_close(self) -> None:
        self.remember_tv(self.ip_var.get() or self.last_ip)
        self.stop_stream()
        self.media.stop()
        self.root.destroy()


def main() -> None:
    import sys

    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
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
