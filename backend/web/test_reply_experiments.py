import asyncio
from unittest.mock import AsyncMock, Mock

from django.test import SimpleTestCase
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from web.management.commands.compare_reply_methods import ReplyMethods


class ReviewReplyTests(SimpleTestCase):
    def test_cross_review_repairs_missing_revision(self):
        research = Mock()
        research.ask = AsyncMock(side_effect=[{'issue': '错称已经发送', 'reply': ''},
                                              {'reply': '我可以帮你写，你自己发。'}])
        methods = ReplyMethods(research)
        methods.draft = AsyncMock(return_value=AIMessage('我已经发了。'))
        messages = [SystemMessage('测试角色'), HumanMessage('能替我发吗？')]

        result = asyncio.run(methods.respond('cross_review', 'ayame', messages[-1].content, messages))

        self.assertEqual(result.content, '我可以帮你写，你自己发。')
        self.assertEqual(research.ask.await_count, 2)
        self.assertTrue(methods.log[0]['changed'])
        self.assertFalse(methods.log[0]['fallback'])

    def test_unusable_revision_keeps_and_records_the_draft(self):
        research = Mock()
        research.ask = AsyncMock(side_effect=[{'issue': '答非所问'}, {'reply': ' '}])
        methods = ReplyMethods(research)
        methods.draft = AsyncMock(return_value=AIMessage('来聊点其他的吧。'))
        messages = [SystemMessage('测试角色'), HumanMessage('能替我发吗？')]

        result = asyncio.run(methods.respond('cross_review', 'ayame', messages[-1].content, messages))

        self.assertEqual(result.content, '来聊点其他的吧。')
        self.assertTrue(methods.log[0]['fallback'])

    def test_selective_review_leaves_untriggered_turn_single_call(self):
        research = Mock()
        research.ask = AsyncMock()
        methods = ReplyMethods(research)
        methods.draft = AsyncMock(return_value=AIMessage('那件小事挺有意思的。'))
        messages = [SystemMessage('测试角色'), HumanMessage('今天路口有一只猫。')]

        asyncio.run(methods.respond('selective', 'hika', messages[-1].content, messages))

        methods.draft.assert_awaited_once()
        research.ask.assert_not_awaited()
