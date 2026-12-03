import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from web.models.character import Character
from web.models.friend import Friend, MemoryItem, Message
from web.models.user import UserProfile
from web.views.friend.message.memory.structured import (
    address_boundary_key, delete_item, edit_item, enqueue, extract_address_boundaries, extract_explicit,
    process_job, retrieve_memories,
)


class AddressBoundaryExtractionTests(SimpleTestCase):
    def test_direct_statements_with_plain_or_quoted_nicknames(self):
        for phrase in ('不习惯被叫主人', '我不太喜欢你叫我主人', '请不要再叫我“主人”了',
                       '不要叫我「主人」', '我不喜欢“主人”这个称呼', '别用“主人”称呼我', '不要称呼我为主人'):
            with self.subTest(phrase=phrase):
                self.assertEqual(extract_address_boundaries(phrase), [{'term': '主人', 'allowed': False}])
        text = '别叫我老板，不要叫我“主人”。现在可以重新叫我老板了，改叫我小林吧。'
        self.assertEqual(extract_address_boundaries(text), [
            {'term': '老板', 'allowed': True}, {'term': '主人', 'allowed': False},
            {'term': '小林', 'allowed': True}])
        self.assertEqual(next(f['content']['value'] for f in extract_explicit(text) if f['key'] == 'name'), '小林')

    def test_quoted_reported_hypothetical_or_ambiguous_words_do_not_set_boundaries(self):
        for text in ('朋友说：“这可不行，别叫我主人，叫我小林。”', '他说，如果不行，请叫我老板。',
                     '小明说，别叫我老板。', '朋友昨天跟我说，别叫我老板。', '请翻译，别叫我老板。',
                     '如果明天下雨，别叫我老板。', '「不要叫我主人」是什么意思？',
                     '书上写着“别叫我主人”。', '不要叫我老板吗？', '不要叫我去开会。',
                     '我不喜欢老板', '我叫小林', '「你好，别叫我老板，叫我小林」'):
            with self.subTest(text=text):
                self.assertEqual(extract_address_boundaries(text), [])
        self.assertEqual(extract_explicit('朋友说：“这可不行，别叫我主人，叫我小林。”'), [])


class AddressBoundaryMemoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        profile = UserProfile.objects.create(user=User.objects.create_user(username='address-owner'))
        char = Character.objects.create(author=profile, name='address-role', profile='fixture')
        cls.friend = Friend.objects.create(me=profile, character=char)

    def queue(self, text, answer='回复'):
        message = Message.objects.create(friend=self.friend, user_message=text, input='', output=answer)
        return enqueue(message)

    def remember(self, text):
        self.assertTrue(process_job(self.queue(text).pk))
        self.friend.refresh_from_db()

    def test_denial_survives_distractors_suppresses_conflicting_name_and_can_be_restored(self):
        self.remember('叫我主人')
        self.remember('我不习惯被叫“主人”，也太正式了。')
        MemoryItem.objects.bulk_create([
            MemoryItem(friend=self.friend, kind='episodic', key=f'promise:{i}', content={'text': f'约好周末散步{i}'})
            for i in range(105)])
        for mode in ('recent', 'lexical'):
            with patch.dict(os.environ, {'MEMORY_RETRIEVAL_MODE': mode}):
                rows = retrieve_memories(self.friend, '早上好')
                self.assertEqual(rows[0]['address_boundary'], {'term': '主人', 'allowed': False})
                self.assertFalse(any('希望被称呼为主人' in r['text'] for r in rows))
        self.remember('不要叫我老板。现在可以叫我“主人”了。')
        rows = retrieve_memories(self.friend, '早上好')
        self.assertIn({'term': '主人', 'allowed': True}, [r.get('address_boundary') for r in rows])
        self.assertEqual(rows[0]['address_boundary'], {'term': '老板', 'allowed': False})
        self.remember('以后改叫我老板吧')
        item = MemoryItem.objects.get(friend=self.friend, key=address_boundary_key('老板'))
        self.assertTrue(item.content['allowed'])
        self.assertEqual(MemoryItem.objects.get(friend=self.friend, key='name').content['value'], '老板')

    def test_manual_edit_and_deletion_do_not_restore_original_machine_decision(self):
        self.remember('不要叫我老板')
        item = MemoryItem.objects.get(key=address_boundary_key('老板'))
        pending = self.queue('不要再叫我老板')
        edit_item(self.friend, item, '只在生日当天用这个昵称', self.friend.memory_revision)
        self.remember('不要叫我老板')
        rows = retrieve_memories(self.friend, '晚上好')
        self.assertEqual([r['text'] for r in rows], ['只在生日当天用这个昵称'])
        self.assertNotIn('address_boundary', rows[0])
        self.assertEqual(rows[0]['address_boundary_override'],
                         {'key': address_boundary_key('老板'), 'through_message_id': pending.message_id})
        self.friend.refresh_from_db()
        delete_item(self.friend, item, self.friend.memory_revision)
        self.assertEqual(retrieve_memories(self.friend), [])
        item.refresh_from_db()
        self.assertNotIn('老板', item.key)
        self.assertEqual(item.content, {})

    def test_old_worker_and_assistant_only_text_cannot_revive_a_denial(self):
        older = self.queue('不要叫我老板')
        self.remember('以后请叫我老板')
        self.assertTrue(process_job(older.pk))
        self.assertFalse(MemoryItem.objects.filter(key=address_boundary_key('老板'), content__allowed=False).exists())
        unrelated = self.queue('说晚安', answer='不要叫我主人')
        self.assertTrue(process_job(unrelated.pk))
        self.assertFalse(MemoryItem.objects.filter(key=address_boundary_key('主人')).exists())

    def test_last_statement_in_a_single_message_wins(self):
        self.remember('别叫我老板，现在叫我老板吧。')
        self.assertTrue(MemoryItem.objects.get(key=address_boundary_key('老板')).content['allowed'])
        self.remember('叫我老板。别叫我老板了。')
        rows = retrieve_memories(self.friend)
        self.assertEqual(rows[0]['address_boundary'], {'term': '老板', 'allowed': False})
        self.assertFalse(any('希望被称呼为老板' in r['text'] for r in rows))

    def test_stating_a_name_is_not_consent_to_a_disliked_form_of_address(self):
        old = self.queue('不要叫我小明')
        self.remember('我叫小明')
        self.assertTrue(process_job(old.pk))
        rows = retrieve_memories(self.friend)
        self.assertEqual(rows[0]['address_boundary'], {'term': '小明', 'allowed': False})
        self.assertFalse(any('希望被称呼为小明' in r['text'] for r in rows))

