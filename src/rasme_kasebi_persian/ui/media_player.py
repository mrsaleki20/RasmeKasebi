"""Responsive in-application media playback for Rasme Kasebi.

Video is embedded through the optional VLC runtime (python-vlc + libVLC).
Audio prefers VLC and falls back to Windows MCI for common legacy formats.
When a codec/backend is unavailable, the file is handed to the Windows default
player instead of showing raw MCI driver errors to the user.
"""
from __future__ import absolute_import

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import uuid
import tkinter as tk
from tkinter import messagebox, ttk

from rasme_shared_core.persian_text import to_persian_digits


_AUDIO_EXTENSIONS = {
    ".wav", ".mp3", ".wma", ".mid", ".midi", ".mp2", ".aif", ".aiff",
    ".aac", ".m4a", ".flac", ".ogg", ".opus",
}
_VIDEO_EXTENSIONS = {
    ".avi", ".mpg", ".mpeg", ".m1v", ".mp4", ".m4v", ".wmv", ".mov",
    ".asf", ".mkv", ".webm",
}
# Keep the legacy MCI fallback to simple uncompressed WAV only. Compressed
# formats are decoded by VLC or handed to the system player; opening them
# through legacy MCI codecs can stall and varies by Windows installation.
_MCI_AUDIO_DEVICES = {".wav": "waveaudio"}


def media_kind(path):
    """Return ``audio``, ``video`` or an empty string for unsupported files."""
    extension = os.path.splitext(str(path or ""))[1].lower()
    if extension in _AUDIO_EXTENSIONS:
        return "audio"
    if extension in _VIDEO_EXTENSIONS:
        return "video"
    return ""


def mci_audio_device(path):
    """Return a Windows MCI device for a legacy audio extension, if known."""
    return _MCI_AUDIO_DEVICES.get(os.path.splitext(str(path or ""))[1].lower(), "")


def _prepare_vlc_search_path():
    """Add common VLC install directories before python-vlc loads libVLC."""
    candidates = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(os.path.join(base, "VideoLAN", "VLC"))
    executable_dir = os.path.dirname(os.path.abspath(sys.executable))
    candidates.extend((
        os.path.join(executable_dir, "vlc"),
        os.path.join(executable_dir, "VideoLAN", "VLC"),
        os.path.join(os.path.dirname(__file__), "vlc"),
    ))
    for directory in candidates:
        if os.path.isdir(directory):
            current = os.environ.get("PATH", "")
            if directory.lower() not in current.lower().split(os.pathsep):
                os.environ["PATH"] = directory + os.pathsep + current
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(directory)
                except (OSError, AttributeError):
                    pass


def _create_vlc_backend():
    """Create VLC objects or raise a clear exception when libVLC is absent."""
    _prepare_vlc_search_path()
    try:
        import vlc
    except Exception as exc:
        raise RuntimeError("کتابخانه پخش داخلی نصب نیست.") from exc
    try:
        instance = vlc.Instance("--no-video-title-show", "--quiet")
        if instance is None:
            raise RuntimeError("موتور پخش داخلی راه‌اندازی نشد.")
        player = instance.media_player_new()
        if player is None:
            raise RuntimeError("ساخت پخش‌کننده داخلی ناموفق بود.")
        return instance, player
    except Exception as exc:
        raise RuntimeError("موتور پخش داخلی در این ویندوز قابل راه‌اندازی نیست: {}".format(exc)) from exc


class MCIPlayerError(RuntimeError):
    pass


