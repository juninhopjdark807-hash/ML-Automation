from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from tkinter import messagebox
from typing import Any

import customtkinter as ctk

from desktop.services import (
    COLLECTED_FILE,
    DATA_DIR,
    LOG_DIR,
    PINTEREST_DRAFT_LIMIT,
    ROOT,
    UI_CONFIG_FILE,
    ManagedProcess,
    dashboard_snapshot,
    format_timestamp,
    safe_json,
    shorten,
)
from desktop.theme import COLORS, STATE_NAMES
from desktop.widgets import MetricCard, StatusPanel

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


class AutomationDesktop(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.title("ML Automation Control Center")
        self.geometry("1240x820")
        self.minsize(1060, 700)
        self.configure(fg_color=COLORS["background"])
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.events: queue.Queue = queue.Queue()
        self.collector_process = ManagedProcess("collector", self.events)
        self.pinterest_process = ManagedProcess("pinterest", self.events)
        self.config_data = self._load_config()
        self.log_lines = 0

        self._create_header()
        self._create_tabs()
        self._create_overview_tab()
        self._create_collector_tab()
        self._create_pinterest_tab()
        self._create_logs_tab()

        self.after(150, self._consume_events)
        self.after(500, self._refresh_dashboard)

    def _create_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=28, pady=(22, 10))
        ctk.CTkLabel(
            header,
            text="ML Automation",
            text_color=COLORS["text"],
            font=ctk.CTkFont(size=26, weight="bold"),
        ).pack(side="left")
        ctk.CTkLabel(
            header,
            text="Mercado Livre  →  Pinterest",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(size=13),
        ).pack(side="left", padx=18, pady=(7, 0))
        self.header_status = ctk.CTkLabel(
            header,
            text="SISTEMA PRONTO",
            text_color=COLORS["success"],
            fg_color=COLORS["surface"],
            corner_radius=10,
            padx=14,
            pady=6,
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        self.header_status.pack(side="right")

    def _create_tabs(self) -> None:
        self.tabs = ctk.CTkTabview(
            self,
            fg_color=COLORS["background"],
            segmented_button_fg_color=COLORS["surface"],
            segmented_button_selected_color=COLORS["primary"],
            segmented_button_selected_hover_color=COLORS["primary_hover"],
            segmented_button_unselected_color=COLORS["surface"],
            segmented_button_unselected_hover_color=COLORS["surface_alt"],
            text_color=COLORS["text"],
            corner_radius=12,
        )
        self.tabs.pack(fill="both", expand=True, padx=24, pady=(0, 22))
        for name in ("Visão geral", "Coleta Mercado Livre", "Pinterest", "Logs"):
            self.tabs.add(name)

    def _create_overview_tab(self) -> None:
        tab = self.tabs.tab("Visão geral")
        tab.configure(fg_color=COLORS["background"])
        for column in range(4):
            tab.grid_columnconfigure(column, weight=1)
        tab.grid_rowconfigure(1, weight=1)

        self.product_card = MetricCard(tab, "Produtos coletados", COLORS["primary"])
        self.retry_card = MetricCard(tab, "Aguardando retry", COLORS["warning"])
        self.pin_ready_card = MetricCard(tab, "Pins na fila", "#9B7BFF")
        self.draft_card = MetricCard(tab, "Rascunhos confirmados", COLORS["success"])
        for index, card in enumerate(
            (self.product_card, self.retry_card, self.pin_ready_card, self.draft_card)
        ):
            card.grid(row=0, column=index, padx=7, pady=(16, 12), sticky="ew")

        self.collector_panel = StatusPanel(tab, "Coletor Mercado Livre")
        self.collector_panel.grid(
            row=1,
            column=0,
            columnspan=2,
            padx=(7, 7),
            pady=7,
            sticky="new",
        )
        self.pinterest_panel = StatusPanel(tab, "Gerador de rascunhos")
        self.pinterest_panel.grid(
            row=1,
            column=2,
            columnspan=2,
            padx=(7, 7),
            pady=7,
            sticky="new",
        )

        details = ctk.CTkFrame(
            tab,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=14,
        )
        details.grid(row=2, column=0, columnspan=4, padx=7, pady=7, sticky="ew")
        details.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            details,
            text="Último checkpoint",
            text_color=COLORS["muted"],
        ).grid(row=0, column=0, padx=18, pady=(16, 4), sticky="w")
        self.last_checkpoint = ctk.CTkLabel(
            details,
            text="—",
            text_color=COLORS["text"],
            anchor="w",
        )
        self.last_checkpoint.grid(row=0, column=1, padx=18, pady=(16, 4), sticky="ew")
        ctk.CTkLabel(
            details,
            text="Onde parou",
            text_color=COLORS["muted"],
        ).grid(row=1, column=0, padx=18, pady=(4, 16), sticky="w")
        self.where_stopped = ctk.CTkLabel(
            details,
            text="—",
            text_color=COLORS["text"],
            anchor="w",
        )
        self.where_stopped.grid(row=1, column=1, padx=18, pady=(4, 16), sticky="ew")

    def _section(self, master, title: str, row: int, column: int) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(
            master,
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=14,
        )
        frame.grid(row=row, column=column, padx=8, pady=8, sticky="nsew")
        frame.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            frame,
            text=title,
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=COLORS["text"],
        ).grid(row=0, column=0, columnspan=2, padx=18, pady=(16, 12), sticky="w")
        return frame

    def _entry_row(
        self,
        frame,
        row: int,
        label: str,
        variable: ctk.StringVar,
        help_text: str,
    ) -> None:
        ctk.CTkLabel(frame, text=label, text_color=COLORS["text"]).grid(
            row=row,
            column=0,
            padx=(18, 12),
            pady=7,
            sticky="w",
        )
        entry = ctk.CTkEntry(
            frame,
            textvariable=variable,
            fg_color=COLORS["surface_alt"],
            border_color=COLORS["border"],
            text_color=COLORS["text"],
        )
        entry.grid(row=row, column=1, padx=(0, 18), pady=7, sticky="ew")
        ctk.CTkLabel(
            frame,
            text=help_text,
            text_color=COLORS["muted"],
            font=ctk.CTkFont(size=10),
        ).grid(row=row + 1, column=1, padx=(0, 18), pady=(0, 3), sticky="w")

    def _create_collector_tab(self) -> None:
        tab = self.tabs.tab("Coleta Mercado Livre")
        tab.configure(fg_color=COLORS["background"])
        for column in (0, 1):
            tab.grid_columnconfigure(column, weight=1)

        config = self._section(tab, "Configuração da coleta", 0, 0)
        self.ml_max_new = ctk.StringVar(value=str(self.config_data.get("ml_max_new", 500)))
        self.ml_max_attempts = ctk.StringVar(
            value=str(self.config_data.get("ml_max_attempts", 1000))
        )
        self.ml_start = ctk.StringVar(value=str(self.config_data.get("ml_start", 100)))
        self.ml_empty_scrolls = ctk.StringVar(
            value=str(self.config_data.get("ml_empty_scrolls", 8))
        )
        self.ml_scroll_step = ctk.StringVar(
            value=str(self.config_data.get("ml_scroll_step", 900))
        )
        self._entry_row(config, 1, "Novos produtos", self.ml_max_new, "Meta de produtos válidos")
        self._entry_row(config, 3, "Máximo de tentativas", self.ml_max_attempts, "Inclui produtos com erro")
        self._entry_row(config, 5, "Iniciar no produto", self.ml_start, "Posição lógica com URLs únicas")
        self._entry_row(config, 7, "Scrolls vazios", self.ml_empty_scrolls, "Condição de encerramento")
        self._entry_row(config, 9, "Passo do scroll", self.ml_scroll_step, "Distância em pixels")

        self.ml_headless = ctk.BooleanVar(value=bool(self.config_data.get("ml_headless", False)))
        self.ml_force = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            config,
            text="Executar em modo headless",
            variable=self.ml_headless,
            progress_color=COLORS["primary"],
        ).grid(row=11, column=0, columnspan=2, padx=18, pady=(12, 6), sticky="w")
        ctk.CTkSwitch(
            config,
            text="Forçar nova varredura do catálogo concluído",
            variable=self.ml_force,
            progress_color=COLORS["warning"],
        ).grid(row=12, column=0, columnspan=2, padx=18, pady=(6, 16), sticky="w")

        control = self._section(tab, "Execução e progresso", 0, 1)
        self.ml_state = ctk.CTkLabel(
            control,
            text="Pronto para iniciar",
            text_color=COLORS["muted"],
            justify="left",
            wraplength=450,
        )
        self.ml_state.grid(row=1, column=0, columnspan=2, padx=18, pady=10, sticky="ew")
        self.ml_progress = ctk.CTkProgressBar(
            control,
            progress_color=COLORS["primary"],
            fg_color=COLORS["surface_alt"],
        )
        self.ml_progress.grid(row=2, column=0, columnspan=2, padx=18, pady=10, sticky="ew")
        self.ml_progress.set(0)
        self.ml_detail = ctk.CTkLabel(
            control,
            text="",
            text_color=COLORS["muted"],
            justify="left",
            wraplength=450,
        )
        self.ml_detail.grid(row=3, column=0, columnspan=2, padx=18, pady=10, sticky="ew")
        self.ml_start_button = ctk.CTkButton(
            control,
            text="Iniciar coleta",
            command=self._start_collector,
            fg_color=COLORS["primary"],
            hover_color=COLORS["primary_hover"],
            height=40,
        )
        self.ml_start_button.grid(row=4, column=0, padx=(18, 6), pady=14, sticky="ew")
        self.ml_stop_button = ctk.CTkButton(
            control,
            text="Interromper",
            command=self.collector_process.stop,
            fg_color=COLORS["danger"],
            hover_color="#D94B56",
            height=40,
            state="disabled",
        )
        self.ml_stop_button.grid(row=4, column=1, padx=(6, 18), pady=14, sticky="ew")
        ctk.CTkButton(
            control,
            text="Abrir login ML",
            command=self._open_ml_login,
            fg_color=COLORS["surface_alt"],
            hover_color=COLORS["border"],
        ).grid(row=5, column=0, padx=(18, 6), pady=(0, 8), sticky="ew")
        ctk.CTkButton(
            control,
            text="Salvar sessão ML",
            command=self._save_ml_session,
            fg_color=COLORS["surface_alt"],
            hover_color=COLORS["border"],
        ).grid(row=5, column=1, padx=(6, 18), pady=(0, 8), sticky="ew")
        ctk.CTkButton(
            control,
            text="Abrir pasta de logs",
            command=lambda: self._open_path(LOG_DIR),
            fg_color=COLORS["surface_alt"],
            hover_color=COLORS["border"],
        ).grid(row=6, column=0, columnspan=2, padx=18, pady=(0, 16), sticky="ew")

    def _create_pinterest_tab(self) -> None:
        tab = self.tabs.tab("Pinterest")
        tab.configure(fg_color=COLORS["background"])
        for column in (0, 1):
            tab.grid_columnconfigure(column, weight=1)

        config = self._section(tab, "Configuração dos rascunhos", 0, 0)
        self.pin_max = ctk.StringVar(value=str(self.config_data.get("pin_max", 50)))
        self.pin_board = ctk.StringVar(value=str(self.config_data.get("pin_board", "")))
        self.pin_login_timeout = ctk.StringVar(
            value=str(self.config_data.get("pin_login_timeout", 300))
        )
        self._entry_row(
            config,
            1,
            "Quantidade de rascunhos",
            self.pin_max,
            "De 1 a 50; o limite absoluto do Pinterest é 50",
        )
        self._entry_row(
            config,
            3,
            "Pasta / board",
            self.pin_board,
            "Nome exato; vazio mantém a seleção atual",
        )
        self._entry_row(
            config,
            5,
            "Tempo para login",
            self.pin_login_timeout,
            "Segundos para login manual na janela visível",
        )
        warning = ctk.CTkLabel(
            config,
            text=(
                "Segurança: a automação somente salva rascunhos. "
                "Não existe clique automático em Publicar."
            ),
            text_color=COLORS["success"],
            justify="left",
            wraplength=430,
        )
        warning.grid(row=7, column=0, columnspan=2, padx=18, pady=18, sticky="w")

        control = self._section(tab, "Execução e progresso", 0, 1)
        self.pin_state = ctk.CTkLabel(
            control,
            text="Pronto para iniciar",
            text_color=COLORS["muted"],
            justify="left",
            wraplength=450,
        )
        self.pin_state.grid(row=1, column=0, columnspan=2, padx=18, pady=10, sticky="ew")
        self.pin_progress = ctk.CTkProgressBar(
            control,
            progress_color="#9B7BFF",
            fg_color=COLORS["surface_alt"],
        )
        self.pin_progress.grid(row=2, column=0, columnspan=2, padx=18, pady=10, sticky="ew")
        self.pin_progress.set(0)
        self.pin_detail = ctk.CTkLabel(
            control,
            text="",
            text_color=COLORS["muted"],
            justify="left",
            wraplength=450,
        )
        self.pin_detail.grid(row=3, column=0, columnspan=2, padx=18, pady=10, sticky="ew")
        self.pin_start_button = ctk.CTkButton(
            control,
            text="Criar rascunhos",
            command=self._start_pinterest,
            fg_color="#7D5CFF",
            hover_color="#6847E6",
            height=40,
        )
        self.pin_start_button.grid(row=4, column=0, padx=(18, 6), pady=14, sticky="ew")
        self.pin_stop_button = ctk.CTkButton(
            control,
            text="Interromper",
            command=self.pinterest_process.stop,
            fg_color=COLORS["danger"],
            hover_color="#D94B56",
            height=40,
            state="disabled",
        )
        self.pin_stop_button.grid(row=4, column=1, padx=(6, 18), pady=14, sticky="ew")
        ctk.CTkButton(
            control,
            text="Abrir dados locais",
            command=lambda: self._open_path(DATA_DIR),
            fg_color=COLORS["surface_alt"],
            hover_color=COLORS["border"],
        ).grid(row=5, column=0, columnspan=2, padx=18, pady=(0, 16), sticky="ew")

    def _create_logs_tab(self) -> None:
        tab = self.tabs.tab("Logs")
        tab.configure(fg_color=COLORS["background"])
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)
        actions = ctk.CTkFrame(tab, fg_color="transparent")
        actions.grid(row=0, column=0, padx=8, pady=(12, 4), sticky="ew")
        ctk.CTkLabel(
            actions,
            text="Saída em tempo real",
            text_color=COLORS["text"],
            font=ctk.CTkFont(size=16, weight="bold"),
        ).pack(side="left")
        ctk.CTkButton(
            actions,
            text="Limpar",
            width=90,
            command=self._clear_logs,
            fg_color=COLORS["surface_alt"],
            hover_color=COLORS["border"],
        ).pack(side="right")
        self.log_box = ctk.CTkTextbox(
            tab,
            fg_color="#080C11",
            border_width=1,
            border_color=COLORS["border"],
            text_color="#C7D4E0",
            corner_radius=12,
            font=ctk.CTkFont(family="Consolas", size=12),
            wrap="word",
        )
        self.log_box.grid(row=1, column=0, padx=8, pady=8, sticky="nsew")
        self.log_box.configure(state="disabled")

    def _positive(self, value: str, label: str, maximum: int | None = None) -> int:
        try:
            number = int(value)
        except ValueError as exc:
            raise ValueError(f"{label} precisa ser um número inteiro.") from exc
        if number < 1:
            raise ValueError(f"{label} precisa ser maior que zero.")
        if maximum is not None and number > maximum:
            raise ValueError(f"{label} não pode ultrapassar {maximum}.")
        return number

    def _open_ml_login(self) -> None:
        script = ROOT / "01_abrir_login_mercado_livre.bat"
        if os.name != "nt":
            messagebox.showinfo(
                "Disponível no Windows",
                f"Execute manualmente: {script.name}",
            )
            return
        try:
            os.startfile(script)  # type: ignore[attr-defined]
            self._append_log("[AUTH] Janela de login do Mercado Livre solicitada.")
        except OSError as exc:
            messagebox.showerror("Não foi possível abrir o login", str(exc))

    def _save_ml_session(self) -> None:
        if self.collector_process.running or self.pinterest_process.running:
            messagebox.showwarning(
                "Processo em execução",
                "Interrompa a automação antes de salvar uma nova sessão.",
            )
            return

        def save() -> None:
            process = subprocess.run(
                [sys.executable, "-u", str(ROOT / "mercado_livre_session.py")],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                check=False,
            )
            output = (process.stdout + "\n" + process.stderr).strip()
            for line in output.splitlines():
                self.events.put(("log", "session", line))
            self.events.put(("utility_finished", "session", process.returncode))

        self._append_log("[AUTH] Salvando sessão do Mercado Livre...")
        threading.Thread(target=save, daemon=True).start()
        self.tabs.set("Logs")

    def _start_collector(self) -> None:
        if self.pinterest_process.running:
            messagebox.showwarning(
                "Processo em execução",
                "Aguarde o Pinterest terminar antes de iniciar uma nova coleta.",
            )
            return
        try:
            max_new = self._positive(self.ml_max_new.get(), "Novos produtos")
            max_attempts = self._positive(
                self.ml_max_attempts.get(), "Máximo de tentativas"
            )
            start = self._positive(self.ml_start.get(), "Produto inicial")
            empty = self._positive(self.ml_empty_scrolls.get(), "Scrolls vazios")
            step = self._positive(self.ml_scroll_step.get(), "Passo do scroll")
            command = [
                sys.executable,
                "-u",
                str(ROOT / "mercado_livre_collector.py"),
                "--max-new-products",
                str(max_new),
                "--max-attempts",
                str(max_attempts),
                "--start-from-product",
                str(start),
                "--max-empty-scrolls",
                str(empty),
                "--scroll-step",
                str(step),
            ]
            if self.ml_headless.get():
                command.append("--headless")
            if self.ml_force.get():
                command.append("--force-rescan")
            self._save_config()
            self.collector_process.start(command)
        except Exception as exc:
            messagebox.showerror("Não foi possível iniciar", str(exc))

    def _start_pinterest(self) -> None:
        if self.collector_process.running:
            messagebox.showwarning(
                "Processo em execução",
                "Aguarde a coleta terminar antes de iniciar o Pinterest.",
            )
            return
        try:
            max_drafts = self._positive(
                self.pin_max.get(),
                "Quantidade de rascunhos",
                PINTEREST_DRAFT_LIMIT,
            )
            login_timeout = self._positive(
                self.pin_login_timeout.get(),
                "Tempo para login",
            )
            if not COLLECTED_FILE.exists():
                raise ValueError("Nenhum estoque coletado foi encontrado.")
            command = [
                sys.executable,
                "-u",
                str(ROOT / "pinterest_draft_creator.py"),
                "run",
                "--max-drafts",
                str(max_drafts),
                "--login-timeout",
                str(login_timeout),
            ]
            board = self.pin_board.get().strip()
            if board:
                command.extend(["--board", board])
            self._save_config()
            self.pinterest_process.start(command)
        except Exception as exc:
            messagebox.showerror("Não foi possível iniciar", str(exc))

    def _consume_events(self) -> None:
        try:
            while True:
                event, component, payload = self.events.get_nowait()
                if event == "log":
                    prefix = {
                        "collector": "ML",
                        "pinterest": "PIN",
                        "session": "AUTH",
                    }.get(component, component.upper())
                    self._append_log(f"[{prefix}] {payload}")
                elif event == "started":
                    self._append_log(f"[{component.upper()}] Processo iniciado.")
                    self.tabs.set("Logs")
                elif event == "finished":
                    self._append_log(
                        f"[{component.upper()}] Processo encerrado com código {payload}."
                    )
                elif event == "utility_finished":
                    self._append_log(
                        f"[AUTH] Salvamento de sessão encerrado com código {payload}."
                    )
        except queue.Empty:
            pass
        self._sync_buttons()
        self.after(150, self._consume_events)

    def _append_log(self, line: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        self.log_lines += 1
        if self.log_lines > 2500:
            self.log_box.delete("1.0", "300.0")
            self.log_lines -= 299
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _clear_logs(self) -> None:
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")
        self.log_lines = 0

    def _sync_buttons(self) -> None:
        collector_running = self.collector_process.running
        pinterest_running = self.pinterest_process.running
        self.ml_start_button.configure(
            state="disabled" if collector_running or pinterest_running else "normal"
        )
        self.ml_stop_button.configure(state="normal" if collector_running else "disabled")
        self.pin_start_button.configure(
            state="disabled" if collector_running or pinterest_running else "normal"
        )
        self.pin_stop_button.configure(state="normal" if pinterest_running else "disabled")
        if collector_running:
            self.header_status.configure(text="COLETANDO", text_color=COLORS["primary"])
        elif pinterest_running:
            self.header_status.configure(text="CRIANDO RASCUNHOS", text_color="#9B7BFF")
        else:
            self.header_status.configure(text="SISTEMA PRONTO", text_color=COLORS["success"])

    def _refresh_dashboard(self) -> None:
        snapshot = dashboard_snapshot()
        self.product_card.set(snapshot["products"])
        self.retry_card.set(snapshot["retryable"])
        self.pin_ready_card.set(snapshot["pin_ready"])
        self.draft_card.set(snapshot["drafts"])

        collector = snapshot["collector"]
        collector_max = max(1, int(collector.get("max_new_products", 1)))
        collector_new = int(collector.get("new_products", 0))
        collector_progress = collector_new / collector_max
        collector_detail = (
            f"Novos: {collector_new}/{collector_max}  •  "
            f"Tentativas: {collector.get('attempts', 0)}  •  "
            f"Scrolls: {collector.get('scrolls', 0)}  •  "
            f"Catálogo: {collector.get('catalog_scanned', snapshot['catalog_scanned'])}"
        )
        self.collector_panel.update_status(
            str(collector.get("state", "")),
            str(collector.get("message", "Nenhuma coleta executada.")),
            collector_progress,
            collector_detail,
        )
        self.ml_progress.set(max(0, min(1, collector_progress)))
        self.ml_state.configure(
            text=(
                f"{STATE_NAMES.get(collector.get('state'), collector.get('state', 'PRONTO'))} • "
                f"{collector.get('message', 'Aguardando início.') }"
            )
        )
        self.ml_detail.configure(
            text=(
                collector_detail
                + "\nAtualizado: "
                + format_timestamp(collector.get("updated_at"))
                + "\nURL: "
                + shorten(collector.get("current_url") or collector.get("last_product_url"))
            )
        )

        pinterest = snapshot["pinterest"]
        pin_max = max(1, int(pinterest.get("max_drafts", 50)))
        pin_attempts = int(pinterest.get("attempts", 0))
        pin_saved = int(pinterest.get("drafts_saved", 0))
        pin_progress = pin_attempts / pin_max
        pin_detail = (
            f"Tentativas: {pin_attempts}/{pin_max}  •  "
            f"Salvos nesta execução: {pin_saved}  •  "
            f"Fila: {pinterest.get('ready_items', snapshot['pin_ready'])}  •  "
            f"Erros totais: {snapshot['pin_errors']}"
        )
        self.pinterest_panel.update_status(
            str(pinterest.get("state", "")),
            str(pinterest.get("message", "Nenhum processamento executado.")),
            pin_progress,
            pin_detail,
        )
        self.pin_progress.set(max(0, min(1, pin_progress)))
        self.pin_state.configure(
            text=(
                f"{STATE_NAMES.get(pinterest.get('state'), pinterest.get('state', 'PRONTO'))} • "
                f"{pinterest.get('message', 'Aguardando início.') }"
            )
        )
        self.pin_detail.configure(
            text=(
                pin_detail
                + "\nAtualizado: "
                + format_timestamp(pinterest.get("updated_at"))
                + "\nProduto: "
                + shorten(pinterest.get("current_product") or pinterest.get("last_product"))
            )
        )

        checkpoint_url = snapshot["last_product_url"]
        self.last_checkpoint.configure(
            text=(
                f"{snapshot['catalog_scanned']} produtos examinados • "
                f"catálogo {'concluído' if snapshot['catalog_complete'] else 'em aberto'}"
            )
        )
        active_states = {"RUNNING", "STARTING", "WAITING_LOGIN", "STOPPING"}
        if pinterest.get("state") in active_states:
            stopped = pinterest.get("current_product") or pinterest.get("last_product")
        elif collector.get("state") in active_states:
            stopped = collector.get("current_url") or collector.get("last_product_url")
        else:
            stopped = (
                pinterest.get("last_product")
                or collector.get("last_product_url")
                or checkpoint_url
            )
        self.where_stopped.configure(text=shorten(stopped, 120))
        self._sync_buttons()
        self.after(1_000, self._refresh_dashboard)

    def _load_config(self) -> dict[str, Any]:
        data = safe_json(UI_CONFIG_FILE, {})
        return data if isinstance(data, dict) else {}

    def _save_config(self) -> None:
        data = {
            "ml_max_new": self.ml_max_new.get(),
            "ml_max_attempts": self.ml_max_attempts.get(),
            "ml_start": self.ml_start.get(),
            "ml_empty_scrolls": self.ml_empty_scrolls.get(),
            "ml_scroll_step": self.ml_scroll_step.get(),
            "ml_headless": self.ml_headless.get(),
            "pin_max": self.pin_max.get(),
            "pin_board": self.pin_board.get(),
            "pin_login_timeout": self.pin_login_timeout.get(),
        }
        UI_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = UI_CONFIG_FILE.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(UI_CONFIG_FILE)

    def _open_path(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except OSError as exc:
            messagebox.showerror("Não foi possível abrir", str(exc))

    def _on_close(self) -> None:
        if self.collector_process.running or self.pinterest_process.running:
            if not messagebox.askyesno(
                "Encerrar automação",
                "Existe um processo em execução. Deseja interrompê-lo e fechar?",
            ):
                return
            self.collector_process.stop()
            self.pinterest_process.stop()
        self._save_config()
        self.destroy()



def main() -> None:
    app = AutomationDesktop()
    app.mainloop()
