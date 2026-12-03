"""Evaluate retrieval of saved Chinese notes with independently annotated CMRC answer spans."""
import argparse
from collections import Counter
from datetime import timedelta
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import random
import statistics
import sys
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend/evaluations/active-memory-public-20261202"
URL = ("https://raw.githubusercontent.com/ymcui/cmrc2018/"
       "c0eb1b6ba219847457e6af3180da722bbeb656af/squad-style-data/cmrc2018_dev.json")
SHA = "e9ff74231f05c230c6fa88b84441ee334d97234cbb610991cd94b82db00c7f1f"
SEED = 6089
PREFIX = "我以前保存的笔记里，"


def dataset(download):
    OUT.mkdir(exist_ok=True,parents=True)
    path = OUT/"cmrc2018_dev.json"
    if download and not path.exists():
        import httpx
        data = httpx.get(URL,follow_redirects=True,timeout=90)
        data.raise_for_status()
        if sha256(data.content).hexdigest()!=SHA:
            raise ValueError("Source changed")
        path.write_bytes(data.content)
    raw = path.read_bytes()
    if sha256(raw).hexdigest()!=SHA:
        raise ValueError("Incorrect CMRC source")
    paragraphs = [p for article in json.loads(raw)["data"] for p in article["paragraphs"]]
    chunks = []
    for p in paragraphs:
        for start in range(0,len(p["context"]),300):
            text = p["context"][start:start+360]
            chunks.append((p["id"],start,text))
            if start+360>=len(p["context"]):
                break
    random.Random(SEED).shuffle(chunks)
    tests = []
    for p in random.Random(SEED+1).sample(paragraphs,192):
        q = random.Random(f'{SEED}/{p["id"]}').choice(p["qas"])
        spans = [(a["answer_start"],a["answer_start"]+len(a["text"])) for a in q["answers"]
                 if a["text"] and p["context"][a["answer_start"]:a["answer_start"]+len(a["text"])]==a["text"]]
        tests.append((p["id"],q["id"],q["question"],spans))
    return chunks,tests


def old_order(friend,query):
    # These product rows are all active manual notes without a subject or name.
    # The previous production ordering then reduces exactly to update time.
    from web.models.friend import MemoryItem
    return list(MemoryItem.objects.filter(friend=friend,status="active")
                .order_by("-update_time","-pk").values_list("pk",flat=True)[:12])


