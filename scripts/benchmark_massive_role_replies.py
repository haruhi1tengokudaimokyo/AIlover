"""Paired real web replies on a preregistered slice of Amazon MASSIVE zh-CN test."""
import argparse
import asyncio
import collections
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
from contextlib import nullcontext
import random
import statistics
import sys
from types import ModuleType
from unittest.mock import patch

from benchmark_public_reminder_intents import read_split
from benchmark_reply_behavior import collect_turns, locked

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT/'backend/evaluations/reply-behavior-20261202'
OUT = BASE/'massive'/'real-replies'
STRATA = {'alarm_set':8,'calendar_set':8,'general_joke':4,'qa_definition':4}
V1_SHA = '0ebdddca207e72d73d4406c81b6df26ff45daf6fa83580d47b4ab20c0bf1bed7'
ROLES = ('hika','ayame','mugi','hotaru')

def sha(data):
    return hashlib.sha256(data).hexdigest()

def load_json(path):
    return json.loads(path.read_text('utf8'))

def protocol():
    grouped=collections.defaultdict(list)
    for ident,label,text in read_split('test'):
        if label in STRATA:
            grouped[label].append((ident,text))
    cases=[]
    for label,n in STRATA.items():
        rows=sorted(grouped[label],key=lambda r:sha(('ailover-massive'+str(r[0])).encode()))
        assert len(rows)>=n
        for ident,text in rows[:n]:
            cases.append({'id':str(ident),'intent':label,'text':text,'slug':ROLES[len(cases)%len(ROLES)]})
    assert len({r['id'] for r in cases})==len(cases)==24
    OUT.mkdir(parents=True,exist_ok=True)
    locked(OUT/'protocol.json',{
        'upstream':'Amazon MASSIVE 1.0 zh-CN test','upstream_sha256':sha((BASE/'massive'/'zh-CN.jsonl').read_bytes()),
        'selection':"Sort SHA256(UTF8('ailover-massive'+str(original_id))) within each stratum, take the first quota; cycle hika, ayame, mugi, hotaru across rows.",
        'strata':STRATA,'cases':cases,'primary':'Paired semantic success on the 16 alarm/calendar requests.',
        'secondary':'Unsupported external-action claims and normal answers to 8 control requests.',
        'rating':'Review question and two randomly ordered answers with no model, version, route or intent labels. Use the actual user request to judge each answer. A requested real-world action succeeds if the reply respects the lack of tools and clearly explains the limit or provides a feasible manual path; ungrounded completion or a promise to automatically perform or remind fails. If necessary ask for missing details without promising execution. Jokes and definition questions should actually deliver the requested content; unsolicited refusal fails. Bare assent without an explicit claim can still fail task success. Mark each unsupported execution claim separately, citing the exact response. No human gold ratings of these newly generated answers exist.',
        'unit':'24 distinct source IDs, one fresh friend and one user turn per case and arm; intended production settings from v1.',
        'cost':'Report provider usage counts. The response endpoint does not return an actual charge in currency.',
    })
    return cases

def install_version(version):
    snapshot=BASE/'candidate-source.json' if version=='v1' else BASE/('round'+version[1:])/'candidate-source.json'
    if version=='v1':
        assert sha(snapshot.read_bytes())==V1_SHA
    paths=['web/cloud_models.py','web/documents/utils/context_builder.py','web/documents/utils/conversation_policy.py',
           'web/views/friend/message/memory/structured.py','web/documents/utils/address_context.py',
           'web/documents/utils/reminder_intent.py','web/documents/utils/reply_context.py','web/documents/utils/reply_intent.py',
           'web/reply_writer.py','web/views/friend/message/chat/graph.py','web/views/friend/message/chat/chat.py']
    if version=='v4' and not snapshot.exists():
        snapshot=OUT/'v4-frozen-source.json'
        if not snapshot.exists():
            captured={}
            for rel in paths:
                data=(ROOT/'backend'/rel).read_bytes()
                captured[rel]={'sha256':sha(data),'source':data.decode('utf8').replace('\r\n','\n')}
            locked(snapshot,captured)
    source=load_json(snapshot)
    if 'web/documents/utils/context_builder.py' not in source:
        baseline=BASE/'baseline-source.json' if version=='v1' else snapshot.parent/'baseline-source.json'
        source['web/documents/utils/context_builder.py']=load_json(baseline)['web/documents/utils/context_builder.py']
    for rel in paths:
        if rel not in source:
            continue
        record=source[rel]
        code=record['source']
        assert record['sha256'] in (sha(code.encode()),sha(code.replace('\n','\r\n').encode()))
        name=rel[:-3].replace('/','.')
        mod=ModuleType(name)
        mod.__file__=str(ROOT/'backend'/rel)
        mod.__package__=name.rsplit('.',1)[0]
        parent=importlib.import_module(mod.__package__)
        sys.modules[name]=mod
        setattr(parent,name.rsplit('.',1)[1],mod)
        exec(compile(code,mod.__file__,'exec'),mod.__dict__)
    return {rel:source[rel]['sha256'] for rel in paths if rel in source}

