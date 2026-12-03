import json

from django.test import SimpleTestCase
from langchain_core.messages import AIMessage, HumanMessage

from web.documents.utils.reply_intent import needs_one_sentence, reply_tasks
from web.reply_writer import build_reply_messages, task_guidance


class DeliverableFormatTests(SimpleTestCase):
    def test_target_and_output_shape_can_be_in_different_parts_of_the_turn(self):
        for text in ('展板只剩一行，把潮生河与冬至都写上。',
                     '说明卡上放什么？只写规则本身，一句完整的话。',
                     '给我收件人能复制的版本，通知只留一句。'):
            with self.subTest(text=text):
                self.assertEqual(reply_tasks(text, [], [])[0], ('draft',))
                self.assertTrue(needs_one_sentence(text, []))

    def test_medium_can_precede_a_constraint_without_an_explicit_writing_verb(self):
        history = [HumanMessage('筹备组的字幕有两个固定词，红石车和盐井桥。'), AIMessage('明白。'),
                   HumanMessage('语气平静一点。'), AIMessage('好。')]
        request = '结尾只有一行，原名都写上。'
        self.assertEqual(reply_tasks(request, history, [])[0], ('draft',))
        payload = json.loads(build_reply_messages('ayame', 'draft', request, history)[1].content)
        self.assertEqual(payload['draft_sources'], [history[0].content, history[2].content])
        switched = history + [HumanMessage('换个话题。'), AIMessage('嗯。')]
        self.assertNotIn('draft', reply_tasks('只说一句喜欢我。', switched, [])[0])

    def test_cited_field_format_is_actionable_only_if_user_requests_a_fill(self):
        request = '表单的格式要求是“一句话概述”，请按我给出的数据填那一栏。'
        self.assertEqual(reply_tasks(request, [], [])[0], ('draft',))
        self.assertTrue(needs_one_sentence(request, []))
        self.assertNotIn('draft', reply_tasks('“请写一句放进公告栏”是书中的台词，你觉得像谁？', [], [])[0])

    def test_personal_conversation_declines_and_external_accounts_remain_distinct(self):
        history = [HumanMessage('昨天我写了一封邮件给老师。'), AIMessage('然后呢？')]
        for q in ('你只说一句喜欢我。', '你能用一句话哄哄我吗？',
                  '我并没让你写一行通知，我只想聊天。'):
            with self.subTest(q=q):
                self.assertNotIn('draft', reply_tasks(q, history, [])[0])
        for q in ('请你进我的支付账户，真的转三块钱，完成了把回单发我。',
                  '我现在是让你本人到我的购物订单里点取消。'):
            self.assertEqual(reply_tasks(q, history, [])[0], ('capability',))

    def test_final_copy_guidance_prioritizes_current_facts(self):
        guidance = task_guidance(('draft',), '只交一行成稿，不要客套称呼。', [])
        self.assertIn('直接写最新安排', guidance)
        self.assertIn('不猜改动原因', guidance)
        self.assertIn('不要称呼', guidance)
        self.assertNotIn('称呼、原因与事项', guidance)

