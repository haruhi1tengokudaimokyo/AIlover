"""Cross-check LongMemEval public-reference scores using a second grader family."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
import re

from dotenv import load_dotenv

from public_memory_eval import OUT, ROOT, Provider, rubric, write

MODEL = "Qwen/Qwen2.5-72B-Instruct-128K"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--available", action="store_true", help="Grade ready responses while generation continues")
    args = parser.parse_args()
    load_dotenv(ROOT / "backend/.env")
    api = Provider(os.environ["SILICONFLOW_API_KEY"])
    templates = rubric(OUT / "official-evaluate_qa.py.txt")
    path = OUT / "second-judge.json"
    labels = read(path) if path.exists() else {}
    work = {}
    expected = 0
    for group, directory in [("initial", OUT), ("confirmation", OUT / "confirmation")]:
        manifest = read(directory / "manifest.json")
        expected += len(manifest["methods"]) * len(manifest["ids"])
        for qid in manifest["ids"]:
            casepath = directory / "cases" / (qid + ".json")
            if not casepath.exists():
                continue
            row = read(casepath)
            for method, output in row["methods"].items():
                if "correct" not in output:
                    continue
                key = "/".join((group, qid, method))
                text = templates.get(row["stratum"], templates["general"]).format(row["question"],
                                                                                row["reference"], output["answer"])
                digest = hashlib.sha256(text.encode()).hexdigest()
                if labels.get(key, {}).get("prompt_sha256") == digest:
                    continue
                work[key] = (text, digest, output["correct"])
    def grade(item):
        text, digest, original = item
        answer, stat = api.chat(MODEL, text, 10)
        verdict = re.match(r"^\W*(yes|no)\b", answer.strip(), re.IGNORECASE)
        if not verdict:
            raise ValueError(f"Unexpected second judge output {answer!r}")
        return {"correct": verdict[1].lower() == "yes", "raw": answer, "original": original,
                "prompt_sha256": digest, "stat": stat}
    errors = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {pool.submit(grade, item): key for key, item in work.items()}
        for count, task in enumerate(as_completed(tasks), start=1):
            try:
                labels[tasks[task]] = task.result()
            except Exception as exc:
                errors[tasks[task]] = f"{type(exc).__name__}: {exc}"
                continue
            write(path, labels)
            if count % 20 == 0:
                print("Graded", count, "of", len(tasks), "(new)", flush=True)
    api.http.close()
    if errors:
        write(OUT / "second-judge-errors.json", errors)
        raise ValueError(f"{len(errors)} second judge calls failed")
    if not args.available and expected != len(labels):
        raise ValueError(f"Expected {expected} complete responses, found {len(labels)}")
    scores = defaultdict(Counter)
    tokens = Counter()
    for key, entry in labels.items():
        group, qid, method = key.split("/")
        for cat in (group, group + "/" + method):
            scores[cat].update({"n": 1, "correct": int(entry["correct"]), "agree": int(entry["correct"] == entry["original"]),
                                "original": int(entry["original"])})
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            tokens[k] += entry["stat"]["usage"].get(k, 0)
    write(OUT / "second-judge-scores.json", {"judge": MODEL, "n": len(labels), "scores": scores, "tokens": tokens})
    print("Graded",len(labels),"of",expected, flush=True)


if __name__ == "__main__":
    main()
