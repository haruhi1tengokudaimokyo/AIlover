"""Resolve explicit new address choices before exposing older memories to a writer."""
from web.views.friend.message.memory.structured import extract_address_boundaries


def current_address_context(message, memories):
    rules = {entry['term']: entry['allowed'] for entry in extract_address_boundaries(message)}
    if not rules:
        return memories, ''
    denied_names = {f'用户希望被称呼为{term}' for term, allowed in rules.items() if not allowed}
    kept = []
    for memory in memories:
        prior = memory.get('address_boundary')
        if prior and prior['term'] in rules and prior['allowed'] != rules[prior['term']]:
            continue
        if memory.get('text') not in denied_names:
            kept.append(memory)
    guidance = ''
    if any(rules.values()):
        guidance = ('用户本轮明确选定或重新允许了称呼。以本轮原话为准，直接接受用户的新选择；'
                    '仅谈称呼时就用允许的称呼自然应一句。')
    return kept, guidance
