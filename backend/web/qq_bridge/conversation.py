"""Reuse the desktop role cards, prompt policy, graph and memory with QQ-owned histories."""
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from web.character_runtime import ROLES
from web.models.character import Character
from web.models.friend import Friend, Message
from web.models.qq_session import QQSession
from web.models.user import UserProfile
from web.views.friend.message.chat.chat import add_recent_messages, add_system_prompt
from web.views.friend.message.chat.graph import ChatGraph
from web.views.friend.message.memory.structured import enqueue, process_job, structured_enabled


DEFAULT_ROLE = 'mugi'
ROLE_NAMES = dict(zip(ROLES, ('绯华', '菖蒲', '麦', '萤'), strict=True))
ROLE_ALIASES = {**{name: slug for slug, name in ROLE_NAMES.items()}, **{slug: slug for slug in ROLES},
                '狭山绯华': 'hika', '菖蒲·鲁宾斯卡娅': 'ayame', '麦酱': 'mugi', '水无月萤': 'hotaru'}


def _scope(event):
    return hashlib.sha256(f'{event.bot_id}:{event.group_id or 0}:{event.user_id}'.encode()).hexdigest()


def _profile(username):
    user, _ = User.objects.get_or_create(username=username, defaults={'is_active': False, 'password': '!'})
    return UserProfile.objects.get_or_create(user=user)[0]


@sync_to_async
def current_role(event, new_role=None):
    scope = _scope(event)
    if new_role is not None:
        QQSession.objects.update_or_create(scope=scope, defaults={'role': new_role})
        return new_role
    return QQSession.objects.filter(scope=scope).values_list('role', flat=True).first() or DEFAULT_ROLE


@sync_to_async
def _prepare(event, role):
    with transaction.atomic():
        author = _profile('ailover-qq-cards')
        card = json.loads((Path(settings.BASE_DIR) / 'seed_cards' / f'{role}.json').read_text(encoding='utf-8'))
        character, _ = Character.objects.get_or_create(
            author=author, slug=role, defaults={key: card[key] for key in ('name', 'profile', 'greeting')},
        )
        friend, _ = Friend.objects.get_or_create(me=_profile(f'ailover-qq-{_scope(event)}'), character=character)
    state = add_recent_messages({'messages': [SystemMessage(''), HumanMessage(event.text)]}, friend)
    guidance = ('在 QQ 群里回复这一位发言者。不要假称获得 QQ 好友、群管理或发消息给别人的权限。'
                if event.group_id else '用适合 QQ 私聊的自然短消息回复。')
    return friend, add_system_prompt(state, friend, event.text, reply_guidance=guidance)


@dataclass
class Answer:
    friend: Friend
    text: str
    usage: dict


async def generate_answer(event):
    role = await current_role(event)
    friend, state = await _prepare(event, role)
    app = ChatGraph.create_app(role)
    try:
        result = await app.ainvoke({'messages': state['messages']}, config={'recursion_limit': 12})
    finally:
        await ChatGraph.close_app(app)
    last = result['messages'][-1]
    if not isinstance(last, AIMessage) or not isinstance(last.content, str) or not last.content.strip():
        raise ValueError('The model returned no text')
    text = last.content.strip()
    limit = 500 if event.group_id else 1500
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    return Answer(friend, text, last.usage_metadata or {})


@sync_to_async
def save_answer(event, answer):
    with transaction.atomic():
        message = Message.objects.create(
            friend=answer.friend, user_message=event.text, output=answer.text, input='[]',
            input_tokens=answer.usage.get('input_tokens', 0), output_tokens=answer.usage.get('output_tokens', 0),
            total_tokens=answer.usage.get('total_tokens', 0),
        )
        Friend.objects.filter(pk=answer.friend.pk).update(update_time=timezone.now())
        job = enqueue(message) if structured_enabled() else None
    if job:
        process_job(job.pk)
