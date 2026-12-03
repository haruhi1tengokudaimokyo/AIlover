"""Compare inference-time memory retrieval on a frozen stratified LongMemEval-S sample."""
import argparse
import ast
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import time

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend/evaluations/public-memory-20261202"
DATA_SHA = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
GRADER_SHA = "ecce9c4c79dc89d99534ac17b383a5cbb5b9f0c69ee98adaf0684742e3d95251"
READER = "Qwen/Qwen3-30B-A3B-Instruct-2507"
JUDGE = "deepseek-ai/DeepSeek-V3"
RERANKER = "BAAI/bge-reranker-v2-m3"
METHODS = ("recent", "bm25", "query_fusion", "rerank")
K = 10
CLIP = 1800


def write(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def split(rows, n):
    groups = defaultdict(list)
    for row in rows:
        cat = "abstention" if "_abs" in row["question_id"] else row["question_type"]
        groups[cat].append(row)
    selected, used = [], set()
    for cat in sorted(groups):
        ranked = sorted(groups[cat], key=lambda row: hashlib.sha256(
            ("public-memory-20261202|" + row["question_id"]).encode()).digest())
        take = []
        for row in ranked:
            family = row["question_id"].removesuffix("_abs")
            if family not in used:
                take.append(row)
                used.add(family)
                if len(take) == n:
                    break
        if len(take) != n:
            raise ValueError(f"Only {len(take)} rows for {cat}")
        selected.extend(take)
    return selected, {cat: len(group) for cat, group in groups.items()}


def rubric(path):
    # Read only string literals. No downloaded Python code is executed.
    if hashlib.sha256(path.read_bytes()).hexdigest() != GRADER_SHA:
        raise ValueError("Grading source differs from the pinned official script")
    found = {}
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        template = node.value
        if "Model Response: {}" not in template:
            continue
        if "unanswerable question" in template:
            cat = "abstention"
        elif "off-by-one" in template:
            cat = "temporal-reasoning"
        elif "previous information" in template:
            cat = "knowledge-update"
        elif "a rubric for desired" in template:
            cat = "single-session-preference"
        else:
            cat = "general"
        found[cat] = template
    assert len(found) == 5
    return found


def interactions(row):
    for session_id, date, session in zip(row["haystack_session_ids"], row["haystack_dates"],
                                         row["haystack_sessions"], strict=True):
        parts = []
        for turn in session:
            if turn["role"] == "user" and parts:
                yield session_id, date, parts
                parts = []
            parts.append(turn)
        if parts:
            yield session_id, date, parts


def documents(row):
    return [(sid, date, "\n".join(t["role"] + ": " + str(t["content"]) for t in turns))
            for sid, date, turns in interactions(row)]


def tokenize(text):
    return re.findall(r"[a-z0-9]+", text.lower())


class BM25:
    def __init__(self, docs):
        self.counts = [Counter(tokenize(d[2])) for d in docs]
        self.lengths = [sum(c.values()) for c in self.counts]
        self.avg = statistics.mean(self.lengths)
        df = Counter()
        for counts in self.counts:
            df.update(counts.keys())
        self.idf = {w: math.log1p((len(docs) - f + .5) / (f + .5)) for w, f in df.items()}

    def rank(self, query):
        words = set(tokenize(query))
        def score(i):
            counts = self.counts[i]
            norm = 1.2 * (.25 + .75 * self.lengths[i] / self.avg)
            return sum(self.idf[w] * counts[w] * 2.2 / (norm + counts[w])
                       for w in words if w in counts)
        return sorted(range(len(self.counts)), key=lambda i: (score(i), i), reverse=True)


def fused(first, second):
    values = Counter()
    for ranking in [first, second]:
        for pos, i in enumerate(ranking[:100], start=1):
            values[i] += 1 / (60 + pos)
    return sorted(values, key=lambda i: (values[i], i), reverse=True)


def session_diverse(ranking, docs):
    seen = set()
    selected = []
    for i in ranking:
        if docs[i][0] not in seen:
            selected.append(i)
            seen.add(docs[i][0])
            if len(selected) == K:
                break
    used = set(selected)
    return (selected + [i for i in ranking if i not in used])[:K]


class Provider:
    def __init__(self, key):
        self.http = httpx.Client(base_url="https://api.siliconflow.cn/v1/",
                                 headers={"Authorization": "Bearer " + key}, timeout=120)

    def request(self, endpoint, payload):
        start = time.monotonic()
        for attempt in range(10):
            try:
                result = self.http.post(endpoint, json=payload)
                if result.status_code in (408, 429) or result.status_code >= 500:
                    result.raise_for_status()
                if result.status_code >= 400:
                    raise ValueError(f"{payload['model']} returned {result.status_code}")
                data = result.json()
                return data, {"model": payload["model"], "seconds": round(time.monotonic()-start, 3),
                              "attempts": attempt + 1, "usage": data.get("usage", {}),
                              "meta": data.get("meta", {})}
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if attempt == 9:
                    raise
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                    # The provider enforces rolling token-per-minute limits on the shared deployment.
                    time.sleep(min(60, 12 * (attempt + 1)) + random.uniform(0, 4))
                else:
                    time.sleep(min(20, 2 ** attempt))

    def chat(self, model, prompt, limit):
        data, stat = self.request("chat/completions", dict(model=model, temperature=0, max_tokens=limit,
                                  messages=[{"role": "user", "content": prompt}]))
        answer = data["choices"][0]["message"]["content"].strip()
        if not answer:
            raise ValueError(f"{model} returned an empty response")
        return answer, stat


def run_case(row, api, templates, directory, methods):
    qid = row["question_id"]
    path = directory / (qid + ".json")
    result = json.loads(path.read_text("utf-8")) if path.exists() else {
        "id": qid, "stratum": "abstention" if "_abs" in qid else row["question_type"],
        "question": row["question"], "reference": row["answer"], "methods": {}, "aux": {}}
    docs = documents(row)
    bm25 = BM25(docs)
    base = bm25.rank(row["question"])
    for method in methods:
        rec = result["methods"].setdefault(method, {})
        if "correct" in rec:
            continue
        if "ranking" not in rec:
            if method == "recent":
                ranked = sorted(range(len(docs)), key=lambda i: (docs[i][1], i), reverse=True)
            elif method == "bm25":
                ranked = base
            elif method == "bm25_session_diversity":
                ranked = session_diverse(base, docs)
            elif method == "query_fusion":
                if "expansion" not in result["aux"]:
                    query, stat = api.chat(READER, "Rewrite this memory search question as a short list of "
                        "alternative English search phrases. Include synonyms and plausible first-person "
                        "diary phrasings. Do not answer the question or invent names or facts.\n\n"
                        + row["question"], 90)
                    result["aux"]["expansion"] = {"query": query, "stat": stat}
                    write(path, result)
                ranked = fused(base, bm25.rank(result["aux"]["expansion"]["query"]))
            else:
                pool = base[:40]
                data, stat = api.request("rerank", {"model": RERANKER, "query": row["question"],
                    "documents": [docs[i][1] + "\n" + docs[i][2][:CLIP] for i in pool],
                    "top_n": min(K, len(pool)), "return_documents": False})
                ranked = [pool[e["index"]] for e in data["results"]]
                result["aux"]["reranker"] = stat
            indices = ranked[:K]
            rec["ranking"] = indices
            gold = set(row["answer_session_ids"])
            if result["stratum"] != "abstention" and gold:
                hit = {docs[i][0] for i in indices} & gold
                rec.update(recall_all=(gold == hit), recall_any=bool(hit), session_recall=len(hit)/len(gold))
            write(path, result)
        if "answer" not in rec:
            evidence = "\n\n".join(docs[i][1] + "\n" + docs[i][2][:CLIP]
                                   for i in sorted(rec["ranking"], key=lambda i: (docs[i][1], i)))
            prompt = ("Answer the user's question using only the dated excerpts from their previous "
                      "conversations. Use the most recent applicable facts and personalize suggestions "
                      "when supported. If the information is insufficient, say so. Give a concise answer.\n\n"
                      + evidence + "\n\nToday: " + row["question_date"] + "\nQuestion: " + row["question"])
            rec["answer"], rec["reader"] = api.chat(READER, prompt, 200)
            write(path, result)
        key = result["stratum"]
        grading = templates.get(key, templates["general"]).format(row["question"], row["answer"], rec["answer"])
        label, stat = api.chat(JUDGE, grading, 10)
        cleaned = label.lower().strip(" .!\n")
        if cleaned not in ("yes", "no"):
            raise ValueError(f"Unexpected grader value {label!r}")
        rec.update(correct=cleaned == "yes", grade=label, judge=stat)
        write(path, result)
    return result


def summarize(results, methods):
    stats = {}
    for method in methods:
        rows = [r["methods"][method] for r in results]
        pairs = [(r["methods"]["bm25"]["correct"], rec["correct"]) for r, rec in zip(results, rows)]
        cats = sorted({r["stratum"] for r in results})
        recall = [rec for rec in rows if "recall_all" in rec]
        stats[method] = {
            "n": len(rows), "correct": sum(r["correct"] for r in rows),
            "per_stratum": {cat: sum(r["methods"][method]["correct"] for r in results if r["stratum"] == cat)
                            for cat in cats}, "gold_questions": len(recall),
            "recall_all": sum(r["recall_all"] for r in recall),
            "recall_any": sum(r["recall_any"] for r in recall),
            "wins_vs_bm25": sum(not a and b for a, b in pairs),
            "losses_vs_bm25": sum(a and not b for a,b in pairs)}
    cost = defaultdict(Counter)
    def add(stat):
        group = cost[stat["model"]]
        group["calls"] += 1
        group["attempts"] += stat["attempts"]
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            group[k] += stat["usage"].get(k, 0)
        if "billed_units" in stat.get("meta", {}):
            group["rerank_reported_input_tokens"] += stat["meta"]["billed_units"].get("input_tokens", 0)
    for row in results:
        for rec in row["methods"].values():
            add(rec["reader"])
            add(rec["judge"])
        if "expansion" in row["aux"]:
            add(row["aux"]["expansion"]["stat"])
        if "reranker" in row["aux"]:
            add(row["aux"]["reranker"])
    return {"scores": stats, "api_usage": cost}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--per-stratum", type=int, default=6)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--confirmation", action="store_true",
                        help="Compare BM25 vs session diversity on a disjoint balanced QA sample")
    args = parser.parse_args()
    path = args.output / "longmemeval_s_cleaned.json"
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != DATA_SHA:
            raise ValueError("LongMemEval-S bytes differ from pinned dataset")
    rows = json.loads(path.read_bytes())
    cases, populations = split(rows, args.per_stratum)
    methods = METHODS
    output = args.output
    if args.confirmation:
        original_families = {r["question_id"].removesuffix("_abs") for r in cases}
        unseen = [r for r in rows if r["question_id"].removesuffix("_abs") not in original_families]
        cases, _ = split(unseen, args.per_stratum)
        del unseen
        methods = ("bm25", "bm25_session_diversity")
        output = args.output / "confirmation"
    del rows
    directory = output / "cases"
    directory.mkdir(parents=True, exist_ok=True)
    templates = rubric(args.output / "official-evaluate_qa.py.txt")
    manifest = {"sha256": DATA_SHA, "per_stratum": args.per_stratum, "population": populations,
                "ids": [c["question_id"] for c in cases], "methods": methods, "k": K, "clip_chars_per_pair": CLIP,
                "reader": READER, "judge": JUDGE, "reranker": RERANKER}
    write(output / "manifest.json", manifest)
    load_dotenv(ROOT / "backend/.env")
    api = Provider(os.environ["SILICONFLOW_API_KEY"])
    print("Selected", len(cases), "from", sum(populations.values()), populations, flush=True)
    results, errors = [], {}
    with ThreadPoolExecutor(args.workers) as pool:
        tasks = {pool.submit(run_case, row, api, templates, directory, methods): row["question_id"] for row in cases}
        for task in as_completed(tasks):
            qid = tasks[task]
            try:
                results.append(task.result())
                print("Complete", len(results), "/", len(cases), qid, flush=True)
            except Exception as exc:
                errors[qid] = f"{type(exc).__name__}: {exc}"
                print(qid, errors[qid], flush=True)
    api.http.close()
    write(output / "errors.json", errors)
    if errors:
        raise SystemExit(f"Incomplete: {len(errors)} of {len(cases)} cases")
    report = summarize(results, methods)
    write(output / "scores.json", report)
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