def run(chunks,tests):
    import django
    django.setup()
    from django.contrib.auth.models import User
    from django.utils.timezone import now
    from web.documents.utils.evaluation_store import isolated_store
    from web.documents.utils.story_retriever import terms,GENERIC_TERMS
    from web.models.character import Character
    from web.models.friend import Friend,MemoryItem
    from web.models.user import UserProfile
    from web.views.friend.message.memory.structured import retrieve_memories
    with isolated_store():
        user = UserProfile.objects.create(user=User.objects.create_user(username="public-notes"))
        role = Character.objects.create(author=user,name="测试",slug="mugi",profile="评估")
        friend = Friend.objects.create(me=user,character=role)
        start = now()-timedelta(days=1)
        items = MemoryItem.objects.bulk_create([
            MemoryItem(friend=friend,kind="semantic",key=f"manual:benchmark:{i}",content={"text":text},
                       manual=True,update_time=start+timedelta(seconds=i)) for i,(_,_,text) in enumerate(chunks)])
        indexed = {r.pk:v for r,v in zip(items,chunks)}
        # A strong lexical reference can inspect every note. Its index exists only in this benchmark.
        postings = {}
        for pk,(_,_,text) in indexed.items():
            for t in terms(text)-GENERIC_TERMS:
                postings.setdefault(t,[]).append(pk)
        def global_overlap(query):
            scores = Counter()
            for t in sorted(terms(query)-GENERIC_TERMS):
                ids = postings.get(t,[])
                w = math.log((len(items)+1)/(len(ids)+1))
                for pk in ids:
                    scores[pk] += w
            return sorted(scores,key=lambda pk:(scores[pk],pk),reverse=True)[:12]
        rows = []
        missing = []
        for doc,qid,question,spans in tests:
            gold = {pk for pk,(pid,start,txt) in indexed.items() if pid==doc and
                    any(start<=a and b<=start+len(txt) for a,b in spans)}
            if not gold:
                missing.append(qid)
                continue
            for frame,query in (("original",question),("saved_note",PREFIX+question)):
                old = old_order(friend,query)
                with patch.dict(os.environ,{"MEMORY_RETRIEVAL_MODE":"recent"}):
                    default = [int(v["id"].split(":")[1]) for v in retrieve_memories(friend,query,k=12)]
                if default != old:
                    raise AssertionError("Default ranking diverges from the archived ranking of saved notes")
                with patch.dict(os.environ,{"MEMORY_RETRIEVAL_MODE":"lexical"}):
                    began = time.perf_counter()
                    new = [int(v["id"].split(":")[1]) for v in retrieve_memories(friend,query,k=12)]
                    elapsed = 1000*(time.perf_counter()-began)
                methods = {"previous":default,"product":new,"full_index":global_overlap(query)}
                positions = {m:next((i+1 for i,pk in enumerate(ids) if pk in gold),None)
                             for m,ids in methods.items()}
                rows.append({"id":qid,"frame":frame,"answer_chunk_rank":positions,"product_ms":elapsed})
    return rows,missing


def summarize(rows):
    by_frame = {}
    for frame in ("original","saved_note"):
        group = [r for r in rows if r["frame"]==frame]
        results = {}
        for method in ("previous","product","full_index"):
            ranks = [r["answer_chunk_rank"][method] or 99 for r in group]
            results[method] = {f"hit_at_{k}":sum(i<=k for i in ranks) for k in (1,3,12)}
        changes = [(int((r["answer_chunk_rank"]["product"] or 99)<=12)
                    -int((r["answer_chunk_rank"]["previous"] or 99)<=12)) for r in group]
        rng = random.Random(SEED)
        boot = sorted(statistics.mean(rng.choices(changes,k=len(changes))) for _ in range(4000))
        ms = sorted(r["product_ms"] for r in group)
        by_frame[frame] = {"n":len(group),"results":results,"improved":changes.count(1),
                           "regressed":changes.count(-1),"paired_delta_95":[boot[99],boot[3899]],
                           "product_median_ms":statistics.median(ms),"product_p95_ms":ms[math.ceil(.95*len(ms))-1]}
    return by_frame


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download",action="store_true")
    parser.add_argument("--prepare",action="store_true")
    args = parser.parse_args()
    chunks,tests=dataset(args.download)
    protocol={"url":URL,"sha256":SHA,"seed":SEED,"sample":len(tests),"chunks":len(chunks),
              "window_chars":360,"step_chars":300,"top_k":12,"primary":"saved_note: answer span recall@12",
              "frames":["original","saved_note"],"query_prefix":PREFIX,"question_ids":[q[1] for q in tests]}
    manifest=OUT/"cmrc-protocol.json"
    if manifest.exists() and json.loads(manifest.read_text("utf-8"))!=protocol:
        raise ValueError("CMRC protocol mismatch")
    manifest.write_text(json.dumps(protocol,ensure_ascii=False,indent=2),encoding="utf-8")
    if args.prepare:
        print("Frozen",len(tests),"question IDs;",len(chunks),"notes")
        sys.exit(0)
    sys.path.insert(0,str(ROOT/"backend"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE","backend.settings")
    rows,missing=run(chunks,tests)
    result={"protocol":protocol,"no_matching_official_span":missing,"groups":summarize(rows),"rows":rows}
    (OUT/"cmrc-results.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(result["groups"],flush=True)
