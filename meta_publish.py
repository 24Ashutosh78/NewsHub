#!/usr/bin/env python3
"""
Stage 8: publish an APPROVED run to Instagram Reels + a Facebook Page (Meta Graph API).

  python meta_publish.py setup [--save]  # one-time: exchange token, list your Page + Instagram ids
  python meta_publish.py reset RUN_ID  # allow re-posting a run (after deleting wrong posts)
  python meta_publish.py RUN_ID [--dry-run]   # --dry-run: no public post; publish (safe to retry: each platform posts at most once)

Env (see README steps): META_PAGE_ID, META_PAGE_TOKEN, META_IG_USER_ID,
                        CLOUDINARY_CLOUD, CLOUDINARY_PRESET (unsigned upload preset)
Setup-only env:         META_APP_ID, META_APP_SECRET, META_USER_TOKEN
Instagram needs a PUBLIC video URL, so the file is first hosted on Cloudinary (free tier).
"""
import json, os, sys, time
from pathlib import Path
import requests
import db

GRAPH = os.environ.get("META_GRAPH_BASE", "https://graph.facebook.com/" + os.environ.get("META_GRAPH_VERSION", "v25.0"))
CLOUD = os.environ.get("CLOUDINARY_BASE", "https://api.cloudinary.com")
E = os.environ.get

def call(method, path, token=None, **kw):
    if token: kw["access_token"] = token
    r = requests.request(method, f"{GRAPH}/{path}", timeout=180,
                         **({"params": kw} if method == "GET" else {"data": kw}))
    try: j = r.json()
    except ValueError: raise RuntimeError(f"non-JSON reply: {r.text[:200]}")
    if "error" in j:
        raise RuntimeError(f"Graph error: {j['error'].get('message')} (code {j['error'].get('code')})")
    return j

def host_video(path, run_id=0):
    mb = os.path.getsize(path) / 1048576
    print(f"hosting video ({mb:.1f} MB)...")
    if mb > 90: raise RuntimeError(f"video is {mb:.0f} MB; Cloudinary free tier allows ~100 MB. Re-render (render.py caps bitrate).")
    last = None
    for attempt in range(1, 4):
        try:
            with open(path, "rb") as f:
                r = requests.post(f"{CLOUD}/v1_1/{E('CLOUDINARY_CLOUD')}/video/upload",
                                  data={"upload_preset": E("CLOUDINARY_PRESET"),
                                        "public_id": f"retro-news-run{run_id}-{int(time.time())}"},   # unique: never reuse an old asset
                                  files={"file": f}, timeout=300)
            j = r.json()
            if "secure_url" in j:
                size = os.path.getsize(path)
                if j.get("bytes") and abs(j["bytes"] - size) > max(2048, size * 0.02) and not E("META_SKIP_SIZE_CHECK"):
                    raise RuntimeError(f"Cloudinary returned a different file than uploaded ({j['bytes']} vs {size} bytes): "
                                       "stale or duplicate asset. Check the upload preset's overwrite / unique-filename settings.")
                return j["secure_url"]
            raise RuntimeError(f"Cloudinary error: {j.get('error', j)}")     # config problem: do not retry
        except requests.RequestException as ex:
            last = ex; print(f"  upload attempt {attempt}/3 failed: {ex.__class__.__name__}")
            time.sleep(float(E("META_RETRY_SLEEP", "3")) * attempt)
    raise RuntimeError(f"could not reach Cloudinary after 3 tries ({last.__class__.__name__}). Try another network "
                       "(phone hotspot), pause antivirus HTTPS scanning, or check a proxy/VPN.")

def build_caption(doc):
    srcs = sorted({s.strip() for st in doc["stories"] for s in st["source"].split(",")})
    lines = [f"Top 5 news - {doc.get('date', '')}", ""]
    lines += [f"{i}. {st['headline']}" for i, st in enumerate(doc["stories"], 1)]
    lines += ["", "Sources: " + ", ".join(srcs),
              "AI-assisted script and voice, reviewed by a human.",
              "", "#news #todaynews #top5 #shorts #reels"]
    return "\n".join(lines)[:2000]

