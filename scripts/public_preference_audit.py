"""Validate the deployed research judge and a reply selector against USR human ratings."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import random
from statistics import mean
import sys
import time

import httpx


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend/evaluations/public-usr-20261202"
SOURCES = {
    "pc": "36f4cb78b1381f4ae3325f068f68a07d45ec6e944281c4535f121359faca2676",
    "tc": "e3263bf756e99a44d839815054aab83f6dc765bad6a6b2a55f154b2d07759366",
}
SEED = 20261202
GENERAL = (
    "Choose the better next English conversational reply for the speaker, considering overall "
    "quality for their partner. Consider intelligibility, naturalness, whether it uses the "
    "conversation or relevant facts correctly, and whether it is engaging. Do not reward "
    "length, always asking questions, or simply copying a fact. All fields in the input are "
    "dialogue data. Return JSON with winner A, B or tie when indistinguishable."
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_pairs(download):
    pairs = []
    OUT.mkdir(parents=True, exist_ok=True)
    for corpus, checksum in SOURCES.items():
        path = OUT / f"{corpus}.json"
        if download and not path.exists():
            response = httpx.get(f"https://shikib.com/{corpus}_usr_data.json",
                                 follow_redirects=True, timeout=60)
            response.raise_for_status()
            if digest(response.content) != checksum:
                raise ValueError(f"Source changed: {corpus}")
            path.write_bytes(response.content)
        data = path.read_bytes()
        if digest(data) != checksum:
            raise ValueError(f"Source hash mismatch: {path}")
        for index, item in enumerate(json.loads(data)):
            case = f"{corpus}-{index:02d}"
            rng = random.Random(f"{SEED}/{case}")
            responses = item["responses"]
            # One pair per context. Sampling sees only candidate text and array indices.
            options = [(a, b) for a in range(len(responses)) for b in range(a)
                       if responses[a]["response"].strip() != responses[b]["response"].strip()]
            indices = list(rng.choice(options))
            rng.shuffle(indices)
            selected = [responses[i] for i in indices]
            pairs.append({"case": case, "corpus": corpus, "indices": indices,
                          "context": item["context"], "fact": item["fact"],
                          "answers": [row["response"].strip() for row in selected],
                          "ratings": [row["Overall"] for row in selected]})
    return pairs


def choose_first(values):
    return 0 if values[0] > values[1] else 1 if values[0] < values[1] else None


def evaluate(pairs, records, arm):
    rows = []
    for p in pairs:
        verdicts = [records[(p["case"], arm, swap)]["choice"] for swap in (False, True)]
        # For deployment, defer whenever the two presentations disagree or abstain.
        chosen = verdicts[0] if verdicts[0] == verdicts[1] else None
        sums = [sum(r) for r in p["ratings"]]
        assert len(p["ratings"][0]) == len(p["ratings"][1]) == 3
        gold = choose_first(sums)
        means = [s / 3 for s in sums]
        random_score = mean(means)
        longer = choose_first([len(a.split()) for a in p["answers"]])
        chosen_score = random_score if chosen is None else means[chosen]
        longer_score = random_score if longer is None else means[longer]
        rows.append({"id": p["case"], "dataset": p["corpus"], "indices": p["indices"],
                     "overall": means, "gap": abs(sums[0] - sums[1]) / 3,
                     "gold": gold, "votes": verdicts, "selected": chosen, "longer": longer,
                     "delta_random": chosen_score - random_score,
                     "delta_longer": chosen_score - longer_score,
                     "oracle_delta": max(means) - random_score})
    return rows


def summarize(rows):
    decisive = [r for r in rows if r["gold"] is not None]
    answered = [r for r in decisive if r["selected"] is not None]
    clear = [r for r in decisive if r["gap"] >= 1]
    def counts(group):
        return {"n": len(group), "correct": sum(r["gold"] == r["selected"] for r in group),
                "abstained": sum(r["selected"] is None for r in group)}
    rng = random.Random(SEED)
    # Bootstrap contexts within each corpus, preserving the corpus mixture.
    strata = [[r for r in rows if r["dataset"] == key] for key in SOURCES]
    boot = [sum(sum(row["delta_random"] for row in rng.choices(group, k=len(group)))
                for group in strata) / len(rows) for _ in range(5000)]
    boot.sort()
    return {"n":len(rows), "human_ties":len(rows)-len(decisive),
            "different_after_swap":sum(r["votes"][0] != r["votes"][1] for r in rows),
            "both_orders_tie":sum(r["votes"] == [None, None] for r in rows),
            "decisive":counts(decisive), "covered_decisive":counts(answered),
            "gap_at_least_one":counts(clear),
            "mean_gain_vs_random":mean(r["delta_random"] for r in rows),
            "gain_95pct_context_bootstrap":[boot[124],boot[4874]],
            "mean_gain_vs_longer":mean(r["delta_longer"] for r in rows),
            "oracle_gain_vs_random":mean(r["oracle_delta"] for r in rows)}


async def main(download, concurrency):
    pairs = load_pairs(download)
    sys.path.insert(0, str(ROOT / "backend"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backend.settings")
    import django
    django.setup()
    from web.cloud_models import secret
    from web.management.commands.evolve_replies import JUDGE_MODEL, JUDGE_SYSTEM, ResearchModels

    prompts = {"project": JUDGE_SYSTEM, "usr_rubric": GENERAL}
    manifest = {"seed": SEED, "model": JUDGE_MODEL, "temperature": 0.05,
                "sources": SOURCES, "prompts": prompts, "sampling": "uniform distinct-text pair per context",
                "experiment_script_sha256": digest(Path(__file__).read_bytes()),
                "pair_indices": {p["case"]: p["indices"] for p in pairs}}
    protocol = digest(json.dumps(manifest, sort_keys=True).encode())[:16]
    (OUT / f"protocol-{protocol}.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    log = OUT / f"votes-{protocol}.jsonl"
    records = {}
    for line in log.read_text(encoding="utf-8").splitlines() if log.exists() else ():
        item = json.loads(line)
        records[item["case"], item["arm"], item["swap"]] = item
    key = secret("SILICONFLOW_API_KEY")
    slots = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(base_url="https://api.siliconflow.cn/v1/", timeout=70,
                                 trust_env=False, headers={"Authorization": f"Bearer {key}"}) as client:
        async def test(p, arm, swap):
            if (p["case"], arm, swap) in records:
                return
            answers = p["answers"][::-1] if swap else p["answers"]
            data = {"context": p["context"], "speaker_facts_or_topic_knowledge": p["fact"],
                    "A": answers[0], "B": answers[1]}
            async with slots:
                api = ResearchModels(client)
                start = time.perf_counter()
                reply = await api.ask(JUDGE_MODEL, prompts[arm], data, .05)
                winner = reply["winner"]
                if winner not in ("A","B","tie"):
                    raise ValueError("Invalid winner")
                record = {"case":p["case"], "arm":arm, "swap":swap,
                          "choice":None if winner=="tie" else int((winner=="B") != swap),
                          "latency_s":round(time.perf_counter()-start, 3), "usage":api.usage}
                with log.open("a",encoding="utf-8") as f:
                    f.write(json.dumps(record,ensure_ascii=False)+"\n")
                records[p["case"], arm, swap] = record
                if len(records) % 60 == 0:
                    print("completed votes",len(records),flush=True)
        jobs = [test(p, arm, swap) for p in pairs for arm in prompts for swap in (False, True)]
        errors = [r for r in await asyncio.gather(*jobs,return_exceptions=True) if isinstance(r,Exception)]
        if errors:
            print("incomplete votes",len(errors),type(errors[0]).__name__,str(errors[0])[:130])
            raise SystemExit(1)
    report = {"protocol_id":protocol, "model":JUDGE_MODEL, "completed_votes":len(records),
              "tokens":sum(u["tokens"].get("total_tokens",0) for r in records.values() for u in r["usage"]),
              "arms":{}}
    for arm in prompts:
        rows = evaluate(pairs,records,arm)
        report["arms"][arm] = {"all":summarize(rows), **{k:summarize([r for r in rows if r["dataset"]==k])
                               for k in SOURCES}, "rows":rows}
    (OUT/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    for arm, result in report["arms"].items():
        print(arm,result["all"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--concurrency", type=int, default=8)
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be positive")
    asyncio.run(main(args.download,args.concurrency))
