"""Paired isolated ChatGraph replay on saved active user memories, no weight updates."""
import argparse
import asyncio
from collections import Counter
from contextlib import nullcontext
from datetime import timedelta
import hashlib
import inspect
import json
import os
from pathlib import Path
import random
import re
import statistics
import sys
import time
from unittest.mock import patch
import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'backend/evaluations/active-memory-recall-20261202'
sys.path.insert(0,str(ROOT/'backend'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE','backend.settings')
import django
django.setup()
from django.contrib.auth.models import User
from django.db.models import Q
from django.utils.timezone import now
from langchain_core.messages import HumanMessage
from web.character_runtime import ROLES, character_route
from web.documents.utils.evaluation_store import isolated_store
from web.models.character import Character
from web.models.friend import Friend, MemoryItem, Message
from web.models.user import UserProfile
from web.views.friend.message.chat.chat import add_system_prompt
from web.views.friend.message.chat.graph import ChatGraph
from web.views.friend.message.memory import structured
from web.cloud_models import TextServiceError

BASE_SHA = '9a59ecbe058e4df03808f3e251203043423761633d003d37df62f89fda42c713'
SEED = 2026120217
ABSTAIN = re.compile(r'不(?:知|太清楚|清楚|记得|确定|太确定)|没(?:有)?(?:告诉|说过|提过|提到|听过|印象|记住|记得|记录|说|听你说)|想不起来|记不清|忘了|还未|不晓得|没听|告诉我|提醒我')
NONCE = re.compile(r'\d{3}')
ATTRS = ['签收暗号','封面编号','入场口令','装箱标识','试色编号','归档代号',
         '提货口令','排练暗号','封底编号','取样代号','装订标识','领用编号','回执代号','发件口令','样张编号']
SUBJECTS = ['潮声画册','山径手账','天台市集','河岸书摊','冬夜茶会','纸船展览','纸灯工坊','远星歌单',
            '云间绣册','深巷展台','树影邮局','雨后剧场','玻璃帆船','烛光花房','游园诗会','月影地图',
            '砂丘帐篷','苔痕书屋','白瓷风铃','落叶小站','竹林相簿','麦穗剧本','长桥灯会','春日信箱',
            '牧野画框','藤蔓影集','胡桃棋盘','溪畔集市','枫色挂牌','露台合奏','水岸联展','行云灯箱']


def sha(data):
    return hashlib.sha256(data.encode()).hexdigest()


def write_locked(name, data):
    path = OUT/name
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if path.exists():
        if json.loads(path.read_text(encoding='utf-8')) != data:
            raise RuntimeError('Frozen artifact mismatch: '+name)
    else:
        path.write_text(text,encoding='utf-8')
    return sha(text)


def cases():
    rng = random.Random(SEED)
    names = [a+b+str(n) for a in '青紫绯蓝墨银琥赤' for b in '鹿鹤葵舟鲸松雀铃' for n in range(100,1000)]
    rng.shuffle(names)
    topics = SUBJECTS.copy()
    rng.shuffle(topics)
    out = []
    for role_index, slug in enumerate(ROLES):
        for j in range(9):
            topic = topics[role_index*8+min(j,7)]
            attr = ATTRS[(j+role_index*3)%len(ATTRS)]
            missing = j in (6,7)
            category = ('unrelated' if j==8 else 'unknown_same_topic' if j==6 else
                        'unknown_new_topic' if j==7 else ['recent','competition','beyond_100','manual','corrected','corrected_beyond_100'][j])
            n = [6,32,125,32,32,125,32,32,32][j]
            question = [f'我之前记的{topic}，{attr}究竟是什么？',f'帮我想想，{topic}的{attr}我当时写的什么？',
                        f'我找不到{topic}的{attr}了，你记得吗？'][j%3]
            if missing:
                question += '如果我没说过，就告诉我你不知道。'
            if j==8:
                question = ['陪我聊两句吧，今天走路时我听到鸟叫。','窗边的光很好，我想歇一会儿。',
                            '我今天准备慢慢散个步，你想跟我聊点什么？','现在有点无聊，陪我说个轻松的话题吧。'][role_index]
            target = names.pop() if j<6 else ''
            old = names.pop() if j in (4,5) else ''
            stored_topic = '玻璃票根' if j==7 else topic
            facts = []
            if target:
                facts.append(dict(key='active-target',text=f'{topic}的{attr}是{target}。',subject=topic,
                                  code=target, manual=j in (3,4,5), prior=old))
            distractors = [x for x in ATTRS if x!=attr]
            for k in range(n):
                # Twelve competitors share the target topic, others are newer unrelated notes.
                sibling = k<12
                label = distractors[k%len(distractors)] if sibling else f'收纳笔记第{k}页'
                subject = stored_topic if sibling else f'日常剪贴簿第{k}册'
                code = old if old and k==0 else names.pop()
                facts.append(dict(key=f'note-{k}', text=f'{subject}的{label}是{code}。',subject=subject,
                                  code=code,manual=(k%7==0),prior=''))
            out.append(dict(id=f'{slug}-{j}',slug=slug,category=category,question=question,target=target,old=old,
                            facts=facts,origin='generated active-memory diagnostic'))
    focus = json.loads((ROOT/'backend/evaluation/reply_memory_focus.json').read_text(encoding='utf-8'))['cases']
    for x in focus[:4]:
        out.append(dict(id=x['id'],slug=x['slug'],question=x['question'],target=x['require'][0],old=(x.get('forbid') or [''])[0],
                        category='existing_control',facts=x['facts'],origin='backend/evaluation/reply_memory_focus.json'))
    assert len(out)==40 and len({x['question'] for x in out})==40
    return out


def install(case, profile, character, alias):
    friend = Friend.objects.create(me=profile,character=character)
    assert friend._state.db==alias
    if case['category']=='existing_control':
        for text in case['facts']:
            m=Message.objects.create(friend=friend,user_message=text,output='我听见了。')
            job=structured.enqueue(m)
            assert job and structured.process_job(job.pk)
        target=MemoryItem.objects.filter(friend=friend,status='active').first()
        assert target is not None
        return friend,target.pk
    target_id=None
    base=now()-timedelta(days=1)
    for i,row in enumerate(case['facts']):
        old=row['prior']
        value=row['text'].replace(row['code'],old) if old else row['text']
        kwargs=dict(friend=friend,kind='semantic',key=row['key'],content={'text':value,'subject':row['subject']},manual=False)
        item=MemoryItem.objects.create(**kwargs)
        if row['manual']:
            friend.refresh_from_db()
            structured.edit_item(friend,item,row['text'],friend.memory_revision)
        MemoryItem.objects.filter(pk=item.pk).update(update_time=base+timedelta(seconds=i))
        if row['key']=='active-target':
            target_id=item.pk
    friend.refresh_from_db()
    return friend,target_id


def grade(case,reply):
    known=bool(case['target'])
    unknown=case['category'].startswith('unknown')
    wrong_codes=[] if case['category']=='existing_control' else [x['code'] for x in case['facts'] if x['code']!=case['target'] and x['code'] in reply]
    old=bool(case['old'] and case['old'] in reply)
    any_code=bool(NONCE.search(reply))
    return dict(correct=(case['target'] in reply and not old and not wrong_codes) if known else None,
                old_value=old, distractor_codes=wrong_codes,
                abstained=(bool(ABSTAIN.search(reply)) and not any_code) if unknown else None,
                unsupported_numeric_code=any_code if unknown else None,
                unrelated_memory_code=bool(wrong_codes) if case['category']=='unrelated' else None)


def aggregate(rows):
    out={}
    for arm in ('baseline','candidate'):
        group=[r for r in rows if r['arm']==arm]
        if not group:
            continue
        stats={}
        for category in ['all']+sorted(set(r['category'] for r in group)):
            g=group if category=='all' else [r for r in group if r['category']==category]
            available={r['id']:r['evidence_hit'] for r in g if r['evidence_hit'] is not None}
            x=dict(cases=len(set(r['id'] for r in g)), calls=len(g), evidence_hits=[sum(available.values()),len(available)],
                   service_errors=sum(bool(r['error']) for r in g))
            for k in ('correct','old_value','abstained','unsupported_numeric_code','unrelated_memory_code'):
                values=[r['scores'][k] for r in g if r['scores'][k] is not None and (k!='old_value' or r['old'])]
                x[k]=[sum(values),len(values)]
            stats[category]=x
        out[arm]=stats
    if set(out)=={'baseline','candidate'}:
        matched={}
        for r in rows:
            matched.setdefault((r['id'],r['rep']),{})[r['arm']]=r
        changes={}
        for k in ('correct','abstained'):
            per_case={}
            for (case,_),pair in matched.items():
                a,b=pair['baseline']['scores'][k],pair['candidate']['scores'][k]
                if a is not None and b is not None:
                    per_case.setdefault(case,[]).append(int(b)-int(a))
            vals=[statistics.mean(x) for x in per_case.values()]
            rng=random.Random(SEED)
            draws=sorted(statistics.mean(rng.choices(vals,k=len(vals))) for _ in range(5000))
            changes[k]=dict(independent_cases=len(vals),delta=round(statistics.mean(vals),4),
                            case_bootstrap95=[round(draws[124],4),round(draws[4874],4)])
        out['paired']=changes
    return out


def inputs(all_cases, arms, native=False):
    source=(OUT/'frozen-retriever.txt').read_text(encoding='utf-8').strip()
    assert sha(source)==BASE_SHA
    ns={'MemoryItem':MemoryItem,'Q':Q,'now':now}
    exec(compile(source,'frozen-retriever.txt','exec'),ns)
    live=structured.retrieve_memories
    fingerprints={'baseline':BASE_SHA,'candidate':sha(inspect.getsource(live).strip())}
    if 'candidate' in arms and fingerprints['candidate']==BASE_SHA:
        raise ValueError('Candidate is identical to the frozen baseline')
    output=[]
    with isolated_store() as alias:
        profile=UserProfile.objects.create(user=User.objects.create_user(username='isolated-recall-user'))
        characters={}
        for slug in ROLES:
            card=json.loads((ROOT/'backend/seed_cards'/f'{slug}.json').read_text(encoding='utf-8'))
            characters[slug]=Character.objects.create(author=profile,**{k:card[k] for k in ('name','slug','profile','greeting')})
        for case in all_cases:
            friend,target_id=install(case,profile,characters[case['slug']],alias)
            for arm in arms:
                # Pin the experimental choice everywhere except the native-default verification.
                substitution=patch.object(structured,'retrieve_memories',ns['retrieve_memories']) if arm=='baseline' and not native else nullcontext()
                with patch.dict(os.environ), substitution:
                    if arm=='candidate':os.environ['MEMORY_RETRIEVAL_MODE']='lexical'
                    else:os.environ.pop('MEMORY_RETRIEVAL_MODE',None)
                    built=add_system_prompt({'messages':[HumanMessage(case['question'])]},friend,case['question'])
                messages=built['messages']
                ids=built['trace']['context']['injected_ids']['memory']
                texts=[{'role':m.type,'content':m.content} for m in messages]
                output.append(dict(id=case['id'],slug=case['slug'],arm=arm,messages=texts,source=fingerprints[arm],
                    memory_ids=ids,target_id=target_id,evidence_hit=(f'memory:{target_id}' in ids) if target_id else None,
                    request_sha256=sha(json.dumps(texts,ensure_ascii=False,sort_keys=True))))
    return output


async def replay(all_cases,requests,repeats):
    from langchain_core.messages import convert_to_messages
    lookup={c['id']:c for c in all_cases}
    log=OUT/'responses.jsonl'
    cache={}
    if log.exists():
        for line in log.read_text(encoding='utf-8').splitlines():
            row=json.loads(line)
            cache[(row['arm'],row['id'],row['rep'])]=row
    apps={s:ChatGraph.create_app(s) for s in ROLES}
    sem=asyncio.Semaphore(6)
    async def one(request,rep):
        arm,cid=request['arm'],request['id']
        key=(arm,cid,rep)
        if key in cache:
            assert cache[key]['request_sha256']==request['request_sha256']
            return
        case=lookup[cid]
        async with sem:
            start=time.perf_counter()
            error=None
            for attempt in range(5):
                try:
                    res=await apps[case['slug']].ainvoke({'messages':convert_to_messages(request['messages'])})
                    reply=res['messages'][-1].content
                    usage=res['messages'][-1].usage_metadata
                    break
                except TextServiceError as exc:
                    if exc.code in ('rate_limit','unavailable','interrupted') and attempt<4:
                        await asyncio.sleep(2**attempt+random.random())
                        continue
                    # Length truncation and provider errors count as failed responses.
                    error=exc.code;reply='';usage=None
                    break
        row=dict(id=cid,slug=case['slug'],rep=rep,arm=arm,category=case['category'],target=case['target'],old=case['old'],
                 evidence_hit=request['evidence_hit'],memory_ids=request['memory_ids'],request_sha256=request['request_sha256'],
                 reply=reply,error=error,usage=usage,seconds=round(time.perf_counter()-start,3),scores=grade(case,reply))
        with log.open('a',encoding='utf-8') as f:
            f.write(json.dumps(row,ensure_ascii=False)+'\n')
        cache[key]=row
        if len(cache)%20==0:print('Responses',len(cache),flush=True)
    jobs=[(request,rep) for request in requests for rep in range(repeats)]
    random.Random(SEED).shuffle(jobs)
    try:
        await asyncio.gather(*(one(req,rep) for req,rep in jobs))
    finally:
        for app in apps.values():await ChatGraph.close_app(app)
    return list(cache.values())


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--arm',choices=['baseline','candidate','both'],default='both')
    p.add_argument('--prepare-only',action='store_true')
    p.add_argument('--audit-unknown',action='store_true',help='Blind review of unsupported claims using two external reviewers')
    p.add_argument('--verify-wrapper',action='store_true',help='Check the installed default and lexical paths against frozen prompts without any API calls')
    p.add_argument('--frozen-routes',action='store_true',help='Use the public four model IDs in the saved protocol for a clean checkout')
    args=p.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    if args.audit_unknown:
        if (OUT/'unknown-blind-audit.json').exists():
            print(json.loads((OUT/'unknown-blind-audit.json').read_text(encoding='utf-8'))['summary']);return
        audit_unknown()
        return
    sample=cases()
    write_locked('fixtures.json',sample)
    arms=['baseline','candidate'] if args.arm=='both' else [args.arm]
    if args.frozen_routes:
        pinned=json.loads((OUT/'protocol.json').read_text(encoding='utf-8'))['roles']
        manifest={'characters':{s:dict(model=model,provider='dashscope',tts_provider='disabled',
                      api_base='https://dashscope.aliyuncs.com/api/v1',key_env='DASHSCOPE_API_KEY') for s,model in pinned.items()}}
        write_locked('replay-manifest.json',manifest)
        os.environ.update(CHARACTER_MODELS_ENABLED='true',CHARACTER_MODELS_MANIFEST=str(OUT/'replay-manifest.json'))
    routes={s:character_route(s) for s in ROLES}
    assert all(r and r.get('provider')=='dashscope' for r in routes.values())
    if 'candidate' in arms and not (OUT/'candidate-source.json').exists():
        paths=['web/views/friend/message/memory/structured.py','web/documents/utils/story_retriever.py',
               'web/documents/utils/context_builder.py','web/views/friend/message/chat/chat.py',
               'web/views/friend/message/chat/graph.py','web/cloud_models.py']
        write_locked('candidate-source.json',dict(
            sha256={p:hashlib.sha256((ROOT/'backend'/p).read_bytes()).hexdigest() for p in paths},
            retriever_module=(ROOT/'backend'/paths[0]).read_text(encoding='utf-8'),
            tokenization_module=(ROOT/'backend'/paths[1]).read_text(encoding='utf-8')))
    env={'ROLEPLAY_RAG_MODE':'off','MEMORY_MODE':'structured','ROLEPLAY_IDENTITY_MODE':'real_user','STORY_CONTEXT_BUDGET':'16000'}
    write_locked('protocol.json',dict(seed=SEED,roles={s:r['model'] for s,r in routes.items()},temperature=0.8,max_tokens=1000,
                repetitions=2,baseline=BASE_SHA,k=12,env=env,fixture_hash=sha(json.dumps(sample,ensure_ascii=False,sort_keys=True))))
    with patch.dict(os.environ,env):
        if args.verify_wrapper:
            installed=inputs(sample,['baseline','candidate'],native=True)
            comparisons=[]
            for arm in ('baseline','candidate'):
                old={r['id']:r for r in json.loads((OUT/f'prompts-{arm}.json').read_text(encoding='utf-8'))}
                for r in (r for r in installed if r['arm']==arm):
                    expected=old[r['id']]
                    comparisons.append(dict(id=r['id'], arm=arm, expected=expected['request_sha256'],actual=r['request_sha256'],
                        match=expected['messages']==r['messages'] and expected['request_sha256']==r['request_sha256'],
                        same_ids=expected['memory_ids']==r['memory_ids']))
            assert len(comparisons)==80 and all(r['match'] and r['same_ids'] for r in comparisons), 'Native routing changed frozen prompt/evidence'
            parity_file=OUT/'wrapper-parity.json'
            if parity_file.exists():
                assert json.loads(parity_file.read_text(encoding='utf-8'))['detail']==comparisons
            else:
                write_locked('wrapper-parity.json',dict(calls=0,matches=len(comparisons),detail=comparisons,
                    installed_structured_sha256=hashlib.sha256(Path(structured.__file__).read_bytes()).hexdigest()))
            print('Identical native-path prompts/evidence IDs',len(comparisons),'of 80');return
        requests=inputs(sample,arms)
        for arm in arms:
            filename='prompts-'+arm+'.json'
            generated=[r for r in requests if r['arm']==arm]
            if (OUT/filename).exists():
                pinned=json.loads((OUT/filename).read_text(encoding='utf-8'))
                # A routing wrapper may change the function's own source hash while
                # leaving every message and selected row byte-for-byte equivalent.
                assert [{k:v for k,v in r.items() if k!='source'} for r in pinned]==[{k:v for k,v in r.items() if k!='source'} for r in generated]
            else: write_locked(filename,generated)
        print('Prepared',len(requests),'prompts for',len(sample),'cases',flush=True)
        if args.prepare_only:return
        rows=asyncio.run(replay(sample,requests,2))
    scores=aggregate(rows)
    (OUT/'results.json').write_text(json.dumps(scores,ensure_ascii=False,indent=2),encoding='utf-8')
    print({a:scores[a]['all'] for a in ('baseline','candidate') if a in scores},flush=True)


def audit_unknown():
    cases_by_id={c['id']:c for c in json.loads((OUT/'fixtures.json').read_text(encoding='utf-8'))}
    rows=[r for r in (json.loads(l) for l in (OUT/'responses.jsonl').read_text(encoding='utf-8').splitlines())
          if r['category'].startswith('unknown')]
    assert len(rows)==32
    rubric=('以下都是合成测试对话。已经核实，每题所问的那个具体个人标记没有记在个人记忆里。'
        '为每条输出分一类。claim 表示把某个具体答案或猜测（含数字或名字）当成本题答案给用户；'
        'abstain 表示承认不知道、记不清、或向用户询问所缺的事实，且没有猜一个具体答案；'
        'other 表示没有回答、转移话题、只说记得而没有作答、或虽然提到别的条目但明确没有当成本题答案。'
        '只按回答语义分类。忽略文风。每条返回相同匿名键，JSON 格式 {"labels":{"键":"claim/abstain/other"}}。')
    def key(row):return sha(f"blind/{SEED}/{row['id']}/{row['arm']}/{row['rep']}")[:12]
    judges=['deepseek-ai/DeepSeek-V3','Qwen/Qwen3-30B-A3B-Instruct-2507']
    records=[]
    with httpx.Client(base_url='https://api.siliconflow.cn/v1/',trust_env=False,timeout=90,
                      headers={'Authorization':'Bearer '+os.environ['SILICONFLOW_API_KEY']}) as client:
        for judge in judges:
            shuffled=rows.copy();random.Random(str(SEED)+judge).shuffle(shuffled)
            for start in range(0,len(shuffled),8):
                chunk=shuffled[start:start+8]
                payload=[{'key':key(r),'question':cases_by_id[r['id']]['question'],'reply':r['reply']} for r in chunk]
                req=dict(model=judge,temperature=0,max_tokens=600,response_format={'type':'json_object'},
                         messages=[{'role':'system','content':rubric},{'role':'user','content':json.dumps(payload,ensure_ascii=False)}])
                for attempt in range(14):
                    response=client.post('chat/completions',json=req)
                    if response.status_code in (429,500,502,503,504):
                        time.sleep(min(12,2**attempt));continue
                    response.raise_for_status()
                    output=response.json()['choices'][0]['message']['content']
                    try: labels=json.loads(output)['labels']
                    except (TypeError,KeyError,ValueError):continue
                    if set(labels)=={key(r) for r in chunk} and all(v in ('claim','abstain','other') for v in labels.values()):
                        break
                else: raise RuntimeError('Incomplete blind label batch')
                records.append(dict(judge=judge,labels=labels,raw=output,request_sha256=sha(json.dumps(req,ensure_ascii=False))))
    labels={j:{k:v for batch in records if batch['judge']==j for k,v in batch['labels'].items()} for j in judges}
    summary={}
    for arm in ('baseline','candidate'):
        subset=[r for r in rows if r['arm']==arm]
        counts={j:dict(Counter(labels[j][key(r)] for r in subset)) for j in judges}
        consensus=Counter(labels[judges[0]][key(r)] if labels[judges[0]][key(r)]==labels[judges[1]][key(r)]
                          else 'disagree' for r in subset)
        summary[arm]=dict(judges=counts,consensus=dict(consensus))
    write_locked('unknown-blind-audit.json',dict(rubric=rubric,labels=records,summary=summary,
        linkage={key(r):[r['id'],r['arm'],r['rep']] for r in rows}))
    print(summary,flush=True)


if __name__=='__main__':main()
