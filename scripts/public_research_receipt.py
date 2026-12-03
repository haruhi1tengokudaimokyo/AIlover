"""Reconcile retained December research records and fingerprint the primary result files."""
from hashlib import sha256
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "backend/evaluations"
DOCS = ROOT / "docs/evaluation"


def load(path):
    return json.loads(path.read_text("utf-8"))


def lines(path):
    return [json.loads(x) for x in path.read_text("utf-8").splitlines()]


def main():
    groups = {}
    def record(name,calls,tokens,paths,**notes):
        groups[name] = {"successful_api_responses":calls,"reported_chat_tokens":tokens,
                        "local_result_files":{str(p.relative_to(EVAL).as_posix()):sha256(p.read_bytes()).hexdigest()
                                              for p in paths},**notes}
    usr = EVAL/"public-usr-20261202/report.json"
    row = load(usr)
    assert row["completed_votes"]==480
    record("USR",row["completed_votes"],row["tokens"],[usr])
    dialogue = EVAL/"public-dialogue-20261202"
    mc = lines(dialogue/"calls-v2.jsonl")
    ratings = lines(dialogue/"character-calls.jsonl")
    assert len(mc)==600 and len(ratings)==288
    record("C3-D, RoleEval, CharacterEval",len(mc)+len(ratings),sum(x["tokens"] for x in mc+ratings),
           [dialogue/"results-both.json",dialogue/"character-results.json"],
           excluded_superseded_pilot_responses=len(lines(dialogue/"calls.jsonl")))
    dub = EVAL/"public-douban-20261202"
    reports = [dub/"report.json",dub/"replication.json"]
    original,replica = [lines(dub/load(p)["run"]/"events.jsonl") for p in reports]
    assert len(original)==480 and len(replica)==384
    usable = [r for r in original+replica if "failure" not in r]
    total = sum(r["usage"]["total_tokens"] if r["arm"]=="draft"
                else sum(u["tokens"]["total_tokens"] for u in r["usage"]) for r in usable)
    record("Douban character drafts and two selectors",len(usable),total,reports,
           provider_blocked_outcomes=len(original+replica)-len(usable))
    evo = EVAL/"public-douban-evolution-20261202/report.json"
    r = load(evo)
    assert r["n_dev"]==24 and r["n_holdout"]==72
    record("Douban fixed and evolving optimizers",r["total_calls"],r["total_tokens"],[evo])
    mem = EVAL/"public-memory-20261202"
    mpath = mem/"paired-statistics.json"
    stats = load(mpath)
    uses = [u for part in ("initial","confirmation") for u in stats[part]["api_usage"].values()]
    second = mem/"second-judge-scores.json"
    j = load(second)
    record("LongMemEval-S",sum(x["calls"] for x in uses)+j["n"],
           sum(x["total_tokens"] for x in uses)+j["tokens"]["total_tokens"],
           [mpath,second,mem/"full-retrieval.json"],
           reranker_input_tokens_separate=sum(x.get("rerank_reported_input_tokens",0) for x in uses))
    en,guarded,zh = [EVAL/k for k in ("public-rsi-20261202","public-rsi-guarded-20261202","public-rsi-zh-20261202")]
    stage_rows = [r for p in (en,guarded,zh) for r in lines(p/"responses.jsonl")]
    proposals = list(load(en/"policies.json").values())
    for obj in load(guarded/"policies.json").values():
        proposals.extend([obj["accepted"],*obj["rejected"]])
    record("IFEval and Chinese Multi-IF",len(stage_rows)+len(proposals),
           sum(r["usage"]["total_tokens"] for r in stage_rows+proposals),
           [en/"summary.json",guarded/"summary.json",zh/"summary.json",
            EVAL/"public-rsi-format-20261202/summary.json",en/"author-reference-replay.json"])
    result = {"date":"2026-12-02","groups":groups,
              "successful_api_responses":sum(g["successful_api_responses"] for g in groups.values()),
              "reported_chat_tokens":sum(g["reported_chat_tokens"] for g in groups.values()),
              "counting":"Retained successful study API responses, including rerank and completed policy proposals. "
                         "Pilot, connectivity checks, blocked responses and unsaved network retries are excluded."}
    (DOCS/"NO_TRAINING_CHAT_RECEIPT_20261202.json").write_text(
        json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(result["successful_api_responses"],result["reported_chat_tokens"])


if __name__=="__main__":
    main()
