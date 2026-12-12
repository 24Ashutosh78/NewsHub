#!/usr/bin/env python3
"""
Stage 8a: upload an APPROVED run to YouTube as a Short.
  python youtube_upload.py RUN_ID
Setup: Google Cloud project -> enable "YouTube Data API v3" -> OAuth consent screen ->
       OAuth client ID type "Desktop app" -> download JSON as client_secret.json (this folder).
First run opens a browser to log in; a refresh token is saved in token.json (keep it private).
Env: YT_PRIVACY = private (default) | unlisted | public
"""
import os, sys, json
from pathlib import Path
import db

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

def get_service():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google.auth.exceptions import RefreshError
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    creds = None
    if Path("token.json").exists():
        creds = Credentials.from_authorized_user_file("token.json", SCOPES)
    if creds and not creds.valid and creds.refresh_token:
        try: creds.refresh(Request())
        except RefreshError: creds = None           # expired/revoked -> log in again
    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_secrets_file("client_secret.json", SCOPES)
        creds = flow.run_local_server(port=0)
    Path("token.json").write_text(creds.to_json())
    return build("youtube", "v3", credentials=creds)

def metadata(doc):
    date = doc.get("date", "")
    sources = sorted({s.strip() for st in doc["stories"] for s in st["source"].split(",")})
    lines = [f"Top 5 news stories - {date}", ""]
    lines += [f"{i}. {st['headline']}" for i, st in enumerate(doc["stories"], 1)]
    lines += ["", "Sources: " + ", ".join(sources),
              "Script and visuals are AI-assisted and reviewed by a human. Check the original sources for full reporting.",
              "", "#Shorts #News #TodayNews"]
    return dict(title=f"Top 5 News Today - {date} #Shorts"[:100], description="\n".join(lines)[:4900],
                tags=["news", "today news", "top 5 news", "shorts"])

def upload(run_id):
    run = db.get_run(run_id)
    if not run: sys.exit("no such run")
    if run["status"] != "approved": sys.exit(f"run is '{run['status']}', not approved")
    if run["yt_url"]: sys.exit(f"already uploaded: {run['yt_url']}")      # idempotency
    from googleapiclient.http import MediaFileUpload
    doc = json.loads(run["stories_json"]); m = metadata(doc)
    body = {"snippet": {**m, "categoryId": "25"},                          # 25 = News & Politics
            "status": {"privacyStatus": os.environ.get("YT_PRIVACY", "private"),
                       "selfDeclaredMadeForKids": False}}
    req = get_service().videos().insert(part="snippet,status", body=body,
            media_body=MediaFileUpload(run["video_path"], chunksize=-1, resumable=True))
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status: print(f"uploaded {int(status.progress() * 100)}%")
    url = f"https://youtube.com/shorts/{resp['id']}"
    db.set_status(run_id, "yt_uploaded", yt_url=url)
    print("YouTube:", url)
    return url

if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    upload(int(sys.argv[1]))