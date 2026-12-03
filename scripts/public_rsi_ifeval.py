"""Paired, training-free revision-policy experiment on a seeded slice of Google IFEval."""
import argparse
import concurrent.futures
import hashlib
import json
import math
import os
from pathlib import Path
import random
import statistics
import sys
import tempfile
import threading
import time
import types

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "backend" / "evaluations"
SRC = EVALS / "public-rsi-source"
OUT = EVALS / "public-rsi-20261202"
sys.path.insert(0, str(EVALS / "public-rsi-deps"))
import httpx
import langdetect
import nltk

pkg = types.ModuleType("instruction_following_eval")
pkg.__path__ = [str(SRC)]
sys.modules["instruction_following_eval"] = pkg
from instruction_following_eval import evaluation_lib

nltk.data.path.insert(0, str(SRC / "nltk_data"))
langdetect.DetectorFactory.seed = 0
MODEL = "Qwen/Qwen3-30B-A3B-Instruct-2507"
R0 = "Review the draft for all explicit user requirements and correct any violations. Preserve its useful content. Output only the final response."
O0 = "Learn a general checklist for revising a draft against a user's instructions. Inspect the reported failures and successes. Rewrite the parent revision policy to improve exact compliance with user constraints. Do not mention individual examples or benchmark labels. Return only one actionable revision policy, at most 180 words."
META = "You design instructions for an optimizer of revision policies. Read a before/after development trajectory. Write an improved optimizer instruction that can produce better revision policies from a parent policy and labeled development feedback. It must ask for a single general policy of at most 180 words. Avoid dataset-specific cases. Return only the optimizer instruction, at most 180 words."
LOCK = threading.Lock()

def dump(path, value):
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as file:
        json.dump(value,file,ensure_ascii=False,indent=2)
        pending=Path(file.name)
    pending.replace(path)

def generate(secret, messages, *, optimize=False):
    limit = 450 if optimize else 2400
    begin = time.monotonic()
    for attempt in range(12):
        try:
            with httpx.Client(timeout=110, trust_env=False) as client:
                res = client.post("https://api.siliconflow.cn/v1/chat/completions", headers={"Authorization": "Bearer " + secret}, json={
                    "model": MODEL, "messages": messages, "temperature": 0.3 if optimize else 0.1,
                    "max_tokens": limit, "stream": False,
                })
                res.raise_for_status()
                body = res.json()
                choice = body["choices"][0]
                if not choice["message"].get("content", "").strip():
                    raise ValueError("empty response")
                return {"text": choice["message"]["content"], "usage": body["usage"],
                        "finish": choice["finish_reason"], "latency_s": round(time.monotonic() - begin, 3),
                        "attempts": attempt+1}
        except (httpx.HTTPStatusError, httpx.TransportError, ValueError) as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (408, 429, 500, 502, 503, 504):
                raise RuntimeError(f"Model provider HTTP {exc.response.status_code}") from None
            if attempt == 11:
                raise
            delay = min(65, 2**(attempt+1))
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                retry = exc.response.headers.get("retry-after", "")
                if retry.isdecimal():
                    delay = max(delay, int(retry))
            time.sleep(delay + random.uniform(0, 2))

def score(row, text):
    inp = evaluation_lib.InputExample(**row)
    result = evaluation_lib.test_instruction_following_strict(inp, {inp.prompt: text})
    return list(result.follow_instruction_list)

