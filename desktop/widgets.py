from __future__ import annotations

from typing import Any

import customtkinter as ctk

from desktop.theme import COLORS, STATE_NAMES


class MetricCard(ctk.CTkFrame):
    def __init__(self, master, title: str, accent: str) -> None:
        super().__init__(
            master,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=14,
        )
        self.grid_columnconfigure(1, weight=1)
        self.accent = ctk.CTkFrame(
            self,
            width=4,
            height=48,
            fg_color=accent,
            corner_radius=4,
        )
        self.accent.grid(row=0, column=0, rowspan=2, padx=(16, 12), pady=18, sticky="nsw")
        self.title = ctk.CTkLabel(
            self,
            text=title,
            text_color=COLORS["muted"],
            font=ctk.CTkFont(size=12),
        )
        self.title.grid(row=0, column=1, padx=(0, 16), pady=(15, 0), sticky="sw")
        self.value = ctk.CTkLabel(
            self,
            text="0",
            text_color=COLORS["text"],
            font=ctk.CTkFont(size=27, weight="bold"),
        )
        self.value.grid(row=1, column=1, padx=(0, 16), pady=(0, 14), sticky="nw")

    def set(self, value: Any) -> None:
        self.value.configure(text=str(value))


class StatusPanel(ctk.CTkFrame):
    def __init__(self, master, title: str) -> None:
        super().__init__(
            master,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=14,
        )
        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self,
            text=title,
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=COLORS["text"],
        ).grid(row=0, column=0, padx=18, pady=(16, 4), sticky="w")
        self.state_label = ctk.CTkLabel(
            self,
            text="SEM EXECUÇÃO",
            fg_color=COLORS["surface_alt"],
            text_color=COLORS["muted"],
            corner_radius=8,
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        self.state_label.grid(row=0, column=1, padx=18, pady=(16, 4), sticky="e")
        self.message = ctk.CTkLabel(
            self,
            text="Nenhuma informação disponível.",
            text_color=COLORS["muted"],
            justify="left",
            anchor="w",
            wraplength=470,
        )
        self.message.grid(row=1, column=0, columnspan=2, padx=18, pady=(8, 4), sticky="ew")
        self.progress = ctk.CTkProgressBar(
            self,
            progress_color=COLORS["primary"],
            fg_color=COLORS["surface_alt"],
            height=8,
        )
        self.progress.grid(row=2, column=0, columnspan=2, padx=18, pady=(10, 7), sticky="ew")
        self.progress.set(0)
        self.detail = ctk.CTkLabel(
            self,
            text="",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(size=11),
            anchor="w",
        )
        self.detail.grid(row=3, column=0, columnspan=2, padx=18, pady=(0, 15), sticky="ew")

    def update_status(
        self,
        state: str,
        message: str,
        progress: float,
        detail: str,
    ) -> None:
        state_colors = {
            "RUNNING": COLORS["primary"],
            "STARTING": COLORS["warning"],
            "WAITING_LOGIN": COLORS["warning"],
            "COMPLETED": COLORS["success"],
            "ERROR": COLORS["danger"],
            "STOPPED": COLORS["muted"],
            "STOPPING": COLORS["warning"],
        }
        color = state_colors.get(state, COLORS["muted"])
        self.state_label.configure(
            text=STATE_NAMES.get(state, state or "SEM EXECUÇÃO"),
            text_color=color,
        )
        self.message.configure(text=message or "Nenhuma informação disponível.")
        self.progress.set(max(0.0, min(1.0, progress)))
        self.detail.configure(text=detail)
