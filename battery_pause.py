"""Offer to pause monitoring when Windows switches to battery power."""

from __future__ import annotations

import ctypes
import logging
import math
import time
import tkinter as tk
from ctypes import wintypes
from typing import Callable

from PIL import Image, ImageDraw, ImageTk


LOGGER = logging.getLogger("seat_sentinel.battery_pause")
POWER_POLL_MS = 250
PROMPT_DELAY_SECONDS = 3
PROMPT_SECONDS = 5
SPI_GETWORKAREA = 0x0030
AC_OFFLINE = 0
AC_ONLINE = 1
NO_SYSTEM_BATTERY = 0x80
UNKNOWN_BATTERY_FLAG = 255
WHITE = "#FFFFFF"
OUTLINE = "#A9BDD3"
BLUE = "#0750DF"


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ac_line_status", ctypes.c_ubyte),
        ("battery_flag", ctypes.c_ubyte),
        ("battery_life_percent", ctypes.c_ubyte),
        ("system_status_flag", ctypes.c_ubyte),
        ("battery_life_time", wintypes.DWORD),
        ("battery_full_life_time", wintypes.DWORD),
    ]


def _read_ac_power() -> bool | None:
    """True for AC, False for battery, None when the source is unknown."""
    status = _SystemPowerStatus()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None
    if status.ac_line_status == AC_ONLINE:
        return True
    no_battery = (
        status.battery_flag != UNKNOWN_BATTERY_FLAG
        and bool(status.battery_flag & NO_SYSTEM_BATTERY)
    )
    if status.ac_line_status == AC_OFFLINE and not no_battery:
        return False
    return None


def _round_window(handle: int, width: int, height: int, diameter: int) -> None:
    create_region = ctypes.windll.gdi32.CreateRoundRectRgn
    create_region.argtypes = [ctypes.c_int] * 6
    create_region.restype = wintypes.HRGN
    region = create_region(0, 0, width + 1, height + 1, diameter, diameter)
    if not region:
        return
    set_region = ctypes.windll.user32.SetWindowRgn
    set_region.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    set_region.restype = ctypes.c_int
    # Windows owns the region after a successful call.
    if not set_region(handle, region, True):
        delete_region = ctypes.windll.gdi32.DeleteObject
        delete_region.argtypes = [wintypes.HGDIOBJ]
        delete_region.restype = wintypes.BOOL
        delete_region(region)


def _battery_icon(parent: tk.Misc, size: int) -> ImageTk.PhotoImage:
    image = Image.new("RGB", (132, 132), WHITE)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 131, 131), radius=24, fill="#E4EFFF")
    draw.rounded_rectangle((25, 43, 101, 88), radius=10, outline=BLUE, width=6)
    draw.rounded_rectangle((100, 55, 110, 76), radius=4, fill=BLUE)
    for left in (37, 51, 65):
        draw.rounded_rectangle((left, 55, left + 7, 76), radius=3, fill=BLUE)
    return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=parent)


def _action_button(
    parent: tk.Misc,
    text: str,
    command: Callable[[], None],
    size: tuple[int, int],
    *,
    primary: bool = False,
) -> tk.Button:
    width, height = size
    outline = None if primary else OUTLINE

    def background(fill: str) -> ImageTk.PhotoImage:
        image = Image.new("RGB", (width * 3, height * 3), WHITE)
        ImageDraw.Draw(image).rounded_rectangle(
            (0, 0, image.width - 1, image.height - 1),
            radius=round(height * 0.60),
            fill=fill,
            outline=outline,
            width=3,
        )
        return ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS), master=parent)

    normal = background(BLUE if primary else WHITE)
    hover = background("#0844BE" if primary else "#F0F6FF")
    foreground = WHITE if primary else "#26364B"
    button = tk.Button(
        parent, text=text, command=command, image=normal, compound="center",
        background=WHITE, activebackground=WHITE, foreground=foreground,
        activeforeground=foreground, font=("Microsoft YaHei UI", 9, "bold"),
        relief="flat", borderwidth=0, highlightthickness=0, padx=0, pady=0,
        cursor="hand2",
    )
    button.bind("<Enter>", lambda _event: button.configure(image=hover))
    button.bind("<Leave>", lambda _event: button.configure(image=normal))
    return button


