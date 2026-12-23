"""Bulk tagging through a spreadsheet: export, preview, apply."""
import csv
import io
import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def fills(day, start, entry="BOT", exit_="SOLD"):
    return json.dumps([
        {"date": day, "time": start, "action": entry, "qty": 100, "price": 10.0},
        {"date": day, "time": "15:00:00", "action": exit_, "qty": 100, "price": 11.0},
    ])


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "journal.db"
    monkeypatch.setenv("DATABASE_PATH", str(db))
    for name in ("database", "main", "tag_sheet", "library"):
        sys.modules.pop(name, None)
    import database
    database.DB_PATH = str(db)
    import main
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        c.db = str(db)
        conn = sqlite3.connect(db)
        conn.execute("DELETE FROM accounts")
        conn.executemany("INSERT INTO accounts (id, name, type) VALUES (?,?,'day_trading')", [(1, "Day"), (2, "Swing")])
        conn.executemany(
            "INSERT INTO trades (id, account_id, trade_group, date, ticker, instrument_type, side, gross_pnl, net_pnl, "
            "executions) VALUES (?,?,?,?,?,?,?,?,?,?)", [
                (1, 1, "g1", "2026-08-24", "AAPL", "STOCK", "LONG", 100, 98.5, fills("8/24/26", "09:35:12")),
                (2, 1, "g2", "2026-08-05", "TSLA", "STOCK", "SHORT", 50, 49, fills("8/5/26", "10:01:00", "SOLD", "BOT")),
                (3, 1, "g3", "2026-08-25", "/ES", "FUTURE", "LONG", -20, -24, fills("8/25/26", "11:00:00")),
                # same trade_group name as account 1's g1: labels must not leak across accounts
                (4, 2, "g1", "2026-08-24", "AAPL", "STOCK", "LONG", 5, 5, fills("8/24/26", "09:35:12")),
            ])
        conn.commit()
        conn.close()
        yield c


def q(client, sql, *args):
    conn = sqlite3.connect(client.db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def run(client, sql, *args):
    conn = sqlite3.connect(client.db)
    conn.execute(sql, args)
    conn.commit()
    conn.close()


def export(client, **params):
    r = client.get("/api/tag-sheet", params=params)
    assert r.status_code == 200, r.text
    return list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))


def sheet(rows, delimiter=","):
    out = io.StringIO()
    w = csv.DictWriter(out, list(rows[0]), delimiter=delimiter)
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


def preview(client, content, name="tags.csv"):
    body = content if isinstance(content, bytes) else content.encode()
    return client.post("/api/tag-sheet/preview", files={"file": (name, body, "text/csv")})


def apply(client, content, token=None):
    token = token or preview(client, content).json()["token"]
    return client.post("/api/tag-sheet/apply", data={"token": token}, files={"file": ("t.csv", content.encode(), "text/csv")})


def label(client, trade, **labels):
    rows = [r for r in export(client) if r["trade_id"] == str(trade)]
    rows[0].update(labels)
    return rows


MONEY = "SELECT id, gross_pnl, net_pnl, commissions, executions FROM trades ORDER BY id"


def test_export_follows_the_filters_and_carries_reference_columns(client):
    assert {r["trade_id"] for r in export(client)} == {"1", "2", "3", "4"}
    (row,) = export(client, account_id="1", ticker="AAPL")
    assert (row["account"], row["date"], row["open_time"], row["side"], row["quantity"], row["net_pnl"]) == (
        "Day", "2026-08-24", "09:35:12", "LONG", "100", "98.5")


def test_an_untouched_sheet_changes_nothing(client):
    run(client, "INSERT INTO trade_tags (trade_group, account_id, tag_type, tag_value, source) VALUES ('g1',1,'mistake','Late; chased','ai')")
    run(client, "INSERT INTO trade_analysis (trade_group, account_id, ticker, date, strategy) VALUES ('g1',1,'AAPL','2026-08-24','=Momentum')")
    run(client, "UPDATE trades SET setup='Old name' WHERE id=2")
    rows = export(client)
    assert next(r for r in rows if r["trade_id"] == "1")["strategy"] == "'=Momentum"   # never run as a formula
    p = preview(client, sheet(rows)).json()
    assert (p["changes"], p["problems"], p["unchanged"]) == ([], [], 4)
    # A stored tag that holds a semicolon stays one tag when another is added after it.
    p = preview(client, sheet(label(client, 1, mistake_tags="Late; chased; Oversized"))).json()
    assert [e["to"] for e in p["changes"][0]["edits"]] == ["Oversized"]