class MCIPlayerWindow(object):
    """A small RTL player window with responsive backend initialization."""

    def __init__(self, parent, path, title="پخش فایل", font_family="Vazirmatn", theme=None):
        if sys.platform != "win32":
            raise MCIPlayerError("پخش‌کننده داخلی فعلاً برای نسخه ویندوز برنامه فراهم شده است.")
        self.parent = parent.winfo_toplevel()
        self.path = os.path.abspath(str(path))
        self.kind = media_kind(self.path)
        if not self.kind:
            raise MCIPlayerError("قالب این فایل برای پخش‌کننده شناخته‌شده نیست.")
        if not os.path.isfile(self.path):
            raise MCIPlayerError("فایل انتخاب‌شده پیدا نشد.")

        self.font = font_family
        self.colors = dict(theme or {})
        self.bg = self.colors.get("background", "#EEF4F8")
        self.surface = self.colors.get("surface", "#FFFFFF")
        self.text = self.colors.get("text", "#183447")
        self.accent = self.colors.get("accent", "#2587B8")
        self.navy = self.colors.get("navy", "#12344A")
        self.alias = "rk_" + uuid.uuid4().hex[:10]
        self.backend = ""
        self.instance = None
        self.player = None
        self.winmm = None
        self._closing = False
        self._ready = False
        self._busy_action = False
        self._pending_volume_job = None
        self._last_position = None
        self._last_length = None
        self._playback_state = "ready"
        self._seeking = False
        self._updating_seek = False
        self.length_ms = 0
        self._is_fullscreen = False

        self.window = tk.Toplevel(parent)
        self.window.title(title)
        self.window.configure(bg=self.bg)
        self.window.geometry("760x520" if self.kind == "video" else "540x290")
        self.window.minsize(440, 240)
        self.window.transient(parent.winfo_toplevel())
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        # Let Tk finish creating the child window before attaching a video surface.
        self.window.after(80, self._start_backend)

    def _build(self):
        heading = tk.Label(
            self.window, text=os.path.basename(self.path), bg=self.bg, fg=self.text,
            font=(self.font, 9, "bold"), anchor="e", justify="right",
        )
        heading.pack(fill="x", padx=12, pady=(10, 4))

        self.video_host = tk.Frame(self.window, bg="#101820", bd=0, highlightthickness=0)
        if self.kind == "video":
            self.video_host.pack(fill="both", expand=True, padx=12, pady=5)
        else:
            tk.Label(
                self.video_host, text="پخش فایل صوتی", bg=self.surface, fg=self.text,
                font=(self.font, 14, "bold"),
            ).pack(fill="both", expand=True)
            self.video_host.pack(fill="both", expand=True, padx=12, pady=5)

        controls = tk.Frame(self.window, bg=self.bg)
        controls.pack(fill="x", padx=12, pady=(3, 9))
        self.status_var = tk.StringVar(master=self.window, value="در حال آماده‌سازی فایل...")
        tk.Label(
            controls, textvariable=self.status_var, bg=self.bg, fg=self.accent,
            font=(self.font, 8, "bold"), anchor="e",
        ).pack(fill="x", pady=(0, 2))

        self.position_var = tk.DoubleVar(master=self.window, value=0)
        self.seek_scale = tk.Scale(
            controls, variable=self.position_var, from_=0, to=1,
            orient="horizontal", showvalue=False, resolution=1,
            command=self._preview_seek, bg=self.bg, fg=self.text,
            troughcolor=self.surface, highlightthickness=0,
            activebackground=self.accent, length=420,
        )
        self.seek_scale.pack(fill="x")
        self.seek_scale.bind("<ButtonPress-1>", self._begin_seek, add="+")
        self.seek_scale.bind("<ButtonRelease-1>", self._commit_seek, add="+")
        self.seek_scale.bind("<KeyRelease>", self._commit_seek, add="+")

        self.time_label = tk.Label(
            controls, text="۰۰:۰۰ / ۰۰:۰۰", bg=self.bg, fg=self.text,
            font=(self.font, 8),
        )
        self.time_label.pack(anchor="e")

        self.progress = ttk.Progressbar(controls, mode="indeterminate", length=180)
        self.progress.pack(anchor="center", pady=(1, 2))

        buttons = tk.Frame(controls, bg=self.bg)
        buttons.pack(anchor="center", pady=(3, 0))
        self.action_buttons = {}
        self._add_action_button(buttons, "play", "پخش", self._backend_play)
        self._add_action_button(buttons, "resume", "ادامه", self._backend_resume)
        self._add_action_button(buttons, "pause", "مکث", self._backend_pause)
        self._add_action_button(buttons, "stop", "توقف", self._backend_stop)

        tk.Label(buttons, text="صدا", bg=self.bg, fg=self.text,
                 font=(self.font, 8)).pack(side="right", padx=(8, 2))
        self.volume_var = tk.IntVar(master=self.window, value=80)
        tk.Scale(
            buttons, variable=self.volume_var, from_=0, to=100,
            orient="horizontal", showvalue=False, length=100,
            command=self._queue_volume, bg=self.bg, fg=self.text,
            troughcolor=self.surface, highlightthickness=0,
        ).pack(side="right", padx=2)
        if self.kind == "video":
            tk.Button(
                buttons, text="تمام‌صفحه", command=self.toggle_fullscreen,
                font=(self.font, 9), bg=self.surface, fg=self.text,
                relief="solid", padx=8, cursor="hand2",
            ).pack(side="right", padx=3)
            self.window.bind("<Escape>", self.exit_fullscreen)

    def _add_action_button(self, parent, key, title, callback):
        button = tk.Button(
            parent, text=title, command=lambda: self._run_action(key, callback),
            font=(self.font, 9, "bold"), bg=self.surface, fg=self.text,
            activebackground=self.accent, activeforeground="#FFFFFF",
            relief="solid", padx=10, pady=4, cursor="hand2",
        )
        button.pack(side="right", padx=3)
        self.action_buttons[key] = {"widget": button, "title": title}

    def _start_backend(self):
        if self._closing or not self.window.winfo_exists():
            return
        try:
            self.instance, self.player = _create_vlc_backend()
        except Exception:
            self.instance = self.player = None

        if self.player is not None:
            try:
                self.backend = "vlc"
                media = self.instance.media_new(self.path)
                self.player.set_media(media)
                if self.kind == "video":
                    if not hasattr(self.player, "set_hwnd"):
                        raise RuntimeError("نسخه نصب‌شده موتور پخش داخلی امکان اتصال تصویر به پنجره برنامه را ندارد.")
                    self.player.set_hwnd(int(self.video_host.winfo_id()))
                self.player.audio_set_volume(int(self.volume_var.get()))
                result = self.player.play()
                if result == -1:
                    raise RuntimeError("موتور پخش داخلی نتوانست فایل را برای پخش آماده کند.")
                self._ready = True
                self._playback_state = "playing"
                self._set_status("در حال پخش")
                self.progress.stop()
                self.progress.pack_forget()
                self._update_action_styles()
                self.window.after(250, self._tick)
                return
            except Exception as exc:
                self._release_vlc()
                self._fallback_to_default("موتور پخش داخلی نتوانست این فایل را آماده کند: {}".format(exc))
                return

        if self.kind == "video":
            self._fallback_to_default(
                "برای پخش ویدئو داخل نرم‌افزار، نصب موتور پخش و افزونه مربوط به آن لازم است. "
                "در نبود آن، فایل با پخش‌کننده پیش‌فرض ویندوز باز می‌شود."
            )
            return

        device = mci_audio_device(self.path)
        if not device:
            self._fallback_to_default(
                "برای پخش روان این قالب، موتور پخش داخلی لازم است؛ فایل با پخش‌کننده پیش‌فرض ویندوز باز می‌شود."
            )
            return
        try:
            self.winmm = ctypes.WinDLL("winmm")
            self._configure_mci_api()
        except Exception as exc:
            self._fallback_to_default("راه‌اندازی پخش‌کننده صوتی ویندوز ناموفق بود: {}".format(exc))
            return
        self.backend = "mci"
        self.progress.start(12)
        self._set_status("در حال آماده‌سازی فایل صوتی...")
        worker = threading.Thread(target=self._open_mci_worker, args=(device,), daemon=True)
        worker.start()

    def _configure_mci_api(self):
        self._send_fn = self.winmm.mciSendStringW
        self._send_fn.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        self._send_fn.restype = ctypes.c_uint
        self._error_fn = self.winmm.mciGetErrorStringW
        self._error_fn.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
        self._error_fn.restype = ctypes.c_int

    def _mci_error_text(self, code):
        buffer = ctypes.create_unicode_buffer(512)
        try:
            self._error_fn(code, buffer, len(buffer))
        except Exception:
            return "خطای پخش چندرسانه‌ای ویندوز."
        return buffer.value or "خطای پخش چندرسانه‌ای ویندوز."

    def _mci_send(self, command, allow_error=False):
        code = self._send_fn(command, None, 0, None)
        if code and not allow_error:
            raise MCIPlayerError(self._mci_error_text(code))
        return code

    def _mci_query(self, command):
        buffer = ctypes.create_unicode_buffer(128)
        code = self._send_fn(command, buffer, len(buffer), None)
        if code:
            raise MCIPlayerError(self._mci_error_text(code))
        try:
            return int(buffer.value.strip())
        except (TypeError, ValueError):
            return 0

    def _open_mci_worker(self, device):
        opened = False
        error = None
        length_ms = 0
        try:
            quoted = self.path.replace('"', "")
            self._mci_send('open "{}" type {} alias {}'.format(quoted, device, self.alias))
            opened = True
            # Not every MCI audio driver supports every optional time command.
            self._mci_send("set {} time format milliseconds".format(self.alias), allow_error=True)
            try:
                length_ms = max(0, self._mci_query("status {} length".format(self.alias)))
            except MCIPlayerError:
                length_ms = 0
        except Exception as exc:
            error = str(exc)
        if self._closing:
            if opened:
                self._mci_send("close {}".format(self.alias), allow_error=True)
            return
        try:
            self.window.after(0, lambda: self._on_mci_opened(length_ms, error))
        except Exception:
            if opened:
                self._mci_send("close {}".format(self.alias), allow_error=True)

    def _on_mci_opened(self, length_ms, error):
        if self._closing or not self.window.winfo_exists():
            self._mci_send("close {}".format(self.alias), allow_error=True)
            return
        self.progress.stop()
        self.progress.pack_forget()
        if error:
            self._fallback_to_default(
                "پخش داخلی صوت در این ویندوز آماده نشد؛ فایل با پخش‌کننده پیش‌فرض باز می‌شود."
            )
            return
        self.length_ms = int(length_ms or 0)
        self._ready = True
        if self.length_ms > 0:
            self.seek_scale.configure(to=self.length_ms)
        self._mci_send("setaudio {} volume to {}".format(self.alias, int(self.volume_var.get() * 10)), allow_error=True)
        self._set_status("فایل آماده پخش است")
        self._tick()

    def _fallback_to_default(self, reason):
        if self._closing:
            return
        self._closing = True
        try:
            if self.backend == "mci" and getattr(self, "_send_fn", None):
                self._mci_send("close {}".format(self.alias), allow_error=True)
            self._release_vlc()
            try:
                self.window.destroy()
            except Exception:
                pass
            _open_default_player(self.path)
        except Exception as exc:
            try:
                messagebox.showerror("بازکردن فایل", "{}\n\n{}".format(reason, exc), parent=self.parent)
            except Exception:
                pass
            return
        try:
            messagebox.showinfo("پخش فایل", reason, parent=self.parent)
        except Exception:
            pass

    def _set_status(self, text):
        if not self._closing:
            self.status_var.set(to_persian_digits(str(text)))

    def _run_action(self, key, callback):
        if not self._ready or self._busy_action or self._closing:
            if not self._ready:
                self._set_status("فایل هنوز آماده‌سازی نشده است؛ کمی صبر کنید")
            return
        self._busy_action = True
        info = self.action_buttons[key]
        button = info["widget"]
        button.configure(text="در حال اجرا...", bg=self.navy, fg="#FFFFFF", state="disabled")
        self._set_status("در حال اجرای دستور «{}»...".format(info["title"]))
        # Schedule the backend call after Tk paints the pressed/busy state.
        self.window.after_idle(lambda: self._execute_action(key, callback))

    def _execute_action(self, key, callback):
        if self._closing or not self.window.winfo_exists():
            return
        try:
            callback()
        except Exception as exc:
            self._set_status("اجرای دستور ناموفق بود: {}".format(exc))
            try:
                messagebox.showerror("کنترل پخش", str(exc), parent=self.window)
            except Exception:
                pass
        finally:
            if self.window.winfo_exists():
                self.window.after(280, lambda: self._finish_action(key))

    def _finish_action(self, key):
        if self._closing or not self.window.winfo_exists():
            return
        info = self.action_buttons[key]
        info["widget"].configure(text=info["title"], state="normal")
        self._busy_action = False
        self._set_status({
            "playing": "در حال پخش", "paused": "پخش در حالت مکث است",
            "stopped": "پخش متوقف شده است", "ready": "فایل آماده پخش است",
        }.get(self._playback_state, "فایل آماده است"))
        self._update_action_styles()

    def _update_action_styles(self):
        active_key = "play" if self._playback_state == "playing" else (
            "pause" if self._playback_state == "paused" else (
                "stop" if self._playback_state == "stopped" else ""))
        for key, info in self.action_buttons.items():
            button = info["widget"]
            if key == active_key:
                button.configure(bg=self.accent, fg="#FFFFFF", relief="sunken")
            else:
                button.configure(bg=self.surface, fg=self.text, relief="solid")

    def _backend_play(self):
        if self.backend == "vlc":
            state = self.player.get_state()
            vlc_state = self._vlc_module().State
            if state == vlc_state.Ended:
                self.player.stop()
                self.player.set_time(0)
            result = self.player.play()
            if result == -1:
                raise RuntimeError("شروع پخش فایل ناموفق بود.")
        else:
            self._mci_send("play {}".format(self.alias))
        self._playback_state = "playing"

    def _backend_pause(self):
        if self.backend == "vlc":
            self.player.set_pause(1)
        else:
            self._mci_send("pause {}".format(self.alias))
        self._playback_state = "paused"

    def _backend_resume(self):
        if self.backend == "vlc":
            self.player.set_pause(0)
        else:
            self._mci_send("resume {}".format(self.alias))
        self._playback_state = "playing"

    def _backend_stop(self):
        if self.backend == "vlc":
            self.player.stop()
            try:
                self.player.set_time(0)
            except Exception:
                pass
        else:
            self._mci_send("stop {}".format(self.alias), allow_error=True)
            self._mci_send("seek {} to 0".format(self.alias), allow_error=True)
        self._playback_state = "stopped"
        self.position_var.set(0)

    def play(self):
        self._run_action("play", self._backend_play)

    def pause(self):
        self._run_action("pause", self._backend_pause)

    def resume(self):
        self._run_action("resume", self._backend_resume)

    def stop(self):
        self._run_action("stop", self._backend_stop)

    def _preview_seek(self, value):
        if self._closing:
            return
        position = int(float(value or 0))
        if self.backend == "vlc":
            self.time_label.configure(text="{} / {}".format(
                self._clock(position), self._clock(self._last_length or self.length_ms)))

    def _begin_seek(self, _event=None):
        self._seeking = True

    def _commit_seek(self, _event=None):
        self._seeking = False
        if not self._ready or self._closing or self._updating_seek:
            return
        position = int(float(self.position_var.get() or 0))
        try:
            if self.backend == "vlc":
                self.player.set_time(position)
            else:
                self._mci_send("seek {} to {}".format(self.alias, position))
        except Exception as exc:
            self._set_status("جابجایی زمان پخش انجام نشد: {}".format(exc))

    def _queue_volume(self, _value):
        if self._closing:
            return
        if self._pending_volume_job is not None:
            try:
                self.window.after_cancel(self._pending_volume_job)
            except Exception:
                pass
        self._pending_volume_job = self.window.after(140, self._apply_volume)

    def _apply_volume(self):
        self._pending_volume_job = None
        if not self._ready or self._closing:
            return
        value = int(self.volume_var.get())
        try:
            if self.backend == "vlc":
                self.player.audio_set_volume(value)
            else:
                self._mci_send("setaudio {} volume to {}".format(self.alias, value * 10), allow_error=True)
        except Exception:
            pass

    def toggle_fullscreen(self):
        self._is_fullscreen = not self._is_fullscreen
        self.window.attributes("-fullscreen", self._is_fullscreen)

    def exit_fullscreen(self, _event=None):
        if self._is_fullscreen:
            self._is_fullscreen = False
            self.window.attributes("-fullscreen", False)

    @staticmethod
    def _clock(milliseconds):
        seconds = max(0, int(float(milliseconds or 0) / 1000))
        value = "{:02d}:{:02d}".format(seconds // 60, seconds % 60)
        return to_persian_digits(value)

    def _vlc_module(self):
        import vlc
        return vlc

    def _tick(self):
        if self._closing or not self.window.winfo_exists():
            return
        try:
            if self.backend == "vlc":
                position = max(0, int(self.player.get_time() or 0))
                length = max(0, int(self.player.get_length() or 0))
                if length > 0:
                    self.length_ms = length
                    self.seek_scale.configure(to=length)
            else:
                position = max(0, int(self._mci_query("status {} position".format(self.alias))))
                length = self.length_ms
            self._last_position = position
            self._last_length = length
            self._updating_seek = True
            if not self._seeking:
                self.position_var.set(min(position, length) if length else position)
            self._updating_seek = False
            self.time_label.configure(text="{} / {}".format(self._clock(position), self._clock(length)))
            if self.backend == "vlc":
                state = self.player.get_state()
                vlc_state = self._vlc_module().State
                if state == vlc_state.Ended and self._playback_state != "stopped":
                    self._playback_state = "stopped"
                    self._set_status("پخش فایل به پایان رسید")
                    self._update_action_styles()
        except Exception:
            self._updating_seek = False
        self.window.after(700, self._tick)

    def _release_vlc(self):
        try:
            if self.player is not None:
                self.player.stop()
                self.player.release()
        except Exception:
            pass
        try:
            if self.instance is not None:
                self.instance.release()
        except Exception:
            pass
        self.player = None
        self.instance = None

    def close(self):
        if self._closing:
            return
        self._closing = True
        if self._pending_volume_job is not None:
            try:
                self.window.after_cancel(self._pending_volume_job)
            except Exception:
                pass
        try:
            if self.backend == "mci" and getattr(self, "_send_fn", None):
                self._mci_send("stop {}".format(self.alias), allow_error=True)
                self._mci_send("close {}".format(self.alias), allow_error=True)
        finally:
            self._release_vlc()
            try:
                self.window.destroy()
            except Exception:
                pass


def _open_default_player(path):
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def open_media_player(parent, path, font_family="Vazirmatn", theme=None):
    return MCIPlayerWindow(parent, path, font_family=font_family, theme=theme)