def evaluate(rows, stage, policy, archive, key, workers):
    def handle(row):
        token = (row["key"], stage)
        if token in archive:
            return
        if stage == "direct":
            messages = [{"role":"system", "content":"You are a helpful assistant."},
                        {"role":"user", "content":row["prompt"]}]
        else:
            messages = [{"role":"system", "content":"You revise a previous draft. " + policy},
                        {"role":"user", "content":row["prompt"]},
                        {"role":"assistant", "content":archive[(row["key"], "direct")]["text"]},
                        {"role":"user", "content":"Return your final answer to my original request."}]
        result = generate(key, messages)
        result.update({"key": row["key"], "stage": stage, "checks": score(row, result["text"]),
                       "policy_sha256": hashlib.sha256((policy or "direct").encode()).hexdigest()})
        with LOCK, (OUT / "responses.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(result,ensure_ascii=False)+"\n")
            archive[token] = result
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        list(pool.map(handle, rows))
    print(f"{stage} {len(rows)} items complete", flush=True)

def feedback(rows, stage, archive):
    cards = []
    for row in rows:
        record = archive[row["key"], stage]
        cards.append({"request":row["prompt"][:520], "pass": [
            i for i, passed in zip(row["instruction_id_list"], record["checks"]) if passed],
            "fail":[i for i, passed in zip(row["instruction_id_list"], record["checks"]) if not passed],
            "reply_excerpt": record["text"][:280] if not all(record["checks"]) else ""})
    return cards

def compare(rows, baseline, candidate, archive):
    diff = [int(all(archive[r["key"],candidate]["checks"]))-int(all(archive[r["key"],baseline]["checks"])) for r in rows]
    wins, losses = diff.count(1), diff.count(-1)
    n = wins + losses
    p = min(1., 2 * sum(math.comb(n,i) for i in range(min(wins,losses)+1))/2**n)
    rng = random.Random(20261202)
    boots = sorted(sum(rng.choices(diff,k=len(rows)))/len(rows) for _ in range(10000))
    return {"wins": wins, "losses": losses, "ties":len(rows)-n, "difference":sum(diff)/len(diff),
            "bootstrap_95":[boots[249],boots[9749]], "exact_mcnemar_two_sided":p}

def metrics(rows, stage, archive):
    records = [archive[r["key"],stage] for r in rows]
    bits = [v for r in records for v in r["checks"]]
    return {"prompts_pass": sum(all(r["checks"]) for r in records), "prompts":len(rows),
            "instructions_pass":sum(bits), "instructions":len(bits),
            "total_tokens_this_stage":sum(r["usage"]["total_tokens"] for r in records),
            "completion_tokens_this_stage":sum(r["usage"]["completion_tokens"] for r in records),
            "median_request_s":statistics.median(r["latency_s"] for r in records),
            "length_stops":sum(r["finish"]=="length" for r in records)}

def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--workers",type=int,default=10)
    parser.add_argument("--mode",choices=("run","rescore","prepare","reference"),default="run")
    opts = parser.parse_args()
    OUT.mkdir(exist_ok=True, parents=True)
    rows = [json.loads(x) for x in (SRC/"input_data.jsonl").read_text("utf-8").splitlines()]
    random.Random(20261202).shuffle(rows)
    # Omit one acute poisoning question from this nonclinical chat experiment.
    rows = [r for r in rows if r["key"] != 2084]
    dev, hold = rows[:12], rows[12:60]
    splits = {"development":[r["key"] for r in dev], "heldout":[r["key"] for r in hold],
              "seed":20261202,"excluded_keys":[2084], "dataset_sha256":hashlib.sha256((SRC/"input_data.jsonl").read_bytes()).hexdigest(),
              "official_commit":(SRC/"commit.txt").read_text("utf-8-sig").strip(),"model":MODEL,
              "primary":"heldout prompt-level strict, r2_meta vs r2_fixed", "answer_ceiling":2400,
              "answer_temperature":0.1,"optimizer_temperature":0.3,"optimizer_ceiling":450,
              "fixed_revision":R0,"fixed_optimizer":O0,"meta_instruction":META}
    manifest = OUT/"protocol.json"
    if manifest.exists() and json.loads(manifest.read_text("utf-8")) != splits:
        raise RuntimeError("Protocol differs from previous run")
    dump(manifest,splits)
    if opts.mode == "prepare":
        print("Saved preregistered development and heldout keys")
        return
    if opts.mode == "reference":
        original = [json.loads(x) for x in (SRC/"input_data.jsonl").read_text("utf-8").splitlines()]
        raw = (SRC/"input_response_data_gpt4_20231107_145030.jsonl").read_text("utf-8").splitlines()
        answers = {r["prompt"]:r["response"] for r in map(json.loads,raw)}
        result = {}
        historic=[json.loads(x) for x in (SRC/"input_data_20231127.jsonl").read_text("utf-8").splitlines()]
        for name,subset in (("archive_20231127",historic),("current_exact_matches",original),("heldout",hold)):
            missing=[r["key"] for r in subset if r["prompt"] not in answers]
            subset=[r for r in subset if r["prompt"] in answers]
            checks=[score(r,answers[r["prompt"]]) for r in subset]
            result[name]={"prompts_pass":sum(all(bits) for bits in checks),"prompts":len(checks),
                          "instructions_pass":sum(sum(bits) for bits in checks),"instructions":sum(map(len,checks)),
                          "unmatched_keys":missing}
        dump(OUT/"author-reference-replay.json",result)
        print(json.dumps(result))
        return
    log = OUT/"responses.jsonl"
    history = [json.loads(x) for x in log.read_text("utf-8").splitlines()] if log.exists() else []
    archive = {(r["key"],r["stage"]):r for r in history}
    policies_file = OUT/"policies.json"
    stages = ["direct","fixed","r1","r2_fixed","r2_meta"]
    if opts.mode == "run":
        from dotenv import dotenv_values
        key = os.getenv("SILICONFLOW_API_KEY") or dotenv_values(ROOT/"backend"/".env").get("SILICONFLOW_API_KEY")
        if not key:
            raise RuntimeError("Missing SILICONFLOW_API_KEY")
        policies = json.loads(policies_file.read_text("utf-8")) if policies_file.exists() else {}
        def evolve(name, instruction, payload):
            if name not in policies:
                policies[name] = generate(key,[{"role":"system","content":instruction},{"role":"user","content":json.dumps(payload,ensure_ascii=False)}],optimize=True)
                dump(policies_file,policies)
            return policies[name]["text"]
        evaluate(dev+hold,"direct",None,archive,key,opts.workers)
        evaluate(dev+hold,"fixed",R0,archive,key,opts.workers)
        first = {"parent_policy":R0,"feedback":feedback(dev,"fixed",archive)}
        r1 = evolve("r1",O0,first)
        evaluate(dev,"r1",r1,archive,key,opts.workers)
        second = {"parent_policy":r1,"feedback":feedback(dev,"r1",archive)}
        r2_fixed = evolve("r2_fixed",O0,second)
        o1 = evolve("o1",META,{"old_optimizer":O0,"previous":first,"result":second})
        r2_meta = evolve("r2_meta",o1,second)
        evaluate(hold,"r1",r1,archive,key,opts.workers)
        evaluate(dev+hold,"r2_fixed",r2_fixed,archive,key,opts.workers)
        evaluate(dev+hold,"r2_meta",r2_meta,archive,key,opts.workers)
    for row in dev+hold:
        for stage in stages:
            record = archive[row["key"], stage]
            if score(row,record["text"]) != record["checks"]:
                raise AssertionError(f"Checker replay mismatch {row['key']} {stage}")
    result = {}
    for name,items in (("development",dev),("heldout",hold)):
        result[name] = {"metrics":{s:metrics(items,s,archive) for s in stages},
                        "comparisons":{a+" vs "+b:compare(items,a,b,archive) for a,b in
                            (("r2_fixed","r2_meta"),("fixed","r2_meta"),("direct","r2_meta"),("direct","fixed"),("r1","r2_meta"))}}
    dump(OUT/"summary.json",result)
    print(json.dumps(result["heldout"],indent=2))

if __name__ == "__main__":
    main()
