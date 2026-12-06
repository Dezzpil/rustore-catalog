from datetime import datetime, timedelta, timezone

import pytest

from rustore_catalog import live

NOON = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)


def test_bucket_labels_dense_and_ascending():
    labels = live.bucket_labels(NOON, 5)
    assert labels[0] == NOON - timedelta(minutes=4)
    assert labels[-1] == NOON
    assert all(b - a == timedelta(minutes=1) for a, b in zip(labels, labels[1:]))


def test_to_per_minute_fills_gaps_with_zeros():
    points = [
        {"ts": NOON - timedelta(minutes=4), "n": 3},
        {"ts": NOON - timedelta(seconds=31), "n": 5},
        {"ts": NOON - timedelta(minutes=9), "n": 7},  # вне окна
    ]
    series = live.to_per_minute(points, NOON, 5)
    assert [p["n"] for p in series] == [3, 0, 0, 5, 0]
    assert series[-1]["ts"] == NOON.isoformat()


def test_to_per_minute_accepts_naive_timestamps():
    naive = {"ts": (NOON - timedelta(minutes=1)).replace(tzinfo=None), "n": 2}
    series = live.to_per_minute([naive], NOON, 2)
    assert [p["n"] for p in series] == [2, 0]


def test_window_rates_compares_two_closed_windows():
    series = [{"n": i} for i in range(30)]
    cur, prev = live.window_rates(series, 15)
    assert cur == round(sum(range(15, 30)) / 15, 2)
    assert prev == round(sum(range(0, 15)) / 15, 2)
    assert live.window_rates([], 15) == (None, None)
    assert live.window_rates([{"n": 5}], 15) == (5.0, None)
    assert live.window_rates(series, 0) == (None, None)


def test_compute_eta_by_window_rate():
    assert live.compute_eta(100, 2, 6) == 1020
    assert live.compute_eta(0, 0, None) == 0
    assert live.compute_eta(50, 1, 0) is None
    assert live.compute_eta(50, 1, None) is None


def test_avg_rate_only_over_tail_window():
    series = [{"ts": "", "n": n} for n in (100, 100, 2, 4)]
    assert live.avg_rate(series, 2) == 3.0
    assert live.avg_rate([], 5) is None


def test_sse_frame_shape():
    from rustore_catalog.sse import sse_frame

    frame = sse_frame("snapshot", {"server_time": "2026-12-05T12:00:00+00:00", "run": None})
    assert frame.startswith("event: snapshot\ndata: ")
    assert frame.endswith("\n\n")
    assert '"run": null' in frame


def _db_available() -> bool:
    try:
        with live.db.connection() as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _db_available(), reason="no database reachable")
def test_snapshot_shapes():
    snap = live.build_snapshot()
    assert set(snap) >= {"server_time", "run", "queue", "rate", "eta", "genres", "errors", "events", "feed", "totals"}
    assert len(snap["rate"]["tasks"]) == live.RATE_WINDOW_MIN
    assert all(k in snap["queue"]["by_kind"] for k in live.TASK_KINDS)
    for kind_counts in snap["queue"]["by_kind"].values():
        assert kind_counts["total"] == sum(kind_counts[s] for s in live.TASK_STATUSES)
    assert snap["eta"]["tasks_left"] == snap["eta"]["pending"] + snap["eta"]["running"]
    for g in snap["genres"]:
        assert g["cards_collected"] <= g["cards_seen"]