class BatteryPausePrompt:
    """Track the power transition and own a single non-activating prompt."""

    def __init__(
        self,
        root: tk.Tk,
        can_pause: Callable[[], bool],
        pause: Callable[[], None],
        show_overlay: Callable[[tk.Misc], int],
    ) -> None:
        self._root = root
        self._can_pause = can_pause
        self._pause = pause
        self._show_overlay = show_overlay
        self._on_ac_power: bool | None = None
        self._after_id: str | None = None
        self._window: tk.Toplevel | None = None
        self._countdown = tk.StringVar(master=root)
        self._show_after: float | None = None
        self._deadline = 0.0

    def start(self) -> None:
        self._poll()

    def close(self) -> None:
        if self._after_id is not None:
            self._root.after_cancel(self._after_id)
            self._after_id = None
        self._dismiss()

    def _poll(self) -> None:
        try:
            previous = self._on_ac_power
            self._on_ac_power = _read_ac_power()
            now = time.monotonic()
            if self._window is not None:
                seconds = math.ceil(self._deadline - now)
                if seconds <= 0 or self._on_ac_power is True or not self._can_pause():
                    self._dismiss()
                else:
                    self._countdown.set(f"{seconds} 秒后关闭")
            elif self._show_after is not None:
                if self._on_ac_power is not False or not self._can_pause():
                    self._dismiss()
                elif now >= self._show_after:
                    self._show_after = None
                    self._show()
            elif previous is True and self._on_ac_power is False and self._can_pause():
                self._show_after = now + PROMPT_DELAY_SECONDS
        except (OSError, tk.TclError) as exc:
            LOGGER.warning("Unable to display battery pause prompt: %s", exc)
            self._dismiss()
        self._after_id = self._root.after(POWER_POLL_MS, self._poll)

    def _dismiss(self) -> None:
        self._show_after = None
        window, self._window = self._window, None
        if window is not None:
            window.destroy()

    def _accept_pause(self) -> None:
        should_pause = (
            self._window is not None
            and time.monotonic() < self._deadline
            and self._can_pause()
            and _read_ac_power() is not True
        )
        self._dismiss()
        if should_pause:
            self._pause()

    def _show(self) -> None:
        window = tk.Toplevel(self._root)
        self._window = window
        window.withdraw()
        window.overrideredirect(True)
        window.title("SeatSentinel")
        window.attributes("-topmost", True)
        window.attributes("-alpha", 0.0)
        window.configure(background=OUTLINE)
        scale = window.winfo_fpixels("1i") / 96

        def px(value: int) -> int:
            return round(value * scale)

        padding = px(16)
        card = tk.Frame(window, background=WHITE, padx=padding, pady=padding)
        card.pack(fill="both", expand=True, padx=1, pady=1)
        body = tk.Frame(card, background=WHITE)
        body.pack(fill="x")
        icon = _battery_icon(body, px(46))
        icon_label = tk.Label(body, image=icon, background=WHITE, borderwidth=0)
        icon_label.image = icon
        icon_label.pack(side="left", padx=(0, px(14)))
        copy = tk.Frame(body, background=WHITE)
        copy.pack(side="left", fill="x", expand=True)
        tk.Label(
            copy, text="已切换到电池供电", background=WHITE, foreground="#141D2B",
            font=("Microsoft YaHei UI", 13, "bold"), anchor="w", padx=0, pady=0,
        ).pack(fill="x")
        tk.Label(
            copy, text="要暂停监控吗？", background=WHITE, foreground="#425166",
            font=("Microsoft YaHei UI", 10), anchor="w", padx=0, pady=0,
        ).pack(fill="x", pady=(px(3), 0))

        footer = tk.Frame(card, background=WHITE)
        footer.pack(fill="x", pady=(px(15), 0))
        self._countdown.set(f"{PROMPT_SECONDS} 秒后关闭")
        tk.Label(
            footer, textvariable=self._countdown, background=WHITE, foreground="#46556B",
            font=("Microsoft YaHei UI", 9), padx=0, pady=0,
        ).pack(side="left")
        button_size = (px(88), px(33))
        pause_button = _action_button(
            footer, "暂停监控", self._accept_pause, button_size, primary=True,
        )
        pause_button.pack(side="right")
        continue_button = _action_button(footer, "继续监控", self._dismiss, button_size)
        continue_button.pack(side="right", padx=(0, px(8)))

        window.update_idletasks()
        width = max(px(356), window.winfo_reqwidth())
        height = window.winfo_reqheight()
        area = wintypes.RECT()
        if not ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(area), 0):
            area.right, area.bottom = window.winfo_screenwidth(), window.winfo_screenheight()
        left = max(area.left, area.right - width - padding)
        top = max(area.top, area.bottom - height - padding)
        window.geometry(f"{width}x{height}+{left}+{top}")
        window.deiconify()
        handle = self._show_overlay(window)
        _round_window(handle, width, height, px(18))
        window.attributes("-alpha", 1.0)
        self._deadline = time.monotonic() + PROMPT_SECONDS
