"""Reuse the desktop role cards, prompt policy, graph and memory with QQ-owned histories."""
import json
from dataclasses import dataclass
from pathlib import Path

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from web.character_runtime import ROLES
from web.models.character import Character
from web.models.friend import Friend, Message
from web.models.qq_session import QQReplyLink, QQSession
from web.models.user import UserProfile
from web.views.friend.message.chat.chat import add_recent_messages, add_system_prompt
from web.views.friend.message.chat.graph import ChatGraph
from web.views.friend.message.memory.structured import enqueue, invalidate, process_job, structured_enabled

from .harness import (GROUP_CONTEXT_AGE, GROUP_GUIDANCE, GROUP_TURNS, PRIVATE_GUIDANCE,
                      compact_reply, room_key, session_key)


DEFAULT_ROLE = 'mugi'
ROLE_NAMES = dict(zip(ROLES, ('绯华', '菖蒲', '麦', '萤'), strict=True))
ROLE_ALIASES = {**{name: slug for slug, name in ROLE_NAMES.items()}, **{slug: slug for slug in ROLES},
                '狭山绯华': 'hika', '菖蒲·鲁宾斯卡娅': 'ayame', '麦酱': 'mugi', '水无月萤': 'hotaru'}


def _profile(username):
    user, _ = User.objects.get_or_create(username=username, defaults={'is_active': False, 'password': '!'})
    return UserProfile.objects.get_or_create(user=user)[0]


@sync_to_async
def current_role(event, new_role=None):
    scope = session_key(event)
    if new_role is not None:
        QQSession.objects.update_or_create(scope=scope, defaults={'role': new_role})
        return new_role
    return QQSession.objects.filter(scope=scope).values_list('role', flat=True).first() or DEFAULT_ROLE


def _friend(event, role):
    with transaction.atomic():
        author = _profile('ailover-qq-cards')
        card = json.loads((Path(settings.BASE_DIR) / 'seed_cards' / f'{role}.json').read_text(encoding='utf-8'))
        character, _ = Character.objects.get_or_create(
            author=author, slug=role, defaults={key: card[key] for key in ('name', 'profile', 'greeting')},
        )
        friend, _ = Friend.objects.get_or_create(
            me=_profile(f'ailover-qq-{session_key(event)}'), character=character,
            defaults={'memory_enabled': event.group_id is None},
        )
        if event.group_id and friend.memory_enabled:
            # Old QQ group sessions used the desktop extractor. Retire those facts.
            invalidate(friend.pk, friend.memory_revision, memory_enabled=False, memory='', memory_legacy_retired=True)
            friend.refresh_from_db()
    return friend


@sync_to_async
def find_quote(event):
    if event.reference is None:
        return None
    match = QQReplyLink.objects.filter(
        room=room_key(event), reply_id=event.reference,
        message__create_time__gte=timezone.now() - GROUP_CONTEXT_AGE,
        message_id__gt=F('message__friend__memory_floor'),
    ).values_list('message__output', flat=True).first()
    return match[:350] if match else None


@sync_to_async
def memory_command(event, role, action):
    with transaction.atomic():
        friend = _friend(event, role)
        if action == 'clear':
            invalidate(friend.pk, friend.memory_revision, memory='', memory_legacy_retired=True)
            friend.memory_items.all().delete()
            Message.objects.filter(friend=friend).delete()
            return '当前会话、角色记忆和引用索引已清空。'
        if event.group_id:
            return '群聊只使用最近半小时内的交谈，不提取个人长期记忆。'
        if not structured_enabled():
            return '本次服务未启用结构化记忆。'
        if action in ('on', 'off'):
            enabled = action == 'on'
            if friend.memory_enabled != enabled:
                invalidate(friend.pk, friend.memory_revision, memory_enabled=enabled, memory_legacy_retired=True)
            return f'这个角色的私聊长期记忆已{"开启" if enabled else "暂停"}。'
        count = friend.memory_items.filter(status='active').count()
        return f'当前角色的私聊长期记忆：{"开启" if friend.memory_enabled else "暂停"}，已有 {count} 条记录。'


@sync_to_async
def _prepare(event, role, quote=None):
    friend = _friend(event, role)
    recent = {'limit': GROUP_TURNS, 'since': timezone.now() - GROUP_CONTEXT_AGE} if event.group_id else {}
    state = add_recent_messages({'messages': [SystemMessage(''), HumanMessage(event.text)]}, friend, **recent)
    notes = [{'id': 'qq-quote', 'text': 'QQ 引用（机器人已经发送的原话）：' + quote}] if quote else ()
    guidance = GROUP_GUIDANCE if event.group_id else PRIVATE_GUIDANCE
    return friend, add_system_prompt(state, friend, event.text, reply_guidance=guidance, channel_notes=notes)


@dataclass
class Answer:
    friend: Friend
    text: str
    usage: dict


async def generate_answer(event, quote=None):
    role = await current_role(event)
    friend, state = await _prepare(event, role, quote)
    app = ChatGraph.create_app(role)
    try:
        result = await app.ainvoke({'messages': state['messages']}, config={'recursion_limit': 12})
    finally:
        await ChatGraph.close_app(app)
    last = result['messages'][-1]
    if not isinstance(last, AIMessage) or not isinstance(last.content, str) or not last.content.strip():
        raise ValueError('The model returned no text')
    text = compact_reply(last.content, group=event.group_id is not None)
    return Answer(friend, text, last.usage_metadata or {})


@sync_to_async
def save_answer(event, answer, reply_id=None):
    with transaction.atomic():
        message = Message.objects.create(
            friend=answer.friend, user_message=event.text, output=answer.text, input='[]',
            input_tokens=answer.usage.get('input_tokens', 0), output_tokens=answer.usage.get('output_tokens', 0),
            total_tokens=answer.usage.get('total_tokens', 0),
        )
        Friend.objects.filter(pk=answer.friend.pk).update(update_time=timezone.now())
        if reply_id is not None:
            QQReplyLink.objects.update_or_create(room=room_key(event), reply_id=reply_id, defaults={'message': message})
        job = enqueue(message) if event.group_id is None and structured_enabled() else None
    if job:
        process_job(job.pk)
