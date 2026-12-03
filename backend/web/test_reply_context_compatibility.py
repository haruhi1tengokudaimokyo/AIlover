import json
import os
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from langchain_core.messages import AIMessage, HumanMessage

from web.documents.utils.reply_intent import WRITER_MARKER
from web.models.character import Character
from web.models.friend import Friend, SystemPrompt
from web.models.user import UserProfile
from web.reply_writer import build_reply_messages
from web.views.friend.message.chat.chat import add_system_prompt


class ReplyContextCompatibilityTests(TestCase):
    def setUp(self):
        card = json.loads((Path(settings.BASE_DIR) / 'seed_cards' / 'ayame.json').read_text('utf-8'))
        owner = UserProfile.objects.create(user=User.objects.create_user(username='reply-context'))
        character = Character.objects.create(author=owner, **{key:card[key] for key in ('slug','name','profile','greeting')})
        self.friend = Friend.objects.create(me=owner, character=character)
        self.task = '帮我写一句通知，开会改到周五。'
        self.enterContext(patch.dict(os.environ, {
            'MEMORY_MODE':'structured','ROLEPLAY_RAG_MODE':'off','ROLEPLAY_IDENTITY_MODE':'real_user',
            'STORY_CONTEXT_BUDGET':'16000','CHAT_TASK_MODEL':'fixture','WRITER_TEST_KEY':'test',
        }))
        self.enterContext(patch('web.views.friend.message.chat.chat.character_route',
                                return_value={'provider':'dashscope','key_env':'WRITER_TEST_KEY'}))

    def render(self, current=None, history=(), *, guidance=''):
        current = current or self.task
        result = add_system_prompt({'messages':[*history,HumanMessage(current)]},self.friend,current,reply_guidance=guidance)
        self.assertTrue(result['messages'][0].additional_kwargs.get(WRITER_MARKER))
        return result

    def test_unedited_card_preserves_wire_and_configured_prompts(self):
        SystemPrompt.objects.create(title='回复',order_number=1,prompt='已有管理员指引。')
        history = [AIMessage(self.friend.character.greeting),HumanMessage('办公室几点开门？'),AIMessage('还没确定。')]
        expected = build_reply_messages('ayame',('draft',),self.task,history)
        expected[0].content = '已有管理员指引。\n' + expected[0].content + '\n实验追加说明。'
        actual = self.render(history=history,guidance='实验追加说明。')
        self.assertEqual([(m.type,m.content) for m in actual['messages']],[(m.type,m.content) for m in expected])
        self.assertEqual(actual['trace'],{'reply_tasks':['draft']})

    def test_protagonist_and_edited_card_use_normal_character_contract(self):
        with patch.dict(os.environ,{'ROLEPLAY_IDENTITY_MODE':'protagonist'}):
            result = self.render()
            self.assertEqual(result['trace']['reply_context_reason'],'identity')
            self.assertEqual(result['trace']['context']['identity'],'protagonist')
            self.assertIn('用户扮演原作主角',result['messages'][0].content)
            self.assertNotIn('直接对真实用户说中文',result['messages'][0].content)
        self.friend.character.name = '用户指定的角色名'
        self.friend.character.profile = '这张用户自己的角色卡要求习惯用敬语。'
        result = self.render()
        self.assertEqual(result['trace']['reply_context_reason'],'character_card')
        self.assertIn(self.friend.character.name,result['messages'][0].content)
        self.assertIn(self.friend.character.profile,result['messages'][0].content)
        self.assertIn('draft',result['trace']['reply_tasks'])

    def test_legacy_summary_and_legacy_style_are_budgeted_and_retirement_is_respected(self):
        self.friend.memory = '用户仍保留火车站寄来的明信片。'
        with patch.dict(os.environ,{'MEMORY_MODE':'legacy','ROLEPLAY_RAG_MODE':'legacy'}), patch(
                'web.documents.utils.style_retriever.retrieve',return_value=['测试用的旧台词风格。']):
            result = self.render()
            trace = result['trace']['context']
            self.assertEqual(result['trace']['reply_context_reason'],'legacy_memory')
            self.assertIn('legacy_summary',trace['injected_ids']['memory'])
            self.assertTrue(trace['injected_ids']['style'])
            self.assertIn(self.friend.memory,result['messages'][-1].content)
            self.friend.memory_legacy_retired = True
            result = self.render()
            self.assertNotIn(self.friend.memory,result['messages'][-1].content)
            self.assertNotIn('reply_context_reason',result['trace'])

    def test_large_compact_input_uses_normal_budget_and_complete_recent_pairs(self):
        history = [HumanMessage('甲'*950),AIMessage('乙'*950)]*4
        facts = [{'id':f'memory:{i}','version':2,'text':f'{i}'+('丙'*370)} for i in range(12)]
        with patch('web.views.friend.message.memory.structured.retrieve_memories',return_value=facts):
            result = self.render(history=history)
        trace = result['trace']['context']
        self.assertEqual(result['trace']['reply_context_reason'],'budget')
        self.assertLessEqual(trace['estimated_token_upper_bound'],16000)
        self.assertEqual(trace['history_messages_kept'] % 2,0)
        self.assertGreater(trace['history_messages_dropped'],0)
        self.assertTrue(trace['injected_ids']['memory'])

    def test_older_turns_survive_when_normal_budget_fits(self):
        history = [m for i in range(5) for m in (HumanMessage(f'来自用户的旧消息{i}'),AIMessage(f'回复{i}'))]
        result = self.render(history=history)
        self.assertEqual(result['trace']['reply_context_reason'],'history')
        self.assertEqual(result['trace']['context']['history_messages_kept'],len(history))
        self.assertEqual(result['messages'][1].content,history[0].content)

    def test_lore_and_a_referenced_followup_keep_retrieved_sources(self):
        evidence = [{'id':'lore:fixture','text':'仅供测试的作品事实。'}]
        with patch.dict(os.environ,{'ROLEPLAY_RAG_MODE':'story'}), \
                patch('web.documents.utils.story_retriever.LoreRetriever.retrieve',return_value=(evidence,{})), \
                patch('web.documents.utils.story_retriever.StyleRetriever.retrieve',return_value=([],{})):
            for current,history in (
                ('帮我写一段介绍，按原作来。',()),
                ('那帮我写一句能介绍给朋友的话。',[HumanMessage('你在原作里的身份是什么？'),AIMessage('你想了解哪一段？')]),
            ):
                with self.subTest(current=current):
                    result = self.render(current,history)
                    self.assertEqual(result['trace']['reply_context_reason'],'lore')
                    self.assertIn('lore:fixture',result['trace']['context']['injected_ids']['lore'])
                    self.assertIn('仅供测试的作品事实',result['messages'][-1].content)
