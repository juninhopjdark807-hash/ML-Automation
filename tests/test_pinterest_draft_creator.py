import sqlite3

import pytest

import pinterest_draft_creator as pinterest


def test_pinterest_draft_limit_accepts_boundaries():
    assert pinterest.validate_draft_limit(1) == 1
    assert pinterest.validate_draft_limit(50) == 50


@pytest.mark.parametrize("value", [0, -1, 51, 100])
def test_pinterest_draft_limit_rejects_values_outside_range(value):
    with pytest.raises(ValueError, match="entre 1 e 50"):
        pinterest.validate_draft_limit(value)


def test_queue_counts_and_ready_count(tmp_path):
    connection = sqlite3.connect(tmp_path / "queue.db")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE pins (id INTEGER PRIMARY KEY, status TEXT)")
    connection.executemany(
        "INSERT INTO pins(status) VALUES (?)",
        [("READY",), ("READY",), ("DRAFT_SAVED",), ("SKIPPED",)],
    )
    connection.commit()

    assert pinterest.count_ready_items(connection) == 2
    assert pinterest.queue_counts(connection) == {
        "READY": 2,
        "DRAFT_SAVED": 1,
        "SKIPPED": 1,
    }
    connection.close()


def test_interrupted_pin_isolated_for_manual_review(tmp_path):
    connection = sqlite3.connect(tmp_path / "queue.db")
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE pins (
            id INTEGER PRIMARY KEY,
            status TEXT,
            last_error TEXT,
            updated_at TEXT
        )
        """
    )
    connection.executemany(
        "INSERT INTO pins(status) VALUES (?)",
        [
            (pinterest.STATUS_STARTING,),
            (pinterest.STATUS_IMAGE_LOADED,),
            (pinterest.STATUS_FIELDS_VALIDATED,),
            (pinterest.STATUS_DRAFT_SAVED,),
        ],
    )
    connection.commit()

    assert pinterest.isolate_interrupted_items(connection) == 3
    statuses = [
        row[0]
        for row in connection.execute("SELECT status FROM pins ORDER BY id").fetchall()
    ]
    assert statuses == [
        pinterest.STATUS_REVIEW_REQUIRED,
        pinterest.STATUS_REVIEW_REQUIRED,
        pinterest.STATUS_REVIEW_REQUIRED,
        pinterest.STATUS_DRAFT_SAVED,
    ]
    connection.close()
