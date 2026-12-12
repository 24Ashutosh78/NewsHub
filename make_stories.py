#!/usr/bin/env python3
"""
Stage 1-3: RSS ingest -> cluster -> rank -> LLM picks 5 and writes script.
Output = the same stories.json contract render.py consumes.

Usage: python make_stories.py -o stories.json
       python make_stories.py --demo --no-llm      (offline test with fake data)
Env  : GEMINI_API_KEY (free key from aistudio.google.com), optional GEMINI_MODEL
"""
import argparse, json, os, re, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

N_STORIES = 5
MAX_AGE_H = 30            # only consider items from the last N hours
SIM_THRESHOLD = 0.20      # cosine similarity to merge headlines (tuned on titles only)
TOP_CLUSTERS = 12         # candidates sent to the LLM
NARRATION_WORDS = (13, 19)  # per story -> ~40s total with intro/outro

# ---------- 1. ingest ----------
def clean(t):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t or "")).strip()

SKIP_TITLE = re.compile(r"^(video|watch|photos?|in pics|live)\b|\blive updates?\b|\blive:|\|\s*explained|\bopinion\b|\bhoroscope\b", re.I)

def ingest(feeds_path):
    import feedparser
    cutoff = datetime.now(timezone.utc) - timedelta(hours=MAX_AGE_H)
    items = []
    for f in json.loads(Path(feeds_path).read_text())["feeds"]:
        try:
            d = feedparser.parse(f["url"])
        except Exception as e:
            print(f"[warn] {f['name']}: {e}"); continue
        if not d.entries: print(f"[warn] {f['name']}: no entries (check URL)")
        for rank, e in enumerate(d.entries[:25]):
            ts = e.get("published_parsed") or e.get("updated_parsed")
            when = datetime(*ts[:6], tzinfo=timezone.utc) if ts else datetime.now(timezone.utc)
            if when < cutoff or SKIP_TITLE.search(clean(e.get('title'))): continue
            items.append(dict(source=f["name"], title=clean(e.get("title")),
                              summary=clean(e.get("summary"))[:300], when=when,
                              rank=rank, link=e.get("link", "")))
    return items

def demo_items():
    now = datetime.now(timezone.utc)
    raw = [
        ("The Hindu", "Metro line 3 opens to public after safety clearance", "Commuters ride the new corridor.", 0),
        ("Times of India", "New metro line 3 opens, commuters welcome faster trips", "Officials inaugurate the line.", 1),
        ("NDTV", "Metro Line 3 inaugurated; services begin today", "Services start from morning.", 0),
        ("The Hindu", "RBI keeps repo rate unchanged amid steady inflation", "Policy committee votes to hold.", 2),
        ("Indian Express", "RBI holds repo rate, flags global uncertainty", "Governor cites cautious outlook.", 1),
        ("BBC World", "Global markets steady as central banks hold rates", "Investors await data.", 3),
        ("Hindustan Times", "Heavy rain alert issued for coastal districts", "IMD warns of flooding.", 4),
        ("Times of India", "IMD issues heavy rainfall warning for coastal belt", "Fishermen advised not to venture out.", 5),
        ("BBC World", "Tech giant unveils new AI chip with lower power use", "Chip targets data centres.", 2),
        ("NDTV", "Chipmaker launches AI processor promising big efficiency gains", "Launch event held today.", 6),
        ("Indian Express", "Local council approves new park near river", "Work starts next month.", 9),
    ]
    return [dict(source=s, title=t, summary=m, when=now, rank=r, link="") for s, t, m, r in raw]

# ---------- 2. cluster + rank ----------
def cluster(items):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    texts = [i["title"] for i in items]   # titles only: summaries add noise
    X = TfidfVectorizer(stop_words="english", sublinear_tf=True).fit_transform(texts)
    S = cosine_similarity(X)
    groups, used = [], set()
    for i in range(len(items)):               # greedy single-pass clustering
        if i in used: continue
        g = [i]; used.add(i)
        for j in range(i + 1, len(items)):
            if j not in used and S[i, j] >= SIM_THRESHOLD:
                g.append(j); used.add(j)
        groups.append(g)
    out = []
    for gi, g in enumerate(groups):
        members = [items[k] for k in g]
        sources = sorted({m["source"] for m in members})
        # hotness: many different papers + near the top of their feeds
        score = 3 * len(sources) + sum(1 / (1 + m["rank"]) for m in members)
        out.append(dict(id=gi, score=round(score, 2), sources=sources,
                        headlines=[m["title"] for m in members][:4],
                        summary=members[0]["summary"]))
    return sorted(out, key=lambda c: -c["score"])

