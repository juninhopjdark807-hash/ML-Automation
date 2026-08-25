from __future__ import annotations

import json
import os
import queue
import signal
import sqlite3
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from runtime_status import RuntimeStatusReporter, read_runtime_status

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
COLLECTED_FILE = DATA_DIR / "collected" / "coleta_produtos.json"
CHECKPOINT_FILE = DATA_DIR / "collected" / "coleta_checkpoint.json"
PINTEREST_DB = DATA_DIR / "pinterest_queue.db"
UI_CONFIG_FILE = DATA_DIR / "ui_config.json"
LOG_DIR = DATA_DIR / "logs"
PINTEREST_DRAFT_LIMIT = 50


def safe_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def pinterest_counts() -> dict[str, int]:
    if not PINTEREST_DB.exists():
        return {}
    try:
        connection = sqlite3.connect(PINTEREST_DB, timeout=0.3)
        rows = connection.execute(
            "SELECT status, COUNT(*) FROM pins GROUP BY status"
        ).fetchall()
        connection.close()
        return {str(status): int(total) for status, total in rows}
    except (sqlite3.Error, OSError):
        return {}


def dashboard_snapshot() -> dict[str, Any]:
    products = safe_json(COLLECTED_FILE, [])
    checkpoint = safe_json(CHECKPOINT_FILE, {})
    pin_counts = pinterest_counts()
    collector_runtime = read_runtime_status("collector")
    pinterest_runtime = read_runtime_status("pinterest")
    return {
        "products": len(products) if isinstance(products, list) else 0,
        "retryable": len(checkpoint.get("retryable_errors", {}))
        if isinstance(checkpoint, dict)
        else 0,
        "catalog_scanned": int(checkpoint.get("catalog_products_scanned", 0))
        if isinstance(checkpoint, dict)
        else 0,
        "catalog_complete": bool(checkpoint.get("catalog_complete", False))
        if isinstance(checkpoint, dict)
        else False,
        "last_product_url": checkpoint.get("last_product_url")
        if isinstance(checkpoint, dict)
        else None,
        "pin_counts": pin_counts,
        "drafts": pin_counts.get("DRAFT_SAVED", 0) + pin_counts.get("DONE", 0),
        "pin_errors": pin_counts.get("SKIPPED", 0)
        + pin_counts.get("REVIEW_REQUIRED", 0),
        "pin_ready": pin_counts.get("READY", 0),
        "collector": collector_runtime,
        "pinterest": pinterest_runtime,
    }


def format_timestamp(value: str | None) -> str:
    if not value:
        return "Sem registro"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone().strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return value


def shorten(value: str | None, limit: int = 92) -> str:
    if not value:
        return "—"
    return value if len(value) <= limit else value[: limit - 1] + "…"


class ManagedProcess:
    """Executa um backend, encaminha logs e encerra toda a árvore de processos."""

    def __init__(self, component: str, event_queue: queue.Queue) -> None:
        self.component = component
        self.event_queue = event_queue
        self.process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self, command: list[str]) -> None:
        with self._lock:
            if self.running:
                raise RuntimeError(f"{self.component} já está em execução.")
            environment = os.environ.copy()
            environment["PYTHONUNBUFFERED"] = "1"
            environment["PYTHONIOENCODING"] = "utf-8"
            creation_flags = 0
            if os.name == "nt":
                creation_flags = (
                    subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                )
            self.process = subprocess.Popen(
                command,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=environment,
                creationflags=creation_flags,
                start_new_session=os.name != "nt",
            )
            self.event_queue.put(("started", self.component, " ".join(command)))
            threading.Thread(target=self._read_output, daemon=True).start()

    def _read_output(self) -> None:
        process = self.process
        if process is None or process.stdout is None:
            return
        for line in process.stdout:
            self.event_queue.put(("log", self.component, line.rstrip()))
        return_code = process.wait()
        self.event_queue.put(("finished", self.component, return_code))

    def stop(self) -> None:
        if not self.running or self.process is None:
            return
        process = self.process
        RuntimeStatusReporter(self.component).update(
            state="STOPPING",
            phase="USER_STOP",
            message="Interrupção solicitada pela interface.",
        )

        def terminate() -> None:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        capture_output=True,
                        check=False,
                    )
                else:
                    os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                process.wait(timeout=8)
            except (subprocess.TimeoutExpired, ProcessLookupError):
                try:
                    process.kill()
                    process.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            finally:
                RuntimeStatusReporter(self.component).update(
                    state="STOPPED",
                    phase="USER_STOP",
                    message="Interrompido pela interface; progresso persistido.",
                )

        threading.Thread(target=terminate, daemon=False).start()
