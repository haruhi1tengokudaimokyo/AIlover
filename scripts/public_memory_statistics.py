"""Recompute paired LongMemEval comparisons and token totals from the saved case logs."""
from collections import defaultdict
import json
import math
import random

from public_memory_eval import OUT, interactions, summarize, write


def comparison(records, candidate, base, measure):
    differences = defaultdict(list)
    wins = losses = 0
    for row in records:
        group = row.get("stratum", row.get("type"))
        delta = int(row["methods"][candidate][measure]) - int(row["methods"][base][measure])
        differences[group].append(delta)
        wins += delta > 0
        losses += delta < 0
    discordant = wins + losses
    p = min(1.0, 2 * sum(math.comb(discordant, j) for j in range(min(wins, losses) + 1)) / 2 ** discordant)
    rng = random.Random(20261202)
    sample = sorted(sum(sum(rng.choices(group, k=len(group))) for group in differences.values()) / len(records)
                    for _ in range(5000))
    return dict(n=len(records), win=wins, loss=losses, tie=len(records)-wins-losses,
                delta=(wins-losses)/len(records), stratified_ci95=[sample[124], sample[4874]],
                exact_mcnemar_p=p)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    all_results = {}
    groups = [("initial", OUT), ("confirmation", OUT / "confirmation")]
    parents = {qid for _, directory in groups for qid in read(directory / "manifest.json")["ids"]}
    raw = {r["question_id"]: r for r in read(OUT / "longmemeval_s_cleaned.json")
           if r["question_id"] in parents and "_abs" not in r["question_id"]}
    families = []
    second = read(OUT / "second-judge.json")
    for name, directory in groups:
        manifest = read(directory / "manifest.json")
        records = [read(directory / "cases" / (qid + ".json")) for qid in manifest["ids"]]
        families.append({r["id"].removesuffix("_abs") for r in records})
        methods = manifest["methods"]
        assert all(set(r["methods"]) == set(methods) for r in records)
        all_results[name] = summarize(records, methods)
        for m in methods:
            matched = []
            for r in records:
                if r["id"] not in raw:
                    continue
                gold = {i for i, (_, _, turns) in enumerate(interactions(raw[r["id"]]))
                        if any(t.get("has_answer") is True for t in turns)}
                assert gold
                matched.append(gold.issubset(r["methods"][m]["ranking"]))
            all_results[name]["scores"][m]["all_gold_pairs"] = sum(matched)
        all_results[name]["pairs"] = [
            dict(candidate=m, base=base, **comparison(records, m, base, "correct"))
            for base in ("bm25", "recent") if base in methods
            for m in methods if m != base and not (base == "bm25" and m == "recent")]
        second_records = [
            {"stratum": r["stratum"], "methods": {
                m: {"correct": second["/".join((name, r["id"], m))]["correct"]} for m in methods}}
            for r in records]
        all_results[name]["second_judge_pairs"] = [
            dict(candidate=m, base=base, **comparison(second_records, m, base, "correct"))
            for base in ("bm25", "recent") if base in methods
            for m in methods if m != base and not (base == "bm25" and m == "recent")]
    assert not families[0].intersection(families[1])
    retrieval = read(OUT / "full-retrieval-cases.json")
    all_results["retrieval_pairs"] = [
        dict(candidate=m, base="bm25", measure=measure, **comparison(retrieval, m, "bm25", measure))
        for measure in ("all", "evidence_all")
        for m in ("recent", "bm25_session_diversity", "bm25_next_pair")]
    write(OUT / "paired-statistics.json", all_results)


if __name__ == "__main__":
    main()
