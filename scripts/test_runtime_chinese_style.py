"""Source alignment contracts for the private runtime localization overlay."""
import copy
import unittest

from prepare_runtime_chinese_style import prepare_rows


class LocalizationTests(unittest.TestCase):
    def setUp(self):
        self.base = {'id': 'a', 'character': 'mugi', 'text': 'Japanese original',
            'source_file': 'fixture.ks', 'source_location': {'line_start': 3}, 'source_sha256': 'ja', 'voice_id': 'voice'}
        self.source = dict(self.base, text='先休息一会儿吧，主人。', source_sha256='zh', jp_script_sha256='ja')
        self.sample = {'target_id': 'a', 'character': 'mugi', 'source_type': 'canonical',
            'source_file': 'fixture.ks', 'split': 'train', 'review_status': 'pending_human',
            'sample': {'conversations': [{'from': 'gpt', 'value': self.source['text']}]}}

    def test_confirmed_train_only_and_sources_unchanged(self):
        base, source = copy.deepcopy(self.base), copy.deepcopy(self.source)
        heldout = dict(self.sample, split='test')
        rows, audit = prepare_rows('mugi', [self.sample, heldout], {'a': source}, {'a': base}, {'archive': 'fixture.zip'})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['text'], source['text'])
        self.assertEqual(rows[0]['translation_review_status'], 'pending_human')
        self.assertEqual(audit['heldout_split'], 1)
        self.assertEqual((base, source), (self.base, self.source))

    def test_same_meaning_without_exact_source_identity_is_rejected(self):
        for key, value in (('jp_script_sha256', 'different'), ('character', 'hika'),
                           ('voice_id', 'other-voice'), ('source_location', {'line_start': 9})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                prepare_rows('mugi', [self.sample], {'a': dict(self.source, **{key: value})}, {'a': self.base}, {})

    def test_editorial_reply_cannot_masquerade_as_localization(self):
        sample = copy.deepcopy(self.sample)
        sample['sample']['conversations'][-1]['value'] = '另写的一句台词。'
        with self.assertRaises(ValueError):
            prepare_rows('mugi', [sample], {'a': self.source}, {'a': self.base}, {})


if __name__ == '__main__':
    unittest.main()
