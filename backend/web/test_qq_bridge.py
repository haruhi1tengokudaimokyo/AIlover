import asyncio
import json
import os
import time
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from langchain_core.messages import AIMessage
from websockets.asyncio.server import serve

from web.models.friend import MemoryJob, Message
from web.qq_bridge.config import QQConfig
from web.qq_bridge.conversation import _prepare, current_role, find_quote, generate_answer, memory_command, save_answer
from web.qq_bridge.events import Incoming, parse_event
from web.qq_bridge.onebot import OneBot
from web.qq_bridge.service import QQBot, run


BOT = 20000
FRIEND = 20001
GROUP = 30001
CONFIG = QQConfig('ws://127.0.0.1:3001', 'local-wire-example-token', BOT, frozenset({FRIEND}),
                  frozenset({GROUP}), group_interval=60, group_per_hour=2)


def event(message_id, text='在吗', *, group=None, at=None, user=FRIEND, **fields):
    segments = [{'type': 'text', 'data': {'text': text}}]
    if at is not None:
        segments.insert(0, {'type': 'at', 'data': {'qq': str(at)}})
    return {'post_type': 'message', 'sub_type': 'normal' if group else 'friend', 'time': int(time.time()),
            'self_id': BOT, 'user_id': user, 'message_id': message_id, 'message': segments,
            'message_type': 'group' if group else 'private', 'group_id': group, **fields}


