"""SQLite busy_timeout/WAL setup, atomic trade_analysis upserts, and IMPORT_LOCK serialization."""
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

TOS_CSV = (
    "Account Statement\n\nCash Balance\n"
    "DATE,TIME,TYPE,REF #,DESCRIPTION,Misc Fees,Commissions & Fees,AMOUNT,BALANCE\n"
    '11/4/26,10:00:00,TRD,="1",BOT +100 AAPL @200.00,,,"-20,000.00","1"\n'
    '11/4/26,10:05:00,TRD,="2",SOLD -100 AAPL @201.00,-0.50,,"20,100.00","1"\n'
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "journal.db"
    monkeypatch.setenv("DATABASE_PATH", str(db))
    (tmp_path / "uploads").mkdir()
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    for name in ("database", "main", "edge_sync", "trade_store", "library"):
        sys.modules.pop(name, None)
    import database
    database.DB_PATH = str(db)
    import main
    import edge_sync
    edge_sync.DB_PATH = str(db)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        c.db = str(db)
        conn = sqlite3.connect(c.db)
        for i, name in ((1, "Main"), (2, "Second")):
            conn.execute("INSERT OR IGNORE INTO accounts (id, name, type) VALUES (?, ?, 'day_trading')", (i, name))
        conn.commit()
        conn.close()
        yield c


def test_get_db_sets_busy_timeout_and_init_db_sets_wal(client):
    import database
    conn = database.get_db()
    try:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == database.SQLITE_BUSY_TIMEOUT_MS
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_trade_analysis_upsert_preserves_stop_and_avoids_unique_error(client, monkeypatch):
    import edge_sync
    r_imp = client.post(
        "/api/import-csv",
        data={"account_id": "1", "broker": "thinkorswim"},
        files={"file": ("s.csv", TOS_CSV.encode(), "text/csv")},
    )
    assert r_imp.status_code == 200
    trade = client.get("/api/trades", params={"account_id": 1}).json()[0]

    # Exit Lab creates the trade_analysis row first with a stop_loss.
    r_stop = client.post(f"/api/exitlab/trades/{trade['id']}/stops", json={"price": 199.0})
    assert r_stop.status_code == 201

    # Journal analysis patch and background edge_sync.run_feedback both upsert cleanly on top.
    r_an = client.patch(
        f"/api/trades/{trade['trade_group']}/analysis",
        params={"account_id": 1},
        json={"notes": "kept alongside stop"},
    )
    assert r_an.status_code == 200
    assert r_an.json()["stop_loss"] == 199.0
    assert r_an.json()["notes"] == "kept alongside stop"

    key = f"1|{trade['trade_group']}"
    monkeypatch.setattr(edge_sync, "ask_ai", lambda batch: {key: {"ai_feedback": "clean exit", "fill": {}}})
    assert edge_sync.run_feedback([("ann-1", 1, trade["trade_group"])]) == 1

    review = client.get(f"/api/trades/{trade['trade_group']}/analysis", params={"account_id": 1}).json()["analysis"]
    assert review["stop_loss"] == 199.0
    assert review["notes"] == "kept alongside stop"
    assert review["ai_feedback"] == "clean exit"


def test_stop_and_analysis_writes_serialize_behind_import_lock(client):
    import trade_store

    client.post(
        "/api/import-csv",
        data={"account_id": "1", "broker": "thinkorswim"},
        files={"file": ("s.csv", TOS_CSV.encode(), "text/csv")},
    )
    trade = client.get("/api/trades", params={"account_id": 1}).json()[0]

    results = {}

    def post_stop():
        r = client.post(f"/api/exitlab/trades/{trade['id']}/stops", json={"price": 198.5})
        results["stop"] = r.status_code

    def patch_notes():
        r = client.patch(
            f"/api/trades/{trade['trade_group']}/analysis",
            params={"account_id": 1},
            json={"notes": "serialized"},
        )
        results["notes"] = r.status_code

    with trade_store.IMPORT_LOCK:
        t1 = threading.Thread(target=post_stop)
        t2 = threading.Thread(target=patch_notes)
        t1.start()
        t2.start()
        time.sleep(0.1)
        assert results == {}, "writers bypassed IMPORT_LOCK"

    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert results == {"stop": 201, "notes": 200}


def test_save_analysis_to_db_skips_deleted_diary_entry(client):
    import database
    from ai_analysis import save_analysis_to_db

    conn = database.get_db()
    try:
        # Missing diary_entry_id (e.g. account deleted mid-AI call) must return cleanly, not crash.
        save_analysis_to_db(conn, 999999, {"diary_date": "2026-11-04", "trade_analyses": [
            {"trade_group": "11/4/26_AAPL_STOCK_1", "ticker": "AAPL", "strategy": "Trend"}
        ]})
        assert conn.execute("SELECT COUNT(*) FROM trade_analysis").fetchone()[0] == 0
    finally:
        conn.close()
