"""Zero-shot Chinese transfer of the two frozen English IFEval second-generation policies."""
import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import random
import sys
import threading

from public_rsi_ifeval import EVALS, MODEL, OUT as EN, ROOT, dump, generate, metrics, compare
from public_rsi_guarded import OUT as GUARDED

SRC = EVALS / "public-rsi-multi-if"
OUT = EVALS / "public-rsi-zh-20261202"
STAGES = ("direct","guard_fixed","guard_meta")
SOURCE_SHA = "6c588af031fe67b17c535b9ba0ccc14a1b9d77b4faf88c294f83aaa5a3000018"
SYSTEM = "You are a helpful assistant."
LOCK = threading.Lock()

def sample(protocol):
    omit = set(protocol["development"] + protocol["heldout"] + protocol["excluded_keys"])
    with (SRC/"dataset.csv").open(encoding="utf-8-sig",newline="") as stream:
        pool = [row for row in csv.DictReader(stream) if row["language"]=="Chinese"]
    pool = [r for r in pool if int(r["key"].split(":")[0]) not in omit]
    random.Random(20261203).shuffle(pool)
    seen = set()
    rows = []
    for row in pool:
        base = row["key"].split(":")[0]
        if base not in seen:
            rows.append(row)
            seen.add(base)
        if len(rows)==20:
            return rows
    raise RuntimeError("Insufficient distinct Chinese source items")

def main():
    opts = argparse.ArgumentParser(__doc__)
    opts.add_argument("--mode",choices=("prepare","run","rescore"),default="run")
    opts.add_argument("--workers",type=int,default=12)
    args=opts.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    rows = sample(json.loads((EN/"protocol.json").read_text("utf-8")))
    if hashlib.sha256((SRC/"dataset.csv").read_bytes()).hexdigest() != SOURCE_SHA:
        raise ValueError("Multi-IF dataset checksum mismatch")
    protocol={"conversations":[r["key"] for r in rows],"seed":20261203,"turns":3,"primary":"third-turn strict prompt pass, guard_meta vs guard_fixed",
              "data_sha256":SOURCE_SHA,"data_revision":"0ab97ce0b45c7f57772e8ba2ac1616f4b00bd3aa",
              "checker_revision":"1cdb53ed18499ad729e0766e5d3099dd5344406f",
              "model":MODEL,"stages":list(STAGES),"independent_unit":"conversation",
              "history":"Each strategy receives its own previous final answers. All share identical first-turn drafts.",
              "transfer":"English schema-checked fixed-optimizer and meta-optimizer second-generation policies frozen before Chinese generation.",
              "amendment":"Before any Chinese requests, artifact inspection identified an example answer as an English revision policy. Both Chinese branches transfer their matched role-checked alternatives."}
    path=OUT/"protocol.json"
    if path.exists() and json.loads(path.read_text("utf-8")) != protocol:
        prior=json.loads(path.read_text("utf-8"))
        if (OUT/"responses.jsonl").exists() or prior["stages"]!=["direct","r2_fixed","r2_meta"]:
            raise ValueError("Protocol changed")
        dump(OUT/"protocol-before-type-check.json",prior)
    dump(path,protocol)
    if args.mode=="prepare":
        return
    sys.path.insert(0,str(EVALS/"public-rsi-multi-deps"))
    sys.path.insert(0,str(SRC))
    os.environ.setdefault("PYTHAINLP_DATA_DIR",str(SRC/"tokenizer_cache"))
    from metrics import gen_acc_strict
    from dotenv import dotenv_values
    secrets = os.getenv("SILICONFLOW_API_KEY") or dotenv_values(ROOT/"backend"/".env").get("SILICONFLOW_API_KEY")
    policies=json.loads((GUARDED/"policies.json").read_text("utf-8"))
    policy_hashes={s:hashlib.sha256(policies[s]["text"].encode()).hexdigest() for s in STAGES[1:]}
    policy_path=OUT/"frozen-policy-hashes.json"
    if policy_path.exists() and json.loads(policy_path.read_text("utf-8"))!=policy_hashes:
        raise ValueError("Frozen policy changed")
    dump(policy_path,policy_hashes)
    path=OUT/"responses.jsonl"
    cache = {(x["key"],x["turn"],x["stage"]):x for x in map(json.loads,path.read_text("utf-8").splitlines())} if path.exists() else {}
    def checked(row,t,answer):
        ids=json.loads(row[f"turn_{t}_instruction_id_list"])
        kwargs=[json.loads(x) for x in json.loads(row[f"turn_{t}_kwargs"])]
        return gen_acc_strict({"response":answer,"instruction_id_list":ids,"kwargs":kwargs})["follow_instruction_list"]
    def request(row,t,s,messages):
        k=(row["key"],t,s)
        if k not in cache:
            result = generate(secrets,messages)
            result.update({"key":k[0],"turn":t,"stage":s,"checks":checked(row,t,result["text"])})
            with LOCK,path.open("a",encoding="utf-8") as file:
                file.write(json.dumps(result,ensure_ascii=False)+"\n")
                cache[k]=result
        return cache[k]["text"]
    def run_dialogue(row):
        histories={s:[] for s in STAGES}
        for t in (1,2,3):
            user=json.loads(row[f"turn_{t}_prompt"])
            for s in STAGES:
                history=histories[s]
                history.append(user)
                if s=="direct":
                    answer=request(row,t,s,[{"role":"system","content":SYSTEM}]+history)
                else:
                    if t==1:
                        draft=cache[row["key"],1,"direct"]["text"]
                    else:
                        draft=request(row,t,s+"_draft",[{"role":"system","content":SYSTEM}]+history)
                    answer=request(row,t,s,[{"role":"system","content":"You revise a previous draft. "+policies[s]["text"]}]+history+[
                        {"role":"assistant","content":draft},{"role":"user","content":"请给出对我最近一次请求的最终回复，遵守此前仍然适用的要求。"}])
                history.append({"role":"assistant","content":answer})
    if args.mode=="run":
        if not secrets:
            raise RuntimeError("Missing SILICONFLOW_API_KEY")
        with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
            list(pool.map(run_dialogue,rows))
    by_key={r["key"]:r for r in rows}
    for (k,t,s),rec in cache.items():
        assert rec["checks"]==checked(by_key[k],t,rec["text"])
    report={"policy_hashes":policy_hashes,"model_requests":len(cache),
            "tokens":sum(x["usage"]["total_tokens"] for x in cache.values()),"by_turn":{}}
    for t in (1,2,3):
        current={(k,s):x for (k,tn,s),x in cache.items() if tn==t}
        report["by_turn"][t]={"metrics":{s:metrics(rows,s,current) for s in STAGES},
            "comparisons":{a+" vs "+b:compare(rows,a,b,current) for a,b in
                           (("guard_fixed","guard_meta"),("direct","guard_meta"),("direct","guard_fixed"))}}
    report["all_three_turns_pass"]={s:sum(all(all(cache[r["key"],t,s]["checks"]) for t in (1,2,3)) for r in rows) for s in STAGES}
    dump(OUT/"summary.json",report)
    print(json.dumps(report["by_turn"][3],indent=2))

if __name__=="__main__":
    main()
