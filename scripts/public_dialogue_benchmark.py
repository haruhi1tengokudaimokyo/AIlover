"""Public Chinese dialogue/character diagnostics with gold labels, no training.

Run from any directory using the project venv. The defaults freeze the sample and
the model. Rerunning resumes successful calls and recomputes paired estimates.
"""
import argparse
import asyncio
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import random
from statistics import median
import tempfile
import time
from urllib.request import urlopen

import httpx


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'backend/evaluations/public-dialogue-20261202'
CACHE = Path(tempfile.gettempdir()) / 'AIlover-public-dialogue-cache'
C3 = 'https://raw.githubusercontent.com/nlpdata/c3/1f41682ebb684d63afe7c583c8f38e137fc8a826/'
ROLE = 'https://raw.githubusercontent.com/Magnetic2014/RoleEval/ca21674873fd0b87758a0fed741395bdcae38984/'
MODEL = 'Qwen/Qwen3-30B-A3B-Instruct-2507'
LETTERS = 'ABCDEFGH'
SEED = 'ailover-20261202-c3-v1'
SOURCES = {}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(url):
    CACHE.mkdir(exist_ok=True)
    cached = CACHE / digest(url.encode())
    if not cached.exists():
        for attempt in range(4):
            try:
                with urlopen(url, timeout=45) as response:
                    data = response.read()
                cached.write_bytes(data)
                break
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
    data = cached.read_bytes()
    SOURCES[url] = digest(data)
    return data.decode('utf-8-sig')


def load_c3():
    docs = json.loads(source(C3 + 'data/c3-d-test.json'))
    # One document is one sampling unit even when it has several questions.
    assert len(set(doc[2] for doc in docs)) == len(docs)
    def order(doc):
        return digest(f'{SEED}/{doc[2]}'.encode())
    items = []
    for turns, questions, doc_id in sorted(docs, key=order)[:100]:
        i = int(digest(f'{SEED}/q/{doc_id}'.encode()), 16) % len(questions)
        q = questions[i]
        assert q['choice'].count(q['answer']) == 1
        items.append(dict(id=f'c3/{doc_id}/{i}', domain='c3', turns=turns,
                          question=q['question'], choices=q['choice'], gold=q['choice'].index(q['answer'])))
    return items


def load_role():
    items = {}
    for group in ['chinese', 'global']:
        for topic in ['anime_and_comics', 'celebrities', 'fiction', 'games', 'movies_and_tv_series']:
            path = f'zh/{group}/dev/{topic}_dev.csv'
            for row in csv.DictReader(io.StringIO(source(ROLE + path))):
                choices = [row[k] for k in 'ABCD']
                key = row['question'].strip(), tuple(sorted(choices))
                gold = 'ABCD'.index(row['answer'].strip())
                if key in items:
                    old = items[key]
                    assert old['choices'][old['gold']] == choices[gold]
                    continue
                items[key] = dict(id=f'role/{group}/{topic}/{row["id"]}', domain='role',
                                  turns=[], question=row['question'], choices=choices, gold=gold)
    return list(items.values())


def methods(item):
    controls = ['direct', 'evidence', 'reverse', 'review']
    return controls + (['last'] if item['domain'] == 'c3' else [])


def make_prompt(item, method, draft):
    options = item['choices']
    order = list(range(len(options)))
    if method == 'reverse':
        order.reverse()
    turns = item['turns'][-1:] if method == 'last' else item['turns']
    prompt = ''
    if turns:
        prefix = '对话：\n'
        if method == 'evidence':
            prefix += '\n'.join(f'第{i}句 {s}' for i, s in enumerate(turns, 1))
        else:
            prefix += '\n'.join(turns)
        prompt += prefix + '\n\n'
    prompt += '问题：' + item['question'] + '\n'
    prompt += '\n'.join(f'{LETTERS[i]}. {options[j]}' for i, j in enumerate(order))
    if method == 'evidence':
        check = ('区分说话人，核对时间、否定和言外之意，给出支持选项的对话证据。' if turns else
                 '区分作品、人物和时间线，回忆能够区分备选项的角色设定。')
        prompt += '\n' + check + '返回 JSON，证据限一句。格式示例：{"evidence":"简短依据","answer":"选项字母"}。'
    elif method == 'review':
        prompt += f'\n第一遍的候选答案是 {draft}。请独立解题，核查该候选，必要时更正。只返回 JSON，格式为 {{"answer":"选项字母"}}。'
    else:
        prompt += '\n只返回 JSON，格式为 {"answer":"选项字母"}。'
    return prompt, order


def parse(text, n):
    clean = text.strip().removeprefix('```json').removesuffix('```').strip()
    try:
        clean = json.loads(clean)['answer']
    except (TypeError, KeyError, ValueError):
        return None
    if isinstance(clean, str):
        clean = clean.strip().upper().rstrip('.。')
        if len(clean) == 1 and clean in LETTERS[:n]:
            return LETTERS.index(clean)
    return None


async def call(client, throttle, payload):
    # Hold the concurrency slot across backoff. Otherwise hundreds of queued
    # tasks can send new requests while the provider is asking this job to wait.
    async with throttle:
        for attempt in range(36):
            try:
                start = time.perf_counter()
                response = await client.post('chat/completions', json=payload)
                response.raise_for_status()
                result = response.json()
                return result, time.perf_counter() - start, attempt + 1
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (408, 429, 500, 502, 503, 504):
                    raise RuntimeError(f'Provider returned HTTP {exc.response.status_code}') from None
                if attempt == 35:
                    raise
                delay = min(12, 3 * (2 ** attempt))
                if isinstance(exc, httpx.HTTPStatusError):
                    retry_after = exc.response.headers.get('retry-after', '')
                    if retry_after.isdigit():
                        delay = max(delay, int(retry_after))
                    if attempt in (2, 12, 24):
                        print('Provider retry', exc.response.status_code,
                              exc.response.text[:200], 'after attempt', attempt+1, flush=True)
                await asyncio.sleep(delay + random.uniform(0, 2))


