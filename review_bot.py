#!/usr/bin/env python3
"""
Stage 7: human review over Telegram (plain Bot API via requests, no heavy libs).

  python review_bot.py whoami            # prints your chat id (message the bot first)
  python review_bot.py send  RUN_ID      # sends video + [Approve][Reject] buttons
  python review_bot.py notify TEXT       # send a plain alert message
  python review_bot.py check             # polls once, records decisions (cron friendly)
  python review_bot.py wait  RUN_ID [hours]   # blocks until decided; exit 0=approved 10=rejected 11=timeout
Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  (optional TELEGRAM_API_BASE for tests)
"""
import json, os, sys, time
import requests
import db

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
BASE = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org")
OFFSET_FILE = ".tg_offset"

def api(method, **kw):
    r = requests.post(f"{BASE}/bot{TOKEN}/{method}", timeout=120, **kw)
    data = r.json()
    if not data.get("ok"): sys.exit(f"Telegram error in {method}: {data}")
    return data["result"]

def caption(run):
    doc = json.loads(run["stories_json"])
    lines = [f"Run #{run['id']} - verify facts before approving:"]
    for i, s in enumerate(doc["stories"], 1):
        lines.append(f"{i}. {s['narration']} [{s['source']}]")
    return "\n".join(lines)[:1000]

def send(run_id):
    run = db.get_run(run_id)
    if not run: sys.exit("no such run")
    kb = {"inline_keyboard": [[{"text": "Approve", "callback_data": f"approve:{run_id}"},
                               {"text": "Reject",  "callback_data": f"reject:{run_id}"}]]}
    with open(run["video_path"], "rb") as f:
        msg = api("sendVideo", data={"chat_id": CHAT, "caption": caption(run),
                  "reply_markup": json.dumps(kb), "supports_streaming": "true"},
                  files={"video": f})
    db.set_status(run_id, "pending_review", tg_message_id=msg["message_id"])
    print(f"sent run {run_id} for review")

def read_offset():
    try: return int(open(OFFSET_FILE).read())
    except Exception: return 0

def poll_once(timeout=0):
    """Process button presses. Only the owner's chat id is trusted."""
    offset = read_offset()
    updates = api("getUpdates", data={"offset": offset, "timeout": timeout,
                                      "allowed_updates": json.dumps(["callback_query"])})
    for u in updates:
        offset = u["update_id"] + 1
        cq = u.get("callback_query")
        if not cq: continue
        if str(cq["message"]["chat"]["id"]) != CHAT:      # ignore strangers
            continue
        action, _, rid = cq["data"].partition(":")
        run = db.get_run(int(rid)) if rid.isdigit() else None
        if run and run["status"] == "pending_review" and action in ("approve", "reject"):
            status = "approved" if action == "approve" else "rejected"
            db.set_status(run["id"], status, decided_at=db.now())
            note = f"Run {run['id']} {status}"
        else:
            note = "Already handled"
        api("answerCallbackQuery", data={"callback_query_id": cq["id"], "text": note})
        api("editMessageReplyMarkup", data={"chat_id": CHAT, "message_id": cq["message"]["message_id"],
                                            "reply_markup": json.dumps({"inline_keyboard": []})})
        print(note)
    open(OFFSET_FILE, "w").write(str(offset))

def wait(run_id, hours=12):
    end = time.time() + hours * 3600
    while time.time() < end:
        poll_once(timeout=25)                 # long polling: cheap, near-instant
        status = db.get_run(run_id)["status"]
        if status == "approved": return 0
        if status == "rejected": return 10
    db.set_status(run_id, "expired", decided_at=db.now())
    return 11

def notify(text):
    """Plain Telegram message (used for failure / success alerts). Never raises."""
    if not (TOKEN and CHAT): return
    try: requests.post(f"{BASE}/bot{TOKEN}/sendMessage", data={"chat_id": CHAT, "text": text[:3500]}, timeout=30)
    except Exception: pass

def whoami():
    for u in api("getUpdates"):
        m = u.get("message")
        if m: print("chat id:", m["chat"]["id"], "from", m["chat"].get("first_name"))

if __name__ == "__main__":
    if not TOKEN: sys.exit(0 if (sys.argv[1:2] == ["notify"]) else "set TELEGRAM_BOT_TOKEN")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "whoami": whoami()
    elif cmd == "notify": notify(" ".join(sys.argv[2:]))
    elif cmd in ("send", "wait") and not CHAT: sys.exit("set TELEGRAM_CHAT_ID (run whoami)")
    elif cmd == "send": send(int(sys.argv[2]))
    elif cmd == "check": poll_once()
    elif cmd == "wait": sys.exit(wait(int(sys.argv[2]), float(sys.argv[3]) if len(sys.argv) > 3 else 12))
    else: sys.exit(__doc__)