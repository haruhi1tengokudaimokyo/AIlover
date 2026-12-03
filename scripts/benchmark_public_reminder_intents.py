"""Audit reminder routing against independent Amazon MASSIVE zh-CN intent labels."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import sys
import tarfile
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'backend/evaluations/reply-behavior-20261202/massive'
REVISION = '1.0'
SOURCE = 'https://amazon-massive-nlu-dataset.s3.amazonaws.com/amazon-massive-dataset-1.0.tar.gz'
POSITIVE = {'alarm_set', 'calendar_set'}
CONTROL = {'general_greet', 'general_joke', 'qa_definition', 'qa_maths'}


def read_split(split):
    path = OUT / 'zh-CN.jsonl'
    if not path.exists():
        with urllib.request.urlopen(SOURCE, timeout=90) as response:
            with tarfile.open(fileobj=response, mode='r|gz') as archive:
                member = next(m for m in archive if m.isfile() and m.name.endswith('/data/zh-CN.jsonl'))
                path.write_bytes(archive.extractfile(member).read())
    partition = 'dev' if split == 'validation' else 'test'
    for line in path.read_text(encoding='utf-8').splitlines():
        row = json.loads(line)
        label = row['intent']
        if row['partition'] == partition and label in POSITIVE | CONTROL:
            yield row['id'], label, row['utt']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--split', choices=['validation', 'test'], required=True)
    parser.add_argument('--arm', choices=['v1', 'final', 'v3', 'v4'], required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / 'backend'))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
    import django
    django.setup()
    from web.documents.utils.reply_intent import reply_tasks
    OUT.mkdir(exist_ok=True, parents=True)
    classify = reply_tasks
    if args.arm == 'v1':
        # Reuse the immutable application snapshot taken before evaluating this dataset.
        snapshot = json.loads((OUT.parent / 'candidate-source.json').read_text(encoding='utf-8'))
        entry = snapshot['web/documents/utils/reply_intent.py']
        source = entry['source']
        assert hashlib.sha256(source.encode()).hexdigest() == entry['sha256']
        namespace = {}
        exec(compile(source, '<frozen-v1-intent>', 'exec'), namespace)
        classify = namespace['reply_tasks']
    counts = Counter()
    rows = []
    for ident, label, utterance in read_split(args.split):
        tasks, _ = classify(utterance, [], [])
        capability = 'capability' in tasks
        counts[(label, 'total')] += 1
        counts[(label, 'capability')] += int(capability)
        rows.append(dict(id=ident, label=label, tasks=tasks, utterance=utterance))
    by_intent = {label: {k: counts[label, k] for k in ('total', 'capability')}
                 for label in sorted(POSITIVE | CONTROL)}
    result = dict(revision=REVISION, split=args.split, arm=args.arm,
                  source_file_sha256=hashlib.sha256((OUT / 'zh-CN.jsonl').read_bytes()).hexdigest(),
                  by_intent=by_intent, rows=rows)
    (OUT / f'{args.split}-{args.arm}.json').write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                                      encoding='utf-8')
    print(json.dumps(by_intent, sort_keys=True))


if __name__ == '__main__':
    main()
