"""SQLite state for the pipeline: one row per daily run. Survives restarts."""
import json, os, sqlite3
from pathlib import Path

ENV_FROM_FILE, ENV_CONFLICTS = set(), []   # which keys came from .env / were overridden by the shell

def _load_env(path=".env"):
    """Load KEY=value lines from .env (real environment variables win)."""
    f = Path(path)
    if not f.exists(): return
    for line in f.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        v = v.strip().strip('"').strip("'")
        if k in os.environ and os.environ[k] != v: ENV_CONFLICTS.append(k)
        elif k not in os.environ: ENV_FROM_FILE.add(k)
        os.environ.setdefault(k, v)
_load_env()
from datetime import datetime, timedelta, timezone

DB_PATH = os.environ.get("NEWS_DB", "news.db")
# status flow: generated -> pending_review -> approved | rejected | expired -> published | failed

def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS runs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, status TEXT,
        video_path TEXT, stories_json TEXT, tg_message_id INTEGER,
        decided_at TEXT, yt_url TEXT, ig_id TEXT)""")
    for col in ("fb_id TEXT", "video_url TEXT"):          # migrations for older databases
        try: c.execute(f"ALTER TABLE runs ADD COLUMN {col}")
        except sqlite3.OperationalError: pass
    c.commit()
    return c

def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")

def create_run(video_path, stories_doc):
    with conn() as c:
        cur = c.execute("INSERT INTO runs(created_at,status,video_path,stories_json) VALUES(?,?,?,?)",
                        (now(), "generated", str(video_path), json.dumps(stories_doc, ensure_ascii=False)))
        return cur.lastrowid

def set_status(run_id, status, **extra):
    cols = ["status=?"] + [f"{k}=?" for k in extra]
    with conn() as c:
        c.execute(f"UPDATE runs SET {','.join(cols)} WHERE id=?", [status, *extra.values(), run_id])

def get_run(run_id):
    with conn() as c:
        return c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()

def pending_runs():
    with conn() as c:
        return c.execute("SELECT * FROM runs WHERE status='pending_review'").fetchall()

def recent_headlines(days=7):
    """Headlines (rewritten + original RSS titles) of runs not rejected - used to avoid repeats."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    out = []
    with conn() as c:
        rows = c.execute("SELECT stories_json FROM runs WHERE created_at>=? AND status NOT IN ('rejected','failed')",
                         (since,)).fetchall()
    for r in rows:
        for s in json.loads(r["stories_json"]).get("stories", []):
            out.append(s.get("headline", "")); out += s.get("orig_headlines", [])
    return [h for h in out if h]

def runs_today():
    """Real (non-demo) runs created since local midnight - used to avoid double runs in one day."""
    start = (datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
             .astimezone(timezone.utc).isoformat(timespec="seconds"))
    with conn() as c:
        rows = c.execute("SELECT id,status,stories_json FROM runs WHERE created_at>=? AND status!='failed'",
                         (start,)).fetchall()
    return [r for r in rows if not json.loads(r["stories_json"]).get("demo")]