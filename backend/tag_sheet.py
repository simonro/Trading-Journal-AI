"""Tag trades in bulk through a spreadsheet: export, fill in, preview, apply.

The sheet has one row per trade. trade_id finds the trade; ticker, date and open_time prove it
is still the same one, so a sheet from another journal, or one that a later import overtook,
is refused row by row instead of tagging the wrong trade.

Only labels are written: setup, strategy, source and tags. A blank cell changes nothing, tags are
only ever added, and fills and P&L are never touched. Apply rebuilds the preview from the same
file and stops if the journal changed in between.
"""
import csv
import hashlib
import io
import json
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

import database
from library import TAG_TYPES
from trade_store import IMPORT_LOCK

router = APIRouter(prefix="/api/tag-sheet")

REFERENCE = ("trade_id", "account", "date", "open_time", "ticker", "type", "side", "quantity", "net_pnl")
TAG_COLUMNS = {f"{t}_tags": t for t in TAG_TYPES}
LABELS = ("setup", "strategy", "source", *TAG_COLUMNS)
COLUMNS = REFERENCE + LABELS
REQUIRED = ("trade_id", "ticker", "date")

MAX_BYTES = 5 * 1024 * 1024
MAX_NAME = 60          # same limit as a playbook setup
BACKUPS_KEPT = 10
# A cell starting with one of these is run as a formula by Excel and Google Sheets.
_FORMULA = ("=", "+", "-", "@")


def get_connection():
    conn = database.get_db()
    try:
        yield conn
    finally:
        conn.close()


# ── Export ───────────────────────────────────────────────────────────────────

def _fills(trade) -> list[dict]:
    fills = trade["executions"]
    if isinstance(fills, str):
        try:
            fills = json.loads(fills or "[]")
        except ValueError:
            fills = []
    return fills or []


def _open_time(trade) -> str:
    fills = _fills(trade)
    if not fills:
        return ""
    first = min(fills, key=lambda e: (_iso(e.get("date")) or "", e.get("time") or ""))
    return first.get("time") or ""


