"""Calibrate four Chinese role-play dimensions against released CharacterEval ratings."""
import argparse
import asyncio
from collections import Counter, defaultdict
import json
import os
import random
from statistics import mean, median, correlation

import httpx

from public_dialogue_benchmark import call, digest, MODEL, OUTPUT, source, SOURCES


UPSTREAM = 'https://raw.githubusercontent.com/morecry/CharacterEval/c3d44a6fc1790cc8c4b2fd7c01f0c72930655e0c/'
SEED = 'ailover-charactereval-v1-20261202'
RUBRICS = {
    'Utterance':'措辞、语气和表达习惯符合该角色。',
    'Behavior':'动作、行为和应对方式符合该角色的性格。',
    'Humanlikeness':'回应自然，能像真实人物那样参与当前对话。',
    'Empathy':'能理解并回应对方在当前情境中的情绪。',
}
ARMS = ['name', 'profile', 'profile_anchors']


def stable(value):
    return digest(f'{SEED}/{value}'.encode())


def sample():
    raw = json.loads(source(UPSTREAM + 'rm_train_data.json'))
    profiles = json.loads(source(UPSTREAM + 'data/character_profiles.json'))
    keys = Counter((r['role'], r['context'].strip(), r['metric_en']) for r in raw)
    roles = sorted({r['role'] for r in raw if r['role'] in profiles}, key=stable)
    anchor_roles = set(roles[:max(1,len(roles)//4)])
    anchors = {}
    target = []
    seen = set()
    for metric in RUBRICS:
        eligible = sorted((r for r in raw if r['metric_en'] == metric and r['role'] in profiles),
                          key=lambda r: stable(r['id']))
        examples = [r for r in eligible if r['role'] in anchor_roles]
        anchors[metric] = [next(r for r in examples if int(r[metric]) == score) for score in (1,3,5)]
        n = 0
        for row in eligible:
            key = row['role'], row['context'].strip()
            if row['role'] in anchor_roles or key in seen:
                continue
            seen.add(key)
            target.append(row)
            n += 1
            if n == 24:
                break
        assert n == 24
    assert len({r['id'] for r in target}) == len(target)
    anchor_examples = [r for group in anchors.values() for r in group]
    assert not {r['role'] for r in anchor_examples} & {r['role'] for r in target}
    audit = dict(published_rows=len(raw), distinct_role_context_metric=len(keys),
                 distinct_role_context=len(set((r['role'],r['context'].strip()) for r in raw)),
                 repeated_groups=sum(n>1 for n in keys.values()),
                 role_count=len(roles), anchor_role_count=len(anchor_roles), target_role_count=len(set(r['role'] for r in target)),
                 overlapping_works=len({r['novel_name'] for r in target} & {r['novel_name'] for r in anchor_examples}),
                 anchor_ids={m:[r['id'] for r in rows] for m,rows in anchors.items()})
    return target, anchors, profiles, audit


def prompt(row, metric, arm, profiles, anchors):
    header = (f'你在评价角色扮演回复。当前只评一项：{row["metric_zh"]}。'
              f'{RUBRICS[metric]} 用 1 到 5 分整数评分，1 分最低，5 分最高。')
    if arm == 'profile_anchors':
        header += '\n下面是其他角色在相同维度上的评分示例。\n'
        for example in anchors[metric]:
            header += (f'作品《{example["novel_name"]}》，角色 {example["role"]}。\n对话：{example["context"]}'
                       f'\n待评回复：{example["model_output"]}\n分数：{example[metric]}\n\n')
    header += f'\n现在评价作品《{row["novel_name"]}》的角色 {row["role"]}。'
    if arm != 'name':
        header += '\n角色档案：' + json.dumps(profiles[row['role']], ensure_ascii=False)
    return (header + f'\n对话：{row["context"]}\n待评回复：{row["model_output"]}'
            + '\n只返回 JSON，如 {"score":3}。请填入你评定的整数分数。')


def ranks(values):
    positions = defaultdict(list)
    for index, value in enumerate(sorted(values)):
        positions[value].append(index + 1)
    return [mean(positions[v]) for v in values]


def corr(a,b):
    return round(correlation(a,b),4) if len(set(a))>1 and len(set(b))>1 else None


def metrics(rows, arm):
    valid = [(x['label'],x[arm]) for x in rows if x[arm] in (1,2,3,4,5)]
    assert len(valid) == len(rows), 'Missing/non-integer score; investigate output before reporting'
    a, b = zip(*valid)
    return dict(n=len(a), mae=round(mean(abs(x-y) for x,y in valid),4),
                pearson=corr(a,b), spearman=corr(ranks(a),ranks(b)),
                exact=sum(x==y for x,y in valid), mean_prediction=round(mean(b),4), mean_published=round(mean(a),4))


def paired_difference(rows, arm, baseline):
    delta = defaultdict(list)
    for r in rows:
        gold = r['label']
        delta[r['role']].append(abs(r[arm]-gold) - abs(r[baseline]-gold))
    clusters = list(delta.values())
    rng = random.Random(SEED)
    draws = []
    for _ in range(5000):
        sample = rng.choices(clusters,k=len(clusters))
        draws.append(sum(map(sum,sample))/sum(map(len,sample)))
    draws.sort()
    return dict(mae_delta=round(mean(x for cluster in clusters for x in cluster),4),
                role_cluster_bootstrap95=[round(draws[124],4),round(draws[4874],4)])


async def run(concurrency):
    rows, anchors, profiles, audit = sample()
    print('Loaded ratings:', audit, flush=True)
    OUTPUT.mkdir(exist_ok=True, parents=True)
    checkpoint = OUTPUT / 'character-calls.jsonl'
    cache = {}
    if checkpoint.exists():
        for line in checkpoint.read_text(encoding='utf-8').splitlines():
            record = json.loads(line)
            cache[(record['id'],record['arm'])] = record
    sem = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(base_url='https://api.siliconflow.cn/v1/',timeout=90,trust_env=False,
                                 headers={'Authorization':'Bearer '+os.environ['SILICONFLOW_API_KEY']}) as client:
        async def predict(row,arm):
            key = row['id'], arm
            query = prompt(row,row['metric_en'],arm,profiles,anchors)
            payload = dict(model=MODEL,messages=[{'role':'user','content':query}],temperature=0,max_tokens=96,
                           response_format={'type':'json_object'},stream=False)
            fingerprint = digest(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode())
            if key in cache:
                assert cache[key]['request_sha256'] == fingerprint
                return
            result,elapsed,attempts = await call(client,sem,payload)
            output = result['choices'][0]['message']['content']
            try:
                val = int(str(json.loads(output)['score']))
            except (TypeError,ValueError,KeyError):
                val = None
            record = dict(id=row['id'], arm=arm, request_sha256=fingerprint, output=output, score=val,
                          tokens=result['usage']['total_tokens'],seconds=round(elapsed,3),attempts=attempts)
            with checkpoint.open('a', encoding='utf-8') as f:
                f.write(json.dumps(record,ensure_ascii=False)+'\n')
            cache[key] = record
            if len(cache)%48 == 0:
                print('Checkpoint',len(cache),flush=True)
        jobs = [(row,arm) for row in rows for arm in ARMS]
        random.Random(SEED).shuffle(jobs)
        await asyncio.gather(*(predict(row,arm) for row,arm in jobs))
    scored = []
    for row in rows:
        metric = row['metric_en']
        scored.append(dict(id=row['id'],role=row['role'],metric=metric,label=int(row[metric]), midpoint=3,
                           **{arm:cache[(row['id'],arm)]['score'] for arm in ARMS}))
    groups = {'overall':scored, **{m:[r for r in scored if r['metric']==m] for m in RUBRICS}}
    report = dict(seed=SEED,model=MODEL,audit=audit,source_sha256=SOURCES,
                  metrics={g:{a:metrics(rs,a) for a in ['midpoint']+ARMS} for g,rs in groups.items()},
                  paired={f'{a}_minus_{b}':paired_difference(scored,a,b) for a,b in
                          [('profile','name'),('profile_anchors','profile'),('profile_anchors','midpoint')]},
                  resources={a:dict(mean_tokens=round(mean(cache[(r['id'],a)]['tokens'] for r in rows),1),
                                    median_seconds=round(median(cache[(r['id'],a)]['seconds'] for r in rows),2)) for a in ARMS},
                  items=scored)
    (OUTPUT/'character-results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report['metrics']['overall']),flush=True)
    print(json.dumps(report['paired']),flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--concurrency',type=int,default=3)
    asyncio.run(run(parser.parse_args().concurrency))
