"""Decide when a focused writing task still needs the character's normal context."""
import json
from functools import lru_cache
from pathlib import Path
import re

from django.conf import settings
from langchain_core.messages import AIMessage, HumanMessage

from .conversation_policy import STYLE_ANCHORS


LORE = re.compile(
    r'原作|原著|原设|官设|游戏(?:剧情|设定|里|中)|角色(?:卡|设定|关系)|人设|'
    r'剧情|故事线|世界观|剧透|原台词|汉化台词|支线|角色路线|'
    r'(?:根据|按照?|遵照)(?:原有|人物|之前的)?设定|人物小传|你的童年|你小时候|'
    r'你(?:的|在游戏里的)(?:身世|过去|家人|家世|妹妹|哥哥|姐姐|弟弟)|'
    r'你(?:和|跟).{1,14}(?:关系|相识|认识|初遇)|织部诚|织部誠|伊知花|天津罪'
)
CONTINUATION = re.compile(r'^(?:那|根据|按照?|用|把|接着|继续|刚才|上面|前面|这[段个]|'
                          r'帮我(?:把|改)|改成|缩短|压缩|润色|换个说法|重新|再写|写成|据此)')


@lru_cache(maxsize=8)
def _seed_identity(path):
    try:
        card = json.loads(path.read_text(encoding='utf-8'))
        return card['name'], card['profile'], card.get('greeting', '')
    except (OSError, KeyError, TypeError, ValueError):
        return None


def full_context_reason(character, identity, legacy_memory, message, history, memories):
    if identity != 'real_user':
        return 'identity'
    if legacy_memory:
        return 'legacy_memory'
    if character.slug not in STYLE_ANCHORS:
        return 'character_card'
    seed = _seed_identity(Path(settings.BASE_DIR) / 'seed_cards' / f'{character.slug}.json')
    if seed != (character.name, character.profile, character.greeting):
        return 'character_card'
    last_user = next((m.content for m in reversed(history) if isinstance(m, HumanMessage)), '')
    if LORE.search(message) or (
        CONTINUATION.search(message.lstrip()) and isinstance(last_user, str) and LORE.search(last_user)
    ):
        return 'lore'
    dialogue = history[1:] if history and isinstance(history[0], AIMessage) else history
    if len(dialogue) > 8 or any(not isinstance(m.content, str) or len(m.content) > 2000 for m in dialogue):
        return 'history'
    if len(memories) > 12 or any(len(m.get('text', '')) > 500 for m in memories):
        return 'memory'
    return ''