def test_apply_writes_labels_and_never_money(client):
    before = q(client, MONEY)
    rows = export(client, account_id="1")
    by = {r["trade_id"]: r for r in rows}
    by["1"].update(setup="VWAP Reclaim", strategy="momentum", source="Scanner", mistake_tags="Late entry; Chased")
    by["3"].update(strategy="Momentum", emotion_tags="calm")
    content = sheet(rows)
    p = preview(client, content).json()
    assert len(p["changes"]) == 2 and p["unchanged"] == 1 and p["replaced"] == 0
    assert {"field": "setup", "names": ["VWAP Reclaim"]} in p["new_names"]
    assert {"field": "strategy", "names": ["Momentum"]} in p["new_names"]   # one spelling, not two
    assert q(client, "SELECT COUNT(*) FROM trade_analysis") == [(0,)]        # preview wrote nothing
    r = apply(client, content, p["token"])
    assert r.status_code == 200 and r.json()["updated"] == 2
    assert q(client, "SELECT setup, setup_source FROM trades WHERE id=1") == [("VWAP Reclaim", "manual")]
    assert q(client, "SELECT account_id, trade_group, strategy, idea_source FROM trade_analysis ORDER BY trade_group") == [
        (1, "g1", "Momentum", "Scanner"), (1, "g3", "Momentum", None)]
    assert q(client, "SELECT account_id, tag_type, tag_value FROM trade_tags ORDER BY tag_value") == [
        (1, "mistake", "Chased"), (1, "mistake", "Late entry"), (1, "emotion", "calm")]
    assert [s["name"] for s in client.get("/api/setups/custom").json()] == ["VWAP Reclaim"]
    assert q(client, MONEY) == before
    assert (Path(client.db).parent / r.json()["backup"]).exists()
    # Uploading it again is harmless.
    again = preview(client, content).json()
    assert again["changes"] == [] and again["new_names"] == []


def test_blank_cells_and_missing_tags_remove_nothing(client):
    assert apply(client, sheet(label(client, 1, setup="Gap", strategy="Momentum", mistake_tags="Late"))).status_code == 200
    p = preview(client, sheet(label(client, 1, setup="", strategy="", mistake_tags=""))).json()
    assert p["changes"] == [] and p["unchanged"] == 1


def test_a_different_label_is_shown_as_a_replacement_and_keeps_the_notes(client):
    run(client, "INSERT INTO trade_analysis (trade_group, account_id, ticker, date, strategy, notes) "
                "VALUES ('g1',1,'AAPL','2026-08-24','Fade','my note')")
    content = sheet(label(client, 1, strategy="Momentum"))
    p = preview(client, content).json()
    assert p["replaced"] == 1 and p["changes"][0]["edits"] == [{"field": "strategy", "from": "Fade", "to": "Momentum"}]
    apply(client, content)
    assert q(client, "SELECT strategy, notes FROM trade_analysis") == [("Momentum", "my note")]


def test_names_follow_existing_spelling_and_merges(client):
    client.post("/api/setups/custom", json={"name": "VWAP Reclaim"})
    client.post("/api/library", json={"kind": "strategy", "name": "Momentum"})
    client.post("/api/library", json={"kind": "strategy", "name": "Momo"})
    client.post("/api/library/merge", json={"kind": "strategy", "source_name": "Momo", "target_name": "Momentum"})
    p = preview(client, sheet(label(client, 1, setup="vwap reclaim", strategy="MOMO"))).json()
    assert [e["to"] for e in p["changes"][0]["edits"]] == ["VWAP Reclaim", "Momentum"]
    assert p["new_names"] == []