def wilson(k, n):
    z = 1.959963984540054
    p = k / n
    d = 1 + z*z/n
    center = (p + z*z/(2*n)) / d
    margin = z * math.sqrt(p * (1-p) / n + z*z/(4*n*n)) / d
    return [round(center-margin, 4), round(center+margin, 4)]


def paired_p(gains, losses):
    n = gains + losses
    return min(1, 2 * sum(math.comb(n, x) for x in range(min(gains, losses) + 1)) / (2 ** n))


def paired_interval(hits, control):
    change = [int(a)-int(b) for a,b in zip(hits,control)]
    rng = random.Random(SEED)
    draws = sorted(sum(rng.choices(change,k=len(change)))/len(change) for _ in range(5000))
    return [round(draws[124],4),round(draws[4874],4)]


def summarize(records, items):
    out = {}
    for domain in sorted(set(x['domain'] for x in items)):
        group = [x for x in items if x['domain'] == domain]
        out[domain] = {}
        for method in methods(group[0]):
            rows = [records[(x['id'], method)] for x in group]
            base = [records[(x['id'], 'direct')] for x in group]
            hits = [r['prediction'] == x['gold'] for r, x in zip(rows, group)]
            direct = [r['prediction'] == x['gold'] for r, x in zip(base, group)]
            k = sum(hits)
            gains = sum(a and not b for a, b in zip(hits, direct))
            losses = sum(b and not a for a, b in zip(hits, direct))
            latencies = [r['seconds'] + (b['seconds'] if method == 'review' else 0) for r, b in zip(rows, base)]
            tokens = sum(r['tokens'] for r in rows) + (sum(b['tokens'] for b in base) if method == 'review' else 0)
            out[domain][method] = dict(n=len(group), correct=k, accuracy=round(k/len(group),4),
                wilson95=wilson(k,len(group)), invalid=sum(r['prediction'] is None for r in rows),
                gains_vs_direct=gains, losses_vs_direct=losses, mcnemar_exact_unadjusted=round(paired_p(gains,losses),6),
                paired_delta_bootstrap95=paired_interval(hits,direct),
                changed_choices=sum(r['prediction'] != b['prediction'] for r, b in zip(rows, base)),
                median_seconds=round(median(latencies),2), mean_tokens=round(tokens/len(group),1))
        ordered = sorted((v for name,v in out[domain].items() if name != 'direct'),
                         key=lambda v: v['mcnemar_exact_unadjusted'])
        previous = 0.0
        for pos, values in enumerate(ordered):
            raw_p = paired_p(values['gains_vs_direct'],values['losses_vs_direct'])
            previous = max(previous,min(1.,(len(ordered)-pos)*raw_p))
            values['mcnemar_holm_within_dataset'] = round(previous,6)
    return out


async def run(args):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    items = (load_c3() if args.dataset in ('c3', 'both') else []) + (load_role() if args.dataset in ('role', 'both') else [])
    print('Loaded', len(items), 'unique items', flush=True)
    report_items = [{k: item[k] for k in ('id','domain','gold')} for item in items]
    checkpoint = OUTPUT / 'calls-v2.jsonl'
    records = {}
    if checkpoint.exists():
        for line in checkpoint.read_text(encoding='utf-8').splitlines():
            row = json.loads(line)
            records[(row['id'],row['method'])] = row
    key = os.environ['SILICONFLOW_API_KEY']
    throttle = asyncio.Semaphore(args.concurrency)
    async with httpx.AsyncClient(base_url='https://api.siliconflow.cn/v1/', timeout=80, trust_env=False,
                                 headers={'Authorization':'Bearer ' + key}) as client:
        async def evaluate(item, method, draft=''):
            pair = item['id'], method
            prompt, order = make_prompt(item, method, draft)
            payload = dict(model=MODEL, temperature=0, max_tokens=768, response_format={'type':'json_object'},
                           messages=[{'role':'user','content':prompt}], stream=False)
            request_hash = digest(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode())
            if pair in records:
                assert records[pair]['request_sha256'] == request_hash
                return records[pair]['prediction']
            result, elapsed, attempts = await call(client, throttle, payload)
            output = result['choices'][0]['message']['content'] or ''
            letter = parse(output, len(order))
            prediction = order[letter] if letter is not None else None
            row = dict(id=item['id'], method=method, request_sha256=request_hash,
                       prediction=prediction, output=output, seconds=round(elapsed,3),
                       tokens=result['usage']['total_tokens'], attempts=attempts, model=result.get('model'),
                       finish_reason=result['choices'][0].get('finish_reason'))
            with checkpoint.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + '\n')
            records[pair] = row
            if len(records) % 50 == 0:
                print('Checkpoint', len(records), flush=True)
            return prediction
        async def evaluate_item(item):
            draft = await evaluate(item, 'direct')
            options = methods(item)[1:]
            await asyncio.gather(*(evaluate(item, method, LETTERS[draft] if draft is not None else '未提供有效选项') for method in options))
        await asyncio.gather(*(evaluate_item(item) for item in items))
    report = dict(model=MODEL, seed=SEED, source_sha256=SOURCES, items=report_items, metrics=summarize(records,items))
    target = OUTPUT / f'results-{args.dataset}.json'
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report['metrics'], ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', choices=['c3','role','both'], default='both')
    parser.add_argument('--concurrency', type=int, default=8)
    asyncio.run(run(parser.parse_args()))
