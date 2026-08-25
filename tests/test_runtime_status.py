import json

import runtime_status


def test_runtime_status_is_atomic_and_keeps_previous_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_status, "RUNTIME_DIR", tmp_path)
    reporter = runtime_status.RuntimeStatusReporter("collector")
    reporter.update(state="RUNNING", attempts=3)
    reporter.update(message="Coletando")

    saved = runtime_status.read_runtime_status("collector")
    assert saved["state"] == "RUNNING"
    assert saved["attempts"] == 3
    assert saved["message"] == "Coletando"
    assert saved["component"] == "collector"
    assert "updated_at" in saved
    assert not (tmp_path / "collector_status.json.tmp").exists()


def test_runtime_status_recovers_from_invalid_json(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_status, "RUNTIME_DIR", tmp_path)
    path = runtime_status.status_path("pinterest")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{invalid", encoding="utf-8")

    assert runtime_status.read_runtime_status("pinterest") == {}
    reporter = runtime_status.RuntimeStatusReporter("pinterest")
    reporter.update(state="ERROR")
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == "ERROR"
