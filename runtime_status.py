from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
RUNTIME_DIR = ROOT / "data" / "runtime"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def status_path(component: str) -> Path:
    safe_name = "".join(char for char in component.lower() if char.isalnum() or char == "_")
    if not safe_name:
        raise ValueError("Nome de componente inválido.")
    return RUNTIME_DIR / f"{safe_name}_status.json"


def read_runtime_status(component: str) -> dict[str, Any]:
    path = status_path(component)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


class RuntimeStatusReporter:
    """Mantém um snapshot atômico para a interface desktop acompanhar."""

    def __init__(self, component: str) -> None:
        self.component = component
        self.path = status_path(component)
        self.data = read_runtime_status(component)

    def update(self, **values: Any) -> dict[str, Any]:
        self.data.update(values)
        self.data["component"] = self.component
        self.data["updated_at"] = utc_now()
        self.data["pid"] = os.getpid()
        self._write()
        return dict(self.data)

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(self.data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(self.path)
