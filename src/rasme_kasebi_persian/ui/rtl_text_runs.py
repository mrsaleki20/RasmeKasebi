# -*- coding: utf-8 -*-
"""Run-based Persian display blocks for long read-only Tk text.

This shares the same direction-tokenization and word-boundary wrapping rules as
warning/confirmation dialogs. It does not insert bidi control characters into
source text and does not pump Tk's idle queue while widgets are being built.
"""
from __future__ import annotations

import re
import tkinter as tk
from tkinter import font as tkfont


def create_directional_text_block(parent, text, font, foreground, background,
                                  max_width, padx=0, pady=0):
    block = tk.Frame(parent, bg=background, bd=0, highlightthickness=0,
                     padx=padx, pady=pady)
    block._rasme_rtl_text_locked = True
    block._rasme_directional_source = str(text or "")
    block._rasme_directional_font = font
    block._rasme_directional_foreground = foreground
    block._rasme_directional_background = background
    block._rasme_directional_max_width = max(180, int(max_width or 180))
    render_directional_text_block(block)
    return block


def render_directional_text_block(block, text=None, max_width=None):
    """Rebuild an existing directional block after content/width changes."""
    from rasme_kasebi_persian.ui.global_messagebox_policy import (
        _directional_runs, _wrap_directional_runs,
    )

    if text is not None:
        block._rasme_directional_source = str(text or "")
    if max_width is not None:
        block._rasme_directional_max_width = max(180, int(max_width or 180))
    for child in block.winfo_children():
        child.destroy()

    raw = str(getattr(block, "_rasme_directional_source", "") or "")
    selected_font = getattr(block, "_rasme_directional_font", ("Vazirmatn", 9))
    foreground = getattr(block, "_rasme_directional_foreground", "#222222")
    background = getattr(block, "_rasme_directional_background", "#FFFFFF")
    width = max(180, int(getattr(block, "_rasme_directional_max_width", 620) or 620))
    try:
        measure_font = tkfont.Font(root=block.winfo_toplevel(), font=selected_font)
    except Exception:
        measure_font = tkfont.nametofont("TkDefaultFont")

    rows = []
    for paragraph in raw.splitlines() or [raw]:
        if not paragraph.strip():
            rows.append([])
        else:
            rows.extend(_wrap_directional_runs(_directional_runs(paragraph), measure_font, width))
    if not rows:
        rows = [[]]

    for runs in rows:
        line = tk.Frame(block, bg=background, bd=0, highlightthickness=0)
        line._rasme_rtl_text_locked = True
        line.pack(fill="x", anchor="e", pady=(0, 1))
        if not runs:
            spacer = tk.Label(line, text=" ", font=selected_font, bg=background,
                              fg=foreground, bd=0, padx=0, pady=0)
            spacer._rasme_rtl_text_locked = True
            spacer.pack(side="right", anchor="e")
            continue
        if len(runs) == 1 and runs[0][0] == "ltr" and not re.search(r"[\u0600-\u06ff]", runs[0][1]):
            label = tk.Label(line, text="", font=selected_font, bg=background,
                             fg=foreground, justify="left", anchor="w", bd=0, padx=0, pady=0)
            label._rasme_rtl_text_locked = True
            label.configure(text=runs[0][1])
            label.pack(side="left", fill="x", expand=True, anchor="w")
            continue
        # First logical run belongs on the visual right; each following run
        # is packed to its left, exactly like the warning-dialog renderer.
        for direction, run_text in runs:
            rtl = direction.startswith("rtl")
            label = tk.Label(
                line, text="", font=selected_font, bg=background, fg=foreground,
                justify="right" if rtl else "left", anchor="e" if rtl else "w",
                bd=0, padx=0, pady=0,
            )
            label._rasme_rtl_text_locked = True
            label._rasme_direction = direction
            label.configure(text=run_text)
            label.pack(side="right", padx=(0, 0) if direction.endswith("_tight") else (0, 3), anchor="e")
    return block