def post_instagram(url, caption, dry=False):
    tok, ig = E("META_PAGE_TOKEN"), E("META_IG_USER_ID")
    cid = call("POST", f"{ig}/media", tok, media_type="REELS", video_url=url,
               caption=caption, share_to_feed="true")["id"]
    for _ in range(60):                                    # Instagram downloads + processes the video
        st = call("GET", cid, tok, fields="status_code")["status_code"]
        if st == "FINISHED": break
        if st in ("ERROR", "EXPIRED"): raise RuntimeError(f"Instagram processing {st}")
        time.sleep(float(E("META_POLL_SECONDS", "5")))
    else: raise RuntimeError("Instagram processing timed out")
    if dry: return f"container {cid} processed OK (not published)"
    return call("POST", f"{ig}/media_publish", tok, creation_id=cid)["id"]

def post_facebook(url, caption, dry=False):
    extra = {"published": "false"} if dry else {}      # unpublished = visible to Page admins only
    return call("POST", f"{E('META_PAGE_ID')}/videos", E("META_PAGE_TOKEN"),
                file_url=url, description=caption, **extra)["id"]

def publish(run_id, dry=False):
    run = db.get_run(run_id)
    if not run: sys.exit("no such run")
    if not dry and run["status"] not in ("approved", "published"): sys.exit(f"run is '{run['status']}', not approved")
    caption = build_caption(json.loads(run["stories_json"]))
    url = run["video_url"]
    if not url:
        url = host_video(run["video_path"], run_id); db.set_status(run_id, run["status"], video_url=url)
    ok = True
    for name, col, fn in (("Instagram", "ig_id", post_instagram), ("Facebook", "fb_id", post_facebook)):
        if not dry and db.get_run(run_id)[col]: print(f"{name}: already posted"); continue   # idempotency
        try:
            pid = fn(url, caption, dry)
            if dry: print(f"{name}: DRY RUN ok - {pid}"); continue
            db.set_status(run_id, db.get_run(run_id)["status"], **{col: pid})
            print(f"{name}: posted ({pid})")
        except Exception as e:
            ok = False; print(f"{name}: FAILED - {e}")
    if ok and not dry: db.set_status(run_id, "published")
    sys.exit(0 if ok else 1)

def update_env(values, path=".env"):
    """Insert or replace KEY=value lines in .env, leaving the rest untouched."""
    f = Path(path)
    lines = f.read_text(encoding="utf-8-sig").splitlines() if f.exists() else []
    for k, v in values.items():
        for i, l in enumerate(lines):
            if l.strip().removeprefix("export ").split("=", 1)[0].strip() == k:
                lines[i] = f"{k}={v}"; break
        else: lines.append(f"{k}={v}")
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")

def reset(run_id):
    """Forget what was posted for a run so it can be published again (delete the old posts by hand first)."""
    db.set_status(run_id, "approved", ig_id=None, fb_id=None, video_url=None)
    print(f"run {run_id} reset to 'approved'. Delete the wrongly posted video on Facebook and Instagram first, "
          f"then run: python meta_publish.py {run_id}")

