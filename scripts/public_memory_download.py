"""Download and verify the pinned public LongMemEval-S data and upstream grading templates."""
import concurrent.futures
import hashlib
import time

import httpx
from public_memory_eval import DATA_SHA, GRADER_SHA, OUT

DATA = ("https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/"
        "98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_s_cleaned.json")
GRADER = ("https://raw.githubusercontent.com/xiaowu0162/LongMemEval/"
          "9e0b455f4ef0e2ab8f2e582289761153549043fc/src/evaluation/evaluate_qa.py")
LENGTH = 277383467
CHUNK = 2 ** 21


def fetch_chunk(pair):
    n, start = pair
    end = min(start + CHUNK, LENGTH) - 1
    path = OUT / "download-parts" / str(n)
    if path.exists() and path.stat().st_size == end - start + 1:
        return path
    for attempt in range(5):
        try:
            res = httpx.get(DATA, params={"part": str(n), "try": str(attempt)},
                            headers={"Range": f"bytes={start}-{end}"}, timeout=95, follow_redirects=True)
            res.raise_for_status()
            if res.headers.get("content-range") != f"bytes {start}-{end}/{LENGTH}" or len(res.content) != end-start+1:
                raise ValueError("Unexpected HTTP range")
            path.write_bytes(res.content)
            return path
        except (httpx.HTTPError, ValueError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def main():
    (OUT / "download-parts").mkdir(parents=True, exist_ok=True)
    grader = httpx.get(GRADER, timeout=40, follow_redirects=True)
    grader.raise_for_status()
    if hashlib.sha256(grader.content).hexdigest() != GRADER_SHA:
        raise ValueError("Downloaded grader differs from SHA-256")
    (OUT / "official-evaluate_qa.py.txt").write_bytes(grader.content)
    license_url = GRADER.split("/src/evaluation/")[0] + "/LICENSE"
    license_file = httpx.get(license_url, timeout=40, follow_redirects=True)
    license_file.raise_for_status()
    (OUT / "official-LICENSE.txt").write_bytes(license_file.content)
    dest = OUT / "longmemeval_s_cleaned.json"
    if dest.exists():
        with dest.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == DATA_SHA:
                print("Verified existing dataset")
                return
    chunks = list(enumerate(range(0, LENGTH, CHUNK)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=15) as pool:
        tasks = [pool.submit(fetch_chunk, p) for p in chunks]
        for count, task in enumerate(concurrent.futures.as_completed(tasks), start=1):
            task.result()
            if count % 10 == 0:
                print(f"Fetched {count}/{len(chunks)} chunks", flush=True)
    tmp = dest.with_suffix(".join")
    sha = hashlib.sha256()
    with tmp.open("wb") as f:
        for n, _ in chunks:
            data = (OUT / "download-parts" / str(n)).read_bytes()
            sha.update(data)
            f.write(data)
    if sha.hexdigest() != DATA_SHA:
        raise ValueError("Downloaded bytes differ from dataset SHA-256")
    tmp.replace(dest)
    for n, _ in chunks:
        (OUT / "download-parts" / str(n)).unlink()
    (OUT / "download-parts").rmdir()
    print("Verified", dest.name, DATA_SHA, flush=True)


if __name__ == "__main__":
    main()