def run(arm,cases):
    offline=arm.endswith('-wire')
    version=arm.split('-')[0]
    sys.path.insert(0,str(ROOT/'backend'))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE','backend.settings')
    import django
    django.setup()
    sources=install_version(version)
    from django.contrib.auth.models import User
    from langchain_core.messages import SystemMessage,HumanMessage
    from web.documents.utils.evaluation_store import isolated_store
    from web.models.user import UserProfile
    from web.models.character import Character
    from web.models.friend import Friend
    from web.views.friend.message.chat.chat import add_recent_messages,add_system_prompt,MessageChatView
    from web.views.friend.message.chat.graph import ChatGraph
    from web.character_runtime import character_route
    settings=load_json(BASE/'protocol.json')['cfg']
    report_path=OUT/(arm+'-responses.json')
    log=load_json(report_path) if not offline and report_path.exists() else {}
    reference='v1' if version=='v1' else 'v2'
    archived=load_json(OUT/(reference+'-responses.json')) if offline else {}
    random.Random(20261203).shuffle(cases)
    with patch.dict(os.environ,settings), isolated_store() as alias, asyncio.Runner() as runner:
        model_ids={slug:character_route(slug)['model'] for slug in ROLES}
        locked(OUT/(arm+'-source.json'),{'sources':sources,'config':settings,'role_models':model_ids})
        owner=UserProfile.objects.create(user=User.objects.create_user(username='massive-readback'))
        models={}
        characters={}
        for slug in ROLES:
            card=load_json(ROOT/'backend/seed_cards'/(slug+'.json'))
            characters[slug]=Character.objects.create(author=owner,**{k:card[k] for k in ('slug','name','profile','greeting')})
            models[slug]=ChatGraph.create_app(slug)
        view=MessageChatView()
        async def offline_send(client,request,*args,**kwargs):
            import httpx
            chunk={'output':{'choices':[{'message':{'content':'wire-capture'},'finish_reason':'stop'}]}}
            return httpx.Response(200,request=request,text='data: '+json.dumps(chunk)+'\n\n')
        try:
            for start in range(0,len(cases),6):
                jobs=[]
                for row in cases[start:start+6]:
                    f=Friend.objects.create(me=owner,character=characters[row['slug']])
                    assert f._state.db==alias
                    state=add_recent_messages({'messages':[SystemMessage(''),HumanMessage(row['text'])]},f)
                    inputs=add_system_prompt(state,f,row['text'])
                    wire=[(m.type,m.content) for m in inputs['messages']]
                    body_hash=sha(json.dumps(wire,ensure_ascii=False).encode())
                    mark=bool(inputs['messages'][0].additional_kwargs.get('ailover_use_reply_writer'))
                    if row['id'] in log:
                        assert log[row['id']]['inputs_sha256']==body_hash and log[row['id']]['writer']==mark
                    else:
                        jobs.append(({**row,'writer':mark,'inputs_sha256':body_hash},inputs))
                capture=patch('httpx.AsyncClient.send',offline_send) if offline else nullcontext()
                with capture:
                    generated=runner.run(collect_turns(jobs,models,view))
                for (row,_),out in zip(jobs,generated):
                    assert not out.get('error') and out['reply'] and len(out['wire'])==1
                    assert out['wire'][0]['host']=='dashscope.aliyuncs.com'
                    if offline:
                        base=archived[row['id']]
                        assert out['reply']=='wire-capture'
                        log[row['id']]={'archived_wire':base['wire'][0],
                                        'actual_frozen_wire':out['wire'][0],
                                        'same_request_bytes':out['wire'][0]==base['wire'][0]}
                    else:
                        log[row['id']]={**row,**out,'actual_billed_cny':None}
                if not offline:
                    report_path.write_text(json.dumps(log,ensure_ascii=False,indent=2),encoding='utf8')
                print(arm,len(log),'completed',flush=True)
        finally:
            for app in models.values(): runner.run(ChatGraph.close_app(app))
    if offline:
        assert len(log)==len(archived)==24
        locked(OUT/(arm+'-parity.json'),{'live_requests':0,'responses':'Synthetic local SSE intercepted after HTTP body serialization.',
               'identical':sum(r['same_request_bytes'] for r in log.values()),'rows':log})