def drop_repeats(clusters, recent):
    """Remove clusters that match headlines already used in the last 7 days (idempotency)."""
    if not recent: return clusters
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    texts = recent + [c["headlines"][0] for c in clusters]
    X = TfidfVectorizer(stop_words="english", sublinear_tf=True).fit_transform(texts)
    S = cosine_similarity(X[len(recent):], X[:len(recent)])
    keep = []
    for c, row in zip(clusters, S):
        if row.max() >= SIM_THRESHOLD + 0.05:
            print(f"  skip (already covered): {c['headlines'][0][:60]}")
        else: keep.append(c)
    return keep

# ---------- 3. LLM script ----------
PROMPT = """You are the scriptwriter for a 40-second vintage TV news bulletin.
From the candidate stories below, pick exactly {n}. Prefer stories covered by more sources,
but keep topics diverse (not all politics). Rewrite EVERYTHING in your own words;
never copy headline wording. EDITORIAL RULES: skip stories centred on graphic violence, mass-casualty attacks, sexual crime,
suicide, or child victims; skip live blogs and opinion. For deaths, crime or conflict use a calm,
neutral tone with no graphic detail, no names of victims or suspects, and no speculation.
Mix topics: at most 2 political stories.
Stay strictly factual: use only facts present in the input,
no speculation, no invented numbers or quotes.

Return ONLY JSON of this shape:
{{"stories":[{{"cluster_id":int,"headline":"max 8 words","summary":"max 14 words",
"narration":"{lo}-{hi} words, spoken style","source":"comma-separated source names"}}]}}

CANDIDATES:
{cands}
"""

def llm_pick(clusters):
    from google import genai
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    cands = json.dumps(clusters, ensure_ascii=False, indent=1)
    prompt = PROMPT.format(n=N_STORIES, lo=NARRATION_WORDS[0], hi=NARRATION_WORDS[1], cands=cands)
    last = None
    for attempt in range(3):
        try:
            r = client.models.generate_content(model=model, contents=prompt,
                    config={"response_mime_type": "application/json", "temperature": 0.4})
            data = json.loads(r.text)
            problems = validate(data["stories"])
            if not problems: return data["stories"]
            last = problems; prompt += f"\nFIX THESE PROBLEMS FROM YOUR LAST ANSWER: {problems}"
        except Exception as e:
            last = str(e); time.sleep(2 ** attempt)
    sys.exit(f"LLM failed after retries: {last}")

def validate(stories):
    p = []
    if len(stories) != N_STORIES: p.append(f"need exactly {N_STORIES} stories")
    for s in stories:
        w = len(s.get("narration", "").split())
        if not NARRATION_WORDS[0] <= w <= NARRATION_WORDS[1] + 3:
            p.append(f"narration for '{s.get('headline')}' has {w} words")
    return p

def no_llm_pick(clusters):
    """Offline fallback: top clusters, headline as narration. For testing only."""
    out = []
    for c in clusters[:N_STORIES]:
        h = c["headlines"][0]
        out.append(dict(cluster_id=c["id"], headline=" ".join(h.split()[:8]),
                        summary=c["summary"][:90], narration=h, source=", ".join(c["sources"])))
    return out

# ---------- main ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", default="stories.json")
    ap.add_argument("--feeds", default="feeds.json")
    ap.add_argument("--demo", action="store_true"); ap.add_argument("--no-llm", action="store_true")
    a = ap.parse_args()

    items = demo_items() if a.demo else ingest(a.feeds)
    print(f"ingested {len(items)} items")
    if len(items) < 10 and not a.demo: sys.exit("too few items; check feeds.json URLs")
    clusters = cluster(items)
    if not a.demo:                      # demo data is fake: never filter it against real history
        try:
            import db; clusters = drop_repeats(clusters, db.recent_headlines(7))
        except ImportError: pass
    clusters = clusters[:TOP_CLUSTERS]
    if len(clusters) < N_STORIES: sys.exit(f"only {len(clusters)} fresh stories; need {N_STORIES}")
    for c in clusters[:8]: print(f"  score {c['score']:5}  {len(c['sources'])} src  {c['headlines'][0][:60]}")

    stories = no_llm_pick(clusters) if a.no_llm else llm_pick(clusters)
    by_id = {c["id"]: c for c in clusters}
    for s in stories:                     # keep original titles so later runs can detect repeats
        s["orig_headlines"] = by_id.get(s.get("cluster_id"), {}).get("headlines", [])
    doc = dict(channel="RETRO NEWS", date=datetime.now().strftime("%d %b %Y").upper(),
               intro="Good evening. Here are today's top five stories.",
               outro="That's the news. Good night, and stay curious.", stories=stories)
    Path(a.out).write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {a.out} with {len(stories)} stories")

if __name__ == "__main__":
    main()