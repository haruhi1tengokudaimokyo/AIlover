"""Independent full-test retrieval diagnostic with the LongMemEval-S gold session labels."""
from collections import Counter, defaultdict
import hashlib
import json

from public_memory_eval import BM25, DATA_SHA, K, OUT, documents, interactions, session_diverse, write


def neighbors(ranking, docs):
    used = set()
    selected = []
    for i in ranking:
        for j in (i, i + 1):
            if j < len(docs) and docs[i][0] == docs[j][0] and j not in used:
                selected.append(j)
                used.add(j)
                if len(selected) == K:
                    return selected
    return selected


def main():
    path = OUT / "longmemeval_s_cleaned.json"
    with path.open("rb") as f:
        assert hashlib.file_digest(f, "sha256").hexdigest() == DATA_SHA
    data = json.loads(path.read_bytes())
    records = []
    all_metrics = defaultdict(lambda: defaultdict(Counter))
    for idx, row in enumerate(data):
        gold = set(row["answer_session_ids"])
        if "_abs" in row["question_id"] or not gold:
            continue
        docs = documents(row)
        lexical = BM25(docs).rank(row["question"])
        ranking = {
            "recent": sorted(range(len(docs)), key=lambda i: (docs[i][1], i), reverse=True)[:K],
            "bm25": lexical[:K], "bm25_session_diversity": session_diverse(lexical, docs),
            "bm25_next_pair": neighbors(lexical, docs)}
        # Only expose the gold markers to metric calculation, after retrieval is complete.
        evidence = {i for i, (_, _, turns) in enumerate(interactions(row))
                    if any(t.get("has_answer") is True for t in turns)}
        assert evidence
        rowstats = {}
        for method, ids in ranking.items():
            hits = gold & {docs[i][0] for i in ids}
            selected_evidence = evidence.intersection(ids)
            measures = dict(n=1, all=int(hits == gold), any=int(bool(hits)), recall=len(hits)/len(gold),
                            evidence_all=int(selected_evidence == evidence), evidence_any=int(bool(selected_evidence)),
                            evidence_recall=len(selected_evidence) / len(evidence))
            for cat in ("all", row["question_type"]):
                all_metrics[cat][method].update(measures)
            rowstats[method] = measures
        records.append({"id": row["question_id"], "type": row["question_type"], "methods": rowstats})
        if (idx + 1) % 100 == 0:
            print("Processed", idx + 1, "/", len(data), flush=True)
    write(OUT / "full-retrieval-cases.json", records)
    write(OUT / "full-retrieval.json", all_metrics)
    print(json.dumps(all_metrics["all"]), flush=True)


if __name__ == "__main__":
    main()