def test_a_removed_setup_comes_back_under_its_own_spelling(client):
    made = client.post("/api/setups/custom", json={"name": "Gap Fill"}).json()
    client.delete(f"/api/setups/custom/{made['id']}")
    content = sheet(label(client, 1, setup="gap fill"))
    assert preview(client, content).json()["new_names"] == [{"field": "setup", "names": ["Gap Fill"]}]
    apply(client, content)
    assert [s["name"] for s in client.get("/api/setups/custom").json()] == ["Gap Fill"]


def test_setup_on_a_future_is_reported_but_the_rest_of_the_row_applies(client):
    p = preview(client, sheet(label(client, 3, setup="Gap", strategy="Momentum"))).json()
    assert [e["field"] for e in p["changes"][0]["edits"]] == ["strategy"]
    assert p["problems"][0]["row_skipped"] is False and "strategy" in p["problems"][0]["reason"]


@pytest.mark.parametrize("change", [
    {"trade_id": "999"}, {"trade_id": ""}, {"trade_id": "abc"}, {"trade_id": "1.000"}, {"trade_id": "²"}, {"ticker": "MSFT"}, {"date": "2026-08-23"},
    {"date": ""}, {"open_time": "09:36:12"}, {"setup": "x" * 61},
])
def test_a_row_that_does_not_match_is_refused(client, change):
    p = preview(client, sheet(label(client, 1, **{"setup": "Gap", **change}))).json()
    assert p["changes"] == [] and p["new_names"] == []
    assert len(p["problems"]) == 1 and p["problems"][0]["row_skipped"] is True


def test_a_repeated_trade_is_refused_the_second_time(client):
    row = label(client, 1, setup="Gap")[0]
    p = preview(client, sheet([row, {**row, "setup": "Other"}])).json()
    assert len(p["changes"]) == 1 and "already on line 2" in p["problems"][0]["reason"]


@pytest.mark.parametrize("day,time", [("24/08/2026", "9:35:12"), ("8/24/2026", "9:35"), ("24.08.26", "9:35 AM"), ("2026-08-24", "")])
def test_dates_and_times_a_spreadsheet_rewrote_still_match(client, day, time):
    p = preview(client, sheet(label(client, 1, date=day, open_time=time, trade_id="1.0", setup="Gap"))).json()
    assert len(p["changes"]) == 1, p["problems"]


def test_semicolon_files_and_windows_encoding(client):
    content = sheet(label(client, 1, strategy="Rottura però", mistake_tags="Late; Chased"), ";").encode("cp1252")
    edits = preview(client, content).json()["changes"][0]["edits"]
    assert [e["to"] for e in edits] == ["Rottura però", "Late", "Chased"]


def test_apply_stops_when_the_journal_changed_after_the_preview(client):
    content = sheet(label(client, 1, setup="Gap"))
    token = preview(client, content).json()["token"]
    client.post("/api/setups/custom", json={"name": "Other"})
    client.patch("/api/trades/1/setup", json={"setup": "Other"})
    r = apply(client, content, token)
    assert r.status_code == 409
    assert q(client, "SELECT setup FROM trades WHERE id=1") == [("Other",)]


def test_a_failed_write_leaves_nothing_behind(client, monkeypatch):
    import tag_sheet
    write = tag_sheet._write

    def half(conn, plan):
        write(conn, plan)
        raise ValueError("disk full")
    content = sheet(label(client, 1, setup="Gap", strategy="Momentum"))
    monkeypatch.setattr(tag_sheet, "_write", half)
    assert apply(client, content).status_code == 400
    assert q(client, "SELECT setup FROM trades WHERE id=1") == [(None,)]
    assert q(client, "SELECT COUNT(*) FROM trade_analysis") == [(0,)]
    assert q(client, "SELECT COUNT(*) FROM custom_setups") == [(0,)]


def test_other_files_get_a_clear_refusal(client):
    r = preview(client, "date,symbol\n2026-08-24,AAPL\n")
    assert r.status_code == 400 and "trade_id" in r.json()["detail"]
    r = preview(client, b"PK\x03\x04", "tags.xlsx")
    assert r.status_code == 400 and "CSV" in r.json()["detail"]
