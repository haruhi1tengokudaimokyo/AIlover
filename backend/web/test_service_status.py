import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from web.models.character import Character
from web.models.friend import Friend, Message
from web.models.user import UserProfile
from web.service_status import ServiceStatusSnapshot


def hosted_route(slug):
    return {'provider': 'dashscope', 'model': 'role-' + slug,
            'api_base': 'https://dashscope.aliyuncs.com', 'tts_provider': 'disabled'}


class ServiceConfigurationTests(SimpleTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'CHARACTER_MODELS_ENABLED': 'true', 'TTS_ENABLED': 'true'}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_four_role_keys_do_not_depend_on_unused_default_key(self):
        with patch.dict(os.environ, DASHSCOPE_API_KEY='fixture-dashscope-key'), \
                patch('web.service_status.character_route', side_effect=hosted_route):
            snapshot = ServiceStatusSnapshot()
            roles = snapshot.characters()
        self.assertEqual(snapshot.default_text['status'], 'missing_key')
        self.assertEqual([row['text']['model'] for row in roles], ['role-' + r for r in ('hika', 'ayame', 'mugi', 'hotaru')])
        self.assertTrue(all(row['text']['configured'] for row in roles))
        self.assertTrue(all(row['voice']['status'] == 'disabled' for row in roles))
        self.assertTrue(all(row['voice']['reason'] == 'not_deployed' for row in roles))
        self.assertNotIn('fixture-dashscope-key', str(roles))

    def test_an_unrelated_key_does_not_make_role_configured(self):
        with patch.dict(os.environ, API_KEY='different-provider-key'), \
                patch('web.service_status.character_route', side_effect=hosted_route):
            snapshot = ServiceStatusSnapshot()
            self.assertTrue(snapshot.default_text['configured'])
            self.assertEqual(snapshot.for_role('hika')['text']['status'], 'missing_key')

    def test_invalid_route_fails_closed_without_paths_or_error_details(self):
        with patch('web.service_status.character_route', side_effect=OSError('D:/private/config.json secret-detail')):
            data = ServiceStatusSnapshot().for_role('ayame')
        self.assertEqual(data['text']['status'], 'invalid_config')
        self.assertFalse(data['voice']['configured'])
        self.assertFalse(data['uses_default'])
        self.assertNotIn('private', str(data))
        self.assertNotIn('secret-detail', str(data))

    def test_repeated_roles_and_failures_are_cached_for_one_request_only(self):
        with patch('web.service_status.character_route', side_effect=ValueError('invalid')) as route:
            snapshot = ServiceStatusSnapshot()
            for _ in range(20):
                snapshot.for_role('hika')
            self.assertEqual(route.call_count, 1)
            ServiceStatusSnapshot().for_role('hika')
            self.assertEqual(route.call_count, 2)

    def test_openai_gateway_needs_both_credentials_and_only_exposes_host(self):
        route = {'model': '/root/models/private-model', 'api_base': 'https://user:password@example.com/v1?key=private',
                 'key_env': 'TEXT_KEY', 'gateway_secret_env': 'GATEWAY_KEY', 'tts_provider': 'disabled'}
        with patch('web.service_status.character_route', return_value=route), patch.dict(os.environ, TEXT_KEY='fixture-key'):
            data = ServiceStatusSnapshot().for_role('mugi')
            self.assertEqual(data['text']['status'], 'missing_key')
            with patch.dict(os.environ, GATEWAY_KEY='fixture-gateway'):
                data = ServiceStatusSnapshot().for_role('mugi')
                self.assertTrue(data['text']['configured'])
        self.assertEqual(data['text']['host'], 'example.com')
        self.assertEqual(data['text']['model'], '本地模型')
        for private in ('password', 'private', 'fixture-', 'GATEWAY_KEY', '/root'):
            self.assertNotIn(private, str(data))

    def test_runpod_voice_requires_signing_key_and_respects_global_off(self):
        route = {**hosted_route('hotaru'), 'tts_provider': 'runpod', 'runpod_endpoint_id': 'endpoint-fixture'}
        with patch('web.service_status.character_route', return_value=route), patch.dict(os.environ, RUNPOD_API_KEY='fixture'):
            self.assertEqual(ServiceStatusSnapshot().for_role('hotaru')['voice']['status'], 'missing_key')
            with patch.dict(os.environ, RUNPOD_WORKER_SECRET='fixture-signing'):
                self.assertTrue(ServiceStatusSnapshot().for_role('hotaru')['voice']['configured'])
                with patch.dict(os.environ, TTS_ENABLED='false'):
                    voice = ServiceStatusSnapshot().for_role('hotaru')['voice']
                    self.assertFalse(voice['configured'])
                    self.assertEqual(voice['reason'], 'global_disabled')

    def test_local_voice_requires_reference_and_does_not_expose_its_path(self):
        route = {**hosted_route('mugi'), 'tts_provider': 'local', 'tts_url': 'http://127.0.0.1:9880'}
        with patch('web.service_status.character_route', return_value=route):
            self.assertEqual(ServiceStatusSnapshot().for_role('mugi')['voice']['status'], 'invalid_config')
            route.update(reference_audio='/private/mugi.wav', reference_text='こんにちは。')
            voice = ServiceStatusSnapshot().for_role('mugi')['voice']
            self.assertTrue(voice['configured'])
            self.assertNotIn('/private', str(voice))

    def test_disabled_routing_and_custom_roles_use_defaults(self):
        with patch.dict(os.environ, API_KEY='fixture', CHARACTER_MODELS_ENABLED='false'), \
                patch('web.service_status.character_route') as route:
            snapshot = ServiceStatusSnapshot()
            self.assertTrue(snapshot.for_role('hika')['uses_default'])
            self.assertTrue(snapshot.for_role('custom')['text']['configured'])
            route.assert_not_called()


class ServiceStatusEndpointTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='status-user', password='fixture-password')
        self.profile = UserProfile.objects.create(user=self.user)
        self.character = Character.objects.create(author=self.profile, name='麦', slug='mugi', profile='测试资料')
        self.friend = Friend.objects.create(me=self.profile, character=self.character)
        Message.objects.create(friend=self.friend, user_message='测试', input='', output='本地测试回复')
        self.client = APIClient()
        env = patch.dict(os.environ, {'CHARACTER_MODELS_ENABLED': 'true', 'DASHSCOPE_API_KEY': 'fixture-private', 'TTS_ENABLED': 'true'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        route = patch('web.service_status.character_route', side_effect=hosted_route)
        route.start()
        self.addCleanup(route.stop)

    def test_authenticated_configuration_snapshot_and_private_counts(self):
        self.assertIn(self.client.get('/api/settings/status/').status_code, (401, 403))
        self.client.force_authenticate(self.user)
        response = self.client.get('/api/settings/status/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Cache-Control'], 'no-store')
        self.assertEqual(response.data['status_scope'], 'configuration_only')
        self.assertEqual(len(response.data['characters']), 4)
        self.assertEqual(response.data['message_count'], 1)
        self.assertNotIn('fixture-private', str(response.data))
        other = User.objects.create_user(username='other-status-user')
        UserProfile.objects.create(user=other)
        self.client.force_authenticate(other)
        response = self.client.get('/api/settings/status/')
        self.assertEqual(response.data['message_count'], 0)
        self.assertEqual(response.data['friend_count'], 0)

    def test_payload_makes_unconfigured_voice_unavailable_before_first_message(self):
        self.client.force_authenticate(self.user)
        response = self.client.get('/api/friend/get_single/', {'friend_id': self.friend.pk})
        self.assertEqual(response.status_code, 200)
        character = response.data['friend']['character']
        self.assertFalse(character['voice_available'])
        self.assertEqual(character['voice_status'], 'disabled')
        self.assertNotIn('fixture-private', str(character))