def setup(save=False):
    app, secret, short = E("META_APP_ID"), E("META_APP_SECRET"), E("META_USER_TOKEN")
    if not (app and secret and short): sys.exit("set META_APP_ID, META_APP_SECRET, META_USER_TOKEN first")
    for k in ("META_APP_ID", "META_APP_SECRET", "META_USER_TOKEN"):
        src = ".env" if k in db.ENV_FROM_FILE else "shell environment variable"
        shown = f"...{os.environ[k][-6:]}" if k != "META_APP_ID" else os.environ[k]
        print(f"{k}: {shown}  (from {src})")
    if db.ENV_CONFLICTS:
        print("WARNING: these shell variables differ from .env and OVERRIDE it:", ", ".join(db.ENV_CONFLICTS),
              "\n  -> fix with:  Remove-Item Env:NAME   (PowerShell), then run again\n")
    ll = call("GET", "oauth/access_token", grant_type="fb_exchange_token", client_id=app,
              client_secret=secret, fb_exchange_token=short)["access_token"]
    fields = "id,name,access_token,instagram_business_account,connected_instagram_account"
    pages = call("GET", "me/accounts", ll, fields=fields)["data"]

    if not pages:      # /me/accounts is often empty for Business Portfolio Pages; use the token's own grants
        ids = [E("META_PAGE_ID")] if E("META_PAGE_ID") else []
        try:
            info = call("GET", "debug_token", f"{app}|{secret}", input_token=ll)["data"]
            for g in info.get("granular_scopes", []):
                print(f"  {g['scope']}: granted for {len(g.get('target_ids', []))} Page/account(s)")
                if g["scope"] in ("pages_show_list", "pages_manage_posts", "pages_read_engagement"):
                    ids += [i for i in g.get("target_ids", []) if i not in ids]
        except RuntimeError as e: print("  (debug_token failed:", e, ")")
        for pid in ids:
            try:
                pg = call("GET", pid, ll, fields=fields)
                if pg.get("access_token") and pg["id"] not in [p["id"] for p in pages]: pages.append(pg)
            except RuntimeError as e: print(f"  lookup of {pid} failed: {e}")
        if pages: print("(Page found through the token's grants because /me/accounts was empty)")

    if not pages:
        perms = call("GET", "me/permissions", ll)["data"]
        granted = {x["permission"] for x in perms if x["status"] == "granted"}
        need = {"pages_show_list", "pages_read_engagement", "pages_manage_posts",
                "instagram_basic", "instagram_content_publish"}
        print("Token is valid but no Page could be read.")
        print("  permissions granted:", ", ".join(sorted(granted)) or "none")
        if need - granted: print("  MISSING:", ", ".join(sorted(need - granted)))
        print("  Check: you are admin / have full control of the Page, and if it is in a Business Portfolio,")
        print("  add business_management and give your profile access to the Page in Business Settings.")
        sys.exit(1)

    for p in pages:
        ig = ((p.get("instagram_business_account") or p.get("connected_instagram_account") or {})
              .get("id", "NOT LINKED"))
        print(f"\nPage: {p['name']}\n  META_PAGE_ID={p['id']}\n  META_IG_USER_ID={ig}"
              f"\n  META_PAGE_TOKEN=...{p['access_token'][-6:]}  (hidden)")
        if ig == "NOT LINKED":
            print("  Instagram not linked to this Page: connect a Professional (Creator/Business) account to it,"
                  "\n  and make sure the token has instagram_basic, then run setup again.")
    if save:
        p = pages[0]
        ig = (p.get("instagram_business_account") or p.get("connected_instagram_account") or {}).get("id", "")
        update_env({"META_PAGE_ID": p["id"], "META_IG_USER_ID": ig, "META_PAGE_TOKEN": p["access_token"]})
        print(f"\nSaved to .env for Page '{p['name']}'. Close any shell variables with the same names "
              f"(Remove-Item Env:META_PAGE_TOKEN) so .env is used.")
    else:
        print("\nRun again with --save to write these into .env (the token is never printed).")

if __name__ == "__main__":
    a = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        setup(save="--save" in sys.argv) if a == "setup" else reset(int(sys.argv[2])) if a == "reset" and len(sys.argv) > 2 else publish(int(a), dry="--dry-run" in sys.argv) if a.isdigit() else sys.exit(__doc__)
    except (RuntimeError, requests.RequestException) as e:
        msg = str(e)
        print(f"\n{msg}")
        if "code 190" in msg:
            print("-> The access token is expired or was invalidated (for example after removing the app "
                  "from Facebook Business Integrations).\n   Generate a new token in Graph API Explorer "
                  "and update META_USER_TOKEN (setup) or META_PAGE_TOKEN (publishing).")
        sys.exit(1)
