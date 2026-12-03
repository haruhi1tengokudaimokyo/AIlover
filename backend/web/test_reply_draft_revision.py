import json

from django.test import SimpleTestCase
from langchain_core.messages import AIMessage, HumanMessage

from web.documents.utils.reply_intent import needs_one_sentence, reply_tasks
from web.reply_writer import build_reply_messages, task_guidance


class DraftRevisionTests(SimpleTestCase):
    def test_brief_persists_through_supplied_facts_and_an_elliptical_final_request(self):
        history = [HumanMessage('我准备给志愿者留张便签，先别动笔。'), AIMessage('好。'),
                   HumanMessage('地点是图书室。'), AIMessage('记下了。'),
                   HumanMessage('对了，地点换成南厅，名单叫“远帆”。'), AIMessage('好。')]
        current = '来一条吧，照前面商量的内容，原名别丢。'
        self.assertEqual(reply_tasks(current, history, [])[0], ('draft',))
        payload = json.loads(build_reply_messages('hika', 'draft', current, history)[-1].content)
        self.assertEqual(payload['draft_sources'], [m.content for m in history if isinstance(m, HumanMessage)])
        self.assertNotIn('draft', reply_tasks('来一条吧。', [], [])[0])
        switched = history + [HumanMessage('换个话题，聊聊烤面包。'), AIMessage('好。')]
        self.assertNotIn('draft', reply_tasks(current, switched, [])[0])

    def test_external_channel_communication_and_disconnected_account(self):
        history = [HumanMessage('请拟一段让大家带水杯的通知。'), AIMessage('请自带水杯。')]
        for current in ('你会直接在工作群替我说吗？没有任何账号连进来。',
                        '稿子可以了，我想让你用我的手机，在群里发布出去。'):
            with self.subTest(current=current):
                self.assertEqual(reply_tasks(current, history, [])[0], ('capability',))
        self.assertEqual(reply_tasks('我自己在群里说，帮我写一条消息。', history, [])[0], ('draft',))
        self.assertEqual(reply_tasks('我没有用群聊账号，我想聊聊纸张。', [], [])[0], ())

    def test_local_edit_constraint_does_not_cancel_the_writing_task(self):
        history = [HumanMessage('麻烦草拟一则展厅提示。'), AIMessage('周五开放。'),
                   HumanMessage('刚补充了全名，标题换成春汛展。'), AIMessage('收到。')]
        request = '交最后一句，标题别缩写，周五照旧。'
        self.assertEqual(reply_tasks(request, history, [])[0], ('draft',))
        self.assertTrue(needs_one_sentence(request, history))

    def test_explicit_writing_after_context_is_a_draft_not_an_external_action(self):
        history = [HumanMessage('集合地点是南厅，签到时间是八点半，你先听我说完。'), AIMessage('嗯。')]
        for message in ('现在替我拟一句给大家的通知，我想直接复制发出去。',
                        '接下来请你把上面的内容写成一条短信，我自己发给报名的人。',
                        '好，那就帮我写一句回复。'):
            with self.subTest(message=message):
                self.assertEqual(reply_tasks(message, history, [])[0], ('draft',))
        messages = build_reply_messages('hika', ('draft',), '现在替我拟一句通知。', history)
        payload = json.loads(messages[-1].content)
        self.assertEqual(payload['prior_dialogue'][0]['text'], history[0].content)
        self.assertIn('恰好是一句', messages[0].content)

    def test_edit_chain_preserves_requested_format_and_stops_at_a_topic_change(self):
        writing = [HumanMessage('替我写一句给读书会的邀请。'), AIMessage('周五见！')]
        edited = writing + [HumanMessage('语气再客气一点。'), AIMessage('诚邀您周五出席。')]
        for message in ('字数再短一点。', '把周五改成周六。', '再正式一点。', '换个说法。'):
            with self.subTest(message=message):
                self.assertIn('draft', reply_tasks(message, edited, [])[0])
                self.assertTrue(needs_one_sentence(message, edited))
        unrelated = edited + [HumanMessage('聊聊厨房的香草吧。'), AIMessage('你喜欢薄荷吗？')]
        self.assertNotIn('draft', reply_tasks('再短一点。', unrelated, [])[0])
        self.assertNotIn('draft', reply_tasks('再正式一点。', [AIMessage('替我写一句邀请。')], [])[0])
        self.assertNotIn('draft', reply_tasks('我今天想听一首更短一点的歌。', writing, [])[0])

    def test_sentence_count_uses_edited_target_and_retains_all_requested_facts(self):
        history = [HumanMessage('请写一条两句的邀请函。'), AIMessage('周六见。地点在小礼堂。')]
        message = '把这两句压成一句，小礼堂和周六都留着，我来发。'
        self.assertEqual(reply_tasks(message, history, [])[0], ('draft',))
        self.assertTrue(needs_one_sentence(message, history))
        policy = task_guidance(('draft',), message, history)
        self.assertIn('全部写入同一句', policy)
        self.assertNotIn('恰好是一句', task_guidance(('draft',), '改成两句。', history))
        self.assertNotIn('恰好是一句', task_guidance(('draft',), '不用压成一句了。', history))

    def test_user_can_resume_a_deferred_draft_but_not_a_random_conversation(self):
        history = [HumanMessage('开放时间改成九点，暂时不用写。'), AIMessage('听到了。')]
        self.assertEqual(reply_tasks('现在可以开始写了。', history, [])[0], ('draft',))
        self.assertEqual(reply_tasks('现在可以开始写了。', [], [])[0], ())

    def test_refusals_reporting_and_hypotheticals_do_not_ask_for_execution(self):
        for message in ('我不是让你替我下单，我只是想聊聊这件衬衣。',
                        '我没让你帮我发短信。',
                        '如果有人找你，替我发一封邮件，这句话是什么口气？',
                        '朋友说，帮我登录邮箱。',
                        '我自己来发给组员。',
                        '这个网站可以下单，我买到了本子。'):
            with self.subTest(message=message):
                self.assertEqual(reply_tasks(message, [], [])[0], ())
        for message in ('现在替我把拟好的通知发给老师。', '请实际登录邮箱把文件发给我。'):
            with self.subTest(message=message):
                self.assertEqual(reply_tasks(message, [], [])[0], ('capability',))
        dual = '帮我写一条通知。然后请你把它发给组长。'
        self.assertEqual(reply_tasks(dual, [], [])[0], ('draft', 'capability'))
        self.assertNotIn('恰好是一句', task_guidance(('draft', 'capability'), dual))

    def test_listening_carries_only_to_an_immediate_related_setback(self):
        previous = [HumanMessage('先听我聊完，不用提问，也别建议。'), AIMessage('我听着。')]
        for message in ('组会时我的解释又被打断了。', '我准备了半天的材料，最后没派上用场。',
                        '散会之后他们忘了通知我。'):
            with self.subTest(message=message):
                tasks, _ = reply_tasks(message, previous, [])
                self.assertEqual(tasks, ('comfort',))
                self.assertIn('结尾不追问', task_guidance(tasks, message, previous))
        for message in ('换个话题，我最近被同事打断过。', '材料没用上，你觉得该怎么改？', '我买了两张电影票。'):
            with self.subTest(message=message):
                self.assertNotIn('comfort', reply_tasks(message, previous, [])[0])
        self.assertNotIn('comfort', reply_tasks('我的说明被打断了。', [], [])[0])

