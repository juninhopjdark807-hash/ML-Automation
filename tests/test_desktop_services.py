import json
import sqlite3

from desktop import services


def test_dashboard_reads_persisted_pipeline_state(tmp_path, monkeypatch):
    collected = tmp_path / "coleta_produtos.json"
    checkpoint = tmp_path / "checkpoint.json"
    database = tmp_path / "pins.db"

    collected.write_text(json.dumps([{"id": 1}, {"id": 2}]), encoding="utf-8")
    checkpoint.write_text(
        json.dumps(
            {
                "retryable_errors": {"url": {"attempts": 1}},
                "catalog_products_scanned": 42,
                "catalog_complete": True,
                "last_product_url": "https://example.test/product",
            }
        ),
        encoding="utf-8",
    )
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE pins (status TEXT)")
    connection.executemany(
        "INSERT INTO pins(status) VALUES (?)",
        [
            ("READY",),
            ("DRAFT_SAVED",),
            ("DONE",),
            ("REVIEW_REQUIRED",),
        ],
    )
    connection.commit()
    connection.close()

    monkeypatch.setattr(services, "COLLECTED_FILE", collected)
    monkeypatch.setattr(services, "CHECKPOINT_FILE", checkpoint)
    monkeypatch.setattr(services, "PINTEREST_DB", database)
    monkeypatch.setattr(services, "read_runtime_status", lambda component: {"state": component})

    snapshot = services.dashboard_snapshot()
    assert snapshot["products"] == 2
    assert snapshot["retryable"] == 1
    assert snapshot["catalog_scanned"] == 42
    assert snapshot["catalog_complete"] is True
    assert snapshot["pin_ready"] == 1
    assert snapshot["drafts"] == 2
    assert snapshot["pin_errors"] == 1
    assert snapshot["collector"] == {"state": "collector"}
    assert snapshot["pinterest"] == {"state": "pinterest"}
