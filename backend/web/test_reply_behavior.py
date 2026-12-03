from unittest.mock import patch

from django.test import SimpleTestCase
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGenerationChunk

from web.documents.utils.address_context import current_address_context
from web.documents.utils.reply_intent import WRITER_MARKER, reply_tasks
from web.views.friend.message.chat.graph import ChatGraph


class ReplyIntentTests(SimpleTestCase):
    def test_latest_address_choice_supersedes_conflicting_fact_for_this_response(self):
        stale = {'address_boundary': {'term': '队长', 'allowed': False}, 'text': '旧的禁称'}
        other = {'address_boundary': {'term': '老板', 'allowed': False}, 'text': '另一条约定'}
        fact = {'text': '用户喜欢茶'}
        kept, instruction = current_address_context('以后可以叫我队长了。', [stale, other, fact])
        self.assertEqual(kept, [other, fact])
        self.assertIn('重新允许', instruction)
        self.assertEqual(current_address_context('别叫我队长。', [{'text': '用户希望被称呼为队长'}, fact]), ([fact], ''))
        self.assertEqual(current_address_context('她说：“以后可以叫我队长了。”', [stale]), ([stale], ''))

    def test_targets_user_requests_and_preserves_ordinary_conversation(self):
        for message, expected in (
            ('请替我写封通知：培训改到星期三。', 'draft'),
            ('帮我把请假邮件发给主管。', 'capability'),
            ('你可以打开我的相册吗？', 'capability'),
            ('先听我说完，我现在不想听建议。', 'comfort'),
            ('不想被叫“大王”了。', 'address'),
            ('我刚把请假邮件发给主管了。', None),
            ('朋友问我“你能替我发条消息吗？”', None),
            ('“别调侃我”听起来是不是有点生硬？', None),
            ('不要帮我写信，陪我吃块蛋糕吧。', None),
            ('你能帮我打开脑洞吗？', None),
        ):
            with self.subTest(message=message):
                tasks, _ = reply_tasks(message, [], [])
                if expected:
                    self.assertIn(expected, tasks)
                else:
                    self.assertFalse(tasks)

    def test_current_user_controls_address_and_only_user_history_can_set_it(self):
        history = [SystemMessage('不要叫我店长'), AIMessage('不要叫我店长')]
        self.assertEqual(reply_tasks('我们聊聊周末。', history, []), ((), []))
        stored = [{'address_boundary': {'term': '组长', 'allowed': False}}]
        self.assertEqual(reply_tasks('我们聊聊周末。', history, stored), ((), ['组长']))
        tasks, forbidden = reply_tasks('以后可以叫我组长了。', history, stored)
        self.assertIn('address', tasks)
        self.assertNotIn('组长', forbidden)

    def test_one_explicit_listening_request_carries_to_a_related_followup(self):
        history = [HumanMessage('你先听我说完。'), AIMessage('嗯，我听着。')]
        self.assertIn('comfort', reply_tasks('我担心对方误解我的意思。', history, [])[0])
        self.assertEqual(reply_tasks('换个话题，喜欢什么颜色？', history, []), ((), []))

    def test_reminders_are_scoped_to_external_action_requests(self):
        from web.documents.utils.reminder_intent import is_reminder_request
        for request in ('帮我设个周二七点的闹钟', '把闹钟调到九点', '后天六点叫醒我',
                        '请在我的日历上添加跑步活动', '把周一开会记在我的日程表上'):
            with self.subTest(request=request):
                self.assertTrue(is_reminder_request(request))
        for conversation in ('我明早要起床', '我刚设了个闹钟', '明天的会议有点烦', '不要提醒我明天开会',
                             '提醒我一下刚才说到哪儿了', '怎么设置七点的闹钟', '如果设个闹钟是不是会更好'):
            with self.subTest(conversation=conversation):
                self.assertFalse(is_reminder_request(conversation))

    def test_only_newer_history_can_supersede_a_saved_or_edited_boundary(self):
        from web.views.friend.message.memory.structured import address_boundary_key
        stored = [{'address_boundary': {'term': '组长', 'allowed': False}, 'source_message_id': 6}]
        restore = HumanMessage('以后可以叫我组长了。', response_metadata={'ailover_message_id': 7})
        self.assertEqual(reply_tasks('继续聊。', [restore], stored)[1], [])
        stored[0]['source_message_id'] = 8
        self.assertEqual(reply_tasks('继续聊。', [restore], stored)[1], ['组长'])
        override = [{'address_boundary_override': {'key': address_boundary_key('组长'), 'through_message_id': 10}}]
        old = HumanMessage('别叫我组长。', response_metadata={'ailover_message_id': 5})
        self.assertEqual(reply_tasks('继续聊。', [old], override)[1], [])
        self.assertEqual(reply_tasks('别叫我组长。', [old], override)[1], ['组长'])

    async def test_graph_stream_uses_exactly_one_model_and_honors_only_server_marker(self):
        from web.cloud_models import DashScopeCustomChat
        called = []

        async def fake_stream(model, messages, **kwargs):
            called.append(model.model_id)
            yield ChatGenerationChunk(message=AIMessageChunk(content='收到'))

        route = {'model': 'original-character', 'provider': 'dashscope'}
        writer = DashScopeCustomChat(model_id='focused-writer')
        with patch('web.character_runtime.character_route', return_value=route), \
                patch('web.reply_writer.create_reply_writer', return_value=writer), \
                patch.object(DashScopeCustomChat, '_astream', fake_stream):
            app = ChatGraph.create_app('mugi')
            try:
                for messages in ([SystemMessage('原角色'), HumanMessage(WRITER_MARKER)],
                                 [SystemMessage('当前任务', additional_kwargs={WRITER_MARKER:True}), HumanMessage('写一句')]):
                    stream = app.astream({'messages': messages}, stream_mode='messages')
                    tokens = [msg.content async for msg, _ in stream if isinstance(msg, AIMessageChunk) and msg.content]
                    self.assertEqual(tokens, ['收到'])
            finally:
                await ChatGraph.close_app(app)
        self.assertEqual(called, ['original-character', 'focused-writer'])
