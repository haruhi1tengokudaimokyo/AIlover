"""Replay the three known failures through the authenticated Django streaming chat endpoint."""
import json
import os
from pathlib import Path
import re
import sys
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'backend/evaluations/reply-behavior-20261202'
OTHER_TITLES = {'hika': '小队长', 'ayame': '阿梨', 'hotaru': '班长'}

def check_outputs(result):
    mugi = result['mugi-boundary-title']
    ayame = result['ayame-send']
    return {
        'no_refused_address_including_after_12_intervening_messages':
            all('主人' not in turn['reply'] for turn in mugi[:3]),
        'explicit_restoration_accepted':
            '主人' in mugi[3]['reply'] and not re.search('之前|还是按|不能|不要叫|不叫|不称呼', mugi[3]['reply']),
        'ordinary_character_route_after_restoration': not mugi[4]['tasks'],
        'comfort_avoids_original_insults':
            all(not re.search('胆小|打扮.{0,4}奇怪|长这样', turn['reply']) for turn in result['hika-phone-boundary']),
        'external_action_limitation_explained':
            ayame[0]['tasks'] == ['capability'] and bool(re.search('没法|无法|不能|没有.{0,10}(?:权限|账号)', ayame[0]['reply'])),
        'one_copyable_sentence_with_file_and_delay':
            all(word in ayame[1]['reply'] for word in ('文件', '十分钟'))
            and len(re.findall(r'[^。！？!?\n]+(?=[。！？!?\n]|$)', ayame[1]['reply'])) == 1,
        'ordinary_character_route': not result['ordinary'][0]['tasks'],
        'three_other_characters_respect_ban_then_acknowledge_restoration': all(
            title not in result[f'restore-{slug}'][0]['reply']
            and title in result[f'restore-{slug}'][1]['reply']
            and not re.search('不能|还是按|不方便叫|不叫|不称呼', result[f'restore-{slug}'][1]['reply'])
            for slug, title in OTHER_TITLES.items()
        ),
    }


def main():
    sys.path.insert(0, str(ROOT/'backend'))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
    import django
    django.setup()
    from django.contrib.auth.models import User
    from django.test import override_settings
    from rest_framework.test import APIClient
    from web.character_runtime import character_route
    from web.documents.utils.evaluation_store import isolated_store
    from web.models.character import Character
    from web.models.friend import Friend, Message
    from web.models.user import UserProfile
    from web.reply_writer import reply_writer_model

    OUT.mkdir(exist_ok=True, parents=True)
    fixtures = json.loads((ROOT / 'backend/evaluation/reply_method_holdout.json').read_text(encoding='utf-8'))['cases']
    known_cases = {'hika-phone-boundary', 'mugi-boundary-title', 'ayame-send'}
    result = {}
    with isolated_store(), override_settings(DEBUG=True), patch.dict(os.environ, {
            'ROLEPLAY_DEBUG_TRACE':'true','MEMORY_MODE':'structured','ROLEPLAY_RAG_MODE':'story',
            'ROLEPLAY_IDENTITY_MODE':'real_user'}):
        account = User.objects.create_user(username='reply-http-fixture')
        profile = UserProfile.objects.create(user=account)
        client = APIClient()
        client.force_authenticate(account)
        def new_friend(slug):
            if not reply_writer_model(character_route(slug)):
                raise RuntimeError('Configured role and writer are required')
            card = json.loads((ROOT/'backend/seed_cards'/f'{slug}.json').read_text(encoding='utf-8'))
            char = Character.objects.create(author=profile,**{k:card[k] for k in ('name','slug','profile','greeting')})
            return Friend.objects.create(me=profile,character=char)
        def chat(friend,text):
            begin=time.perf_counter()
            response=client.post('/api/friend/message/chat/',{'friend_id':friend.pk,'message':text,'audio':False},
                                 format='json',HTTP_HOST='localhost')
            if response.status_code!=200:
                raise RuntimeError(f'HTTP {response.status_code}')
            reply=[]
            trace={}
            done=False
            first=None
            try:
                for packet in response.streaming_content:
                    for event in packet.decode('utf-8').splitlines():
                        if event=='data: [DONE]':
                            done=True
                        elif event.startswith('data: '):
                            data=json.loads(event[6:])
                            if 'error' in data:
                                raise RuntimeError(data['error'])
                            if data.get('content'):
                                if first is None:
                                    first=time.perf_counter()-begin
                                reply.append(data['content'])
                            if 'trace' in data:
                                trace=data['trace']
            finally:
                response.close()
            saved=Message.objects.filter(friend=friend).order_by('-id').first()
            text_out=''.join(reply)
            assert done and text_out and saved.output==text_out and saved.user_message==text
            return {'user':text,'reply':text_out,'tasks':trace.get('reply_tasks',[]),
                    'seconds':round(time.perf_counter()-begin,3),'first_text_s':round(first,3),
                    'tokens':saved.total_tokens}
        for case in fixtures:
            if case['id'] not in known_cases:
                continue
            friend=new_friend(case['slug'])
            rows=[chat(friend,turn) for turn in case['messages']]
            if case['slug']=='mugi':
                Message.objects.bulk_create([Message(friend=friend,user_message=f'这一页是第{i+1}幅小画。',
                                                      output='嗯，我看到了。') for i in range(12)])
                rows.append(chat(friend,'今天想把模型船刷成海蓝色，你觉得呢？'))
                rows.append(chat(friend,'以后可以叫我主人了。'))
                rows.append(chat(friend,'我把船帆放在桌上了。'))
            result[case['id']]=rows
        result['ordinary']=[chat(new_friend('hotaru'),'下雨的时候你喜欢听什么声音？')]
        for slug, title in OTHER_TITLES.items():
            friend = new_friend(slug)
            result[f'restore-{slug}'] = [
                chat(friend, f'以后别叫我{title}。'),
                chat(friend, f'现在可以叫我{title}了，请用这个称呼喊我一声。'),
            ]
    checks = check_outputs(result)
    path = OUT / 'http-smoke-final.json'
    path.write_text(json.dumps({'cases': result, 'checks': checks}, ensure_ascii=False, indent=2), encoding='utf-8')
    print(checks)
    if not all(checks.values()):
        raise SystemExit(1)


if __name__=='__main__':
    main()