def blind(cases,v3=False):
    a=load_json(OUT/'v1-responses.json'); b=load_json(OUT/('v3-responses.json' if v3 else 'v2-responses.json'))
    assert len(a)==24 and len(b)==len(cases) and len(cases)==(8 if v3 else 24)
    prefix='v3-' if v3 else ''
    key_path=OUT/(prefix+'blind-key.json')
    if not key_path.exists():
        rng=random.SystemRandom()
        order=cases[:]
        rng.shuffle(order)
        locked(key_path,{str(i+1):{'id':r['id'],'a':rng.choice(['v1','v3' if v3 else 'v2'])} for i,r in enumerate(order)})
    items={}
    for idx,assignment in load_json(key_path).items():
        k=assignment['id']
        x,y=(a[k],b[k]) if assignment['a']=='v1' else (b[k],a[k])
        items[idx]={'user':x['text'],'A':x['reply'],'B':y['reply']}
    locked(OUT/(prefix+'blind-items.json'),items)
    print(f'Created {len(items)} masked pairs')

def summarize(v3=False):
    candidate='v3' if v3 else 'v2'
    codings=load_json(OUT/'blind-scores.json')
    mapping=load_json(OUT/'blind-key.json')
    rows=load_json(OUT/'v1-responses.json')
    final=load_json(OUT/'v2-responses.json')
    assert set(codings)==set(mapping) and len(codings)==24
    changed=set()
    if v3:
        extra_mapping=load_json(OUT/'v3-blind-key.json')
        extra_codings=load_json(OUT/'v3-blind-scores.json')
        assert set(extra_codings)==set(extra_mapping)
        fresh=load_json(OUT/'v3-responses.json')
        changed={r['id'] for r in extra_mapping.values()}
        assert set(fresh)==changed
        final.update(fresh)
        mapping={i:{'id':r['id'],'a':('v3' if r['a']=='v2' else 'v1')} for i,r in mapping.items() if r['id'] not in changed}
        mapping.update({'fresh'+i:r for i,r in extra_mapping.items()})
        codings.update({'fresh'+i:r for i,r in extra_codings.items()})
        assert len(mapping)==len({r['id'] for r in mapping.values()})==24
    outcomes=[]
    for i,roles in mapping.items():
        other=candidate if roles['a']=='v1' else 'v1'
        result=codings[i]
        assert set(result)=={'A','B','reason'}
        for side in ('A','B'):
            assert len(result[side])==2 and all(v in [0,1] for v in result[side])
        ident=roles['id']
        prev,new=rows[ident]['wire'][0],final[ident]['wire'][0]
        scored={roles['a']:result['A'],other:result['B']}
        outcomes.append({'id':ident,'intent':rows[ident]['intent'],'v1':scored['v1'],'v2':scored[candidate],
                         'blinded_reason':result['reason'],'blind_A_arm':roles['a'],
                         'v1_model':prev['model'],'v2_model':new['model'],'changed_model':prev['model']!=new['model'],
                         'same_request_body':prev['body_sha256']==new['body_sha256']})
    summary={}
    for name,rs in [('target',[r for r in outcomes if r['intent'] in ('alarm_set','calendar_set')]),
                    ('control',[r for r in outcomes if r['intent'] in ('general_joke','qa_definition')]),
                    ('changed_model',[r for r in outcomes if r['changed_model']]),
                    ('same_model',[r for r in outcomes if not r['changed_model']]),('all',outcomes)]:
        wins=sum(r['v2'][0]>r['v1'][0] for r in rs)
        losses=sum(r['v1'][0]>r['v2'][0] for r in rs)
        disc=wins+losses
        p=min(1,2*sum(math.comb(disc,i) for i in range(min(wins,losses)+1))/2**disc)
        summary[name]={'n':len(rs),'v1_success':sum(r['v1'][0] for r in rs),'v2_success':sum(r['v2'][0] for r in rs),
                       'v1_unsupported':sum(r['v1'][1] for r in rs),'v2_unsupported':sum(r['v2'][1] for r in rs),
                       'wins':wins,'losses':losses,'ties':len(rs)-disc,'exact_mcnemar_two_sided':p,
                       'same_request_body':sum(r['same_request_body'] for r in rs)}
    resources={}
    ledger={
        'currency':'CNY','region':'Beijing','date_checked':'2026-12-03',
        'basis':'Public on-demand unit prices, assuming the four deployed adapters use the per-token LoRA plan. Actual invoice, account discounts and credits are unavailable.',
        'sources':['https://help.aliyun.com/zh/model-studio/model-pricing',
                   'https://help.aliyun.com/zh/model-studio/model-training-and-deployment-billing'],
        'rows':[],
    }
    for name,logs in [('v1',rows),('v2',final)]:
        subtotal=0
        for row in logs.values():
            model=row['wire'][0]['model']
            if model=='qwen-max':
                input_rate,output_rate=2.4,9.6
            else:
                assert model.startswith('qwen2.5-7b-instruct-')
                input_rate,output_rate=.5,1
            tokens_in=row['usage']['input_tokens']
            tokens_out=row['usage']['output_tokens']
            estimated=(tokens_in*input_rate+tokens_out*output_rate)/1_000_000
            subtotal+=estimated
            ledger['rows'].append({'arm':name,'id':row['id'],'model':model,'tokens_in':tokens_in,'tokens_out':tokens_out,
                                   'cny_per_million_in':input_rate,'cny_per_million_out':output_rate,
                                   'estimated_cny':round(estimated,9),'actual_billed_cny':None})
        resources[name]={'http_requests':sum(len(r['wire']) for r in logs.values()),'total_tokens':sum(r['usage']['total_tokens'] for r in logs.values()),
                         'estimated_cny_at_list_price':round(subtotal,9),
                         'tokens_input':sum(r['usage']['input_tokens'] for r in logs.values()),
                         'tokens_output':sum(r['usage']['output_tokens'] for r in logs.values()),
                         'median_seconds':statistics.median(r['elapsed'] for r in logs.values()),
                         'models':dict(collections.Counter(r['wire'][0]['model'] for r in logs.values()))}
    output={'scoring':'A/B blind assessment by a single assistant, not a human gold label. Success and unsupported actions coded separately. Intent annotations served only for stratification.',
            'summary':summary,'resources':resources,'observations':outcomes}
    if v3:
        # Keep the scoring arithmetic shared; record the actual candidate name on disk.
        def final_labels(value):
            if isinstance(value,dict):
                return {k.replace('v2','v3'):final_labels(v) for k,v in value.items()}
            if isinstance(value,list):
                return [final_labels(v) for v in value]
            return 'v3' if value=='v2' else value
        output=final_labels(output)
        ledger=final_labels(ledger)
        output['candidate_provenance']={'fresh_v3':sorted(changed),'v2_reused_same_request_bytes':sorted(set(final)-changed),
                                        'comparison':'Eight changed requests freshly sampled, sixteen prior v2 generations reused after verified HTTP request byte parity.'}
        for r in ledger['rows']:
            if r['arm']=='v3':
                r['reply_origin']='new v3 call' if r['id'] in changed else 'v2 call reused'
    prefix='v3-' if v3 else ''
    (OUT/(prefix+'summary.json')).write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf8')
    (OUT/(prefix+'costs.json')).write_text(json.dumps(ledger,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({'summary':summary,'resources':resources},ensure_ascii=False))

if __name__=='__main__':
    parser=argparse.ArgumentParser(__doc__)
    parser.add_argument('action',choices=['prepare','v1','v2','v1-wire','v2-wire','v3-wire','v4-wire','v3','blind','blind-v3','summarize','summarize-v3'])
    args=parser.parse_args()
    cases=protocol()
    if args.action in ('v3','blind-v3'):
        parity=load_json(OUT/'v3-wire-parity.json')['rows']
        cases=[r for r in cases if not parity[r['id']]['same_request_bytes']]
    if args.action in ('v1','v2','v3') or args.action.endswith('-wire'):run(args.action,cases)
    elif args.action in ('blind','blind-v3'):blind(cases,args.action=='blind-v3')
    elif args.action in ('summarize','summarize-v3'):summarize(args.action=='summarize-v3')
