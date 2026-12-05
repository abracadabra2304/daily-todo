#!/usr/bin/env python3
"""
daily. — дела на день с историей и итогами месяца/года.

Запуск:   python daily.py
Откроется браузер на http://127.0.0.1:8765
Данные хранятся в файле daily.db рядом со скриптом.
Нужен только Python 3.8+, сторонние библиотеки не нужны.
"""
import json
import sqlite3
import sys
import threading
import webbrowser
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import os
import shutil

APP_NAME = "daily"
HOST = "127.0.0.1"
PORT = 8765  # используется только в режиме --browser


def _program_dir():
    # у собранного .exe/.app __file__ указывает во временную папку
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _data_dir():
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


DB_PATH = _data_dir() / "daily.db"

# перенос базы из старой версии (лежала рядом со скриптом)
_old_db = _program_dir() / "daily.db"
if _old_db.exists() and not DB_PATH.exists():
    shutil.copy2(_old_db, DB_PATH)


# ───────────────────────── база данных ─────────────────────────

@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks(
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                day        TEXT    NOT NULL,
                text       TEXT    NOT NULL,
                done       INTEGER NOT NULL DEFAULT 0,
                position   INTEGER NOT NULL DEFAULT 0,
                carried_to TEXT,
                created_at TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
                done_at    TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_day ON tasks(day);
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
            """
        )


class ApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def valid_day(s):
    try:
        datetime.strptime(s or "", "%Y-%m-%d")
        return s
    except ValueError:
        raise ApiError(400, "Неверная дата, нужен формат YYYY-MM-DD")


def to_int(v, name):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ApiError(400, f"Неверный параметр {name}")


def row_to_task(r):
    return {
        "id": r["id"], "day": r["day"], "text": r["text"],
        "done": bool(r["done"]), "carried_to": r["carried_to"],
    }


def summarize(total, done):
    total, done = total or 0, done or 0
    pct = round(done * 100 / total) if total else 0
    return {
        "total": total, "done": done, "missed": total - done,
        "pct": pct, "missed_pct": (100 - pct) if total else 0,
    }


def get_task(c, tid):
    r = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not r:
        raise ApiError(404, "Дело не найдено")
    return r


def month_summary(c, y, m):
    rows = c.execute(
        "SELECT day, COUNT(*) total, SUM(done) done FROM tasks "
        "WHERE day LIKE ? GROUP BY day", (f"{y:04d}-{m:02d}-%",)
    ).fetchall()
    days = {r["day"]: summarize(r["total"], r["done"]) for r in rows}
    s = summarize(sum(d["total"] for d in days.values()),
                  sum(d["done"] for d in days.values()))
    s["active_days"] = len(days)
    s["perfect_days"] = sum(1 for d in days.values() if d["pct"] == 100)
    return s, days


def year_summary(c, y):
    rows = c.execute(
        "SELECT CAST(substr(day,6,2) AS INTEGER) m, COUNT(*) total, SUM(done) done, "
        "COUNT(DISTINCT day) active FROM tasks WHERE day LIKE ? GROUP BY m",
        (f"{y:04d}-%",)
    ).fetchall()
    by_m = {r["m"]: r for r in rows}
    months = []
    for m in range(1, 13):
        r = by_m.get(m)
        months.append(summarize(r["total"], r["done"]) if r else summarize(0, 0))
    s = summarize(sum(x["total"] for x in months), sum(x["done"] for x in months))
    s["active_days"] = sum(r["active"] for r in rows)
    perfect = c.execute(
        "SELECT COUNT(*) FROM (SELECT day FROM tasks WHERE day LIKE ? "
        "GROUP BY day HAVING SUM(done)=COUNT(*))", (f"{y:04d}-%",)
    ).fetchone()[0]
    s["perfect_days"] = perfect
    return s, months


def meta_get(c, key):
    r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


# ───────────────────────── API ─────────────────────────

def api(method, parts, q, body):
    with db() as c:
        # GET /api/day?date=YYYY-MM-DD
        if method == "GET" and parts == ["day"]:
            day = valid_day(q.get("date"))
            rows = c.execute("SELECT * FROM tasks WHERE day=? ORDER BY position, id",
                             (day,)).fetchall()
            return [row_to_task(r) for r in rows]

        # POST /api/tasks {date, text}
        if method == "POST" and parts == ["tasks"]:
            day = valid_day(body.get("date"))
            text = str(body.get("text", "")).strip()[:500]
            if not text:
                raise ApiError(400, "Пустое дело")
            pos = c.execute("SELECT COALESCE(MAX(position),0)+1 FROM tasks WHERE day=?",
                            (day,)).fetchone()[0]
            cur = c.execute("INSERT INTO tasks(day,text,position) VALUES(?,?,?)",
                            (day, text, pos))
            return row_to_task(get_task(c, cur.lastrowid))

        # PATCH / DELETE /api/tasks/<id>
        if len(parts) == 2 and parts[0] == "tasks":
            tid = to_int(parts[1], "id")
            get_task(c, tid)
            if method == "PATCH":
                if "done" in body:
                    done = 1 if body["done"] else 0
                    c.execute("UPDATE tasks SET done=?, done_at=CASE WHEN ?=1 "
                              "THEN datetime('now','localtime') END WHERE id=?",
                              (done, done, tid))
                if "text" in body:
                    text = str(body["text"]).strip()[:500]
                    if not text:
                        raise ApiError(400, "Пустое дело")
                    c.execute("UPDATE tasks SET text=? WHERE id=?", (text, tid))
                return row_to_task(get_task(c, tid))
            if method == "DELETE":
                c.execute("DELETE FROM tasks WHERE id=?", (tid,))
                return {"ok": True}

        # POST /api/tasks/<id>/carry {date} — перенести невыполненное на другой день
        if method == "POST" and len(parts) == 3 and parts[0] == "tasks" and parts[2] == "carry":
            tid = to_int(parts[1], "id")
            day = valid_day(body.get("date"))
            orig = get_task(c, tid)
            if orig["done"]:
                raise ApiError(400, "Дело уже выполнено")
            if orig["carried_to"]:
                raise ApiError(400, "Дело уже перенесено")
            pos = c.execute("SELECT COALESCE(MAX(position),0)+1 FROM tasks WHERE day=?",
                            (day,)).fetchone()[0]
            cur = c.execute("INSERT INTO tasks(day,text,position) VALUES(?,?,?)",
                            (day, orig["text"], pos))
            c.execute("UPDATE tasks SET carried_to=? WHERE id=?", (day, tid))
            return row_to_task(get_task(c, cur.lastrowid))

        # GET /api/month?year=&month=
        if method == "GET" and parts == ["month"]:
            y, m = to_int(q.get("year"), "year"), to_int(q.get("month"), "month")
            if not 1 <= m <= 12:
                raise ApiError(400, "Неверный месяц")
            s, days = month_summary(c, y, m)
            return {"year": y, "month": m, "summary": s, "days": days}

        # GET /api/year?year=
        if method == "GET" and parts == ["year"]:
            y = to_int(q.get("year"), "year")
            s, months = year_summary(c, y)
            return {"year": y, "summary": s, "months": months}

        # GET /api/history?today=&limit=
        if method == "GET" and parts == ["history"]:
            today = valid_day(q.get("today"))
            limit = max(1, min(to_int(q.get("limit", 120), "limit"), 1000))
            days = c.execute(
                "SELECT day, COUNT(*) total, SUM(done) done FROM tasks WHERE day<? "
                "GROUP BY day ORDER BY day DESC LIMIT ?", (today, limit)
            ).fetchall()
            out = []
            for d in days:
                missed = c.execute(
                    "SELECT * FROM tasks WHERE day=? AND done=0 ORDER BY position, id",
                    (d["day"],)).fetchall()
                item = summarize(d["total"], d["done"])
                item["day"] = d["day"]
                item["missed_tasks"] = [row_to_task(r) for r in missed]
                out.append(item)
            return out

        # GET /api/recap?today= — итоги прошлого месяца/года, если ещё не показаны
        if method == "GET" and parts == ["recap"]:
            t = datetime.strptime(valid_day(q.get("today")), "%Y-%m-%d")
            py, pm = (t.year - 1, 12) if t.month == 1 else (t.year, t.month - 1)
            res = {"month": None, "year": None}
            mkey = f"{py:04d}-{pm:02d}"
            if meta_get(c, "recap_month") != mkey:
                s, _ = month_summary(c, py, pm)
                if s["total"]:
                    res["month"] = {"key": mkey, "year": py, "month": pm, "summary": s}
            ykey = str(t.year - 1)
            if meta_get(c, "recap_year") != ykey:
                s, months = year_summary(c, t.year - 1)
                if s["total"]:
                    res["year"] = {"key": ykey, "year": t.year - 1, "summary": s, "months": months}
            return res

        # POST /api/recap/seen {kind, key}
        if method == "POST" and parts == ["recap", "seen"]:
            kind = body.get("kind")
            if kind not in ("month", "year"):
                raise ApiError(400, "Неверный тип")
            c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                      (f"recap_{kind}", str(body.get("key", ""))))
            return {"ok": True}

    raise ApiError(404, "Не найдено")


# ───────────────────────── HTTP-сервер ─────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = "daily/1.0"

    def log_message(self, *args):
        pass

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        if isinstance(payload, (bytes, bytearray)):
            data = bytes(payload)
        else:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = [p for p in url.path.split("/") if p]
        try:
            if method == "GET" and not parts:
                return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            if not parts or parts[0] != "api":
                raise ApiError(404, "Не найдено")
            body = {}
            if method in ("POST", "PATCH"):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    try:
                        body = json.loads(self.rfile.read(n).decode("utf-8"))
                    except ValueError:
                        raise ApiError(400, "Неверный JSON")
                if not isinstance(body, dict):
                    raise ApiError(400, "Неверный JSON")
            self._send(200, api(method, parts[1:], q, body))
        except ApiError as e:
            self._send(e.code, {"error": str(e)})
        except Exception as e:  # noqa
            self._send(500, {"error": f"Внутренняя ошибка: {e}"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")


# ───────────────────────── интерфейс ─────────────────────────

PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>daily.</title>
<style>
:root{
  --bg:#0a0a0c; --surface:#121216; --surface2:#18181d; --border:#22222a; --border2:#2c2c35;
  --text:#ececf1; --muted:#8b8b97; --faint:#55555f;
  --accent:#c4f26a; --accent-ink:#0a0a0c; --miss:#ff7b7b;
  --r:16px; --ease:cubic-bezier(.2,.8,.2,1);
}
*{box-sizing:border-box;margin:0;padding:0}
html,body{background:var(--bg);color:var(--text)}
body{font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,"Helvetica Neue",sans-serif;
  -webkit-font-smoothing:antialiased;min-height:100vh}
button{font:inherit;color:inherit;background:none;border:0;cursor:pointer}
input{font:inherit;color:inherit}
.wrap{max-width:760px;margin:0 auto;padding:28px 20px 96px}
header{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:44px;flex-wrap:wrap}
.logo{font-weight:700;font-size:21px;letter-spacing:-.03em}
.logo span{color:var(--accent)}
nav{display:flex;gap:2px;background:var(--surface);border:1px solid var(--border);border-radius:999px;padding:4px}
nav button{padding:7px 16px;border-radius:999px;color:var(--muted);font-size:14px;transition:.2s var(--ease)}
nav button:hover{color:var(--text)}
nav button.on{background:var(--surface2);color:var(--text);box-shadow:inset 0 0 0 1px var(--border2)}
.view{display:none;animation:fade .35s var(--ease)}
.view.on{display:block}
@keyframes fade{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}

.eyebrow{font-size:12px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted);margin-bottom:6px}
.eyebrow.accent{color:var(--accent)}
.headrow{display:flex;align-items:center;justify-content:space-between;gap:24px;margin-bottom:28px}
.datenav{display:flex;align-items:center;gap:6px;margin-left:-10px}
h1{font-size:30px;font-weight:650;letter-spacing:-.03em;line-height:1.15}
.icon{width:34px;height:34px;border-radius:10px;display:grid;place-items:center;color:var(--muted);font-size:20px;transition:.2s}
.icon:hover{background:var(--surface);color:var(--text)}
.link{color:var(--muted);font-size:13px;margin-top:8px;transition:.2s}
.link:hover{color:var(--accent)}

.ringbox{position:relative;width:104px;height:104px;flex:none}
.ringbox svg{display:block}
.ring-fg{transition:stroke-dashoffset .6s var(--ease),opacity .3s}
.ringlabel{position:absolute;inset:0;display:grid;place-items:center;text-align:center}
.ringlabel b{font-size:24px;font-weight:650;letter-spacing:-.03em;display:block;line-height:1}
.ringlabel small{font-size:11px;color:var(--muted);display:block;margin-top:4px}

form.add{display:flex;gap:8px;margin-bottom:18px}
form.add input{flex:1;background:var(--surface);border:1px solid var(--border);border-radius:12px;
  padding:13px 16px;outline:none;transition:.2s}
form.add input::placeholder{color:var(--faint)}
form.add input:focus{border-color:var(--border2);background:var(--surface2)}
form.add button{padding:0 18px;border-radius:12px;background:var(--accent);color:var(--accent-ink);font-weight:600;transition:.2s}
form.add button:hover{filter:brightness(1.08)}

ul.tasks{list-style:none;display:flex;flex-direction:column;gap:6px}
.task{display:flex;align-items:center;gap:14px;padding:13px 14px;background:var(--surface);
  border:1px solid var(--border);border-radius:12px;transition:.25s var(--ease)}
.task:hover{border-color:var(--border2)}
.check{width:22px;height:22px;border-radius:50%;border:1.5px solid var(--faint);flex:none;
  display:grid;place-items:center;transition:.2s var(--ease)}
.check:hover{border-color:var(--accent)}
.check svg{opacity:0;transform:scale(.5);transition:.2s var(--ease)}
.task.done .check{background:var(--accent);border-color:var(--accent)}
.task.done .check svg{opacity:1;transform:none}
.txt{flex:1;min-width:0;word-wrap:break-word;outline:none;border-radius:6px}
.txt[contenteditable=true]{background:var(--surface2);box-shadow:0 0 0 6px var(--surface2)}
.task.done .txt{color:var(--faint);text-decoration:line-through;text-decoration-color:var(--faint)}
.tag{font-size:11px;padding:3px 8px;border-radius:999px;white-space:nowrap}
.tag.miss{color:var(--miss);background:rgba(255,123,123,.1)}
.tag.moved{color:var(--muted);background:var(--surface2)}
.acts{display:flex;gap:2px;opacity:0;transition:.2s}
.task:hover .acts{opacity:1}
.act{font-size:12px;color:var(--muted);padding:5px 9px;border-radius:8px;white-space:nowrap}
.act:hover{background:var(--surface2);color:var(--text)}
.act.del:hover{color:var(--miss)}
.empty{color:var(--faint);text-align:center;padding:48px 0;font-size:14px}
.hint{color:var(--faint);font-size:12px;text-align:center;margin-top:22px}

/* сводка */
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:24px}
.summary{margin-bottom:16px}
.sumtop{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;margin-bottom:18px}
.bignum{font-size:56px;font-weight:650;letter-spacing:-.05em;line-height:.9}
.bignum span{font-size:26px;color:var(--muted);margin-left:2px}
.sumtop .muted{color:var(--muted);font-size:14px;text-align:right}
.split{display:flex;height:8px;border-radius:99px;overflow:hidden;background:var(--surface2);gap:3px}
.split i{display:block;height:100%;border-radius:99px;transition:width .6s var(--ease)}
.split .ok{background:var(--accent)}
.split .no{background:var(--miss);opacity:.75}
.legend{display:flex;justify-content:space-between;gap:12px;margin-top:12px;font-size:13px;color:var(--muted);flex-wrap:wrap}
.legend b{color:var(--text);font-weight:600}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:7px;vertical-align:1px}
.dot.ok{background:var(--accent)} .dot.no{background:var(--miss)}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:20px}
.stat{background:var(--surface2);border-radius:12px;padding:12px 14px}
.stat b{display:block;font-size:20px;font-weight:650;letter-spacing:-.02em}
.stat small{color:var(--muted);font-size:12px}

/* календарь */
.cal{display:grid;grid-template-columns:repeat(7,1fr);gap:6px}
.wd{font-size:11px;color:var(--faint);text-align:center;text-transform:uppercase;letter-spacing:.08em;padding-bottom:4px}
.cell{aspect-ratio:1;border-radius:10px;background:var(--surface2);display:flex;flex-direction:column;
  justify-content:space-between;padding:7px 8px;font-size:13px;transition:transform .15s var(--ease);position:relative;text-align:left}
.cell:hover{transform:scale(1.05)}
.cell small{font-size:10px;opacity:.75}
.cell.blank{background:none;pointer-events:none}
.cell.today{box-shadow:0 0 0 1.5px var(--text)}
.cell.future{color:var(--faint)}
.calwrap{margin-top:16px}
.callegend{display:flex;align-items:center;gap:6px;justify-content:flex-end;font-size:11px;color:var(--faint);margin-top:12px}
.callegend i{width:12px;height:12px;border-radius:3px;display:inline-block}

/* год */
.months{display:flex;flex-direction:column;gap:4px;margin-top:16px}
.mrow{display:grid;grid-template-columns:96px 1fr 48px;align-items:center;gap:14px;padding:9px 12px;border-radius:10px;
  text-align:left;transition:.2s}
.mrow:hover{background:var(--surface2)}
.mrow .mn{color:var(--muted);font-size:14px;text-transform:capitalize}
.mrow .pc{text-align:right;font-size:13px;font-variant-numeric:tabular-nums}
.mrow.none .pc,.mrow.none .mn{color:var(--faint)}
.mrow.cur .mn{color:var(--text)}

/* история */
.hday{margin-bottom:10px}
.hhead{display:flex;align-items:center;justify-content:space-between;width:100%;text-align:left;gap:12px}
.hhead h3{font-size:16px;font-weight:600;letter-spacing:-.01em}
.hhead h3 small{color:var(--muted);font-weight:400;margin-left:8px;font-size:13px}
.hpct{font-size:13px;color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap}
.hpct b{color:var(--text)}
.minibar{height:4px;background:var(--surface2);border-radius:9px;margin:12px 0 4px;overflow:hidden}
.minibar i{display:block;height:100%;background:var(--accent);border-radius:9px}
.hlist{list-style:none;margin-top:10px}
.hlist li{display:flex;align-items:center;gap:12px;padding:8px 0;border-top:1px solid var(--border);font-size:14px}
.hlist li .ht{flex:1;min-width:0;word-wrap:break-word}
.hlist li::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--miss);flex:none}
.hlist li.moved::before{background:var(--faint)}
.hlist li.moved .ht{color:var(--muted)}
.allok{color:var(--accent);font-size:13px;margin-top:10px}
.filter{display:flex;gap:6px;margin-bottom:18px}
.chip{font-size:13px;padding:6px 12px;border-radius:999px;border:1px solid var(--border);color:var(--muted);transition:.2s}
.chip.on{color:var(--text);border-color:var(--border2);background:var(--surface)}

/* модалка итогов */
.overlay{position:fixed;inset:0;background:rgba(5,5,7,.72);backdrop-filter:blur(8px);display:grid;place-items:center;
  z-index:50;padding:20px;animation:fade .3s var(--ease)}
.modal{width:100%;max-width:420px;background:var(--surface);border:1px solid var(--border2);border-radius:22px;padding:30px;text-align:center}
.modal h2{font-size:22px;letter-spacing:-.02em;margin-bottom:4px}
.modal p{color:var(--muted);font-size:14px}
.modal .ringbox{width:150px;height:150px;margin:24px auto}
.modal .ringlabel b{font-size:36px}
.modal .legend{justify-content:center;gap:20px;margin:0 0 22px}
.btn{display:inline-block;padding:11px 22px;border-radius:12px;background:var(--accent);color:var(--accent-ink);font-weight:600}
.btn.ghost{background:var(--surface2);color:var(--text);margin-right:6px}

.toast{position:fixed;left:50%;bottom:28px;transform:translateX(-50%) translateY(20px);background:var(--surface2);
  border:1px solid var(--border2);padding:10px 16px;border-radius:12px;font-size:14px;opacity:0;transition:.3s var(--ease);pointer-events:none;z-index:60}
.toast.on{opacity:1;transform:translateX(-50%)}

@media (max-width:560px){
  h1{font-size:24px} .bignum{font-size:44px}
  .headrow{align-items:flex-start}
  .ringbox{width:84px;height:84px} .ringbox svg{width:84px;height:84px} .ringlabel b{font-size:19px}
  .acts{opacity:1} .stats{grid-template-columns:1fr 1fr 1fr}
  .cell{padding:5px} .cell small{display:none}
  .mrow{grid-template-columns:70px 1fr 40px}
}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="logo">daily<span>.</span></div>
    <nav>
      <button data-v="day" class="on">День</button>
      <button data-v="month">Месяц</button>
      <button data-v="year">Год</button>
      <button data-v="history">История</button>
    </nav>
  </header>

  <!-- ДЕНЬ -->
  <section class="view on" id="v-day">
    <div class="headrow">
      <div>
        <div class="eyebrow" id="d-eyebrow">Сегодня</div>
        <div class="datenav">
          <button class="icon" id="d-prev" title="Предыдущий день (←)">‹</button>
          <h1 id="d-title"></h1>
          <button class="icon" id="d-next" title="Следующий день (→)">›</button>
        </div>
        <button class="link" id="d-today" hidden>← вернуться к сегодня</button>
      </div>
      <div class="ringbox" id="d-ring"></div>
    </div>
    <form class="add" id="add">
      <input id="add-input" placeholder="Что нужно сделать?" autocomplete="off" maxlength="500">
      <button type="submit">Добавить</button>
    </form>
    <ul class="tasks" id="tasks"></ul>
    <div class="empty" id="d-empty" hidden>Дел на этот день нет</div>
    <div class="hint">двойной клик — редактировать · ← → — листать дни</div>
  </section>

  <!-- МЕСЯЦ -->
  <section class="view" id="v-month">
    <div class="headrow">
      <div>
        <div class="eyebrow" id="m-eyebrow"></div>
        <div class="datenav">
          <button class="icon" id="m-prev">‹</button>
          <h1 id="m-title"></h1>
          <button class="icon" id="m-next">›</button>
        </div>
      </div>
    </div>
    <div id="m-summary"></div>
    <div class="card calwrap">
      <div class="cal" id="m-cal"></div>
      <div class="callegend">меньше <i style="background:var(--surface2)"></i><i style="background:color-mix(in srgb,var(--accent) 30%,var(--surface2))"></i><i style="background:color-mix(in srgb,var(--accent) 60%,var(--surface2))"></i><i style="background:var(--accent)"></i> больше</div>
    </div>
  </section>

  <!-- ГОД -->
  <section class="view" id="v-year">
    <div class="headrow">
      <div>
        <div class="eyebrow" id="y-eyebrow"></div>
        <div class="datenav">
          <button class="icon" id="y-prev">‹</button>
          <h1 id="y-title"></h1>
          <button class="icon" id="y-next">›</button>
        </div>
      </div>
    </div>
    <div id="y-summary"></div>
    <div class="card"><div class="months" id="y-months" style="margin-top:0"></div></div>
  </section>

  <!-- ИСТОРИЯ -->
  <section class="view" id="v-history">
    <div class="headrow">
      <div>
        <div class="eyebrow">Прошедшие дни</div>
        <h1>История</h1>
      </div>
    </div>
    <div class="filter">
      <button class="chip on" data-f="missed">С невыполненными</button>
      <button class="chip" data-f="all">Все дни</button>
    </div>
    <div id="h-list"></div>
  </section>
</div>
<div class="toast" id="toast"></div>

<script>
const $ = s => document.querySelector(s);
const MONTHS = ['январь','февраль','март','апрель','май','июнь','июль','август','сентябрь','октябрь','ноябрь','декабрь'];
const MONTHS_GEN = ['января','февраля','марта','апреля','мая','июня','июля','августа','сентября','октября','ноября','декабря'];
const MONTHS_PREP = ['январе','феврале','марте','апреле','мае','июне','июле','августе','сентябре','октябре','ноябре','декабре'];
const WD = ['воскресенье','понедельник','вторник','среда','четверг','пятница','суббота'];
const pad = n => String(n).padStart(2,'0');
const iso = d => `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`;
const parse = s => { const [y,m,d] = s.split('-').map(Number); return new Date(y,m-1,d); };
const today = () => iso(new Date());
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const addDays = (s,n) => { const d = parse(s); d.setDate(d.getDate()+n); return iso(d); };
const dayDiff = (a,b) => Math.round((parse(a)-parse(b))/864e5);
function plural(n, one, few, many){ const m10=n%10, m100=n%100;
  return m10===1&&m100!==11?one : m10>=2&&m10<=4&&(m100<10||m100>=20)?few : many; }
function fmtDay(s, withYear){ const d=parse(s);
  let t = `${cap(WD[d.getDay()])}, ${d.getDate()} ${MONTHS_GEN[d.getMonth()]}`;
  if (withYear || d.getFullYear()!==new Date().getFullYear()) t += ` ${d.getFullYear()}`;
  return t; }

async function api(method, url, body){
  const r = await fetch(url, {method, headers:{'Content-Type':'application/json'}, body: body?JSON.stringify(body):undefined});
  const data = await r.json().catch(()=>({}));
  if (!r.ok) { toast(data.error || 'Ошибка'); throw new Error(data.error); }
  return data;
}
let toastT; function toast(msg){ const t=$('#toast'); t.textContent=msg; t.classList.add('on');
  clearTimeout(toastT); toastT=setTimeout(()=>t.classList.remove('on'),2200); }

function ringSVG(size, stroke){
  const r=(size-stroke)/2, c=2*Math.PI*r, h=size/2;
  return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">
    <circle cx="${h}" cy="${h}" r="${r}" fill="none" stroke="var(--border)" stroke-width="${stroke}"/>
    <circle class="ring-fg" cx="${h}" cy="${h}" r="${r}" fill="none" stroke="var(--accent)" stroke-width="${stroke}"
      stroke-linecap="round" stroke-dasharray="${c}" stroke-dashoffset="${c}" transform="rotate(-90 ${h} ${h})" style="opacity:0"/>
    </svg><div class="ringlabel"><div><b>0%</b><small></small></div></div>`;
}
function setRing(el, pct, sub){
  const fg = el.querySelector('.ring-fg'), c = +fg.getAttribute('stroke-dasharray');
  requestAnimationFrame(()=>{ fg.style.strokeDashoffset = c*(1-pct/100); fg.style.opacity = pct>0?1:0; });
  el.querySelector('b').textContent = pct+'%';
  el.querySelector('small').textContent = sub;
}

const now = new Date();
const S = { view:'day', day: today(), y: now.getFullYear(), m: now.getMonth()+1, year: now.getFullYear(),
            tasks: [], hfilter: 'missed' };

/* ───── навигация ───── */
document.querySelectorAll('nav button').forEach(b => b.onclick = () => show(b.dataset.v));
function show(v){
  S.view = v;
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.dataset.v===v));
  document.querySelectorAll('.view').forEach(s => s.classList.toggle('on', s.id==='v-'+v));
  ({day:loadDay, month:loadMonth, year:loadYear, history:loadHistory})[v]();
}

/* ───── ДЕНЬ ───── */
$('#d-ring').innerHTML = ringSVG(104, 8);
$('#d-prev').onclick = () => { S.day = addDays(S.day,-1); loadDay(); };
$('#d-next').onclick = () => { S.day = addDays(S.day, 1); loadDay(); };
$('#d-today').onclick = () => { S.day = today(); loadDay(); };
document.addEventListener('keydown', e => {
  if (S.view!=='day' || e.target.closest('input,[contenteditable=true]') || $('.overlay')) return;
  if (e.key==='ArrowLeft') $('#d-prev').click();
  if (e.key==='ArrowRight') $('#d-next').click();
});

async function loadDay(){
  const day = S.day;
  const tasks = await api('GET', `/api/day?date=${day}`);
  if (day !== S.day) return;
  S.tasks = tasks; renderDay();
}
function renderDay(){
  const t = today(), diff = dayDiff(S.day, t);
  $('#d-eyebrow').textContent = diff===0?'Сегодня' : diff===-1?'Вчера' : diff===1?'Завтра'
    : diff<0 ? `${-diff} ${plural(-diff,'день','дня','дней')} назад` : `Через ${diff} ${plural(diff,'день','дня','дней')}`;
  $('#d-eyebrow').classList.toggle('accent', diff===0);
  $('#d-title').textContent = fmtDay(S.day);
  $('#d-today').hidden = diff===0;
  const past = diff < 0;
  $('#tasks').innerHTML = S.tasks.map(k => `
    <li class="task${k.done?' done':''}" data-id="${k.id}">
      <button class="check" title="Отметить"><svg width="12" height="12" viewBox="0 0 12 12"><path d="M2.5 6.2l2.3 2.3 4.7-4.9" fill="none" stroke="var(--accent-ink)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
      <span class="txt">${esc(k.text)}</span>
      ${past && !k.done ? (k.carried_to ? `<span class="tag moved">перенесено</span>` : `<span class="tag miss">не выполнено</span>`) : ''}
      <div class="acts">
        ${past && !k.done && !k.carried_to ? `<button class="act carry">→ на сегодня</button>` : ''}
        <button class="act del" title="Удалить">✕</button>
      </div>
    </li>`).join('');
  $('#d-empty').hidden = S.tasks.length>0;
  updateRing();
}
function updateRing(){
  const total = S.tasks.length, done = S.tasks.filter(k=>k.done).length;
  const pct = total ? Math.round(done*100/total) : 0;
  setRing($('#d-ring'), pct, total ? `${done} из ${total}` : 'нет дел');
}
$('#add').onsubmit = async e => {
  e.preventDefault();
  const inp = $('#add-input'), text = inp.value.trim();
  if (!text) return;
  inp.value = '';
  const k = await api('POST', '/api/tasks', {date:S.day, text});
  S.tasks.push(k); renderDay(); inp.focus();
};
$('#tasks').addEventListener('click', async e => {
  const li = e.target.closest('.task'); if (!li) return;
  const id = +li.dataset.id, k = S.tasks.find(x=>x.id===id);
  if (e.target.closest('.check')) {
    k.done = !k.done; li.classList.toggle('done', k.done); updateRing();
    await api('PATCH', `/api/tasks/${id}`, {done:k.done}).catch(()=>{ k.done=!k.done; renderDay(); });
    if (S.day < today()) renderDay();
  } else if (e.target.closest('.del')) {
    li.style.opacity = 0; li.style.transform = 'translateX(12px)';
    await api('DELETE', `/api/tasks/${id}`);
    S.tasks = S.tasks.filter(x=>x.id!==id); setTimeout(renderDay, 160);
  } else if (e.target.closest('.carry')) {
    await api('POST', `/api/tasks/${id}/carry`, {date:today()});
    k.carried_to = today(); renderDay(); toast('Перенесено на сегодня');
  }
});
$('#tasks').addEventListener('dblclick', e => {
  const span = e.target.closest('.txt'); if (!span) return;
  const li = span.closest('.task'), id = +li.dataset.id, k = S.tasks.find(x=>x.id===id);
  span.contentEditable = 'true'; span.focus();
  document.getSelection().selectAllChildren(span); document.getSelection().collapseToEnd();
  const finish = async save => {
    span.onblur = span.onkeydown = null; span.contentEditable = 'false';
    const v = span.textContent.trim();
    if (save && v && v!==k.text) { await api('PATCH', `/api/tasks/${id}`, {text:v}); k.text = v; }
    span.textContent = k.text;
  };
  span.onkeydown = ev => { if (ev.key==='Enter'){ev.preventDefault(); finish(true);} if (ev.key==='Escape') finish(false); };
  span.onblur = () => finish(true);
});

/* ───── сводка (месяц/год) ───── */
function summaryHTML(s){
  if (!s.total) return `<div class="card summary"><div class="empty" style="padding:24px 0">Здесь пока нет ни одного дела</div></div>`;
  return `<div class="card summary">
    <div class="sumtop">
      <div class="bignum">${s.pct}<span>%</span></div>
      <div class="muted">выполнено<br>${s.done} из ${s.total} ${plural(s.total,'дела','дел','дел')}</div>
    </div>
    <div class="split">${s.done?`<i class="ok" style="width:${s.pct}%"></i>`:''}${s.missed?`<i class="no" style="width:${s.missed_pct}%"></i>`:''}</div>
    <div class="legend">
      <span><i class="dot ok"></i>Выполнено <b>${s.done}</b> · ${s.pct}%</span>
      <span><i class="dot no"></i>Не выполнено <b>${s.missed}</b> · ${s.missed_pct}%</span>
    </div>
    <div class="stats">
      <div class="stat"><b>${s.total}</b><small>всего дел</small></div>
      <div class="stat"><b>${s.active_days}</b><small>${plural(s.active_days,'день','дня','дней')} с делами</small></div>
      <div class="stat"><b>${s.perfect_days}</b><small>${plural(s.perfect_days,'день','дня','дней')} на 100%</small></div>
    </div></div>`;
}
const cellColor = p => `color-mix(in srgb, var(--accent) ${Math.round(18 + p*0.82)}%, var(--surface2))`;

/* ───── МЕСЯЦ ───── */
$('#m-prev').onclick = () => { if (--S.m<1){S.m=12;S.y--;} loadMonth(); };
$('#m-next').onclick = () => { if (++S.m>12){S.m=1;S.y++;} loadMonth(); };
async function loadMonth(){
  const {y,m} = S, data = await api('GET', `/api/month?year=${y}&month=${m}`);
  if (y!==S.y || m!==S.m) return;
  const t = today(), key = `${y}-${pad(m)}`, curKey = t.slice(0,7);
  const daysIn = new Date(y,m,0).getDate();
  let eb;
  if (key < curKey) eb = 'Итог месяца';
  else if (key === curKey) { const left = daysIn - +t.slice(8); eb = left ? `В процессе · ${left} ${plural(left,'день','дня','дней')} до итога` : 'Последний день месяца'; }
  else eb = 'Впереди';
  $('#m-eyebrow').textContent = eb; $('#m-eyebrow').classList.toggle('accent', key < curKey);
  $('#m-title').textContent = `${cap(MONTHS[m-1])} ${y}`;
  $('#m-summary').innerHTML = summaryHTML(data.summary);
  const off = (new Date(y,m-1,1).getDay()+6)%7;
  let h = ['Пн','Вт','Ср','Чт','Пт','Сб','Вс'].map(w=>`<div class="wd">${w}</div>`).join('');
  for (let i=0;i<off;i++) h += `<div class="cell blank"></div>`;
  for (let d=1; d<=daysIn; d++){
    const ds = `${key}-${pad(d)}`, st = data.days[ds];
    let style = '', cls = 'cell';
    if (ds===t) cls += ' today';
    if (ds>t && !st) cls += ' future';
    if (st) { style = `background:${cellColor(st.pct)};` + (st.pct>=55?'color:var(--accent-ink)':''); }
    h += `<button class="${cls}" data-d="${ds}" style="${style}" title="${st?`${st.done} из ${st.total} · ${st.pct}%`:'нет дел'}">
      <span>${d}</span>${st?`<small>${st.pct}%</small>`:''}</button>`;
  }
  $('#m-cal').innerHTML = h;
}
$('#m-cal').addEventListener('click', e => { const c=e.target.closest('.cell[data-d]'); if(c){ S.day=c.dataset.d; show('day'); }});

/* ───── ГОД ───── */
$('#y-prev').onclick = () => { S.year--; loadYear(); };
$('#y-next').onclick = () => { S.year++; loadYear(); };
async function loadYear(){
  const y = S.year, data = await api('GET', `/api/year?year=${y}`);
  if (y!==S.year) return;
  const cy = new Date().getFullYear(), cm = new Date().getMonth()+1;
  $('#y-eyebrow').textContent = y<cy ? 'Итог года' : y===cy ? 'Год в процессе' : 'Впереди';
  $('#y-eyebrow').classList.toggle('accent', y<cy);
  $('#y-title').textContent = y;
  $('#y-summary').innerHTML = summaryHTML(data.summary);
  $('#y-months').innerHTML = data.months.map((s,i) => `
    <button class="mrow${s.total?'':' none'}${y===cy&&i+1===cm?' cur':''}" data-m="${i+1}">
      <span class="mn">${MONTHS[i]}</span>
      <div class="split">${s.done?`<i class="ok" style="width:${s.pct}%"></i>`:''}${s.missed?`<i class="no" style="width:${s.missed_pct}%"></i>`:''}</div>
      <span class="pc">${s.total? s.pct+'%' : '—'}</span>
    </button>`).join('');
}
$('#y-months').addEventListener('click', e => { const r=e.target.closest('.mrow'); if(r){ S.y=S.year; S.m=+r.dataset.m; show('month'); }});

/* ───── ИСТОРИЯ ───── */
document.querySelectorAll('.chip').forEach(c => c.onclick = () => {
  S.hfilter = c.dataset.f; document.querySelectorAll('.chip').forEach(x=>x.classList.toggle('on', x===c)); loadHistory();
});
async function loadHistory(){
  let days = await api('GET', `/api/history?today=${today()}&limit=365`);
  if (S.hfilter==='missed') days = days.filter(d => d.missed);
  if (!days.length) { $('#h-list').innerHTML = `<div class="empty">${S.hfilter==='missed'?'Невыполненных дел в прошлом нет — так держать':'Пока нет прошедших дней с делами'}</div>`; return; }
  $('#h-list').innerHTML = days.map(d => `
    <div class="card hday">
      <button class="hhead" data-d="${d.day}">
        <h3>${fmtDay(d.day)}</h3>
        <span class="hpct"><b>${d.pct}%</b> · ${d.done} из ${d.total}</span>
      </button>
      <div class="minibar"><i style="width:${d.pct}%"></i></div>
      ${d.missed_tasks.length ? `<ul class="hlist">${d.missed_tasks.map(k=>`
        <li class="${k.carried_to?'moved':''}" data-id="${k.id}"><span class="ht">${esc(k.text)}</span>
          ${k.carried_to ? `<span class="tag moved">перенесено</span>` : `<button class="act carry">→ на сегодня</button>`}
        </li>`).join('')}</ul>` : `<div class="allok">✓ Всё выполнено</div>`}
    </div>`).join('');
}
$('#h-list').addEventListener('click', async e => {
  const head = e.target.closest('.hhead'); if (head) { S.day = head.dataset.d; show('day'); return; }
  const b = e.target.closest('.carry'); if (!b) return;
  const li = b.closest('li');
  await api('POST', `/api/tasks/${li.dataset.id}/carry`, {date:today()});
  li.classList.add('moved'); b.outerHTML = `<span class="tag moved">перенесено</span>`; toast('Перенесено на сегодня');
});

/* ───── итоги прошлого месяца / года ───── */
async function recap(){
  const r = await api('GET', `/api/recap?today=${today()}`);
  const queue = [];
  if (r.year) queue.push({kind:'year', key:r.year.key, s:r.year.summary,
     title:`Итоги ${r.year.year} года`, sub:'Год завершён — вот как он прошёл', go:()=>{S.year=r.year.year; show('year');}});
  if (r.month) queue.push({kind:'month', key:r.month.key, s:r.month.summary,
     title:`Итоги: ${MONTHS[r.month.month-1]} ${r.month.year}`, sub:`Вот что получилось в ${MONTHS_PREP[r.month.month-1]}`,
     go:()=>{S.y=r.month.year; S.m=r.month.month; show('month');}});
  const next = () => {
    const it = queue.shift(); if (!it) return;
    const ov = document.createElement('div'); ov.className = 'overlay';
    ov.innerHTML = `<div class="modal"><div class="eyebrow accent">${it.kind==='year'?'Годовой итог':'Месячный итог'}</div>
      <h2>${esc(it.title)}</h2><p>${esc(it.sub)}</p>
      <div class="ringbox">${ringSVG(150,11)}</div>
      <div class="legend"><span><i class="dot ok"></i>Выполнено <b>${it.s.done}</b> · ${it.s.pct}%</span>
        <span><i class="dot no"></i>Не выполнено <b>${it.s.missed}</b> · ${it.s.missed_pct}%</span></div>
      <button class="btn ghost" data-a="go">Подробнее</button><button class="btn" data-a="ok">Отлично</button></div>`;
    document.body.appendChild(ov);
    setRing(ov.querySelector('.ringbox'), it.s.pct, `${it.s.done} из ${it.s.total}`);
    ov.onclick = async e => {
      const a = e.target.closest('[data-a]')?.dataset.a; if (!a && e.target!==ov) return;
      await api('POST', '/api/recap/seen', {kind:it.kind, key:it.key});
      ov.remove(); if (a==='go') it.go(); else next();
    };
  };
  next();
}

/* если приложение открыто через полночь — переключаемся на новый день */
let lastToday = today();
setInterval(() => { const t = today(); if (t!==lastToday){ if (S.day===lastToday) S.day=t; lastToday=t; show(S.view); recap(); } }, 60000);

loadDay(); recap();
</script>
</body>
</html>
"""


# ───────────────────────── запуск ─────────────────────────

def run_browser():
    """Запасной режим: интерфейс во вкладке браузера (python daily.py --browser)."""
    server = None
    for port in range(PORT, PORT + 20):
        try:
            server = ThreadingHTTPServer((HOST, port), Handler)
            break
        except OSError:
            continue
    if server is None:
        sys.exit("Не удалось занять порт — закройте другие копии приложения.")
    url = f"http://{HOST}:{port}"
    print(f"daily. работает → {url}\nДанные: {DB_PATH}\nОстановить: Ctrl+C")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nДо встречи!")
    finally:
        server.server_close()


def run_window():
    """Основной режим: отдельное окно приложения."""
    try:
        import webview  # pip install pywebview
    except ImportError:
        print("Для отдельного окна установите библиотеку:  pip install pywebview\n"
              "Пока открываю в браузере…")
        return run_browser()

    # сервер на свободном порту, работает в фоне, пока открыто окно
    server = ThreadingHTTPServer((HOST, 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://{HOST}:{server.server_address[1]}"

    webview.create_window(
        "daily.", url,
        width=920, height=860, min_size=(440, 620),
        background_color="#0A0A0C", text_select=True,
    )
    try:
        webview.start()
    finally:
        server.shutdown()
        server.server_close()


def main():
    init_db()
    if "--browser" in sys.argv or "--no-browser" in sys.argv:
        run_browser()
    else:
        run_window()


if __name__ == "__main__":
    main()
