"""Matched prompt evolution from aggregated development-check failures with typed artifacts."""
import argparse
import collections
import json
import os
import re

from dotenv import dotenv_values
import public_rsi_ifeval as base

EN = base.OUT
OUT = base.EVALS / "public-rsi-guarded-20261202"
KEYS = ("guard_fixed", "guard_meta")
DESIGN = ("Write an optimizer instruction for a separate policy designer. It will receive a previous revision policy and a count of "
          "explicit instruction types that passed or failed in development. Tell the designer how to synthesize, prioritize and verify "
          "a better revision policy for another editor. Address the designer directly. Do not perform the editor's job or answer example tasks.")

def counts(rows,stage,archive):
    outcomes = collections.defaultdict(lambda:{"pass":0,"fail":0})
    for row in rows:
        for instruction,checked in zip(row["instruction_id_list"],archive[row["key"],stage]["checks"]):
            outcomes[instruction]["pass" if checked else "fail"]+=1
    return dict(outcomes)

def typed(name,kind,instruction,payload,cache,key):
    if name in cache:
        return cache[name]["text"]
    history=[]
    for _ in range(4):
        system = ("You are writing a reusable instruction for an experiment, not answering any dataset task. "
                  "Return only JSON with exactly two string fields 'kind' and 'instruction'. "
                  f"The kind must be '{kind}'. The instruction should be in English, 25 to 180 words. "+instruction)
        if history:
            system += " The previous candidate failed this artifact check: "+history[-1]["error"]+". Produce a corrected candidate."
        rec=base.generate(key,[{"role":"system","content":system},{"role":"user","content":json.dumps(payload)}],optimize=True)
        try:
            raw=rec["text"].strip()
            if raw.startswith("```"):
                raw=re.sub(r"^```(?:json)?\s*|\s*```$","",raw)
            obj=json.loads(raw)
            if set(obj)!={"kind","instruction"} or obj["kind"]!=kind:
                raise ValueError("check kind and fields")
            t=obj["instruction"].strip()
            if not 25<=len(t.split())<=180 or any(c in t for c in "{}") or t.startswith("["):
                raise ValueError("instruction must be 25 to 180 words of prose")
            if kind=="optimizer" and not re.search(r"polic|revis(?:er|ion)|designer",t,re.I):
                raise ValueError("optimizer must explicitly address how to design a revision policy")
            if kind=="revision" and not re.search(r"draft|response|answer|reply",t,re.I):
                raise ValueError("editor must explicitly describe how to revise the answer")
            forbidden = (payload.get("prior_optimizer",""),) if kind=="optimizer" else (payload.get("parent_policy",""),)
            if t.strip().casefold() in [x.strip().casefold() for x in forbidden]:
                raise ValueError("candidate is identical to the parent")
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            history.append(dict(rec,error=str(exc)))
            continue
        cache[name]={"text":t,"accepted":rec,"rejected":history}
        base.dump(OUT/"policies.json",cache)
        return t
    base.dump(OUT/(name+"-rejected.json"),history)
    raise RuntimeError("No valid "+kind+" after four proposals")

def main():
    parser=argparse.ArgumentParser(__doc__)
    parser.add_argument("--mode",choices=("evolve","run","rescore"),default="run")
    parser.add_argument("--workers",type=int,default=4)
    args=parser.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    en_protocol=json.loads((EN/"protocol.json").read_text("utf-8"))
    rows={r["key"]:r for r in map(json.loads,(base.SRC/"input_data.jsonl").read_text("utf-8").splitlines())}
    dev=[rows[k] for k in en_protocol["development"]]
    held=[rows[k] for k in en_protocol["heldout"]]
    original={ (x["key"],x["stage"]):x for x in map(json.loads,(EN/"responses.jsonl").read_text("utf-8").splitlines())}
    archive=dict(original)
    log=OUT/"responses.jsonl"
    if log.exists():
        archive.update({(x["key"],x["stage"]):x for x in map(json.loads,log.read_text("utf-8").splitlines())})
    base.dump(OUT/"protocol.json",{"development_ids":en_protocol["development"],"heldout_ids":en_protocol["heldout"],
        "trigger":"Artifact review found identical G1, fixed G2 and O1 text, then an example-specific JSON response instead of a policy.",
        "analysis":"Added exploratory comparison before seeing any heldout aggregate scores. Same English holdout as the original experiment.",
        "primary":"prompt strict guard_meta vs guard_fixed","matched":"same parent, failure counts, typed wrapper, checker, model, answer ceiling, shared drafts",
        "role_check":"JSON schema, prose length, explicit role nouns, exact parent duplicate rejection; max four attempts without evaluation-based selection",
        "optimizer_instruction":DESIGN})
    path=OUT/"policies.json"
    cache=json.loads(path.read_text("utf-8")) if path.exists() else {}
    if args.mode in ("evolve","run"):
        key=os.getenv("SILICONFLOW_API_KEY") or dotenv_values(base.ROOT/"backend"/".env").get("SILICONFLOW_API_KEY")
        r1=json.loads((EN/"policies.json").read_text("utf-8"))["r1"]["text"]
        feedback={"parent_policy":r1,"development_check_counts":counts(dev,"r1",archive)}
        old={"prior_optimizer":base.O0,"prior_policy":base.R0,"prior_outcomes":counts(dev,"fixed",archive),
             "generated_policy":r1,"new_outcomes":feedback["development_check_counts"]}
        typed("guard_fixed","revision",base.O0,feedback,cache,key)
        optimizer=typed("optimizer","optimizer",DESIGN,old,cache,key)
        typed("guard_meta","revision",optimizer,feedback,cache,key)
        if args.mode=="evolve":
            return
        base.OUT=OUT
        for stage in KEYS:
            base.evaluate(dev+held,stage,cache[stage]["text"],archive,key,args.workers)
    for r in dev+held:
        for s in KEYS:
            assert base.score(r,archive[r["key"],s]["text"])==archive[r["key"],s]["checks"]
    # The original comparison may finish its reference branches during this run.
    for record in map(json.loads,(EN/"responses.jsonl").read_text("utf-8").splitlines()):
        archive[record["key"],record["stage"]]=record
    report={}
    for name,items in (("development",dev),("heldout",held)):
        report[name]={"metrics":{s:base.metrics(items,s,archive) for s in KEYS},"paired":{
            a+" vs "+b:base.compare(items,a,b,archive) for a,b in
            (("guard_fixed","guard_meta"),("direct","guard_meta"),("fixed","guard_meta"),("r1","guard_meta"))}}
    base.dump(OUT/"summary.json",report)
    print(json.dumps(report["heldout"],indent=2))

if __name__=="__main__":
    main()