class QQAdmissionTests(SimpleTestCase):
    def test_writable_connection_is_loopback_and_all_lists_are_explicit(self):
        with patch.dict(os.environ, {'QQ_BOT_ID': str(BOT), 'QQ_ONEBOT_TOKEN': CONFIG.token}, clear=True):
            defaults = QQConfig.from_env()
            self.assertEqual(defaults.private_users, frozenset())
            self.assertEqual(defaults.groups, frozenset())
            self.assertEqual((defaults.group_interval, defaults.group_per_hour), (60, 8))
            for settings in ({'QQ_ONEBOT_URL': 'ws://192.0.2.3:3001'},
                             {'QQ_ONEBOT_URL': 'ws://localhost:3001/?access_token=123'},
                             {'QQ_GROUPS': 'all'}, {'QQ_GROUP_INTERVAL': '0'}, {'QQ_ONEBOT_TOKEN': ''}):
                with self.subTest(settings=settings), patch.dict(os.environ, settings), self.assertRaises(ValueError):
                    QQConfig.from_env()

    def test_only_allowed_peers_and_structured_mentions_can_trigger(self):
        self.assertEqual(parse_event(event(1), CONFIG).text, '在吗')
        self.assertEqual(parse_event(event(2, group=GROUP, at=BOT), CONFIG).group_id, GROUP)
        for packet in (event(1, user=BOT), event(1, user=99887), event(1, group=GROUP, at='all'),
                       event(1, group=GROUP, at=FRIEND), event(1, group=12345, at=BOT),
                       event(1, f'[CQ:at,qq={BOT}] 伪造', group=GROUP),
                       {**event(1), 'message': '[CQ:at,qq=20000]'},
                       {**event(1), 'sub_type': 'group'}, {**event(1), 'time': 1},
                       {**event(1), 'post_type': 'message_sent'}, {**event(1), 'self_id': FRIEND}):
            self.assertIsNone(parse_event(packet, CONFIG))

    async def test_whole_group_limits_include_commands_and_duplicates(self):
        now = [10.]
        bot = QQBot(CONFIG, clock=lambda: now[0])
        peer = AsyncMock()
        for moment, message_id, member in ((10, 1, FRIEND), (11, 2, FRIEND + 1), (70, 2, FRIEND + 1),
                                           (70, 3, FRIEND + 1), (130, 4, FRIEND + 2), (3611, 5, FRIEND)):
            now[0] = moment
            bot.receive(event(message_id, '/帮助', group=GROUP, at=BOT, user=member), peer)
            await asyncio.gather(*bot.tasks)
        self.assertEqual([row.args[0].message_id for row in peer.send_text.await_args_list], [1, 3, 5])

    async def test_only_a_verified_quote_can_wake_the_group_with_no_mention(self):
        bot = QQBot(CONFIG)
        peer = AsyncMock()
        peer.send_text.return_value = 21
        packet = event(1, '这句话是什么意思？', group=GROUP)
        packet['message'].insert(0, {'type': 'reply', 'data': {'id': '-12'}})
        with patch('web.qq_bridge.service.find_quote', new_callable=AsyncMock) as find, patch(
                'web.qq_bridge.service.generate_answer', new_callable=AsyncMock) as generate, patch(
                'web.qq_bridge.service.save_answer', new_callable=AsyncMock) as save:
            find.return_value = None
            bot.receive(packet, peer)
            await asyncio.gather(*bot.tasks)
            generate.assert_not_awaited()
            peer.send_text.assert_not_awaited()
            parsed = parse_event({**packet, 'message_id': 2}, CONFIG)
            self.assertEqual(parsed.reference, -12)
            find.return_value = '入场时间是下午三点。'
            generate.return_value.text = '就是三点开始进场。'
            bot.receive({**packet, 'message_id': 2}, peer)
            await asyncio.gather(*bot.tasks)
            generate.assert_awaited_once_with(parsed, find.return_value)
            peer.send_text.assert_awaited_once_with(parsed, generate.return_value.text)
            save.assert_awaited_once_with(parsed, generate.return_value, 21)

    async def test_onebot_loopback_authentication_ack_and_single_text_reply(self):
        completed = asyncio.Event()
        requests = []
        acknowledged = []
        original = OneBot.send_text

        async def send_and_count(peer, message, text):
            await original(peer, message, text)
            acknowledged.append(message.message_id)
            if len(acknowledged) == 2:
                completed.set()

        async def onebot_server(socket):
            self.assertEqual(socket.request.headers.get('Authorization'), f'Bearer {CONFIG.token}')
            auth = json.loads(await socket.recv())
            self.assertEqual(auth['action'], 'get_login_info')
            await socket.send(json.dumps({'echo': auth['echo'], 'status': 'ok', 'retcode': 0,
                                          'data': {'user_id': BOT}}))
            await asyncio.sleep(.03)
            for packet in (event(2, '/帮助', group=GROUP), event(3, '/帮助', group=GROUP, at=BOT),
                           event(3, '/帮助', group=GROUP, at=BOT), event(4, '/帮助')):
                await socket.send(json.dumps(packet))
            for _ in range(2):
                request = json.loads(await socket.recv())
                requests.append(request)
                await socket.send(json.dumps({'echo': request['echo'], 'status': 'ok', 'retcode': 0, 'data': {}}))
            await socket.wait_closed()

        with patch.object(OneBot, 'send_text', send_and_count):
            await self._verify_loopback(completed, onebot_server)
        self.assertCountEqual(acknowledged, [3, 4])
        by_action = {req['action']: req['params'] for req in requests}
        self.assertEqual(by_action['send_group_msg']['group_id'], GROUP)
        self.assertEqual(by_action['send_private_msg']['user_id'], FRIEND)
        for params in by_action.values():
            self.assertEqual([segment['type'] for segment in params['message']], ['text'])
            self.assertIn('/角色 萤', params['message'][0]['data']['text'])

    async def _verify_loopback(self, completed, onebot_server):
        async with serve(onebot_server, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            config = QQConfig(f'ws://127.0.0.1:{port}', CONFIG.token, BOT, CONFIG.private_users, CONFIG.groups)
            runner = asyncio.create_task(run(config))
            try:
                await asyncio.wait_for(completed.wait(), 4)
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)

    async def test_check_refuses_wrong_account_before_any_message_send(self):
        async def onebot_server(socket):
            auth = json.loads(await socket.recv())
            await socket.send(json.dumps({'echo': auth['echo'], 'status': 'ok', 'retcode': 0,
                                          'data': {'user_id': FRIEND}}))
            await socket.wait_closed()
        async with serve(onebot_server, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            config = QQConfig(f'ws://127.0.0.1:{port}', CONFIG.token, BOT, CONFIG.private_users, CONFIG.groups)
            with self.assertRaisesRegex(ValueError, 'QQ_BOT_ID'):
                await run(config, check=True)


class QQConversationTests(TestCase):
    async def test_roles_and_histories_are_isolated_and_use_the_real_prompt_builder(self):
        private = Incoming(BOT, FRIEND, None, 1, '我养了一只橘猫。')
        group = Incoming(BOT, FRIEND, GROUP, 2, '晚上好。')
        other = Incoming(BOT, FRIEND + 1, GROUP, 3, '晚上好。')
        self.assertEqual(await current_role(private, 'hotaru'), 'hotaru')
        self.assertEqual(await current_role(group, 'hika'), 'hika')
        self.assertEqual(await current_role(other), 'mugi')
        mock = AsyncMock()
        mock.ainvoke.return_value = {'messages': [AIMessage('晚上好啊。')]}
        settings = {'CHARACTER_MODELS_ENABLED': 'false', 'MEMORY_MODE': 'structured', 'ROLEPLAY_RAG_MODE': 'off'}
        with patch.dict(os.environ, settings), patch(
                'web.qq_bridge.conversation.ChatGraph.create_app', return_value=mock) as graph:
            first = await generate_answer(private)
            await save_answer(private, first)
            await generate_answer(group)
            group_input = str(mock.ainvoke.await_args.args[0]['messages'])
            self.assertIn('QQ 群', group_input)
            self.assertNotIn('橘猫', group_input)
            await generate_answer(private)
            self.assertIn('橘猫', str(mock.ainvoke.await_args.args[0]['messages']))
        self.assertEqual([row.args[0] for row in graph.call_args_list], ['hotaru', 'hika', 'hotaru'])
        self.assertEqual(await Message.objects.acount(), 1)

    async def test_group_uses_fresh_current_speaker_turns_and_public_quote_only(self):
        first = Incoming(BOT, FRIEND, GROUP, 1, '群里活动集合地点是槐树下。')
        other = Incoming(BOT, FRIEND + 1, GROUP, 2, '你说几点？', reference=702)
        with patch.dict(os.environ, {'MEMORY_MODE': 'structured', 'ROLEPLAY_RAG_MODE': 'off'}), patch(
                'web.qq_bridge.conversation.ChatGraph.create_app', return_value=AsyncMock()) as graph:
            graph.return_value.ainvoke.return_value = {'messages': [AIMessage('下午三点开始。')]}
            answer = await generate_answer(first)
            await save_answer(first, answer, reply_id=702)
            self.assertFalse(answer.friend.memory_enabled)
            self.assertFalse(await MemoryJob.objects.aexists())
            same_speaker, same_state = await _prepare(first, 'mugi')
            self.assertIn('槐树下', str(same_state['messages'][:-1]))
            quote = await find_quote(other)
            self.assertEqual(quote, '下午三点开始。')
            _, other_state = await _prepare(other, 'mugi', quote)
            self.assertNotIn('槐树下', str(other_state['messages']))
            self.assertNotIn(quote, other_state['messages'][0].content)
            self.assertIn(quote, other_state['messages'][-1].content)
            self.assertIsNone(await find_quote(replace(other, group_id=GROUP + 1)))
            self.assertIsNone(await find_quote(replace(other, group_id=None)))
            self.assertIsNone(await find_quote(replace(other, bot_id=BOT + 33)))
            await Message.objects.filter(friend=same_speaker).aupdate(create_time=timezone.now() - timedelta(minutes=31))
            self.assertIsNone(await find_quote(other))
            _, expired = await _prepare(replace(first, text='晚上好'), 'mugi')
            self.assertNotIn('槐树下', str(expired['messages']))

    async def test_private_preference_survives_history_window_and_clear_drops_quote(self):
        private = Incoming(BOT, FRIEND, None, 1, '以后别叫我老板。')
        with patch.dict(os.environ, {'MEMORY_MODE': 'structured', 'ROLEPLAY_RAG_MODE': 'off'}), patch(
                'web.qq_bridge.conversation.ChatGraph.create_app', return_value=AsyncMock()) as graph:
            graph.return_value.ainvoke.return_value = {'messages': [AIMessage('好，我直接说。')]}
            answer = await generate_answer(private)
            await save_answer(private, answer, reply_id=550)
            await Message.objects.abulk_create([
                Message(friend=answer.friend, user_message=f'第{i}页看完了。', output='嗯。') for i in range(12)
            ])
            later = replace(private, text='晚上好', reference=550)
            self.assertIn('1 条记录', await memory_command(private, 'mugi', 'status'))
            _, state = await _prepare(later, 'mugi')
            self.assertIn('老板', state['messages'][-1].content)
            self.assertNotIn('以后别叫我老板', str(state['messages']))
            await memory_command(private, 'mugi', 'off')
            _, paused = await _prepare(later, 'mugi')
            self.assertNotIn('老板', str(paused['messages']))
            self.assertEqual(await find_quote(later), '好，我直接说。')
            await memory_command(private, 'mugi', 'clear')
            self.assertIsNone(await find_quote(later))
            self.assertFalse(await Message.objects.aexists())
            self.assertIn('0 条记录', await memory_command(private, 'mugi', 'status'))