def _iso(value) -> str:
    """A fill's date as YYYY-MM-DD, whichever of the stored forms it is in."""
    for fmt in ("%Y-%m-%d", "%m/%d/%y", "%m/%d/%Y"):
        try:
            return datetime.strptime(str(value or ""), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def _quantity(trade):
    opening = "BOT" if trade["side"] == "LONG" else "SOLD"
    qty = sum(float(e.get("qty") or 0) for e in _fills(trade) if e.get("action") == opening)
    return int(qty) if qty == int(qty) else round(qty, 6)


def _guard(text) -> str:
    text = str(text or "")
    return "'" + text if text.startswith(_FORMULA) else text


def _unguard(text: str) -> str:
    return text[1:] if text.startswith("'") and text[1:].startswith(_FORMULA) else text


def to_csv(conn, trades: list[dict]) -> str:
    """The tagging sheet for these trades, with the labels they already have."""
    accounts = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM accounts")}
    sources = {(r["trade_group"], r["account_id"]): r["idea_source"] for r in conn.execute(
        "SELECT trade_group, account_id, idea_source FROM trade_analysis WHERE idea_source IS NOT NULL")}
    tags = _tags_by_trade(conn)
    out = io.StringIO()
    writer = csv.DictWriter(out, COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    for t in trades:
        key = (t["trade_group"], t["account_id"])
        row = {
            "trade_id": t["id"], "account": _guard(accounts.get(t["account_id"])), "date": t["date"],
            "open_time": _open_time(t), "ticker": _guard(t["ticker"]), "type": t["instrument_type"],
            "side": t["side"], "quantity": _quantity(t),
            "net_pnl": "" if t["net_pnl"] is None else round(t["net_pnl"], 2),
            "setup": _guard(t.get("setup")), "strategy": _guard(t.get("strategy")),
            "source": _guard(sources.get(key)),
        }
        for column, tag_type in TAG_COLUMNS.items():
            row[column] = _guard("; ".join(tags.get((*key, tag_type), [])))
        writer.writerow(row)
    # The BOM makes Excel read accents correctly.
    return "\ufeff" + out.getvalue()


def _tags_by_trade(conn) -> dict:
    found: dict = {}
    for r in conn.execute("SELECT trade_group, account_id, tag_type, tag_value FROM trade_tags ORDER BY id"):
        values = found.setdefault((r["trade_group"], r["account_id"], r["tag_type"]), [])
        if r["tag_value"] not in values:
            values.append(r["tag_value"])
    return found


# ── Reading a sheet back ─────────────────────────────────────────────────────

def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _read(content: str) -> list[tuple[int, dict]]:
    """(line, cells) for every row that is not empty."""
    first = content.split("\n", 1)[0]
    # Excel saves with semicolons where the comma is the decimal mark (Italy, Spain, Germany...).
    delimiter = max(",;\t", key=first.count)
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=delimiter)
    try:
        header = [re.sub(r"[\s_]+", "_", h.strip().lower()) for h in next(reader, [])]
        missing = [c for c in REQUIRED if c not in header]
        if missing:
            raise HTTPException(400, f"This is not a tagging sheet: the column {', '.join(missing)} is missing. "
                                     "Download the sheet from Trade View and keep its header row.")
        repeated = sorted({c for c in header if c in COLUMNS and header.count(c) > 1})
        if repeated:
            raise HTTPException(400, f"The column {', '.join(repeated)} appears more than once.")
        rows = []
        for cells in reader:
            if any(c.strip() for c in cells):
                rows.append((reader.line_num, {h: c.strip() for h, c in zip(header, cells) if h in COLUMNS}))
        return rows
    except csv.Error as e:
        raise HTTPException(400, f"The file could not be read as CSV: {e}")


def _same_day(text: str, stored: str) -> bool:
    """Spreadsheets rewrite 2026-08-24 in the local style, so day-first and month-first both count."""
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if m:
        readings = [(int(m[1]), int(m[2]), int(m[3]))]
    else:
        m = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b", text)
        if not m:
            return False
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        y += 2000 if y < 100 else 0
        readings = [(y, a, b), (y, b, a)]
    for parts in readings:
        try:
            if date(*parts).isoformat() == stored:
                return True
        except ValueError:
            continue
    return False


def _same_minute(text: str, stored: str) -> bool:
    m = re.match(r"^(\d{1,2})[:.](\d{2})(?:[:.]\d{2})?\s*([ap])?\.?m?\.?$", text.strip().lower())
    if not m:
        return False
    hour = int(m[1])
    if m[3]:
        hour = hour % 12 + (12 if m[3] == "p" else 0)
    return f"{hour:02d}:{m[2]}" == stored[:5]


class _Names:
    """Matches a typed name to one the journal already has, ignoring case and following merges
    made in Settings, so "vwap reclaim" never becomes a second VWAP Reclaim."""

    def __init__(self, conn):
        self.known: dict = {}
        self.new: dict = {}
        for r in conn.execute("SELECT kind, tag_type, name FROM library_items ORDER BY id"):
            self._learn(r["kind"], r["tag_type"], r["name"])
        for kind, column in (("strategy", "strategy"), ("source", "idea_source")):
            for r in conn.execute(f"SELECT {column} AS name, COUNT(*) n FROM trade_analysis "
                                  f"WHERE TRIM(COALESCE({column}, '')) <> '' GROUP BY {column} ORDER BY n DESC"):
                self._learn(kind, "", r["name"])
        for r in conn.execute("SELECT tag_type, tag_value AS name, COUNT(*) n FROM trade_tags "
                              "GROUP BY tag_type, tag_value ORDER BY n DESC"):
            self._learn("tag", r["tag_type"], r["name"])
        for r in conn.execute("SELECT name FROM custom_setups WHERE active=1 ORDER BY id"):
            self._learn("setup", "", r["name"])
        # Removed from the playbook: same spelling again, but the preview says it comes back.
        self.retired = {r["name"].casefold(): r["name"] for r in
                        conn.execute("SELECT name FROM custom_setups WHERE active=0")}
        self.aliases = {(r["kind"], r["tag_type"], r["alias"].casefold()): r["canonical"] for r in
                        conn.execute("SELECT kind, tag_type, alias, canonical FROM library_aliases")}

    def _learn(self, kind, tag_type, name):
        self.known.setdefault((kind, tag_type, name.strip().casefold()), name)

    def resolve(self, kind: str, tag_type: str, typed: str) -> str:
        key = (kind, tag_type, typed.casefold())
        if key in self.aliases:
            return self.aliases[key]
        if key in self.known:
            return self.known[key]
        name = self.retired.get(typed.casefold(), typed) if kind == "setup" else typed
        self.known[key] = name
        self.new.setdefault((kind, tag_type), []).append(name)
        return name


def _split_tags(cell: str, stored=()) -> list[str]:
    """The tags in a cell. A stored tag that itself holds a separator (the diary AI can write one)
    is taken out whole first, so it does not come back as two."""
    for tag in stored:
        if re.search(r"[;|]", tag):
            cell = re.sub(re.escape(tag), "", cell, flags=re.IGNORECASE)
    return [p for p in (_unguard(p.strip()) for p in re.split(r"[;\n|]", _unguard(cell))) if p]


def build_plan(conn, content: str) -> dict:
    """What a filled-in sheet would change. Reads only."""
    rows = _read(content)
    names = _Names(conn)
    tags = _tags_by_trade(conn)
    trades = {r["id"]: r for r in conn.execute(
        "SELECT t.*, ta.strategy, ta.idea_source FROM trades t LEFT JOIN trade_analysis ta "
        "ON ta.trade_group = t.trade_group AND ta.account_id = t.account_id")}
    changes, problems, unchanged, seen = [], [], 0, {}

    for line, cells in rows:
        ticker = _unguard(cells.get("ticker", ""))

        def problem(reason, skipped=True):
            problems.append({"line": line, "ticker": ticker, "reason": reason, "row_skipped": skipped})

        # 59.0 or 59,00 is 59, but 1.000 may be one thousand: that row is refused.
        id_text = re.sub(r"[.,]0{1,2}$", "", cells.get("trade_id", ""))
        if not (id_text.isascii() and id_text.isdigit()):
            problem("The trade_id is missing or is not a number.")
            continue
        trade_id = int(id_text)
        if trade_id in seen:
            problem(f"Trade {trade_id} is already on line {seen[trade_id]}.")
            continue
        seen[trade_id] = line
        trade = trades.get(trade_id)
        if trade is None:
            problem(f"Trade {trade_id} is not in this journal.")
            continue
        opened = cells.get("open_time", "")
        if (ticker.upper() != trade["ticker"].upper() or not _same_day(cells.get("date", ""), trade["date"])
                or (opened and not _same_minute(opened, _open_time(trade)))):
            problem(f"Trade {trade_id} is now {trade['ticker']} on {trade['date']} at "
                    f"{_open_time(trade)[:5] or 'no time'}, which does not match this row. Download a fresh sheet.")
            continue

        key = (trade["trade_group"], trade["account_id"])
        current = {"setup": [trade["setup"]], "strategy": [trade["strategy"]], "source": [trade["idea_source"]],
                   **{c: tags.get((*key, t), []) for c, t in TAG_COLUMNS.items()}}
        # A long name the journal already stores is fine; only a new one is refused.
        too_long = [c for c in LABELS for v in (_split_tags(cells.get(c, ""), current[c]) if c in TAG_COLUMNS
                                                else [_unguard(cells.get(c, ""))])
                    if len(v) > MAX_NAME and v.casefold() not in {(x or "").strip().casefold() for x in current[c]}]
        if too_long:
            problem(f"A name in {too_long[0]} is longer than {MAX_NAME} characters.")
            continue

        edits = []
        setup = _unguard(cells.get("setup", ""))
        if setup and setup.casefold() != (trade["setup"] or "").casefold():
            if trade["instrument_type"] != "STOCK":
                problem("Setups are for stock trades. Use the strategy column for options and futures.", skipped=False)
            else:
                value = "NONE" if setup.upper() == "NONE" else names.resolve("setup", "", setup)
                if value != trade["setup"]:
                    edits.append({"field": "setup", "from": trade["setup"], "to": value})
        for column, field, kind in (("strategy", "strategy", "strategy"), ("source", "idea_source", "source")):
            typed, before = _unguard(cells.get(column, "")), trade[field] or ""
            if not typed or typed.casefold() == before.strip().casefold():
                continue
            value = names.resolve(kind, "", typed)
            if value != before:
                edits.append({"field": column, "from": before or None, "to": value})
        for column, tag_type in TAG_COLUMNS.items():
            stored = current[column]
            have = {v.casefold() for v in stored}
            for typed in _split_tags(cells.get(column, ""), stored):
                if typed.casefold() in have:
                    continue
                value = names.resolve("tag", tag_type, typed)
                if value.casefold() not in have:
                    have.add(value.casefold())
                    edits.append({"field": column, "from": None, "to": value})
                have.add(typed.casefold())
        if edits:
            changes.append({"line": line, "trade_id": trade_id, "trade_group": trade["trade_group"],
                            "account_id": trade["account_id"], "ticker": trade["ticker"],
                            "date": trade["date"], "edits": edits})
        else:
            unchanged += 1

    column_of = {("setup", ""): "setup", ("strategy", ""): "strategy", ("source", ""): "source",
                 **{("tag", t): c for c, t in TAG_COLUMNS.items()}}
    plan = {
        "rows": len(rows), "changes": changes, "unchanged": unchanged, "problems": problems,
        "replaced": sum(1 for c in changes for e in c["edits"] if e["from"]),
        "new_names": [{"field": column_of[key], "names": found} for key, found in names.new.items()],
    }
    plan["token"] = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    return plan


# ── Writing ──────────────────────────────────────────────────────────────────

def _backup(conn) -> str:
    db = Path(database.DB_PATH).resolve()
    folder = db.parent / "tag-backups"
    folder.mkdir(exist_ok=True)
    target = folder / f"{db.stem}.{datetime.now():%Y%m%d-%H%M%S-%f}-pretags.db"
    dst = sqlite3.connect(target)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    for old in sorted(folder.glob(f"{db.stem}.*-pretags.db"))[:-BACKUPS_KEPT]:
        old.unlink(missing_ok=True)
    return f"{folder.name}/{target.name}"


def _write(conn, plan: dict) -> None:
    for group in plan["new_names"]:
        if group["field"] == "setup":
            for name in group["names"]:
                conn.execute("INSERT INTO custom_setups (name) VALUES (?) "
                             "ON CONFLICT(name) DO UPDATE SET active=1", (name,))
    for c in plan["changes"]:
        key = (c["trade_group"], c["account_id"])
        for e in c["edits"]:
            field, value = e["field"], e["to"]
            if field == "setup":
                notes = {"manual": True, "note": None, "notes": [f"Set to {value} from a tagging sheet"],
                         "violations": []}
                conn.execute("UPDATE trades SET setup=?, setup_notes=?, setup_source='manual' WHERE id=?",
                             (value, json.dumps(notes), c["trade_id"]))
            elif field in TAG_COLUMNS:
                conn.execute("INSERT INTO trade_tags (trade_group, account_id, tag_type, tag_value, source) "
                             "VALUES (?,?,?,?,'manual')", (*key, TAG_COLUMNS[field], value))
            else:
                column = {"strategy": "strategy", "source": "idea_source"}[field]
                conn.execute(f"INSERT INTO trade_analysis (trade_group, account_id, ticker, date, {column}) "
                             f"VALUES (?,?,?,?,?) ON CONFLICT(trade_group, account_id) "
                             f"DO UPDATE SET {column}=excluded.{column}", (*key, c["ticker"], c["date"], value))


async def _content(file: UploadFile) -> str:
    if not (file.filename or "").lower().endswith((".csv", ".tsv", ".txt")):
        raise HTTPException(400, "Save the sheet as CSV first. In Google Sheets: File, Download, "
                                 "Comma-separated values.")
    raw = await file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(400, "The file is larger than 5 MB.")
    return _decode(raw)


@router.post("/preview")
async def preview(file: UploadFile = File(...), conn: sqlite3.Connection = Depends(get_connection)):
    """What Apply would change. Writes nothing."""
    content = await _content(file)
    return await run_in_threadpool(build_plan, conn, content)


@router.post("/apply")
async def apply(file: UploadFile = File(...), token: str = Form(...),
                conn: sqlite3.Connection = Depends(get_connection)):
    """Write a previewed sheet: every row or none, after a backup of the database."""
    content = await _content(file)

    def locked():
        with IMPORT_LOCK:
            if build_plan(conn, content)["token"] != token:
                raise HTTPException(409, "The file or the journal changed since the preview. Check the preview again.")
            backup = _backup(conn)
            try:
                conn.execute("BEGIN IMMEDIATE")
                # Edits made in the app do not take IMPORT_LOCK, so check once more inside the write.
                plan = build_plan(conn, content)
                if plan["token"] != token:
                    raise HTTPException(409, "The journal changed since the preview. Check the preview again.")
                _write(conn, plan)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            return {"updated": len(plan["changes"]), "skipped": sum(p["row_skipped"] for p in plan["problems"]),
                    "backup": backup}
    return await run_in_threadpool(locked)
