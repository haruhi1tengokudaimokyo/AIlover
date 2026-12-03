from datetime import timedelta
import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils.timezone import now
from langchain_core.messages import HumanMessage

from web.models.character import Character
from web.models.friend import Friend, MemoryItem, Message
from web.models.user import UserProfile
from web.views.friend.message.chat.chat import add_system_prompt
from web.views.friend.message.memory.structured import edit_item, retrieve_memories


class StructuredMemoryRetrievalTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'MEMORY_RETRIEVAL_MODE': 'lexical'}))

    @classmethod
    def setUpTestData(cls):
        profile = UserProfile.objects.create(user=User.objects.create_user(username='memory-search-fixture'))
        character = Character.objects.create(author=profile, name='星予', profile='测试用角色')
        cls.friend = Friend.objects.create(me=profile, character=character)
        other = Character.objects.create(author=profile, name='绘音', profile='其他角色')
        cls.other_friend = Friend.objects.create(me=profile, character=other)

    def fill_recent(self):
        MemoryItem.objects.bulk_create([
            MemoryItem(friend=self.friend, key=f'promise:filler-{i}', kind='episodic',
                       content={'text': f'用户提出约定：下周做点心，第{i}次'})
            for i in range(105)
        ])

    def test_old_promise_and_name_survive_the_recent_window_and_reach_the_chat_prompt(self):
        name = MemoryItem.objects.create(friend=self.friend, key='name', kind='semantic',
                                         content={'text': '用户希望被称呼为小秋'})
        old = MemoryItem.objects.create(friend=self.friend, key='promise:trip', kind='episodic',
                                        content={'text': '用户提出约定：在天文馆北门会合'})
        self.fill_recent()
        query = '还记得我们约定在天文馆哪个门会合吗？'
        with self.assertNumQueries(2):
            results = retrieve_memories(self.friend, query, k=2)
        self.assertEqual([r['id'] for r in results], [f'memory:{name.pk}', f'memory:{old.pk}'])
        with patch.dict(os.environ, {'MEMORY_MODE': 'structured', 'ROLEPLAY_RAG_MODE': 'off'}):
            result = add_system_prompt({'messages': [HumanMessage(query)]}, self.friend, query)
        self.assertIn('天文馆北门', ' '.join(m.content for m in result['messages']))

    def test_old_manual_edit_uses_only_the_current_text(self):
        source = Message.objects.create(friend=self.friend, user_message='原始消息只写了咖啡',
                                        input='', output='旧助手消息里提到海岛')
        item = MemoryItem.objects.create(friend=self.friend, key='preference:咖啡', kind='semantic',
                                         source_message=source, content={'text': '用户喜欢咖啡', 'subject': '咖啡'})
        edit_item(self.friend, item, '蓝色画册放在书柜顶层', self.friend.memory_revision)
        self.fill_recent()
        current = retrieve_memories(self.friend, '蓝色画册放在哪里？', k=1)
        self.assertEqual(current, [dict(id=f'memory:{item.pk}', text='蓝色画册放在书柜顶层',
                                        kind='semantic', version=2, source_message_id=source.pk)])
        for old_subject in ('咖啡', '海岛'):
            self.assertNotIn(f'memory:{item.pk}', [r['id'] for r in retrieve_memories(self.friend, old_subject, k=1)])

    def test_old_matches_honor_friend_status_expiry_and_disable(self):
        for friend, key, status, expiry in [
            (self.other_friend, 'foreign', 'active', None),
            (self.friend, 'forgotten', 'deleted', None),
            (self.friend, 'expired', 'active', now() - timedelta(seconds=1)),
        ]:
            MemoryItem.objects.create(friend=friend, key=key, kind='state', status=status,
                                      expires_at=expiry, content={'text': '银色怀表藏在抽屉中'})
        self.fill_recent()
        result = retrieve_memories(self.friend, '银色怀表在哪？')
        self.assertTrue(result)
        self.assertFalse(any('银色怀表' in r['text'] for r in result))
        # A request may already hold the Friend object when the user disables memory.
        Friend.objects.filter(pk=self.friend.pk).update(memory_enabled=False)
        self.assertEqual(retrieve_memories(self.friend, '银色怀表在哪？'), [])

    def test_idle_chat_and_small_collections_require_one_bounded_query(self):
        MemoryItem.objects.create(friend=self.friend, key='pending_topic', kind='state',
                                  content={'text': '待继续话题：浅海珊瑚'})
        with self.assertNumQueries(1):
            self.assertIn('浅海珊瑚', retrieve_memories(self.friend, '浅海珊瑚怎么养？', k=1)[0]['text'])
        self.fill_recent()
        for greeting in ('你好呀', '晚安', ''):
            with self.subTest(greeting=greeting), self.assertNumQueries(1):
                self.assertEqual(len(retrieve_memories(self.friend, greeting, k=2)), 2)
        with self.assertNumQueries(0):
            self.assertEqual(retrieve_memories(self.friend, '浅海珊瑚', k=0), [])

    def test_default_preserves_subject_state_recency_and_name_outside_window(self):
        os.environ.pop('MEMORY_RETRIEVAL_MODE')
        name = MemoryItem.objects.create(friend=self.friend, key='name', kind='semantic',
                                         content={'text': '称呼小秋'})
        old = MemoryItem.objects.create(friend=self.friend, key='promise:old', kind='episodic',
                                        content={'text': '天文馆需要门票', 'subject': '天文馆'})
        self.fill_recent()
        subject = MemoryItem.objects.create(friend=self.friend, key='preference:咖啡', kind='semantic',
                                            content={'text': '喝咖啡', 'subject': '咖啡'})
        state = MemoryItem.objects.create(friend=self.friend, key='pending_topic', kind='state',
                                          content={'text': '下次讨论糕点'})
        text_only = MemoryItem.objects.create(friend=self.friend, key='manual', kind='semantic',
                                              content={'text': '去天文馆喝咖啡'})
        rows = retrieve_memories(self.friend, '天文馆和咖啡', k=4)
        self.assertEqual([r['id'] for r in rows], [f'memory:{item.pk}' for item in
                                                   (name, subject, state, text_only)])
        self.assertNotIn(f'memory:{old.pk}', [r['id'] for r in retrieve_memories(self.friend, '天文馆', k=110)])
        with self.assertNumQueries(0):
            self.assertEqual(retrieve_memories(self.friend, '天文馆', k=0), [])
        Friend.objects.filter(pk=self.friend.pk).update(memory_enabled=False)
        self.assertEqual(retrieve_memories(self.friend, '天文馆'), [])

