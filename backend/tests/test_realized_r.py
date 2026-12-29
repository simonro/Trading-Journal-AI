"""Realized R from a stop typed in Trade View.

    cd backend && python -m pytest tests/test_realized_r.py -q

Saving a stop must set r_multiple (net P&L over |avg entry - stop| x qty x point value), so
R shows without running the AI analysis. All data synthetic.
"""
import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

ACCOUNT = 1
GROUP = "12/1/26_AMD_STOCK_1"
EXECS = json.dumps([
    {"date": "2026-12-01", "time": "09:45:00", "action": "BOT", "qty": 100, "price": 250.0},
    {"date": "2026-12-01", "time": "10:05:00", "action": "SOLD", "qty": 100, "price": 252.0},
])


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "journal.db"
    monkeypatch.setenv("DATABASE_PATH", str(db))
    (tmp_path / "uploads").mkdir()
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    for name in ("database", "main"):
        sys.modules.pop(name, None)
    import database
    database.DB_PATH = str(db)
    import main
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        conn = main.get_db()
        conn.execute("INSERT INTO accounts (id, name, type) VALUES (?, 'Main', 'day_trading')", (ACCOUNT,))
        conn.execute(
            "INSERT INTO trades (account_id, trade_group, date, ticker, instrument_type, side, "
            "gross_pnl, net_pnl, commissions, executions) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ACCOUNT, GROUP, "2026-12-01", "AMD", "STOCK", "LONG", 200.0, 199.0, 1.0, EXECS))
        conn.commit()
        conn.close()
        c.main = main
        yield c


def save(client, **fields):
    r = client.patch(f"/api/trades/{GROUP}/analysis", params={"account_id": ACCOUNT}, json=fields)
    assert r.status_code == 200, r.text
    return r.json()


def test_stop_sets_realized_r(client):
    # Risk = (250 - 249) x 100 = $100; net P&L $199 -> 1.99R
    assert save(client, stop_loss=249.0)["r_multiple"] == 1.99


def test_changing_stop_recomputes(client):
    save(client, stop_loss=249.0)
    assert save(client, stop_loss=248.0)["r_multiple"] == 0.99  # 199 / 200


def test_unchanged_stop_keeps_r_from_elsewhere(client):
    save(client, stop_loss=249.0)
    conn = client.main.get_db()
    conn.execute("UPDATE trade_analysis SET r_multiple=0.5 WHERE trade_group=?", (GROUP,))
    conn.commit()
    conn.close()
    assert save(client, stop_loss=249.0, strategy="Continuation")["r_multiple"] == 0.5


def test_clearing_stop_clears_its_r(client):
    save(client, stop_loss=249.0)
    assert save(client, stop_loss=None)["r_multiple"] is None


def test_other_fields_leave_r_alone(client):
    save(client, stop_loss=249.0)
    assert save(client, exit_reason="hit target")["r_multiple"] == 1.99


def test_short_and_future_point_value(client):
    main = client.main
    short = {"side": "SHORT", "instrument_type": "STOCK", "ticker": "TSLA", "net_pnl": -150.0,
             "executions": json.dumps([{"action": "SOLD", "qty": 50, "price": 400.0},
                                       {"action": "BOT", "qty": 50, "price": 403.0}])}
    assert main.realized_r(short, 402.0) == -1.5  # risk 2 x 50 = 100
    fut = {"side": "LONG", "instrument_type": "FUTURE", "ticker": "/MES", "gross_pnl": 50.0,
           "net_pnl": 48.76, "executions": json.dumps([{"action": "BOT", "qty": 2, "price": 6000.0},
                                                       {"action": "SOLD", "qty": 2, "price": 6005.0}])}
    assert main.realized_r(fut, 5996.0) == 1.22  # point value 5: risk 4 x 2 x 5 = 40


def test_open_trade_has_no_r(client):
    main = client.main
    open_trade = {"side": "LONG", "instrument_type": "STOCK", "ticker": "AMD", "net_pnl": 0.0,
                  "executions": json.dumps([{"action": "BOT", "qty": 100, "price": 250.0}])}
    assert main.realized_r(open_trade, 249.0) is None
