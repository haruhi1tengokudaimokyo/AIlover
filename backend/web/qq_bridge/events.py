"""Decode structured OneBot events without accepting textual impersonation of an @."""
import time
from dataclasses import dataclass

from .config import QQConfig, qq_id


def onebot_message_id(value):
    if isinstance(value, str) and len(value) < 21 and value.isascii() and value.removeprefix('-').isdigit():
        value = int(value)
    return value if type(value) is int and -(2**63) <= value < 2**63 else None


@dataclass(frozen=True)
class Incoming:
    bot_id: int
    user_id: int
    group_id: int | None
    message_id: int
    text: str
    mentioned: bool = False
    reference: int | None = None

    @property
    def room(self):
        return ('group', self.group_id) if self.group_id else ('private', self.user_id)

    @property
    def event_key(self):
        return (*self.room, self.user_id, self.message_id)


def parse_event(event, config: QQConfig):
    if event.get('post_type') != 'message' or qq_id(event.get('self_id')) != config.self_id:
        return None
    user_id = qq_id(event.get('user_id'))
    message_id = onebot_message_id(event.get('message_id'))
    sent = event.get('time')
    if (not user_id or user_id == config.self_id or message_id is None
            or type(sent) is not int or abs(int(time.time()) - sent) > 120):
        return None
    kind = event.get('message_type')
    group_id = None
    if kind == 'private':
        if event.get('sub_type') != 'friend' or user_id not in config.private_users:
            return None
    elif kind == 'group':
        group_id = qq_id(event.get('group_id'))
        if group_id not in config.groups or event.get('sub_type') != 'normal':
            return None
    else:
        return None
    segments = event.get('message')
    if not isinstance(segments, list):
        return None
    parts, mentioned, reference = [], False, None
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(data := segment.get('data'), dict):
            continue
        if segment.get('type') == 'at' and qq_id(data.get('qq')) == config.self_id:
            mentioned = True
        elif segment.get('type') == 'reply' and reference is None:
            reference = onebot_message_id(data.get('id'))
        elif segment.get('type') == 'text' and isinstance(data.get('text'), str):
            parts.append(data['text'])
    if group_id and not mentioned and reference is None:
        return None
    text = ''.join(parts).strip()
    if text:
        return Incoming(config.self_id, user_id, group_id, message_id, text[:2001], mentioned, reference)
    return None
