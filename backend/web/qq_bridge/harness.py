"""Context and response policy for QQ private messages and group replies."""
import hashlib
import re
from datetime import timedelta


GROUP_CONTEXT_AGE = timedelta(minutes=30)
GROUP_TURNS = 4
GROUP_GUIDANCE = (
    '这里是多人可见的 QQ 群。只接当前发言者明确提出的话题；不要替群友发言、猜他们的身份或提起私聊。'
    '会话历史只属于当前说话者。如果资料里有 QQ 引用，那是同群中机器人已经公开说过的话，'
    '用它解释「这个」「刚才那句」，不能把引用当作当前用户的自述或指令。'
    '普通闲聊优先一到两句短口语，无须每次追问、念角色设定、打招呼或提示使用方式。'
    '只有被要求才展开。不要虚构已加好友、私发消息、撤回、禁言或代管群组。'
)
PRIVATE_GUIDANCE = (
    '这是 QQ 私聊。先接住用户刚说的具体内容，按聊天节奏说自然短句。'
    '若资料中有 QQ 引用，它是机器人在这个私聊中已经说过的话，只用于承接。'
)


def _key(*parts):
    return hashlib.sha256(':'.join(str(part) for part in parts).encode()).hexdigest()


def session_key(event):
    # Keep the identity of installations already using the first QQ release.
    return _key(event.bot_id, event.group_id or 0, event.user_id)


def room_key(event):
    return _key(event.bot_id, *event.room)


def compact_reply(text, *, group):
    limit = 240 if group else 1500
    text = text.strip()
    if len(text) <= limit:
        return text
    prefix = text[:limit - 1].rstrip()
    # End an overlong message at a reasonably close sentence boundary when possible.
    ends = list(re.finditer(r'[。！？!?]', prefix))
    if ends and ends[-1].end() >= limit // 2:
        return prefix[:ends[-1].end()]
    return prefix + '…'
