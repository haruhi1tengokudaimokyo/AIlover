import os
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from web.models.friend import Friend, Message
from web.service_status import ServiceStatusSnapshot


class RuntimeStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        services = ServiceStatusSnapshot()
        friends = Friend.objects.filter(me__user=request.user)
        response = Response({'result': 'success', 'model': services.default_text['model'],
            'model_host': services.default_text['host'], 'model_key_configured': bool(os.getenv('API_KEY', '').strip()),
            'tts_enabled': os.getenv('TTS_ENABLED', 'true').lower() == 'true',
            'tts_key_configured': bool((os.getenv('TTS_API_KEY') or os.getenv('API_KEY', '')).strip()),
            'status_scope': 'configuration_only',
            'character_models_enabled': services.character_models_enabled,
            'characters': services.characters(),
            'default_service': {'text': services.default_text, 'voice': services.default_voice},
            'friend_count': friends.count(), 'message_count': Message.objects.filter(friend__in=friends).count()})
        response['Cache-Control'] = 'no-store'
        return response
