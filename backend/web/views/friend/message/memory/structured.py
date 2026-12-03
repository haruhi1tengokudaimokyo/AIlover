"""SQLite-backed memory lifecycle. No model, network, or background daemon required."""
import hashlib
import os
import re
import uuid
from datetime import timedelta
from django.db import transaction, OperationalError
from django.db.models import Case, F, Q, Value, When
from django.utils.timezone import now
from web.documents.utils.story_retriever import GENERIC_TERMS, terms
from web.models.friend import Friend, Message, MemoryItem, MemoryChange, MemoryJob


class MemoryConflict(Exception):
    pass


def structured_enabled():
    return os.getenv('MEMORY_MODE', 'structured') == 'structured'


ADDRESS_PREFIX = 'address_boundary:'
_QUOTED = re.compile(r'''“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|‘[^’]*(?:’|$)|"[^"]*(?:"|$)|'[^']*(?:'|$)''')
_INDIRECT_CLAUSE = re.compile(
    r'如果|假如|假设|例如|比方说|举个例子|(?:翻译|转述|引用|台词|原文|剧本).{0,10}[，,：:「]|'
    r'(?:他|她|别人|朋友|同事|老师|室友|妈妈|爸爸).{0,10}(?:说|讲|问|写道|告诉我|要求我)[：:，,「]|'
    r'^(?!我(?:想|要|是想)?说)[^，,：:]{1,16}(?:说|写道|问道|提到)[：:，,]')
_ADDRESS_START = r'(?:(?:以后|今后|现在|从现在起|那就|其实|请|麻烦你|你|就))*'
_CALL_ME = r'(?:称呼我(?:为)?|叫我|喊我)'
_TITLE = r'(?:「(?P<quoted>\w{1,20})」|(?P<bare>\w{1,20}?))(?:这个称呼|这种称呼)?(?:就好|就行|就可以|吧|了|啦)?'
_ADDRESS_FORMS = [
    ('deny', re.compile(_ADDRESS_START + r'(?:(?:不要|别|不用)(?:再)?' + _CALL_ME + r'|'
                        r'(?:我)?(?:不太?|不再)(?:习惯|喜欢|想)(?:被(?:称呼为|称为|叫作|叫做|称作|叫|喊)|'
                        r'(?:你|别人)?' + _CALL_ME + r'))' + _TITLE)),
    ('deny', re.compile(_ADDRESS_START + r'(?:我)?不(?:太)?(?:喜欢|习惯|接受)'
                        r'(?=.{1,25}(?:这个称呼|这种称呼)$)' + _TITLE)),
    ('deny', re.compile(_ADDRESS_START + r'(?:别|不要)(?:再)?用' + _TITLE + r'(?:来)?称呼我')),
    ('allow', re.compile(_ADDRESS_START + r'(?:又|重新|还是)?(?:可以|能)(?:再|重新|继续)?' + _CALL_ME + _TITLE)),
    ('prefer', re.compile(_ADDRESS_START + r'(?:还是|改为|改|换成)?' + _CALL_ME + _TITLE)),
]


def _user_clauses(text):
    # Mask punctuation inside quotations before splitting. Preserve a quoted
    # single nickname so that an outer, direct instruction can refer to it.
    def quote(match):
        raw = match[0]
        closers = {'“': '”', '「': '」', '『': '』', '‘': '’'}
        value = raw[1:-1]
        if raw[-1] == closers.get(raw[0], raw[0]) and re.fullmatch(r'\w{1,20}', value):
            return '「' + value + '」'
        return '◆'

    masked = _QUOTED.sub(quote, text[:2000])
    for sentence in re.finditer(r'([^。！？!?；;\n]+)([。！？!?；;\n]*)', masked):
        if _INDIRECT_CLAUSE.search(sentence[1]):
            continue
        clauses = sentence[1].split('，')
        parts = [part.strip() for clause in clauses for part in clause.split(',')]
        for pos, part in enumerate(parts):
            yield part, sentence[2] if pos == len(parts) - 1 else '，'


def _address(clause):
    for action, pattern in _ADDRESS_FORMS:
        match = pattern.fullmatch(clause)
        if match:
            term = match['quoted'] or match['bare']
            # An unquoted verb phrase after 叫我 can ask someone to do a task.
            if not match['quoted'] and (re.search(r'^(?:去|来帮|帮|起床|加班|醒|做作业)|'
                                                  r'好吗|行吗|是不是|的话|的时候|怎么|什么意思|[吗呢么]$', term)):
                return None
            return action, term
    return None


def extract_address_boundaries(text):
    """Return only direct user choices, keeping the latest decision per title."""
    decisions = {}
    for clause, punctuation in _user_clauses(text):
        if '?' in punctuation or '？' in punctuation:
            continue
        choice = _address(re.sub(r'^(?:说错了|更正|纠正)[：:]?', '', clause).strip())
        if choice:
            action, term = choice
            decisions[term] = {'term': term, 'allowed': action != 'deny'}
    return list(decisions.values())


def address_boundary_key(term):
    # Tombstones keep their stable key after all user text has been scrubbed.
    return ADDRESS_PREFIX + hashlib.sha256(term.encode('utf-8')).hexdigest()


def _address_fact(term, allowed, corrected=True):
    text = f'用户明确允许被称呼为「{term}」' if allowed else f'用户明确要求不要称呼其为「{term}」'
    return dict(kind='semantic', key=address_boundary_key(term), corrected=corrected,
                content={'text': text, 'term': term, 'allowed': allowed})


def extract_explicit(text):
    """Intentionally narrow Chinese extractor; never inspect assistant replies.

    Whole-clause matches reject quotes, hypotheticals, questions and embedded
    instructions. Unknown facts are ignored instead of being guessed.
    """
    records, correction_scope = [], False
    for clause, punctuation in _user_clauses(text):
        if any(mark in punctuation for mark in '？?'):
            correction_scope = False
            continue
        if re.match(r'^(?:说错了|更正|纠正)', clause):
            correction_scope = True
        corrected = correction_scope or bool(re.match(r'^(?:其实|现在|已经|我现在|我已经)', clause))
        if any(mark in punctuation for mark in '。！？!?\n'):
            correction_scope = False
        clause = re.sub(r'^(?:说错了|更正|纠正)[：:]?', '', clause).strip()
        choice = _address(clause)
        if choice and choice[0] != 'prefer':
            allowed = choice[0] == 'allow'
            records.append(_address_fact(choice[1], allowed, corrected=allowed or corrected))
            continue
        name = re.fullmatch(r'(?:请)?(?:我叫|我的名字是)(\w{1,20})', clause)
        if name or choice:
            value = name[1] if name else choice[1]
            if value.endswith('吧'):
                value = value[:-1]
            if value:
                content = {'text': f'用户希望被称呼为{value}', 'value': value}
                if choice:
                    content['address_request'] = True
                records.append(dict(kind='semantic', key='name', content=content,
                                    corrected=corrected or clause.startswith(('改叫', '以后改叫'))))
                if choice and any(r['key'] == address_boundary_key(value) for r in records):
                    records.append(_address_fact(value, True))
            continue
        preference = re.fullmatch(r'(?:其实)?我(?:(其实|现在|已经))?(不再喜欢|不喜欢|喜欢|不再喝|不喝|喝|不再吃|不吃|吃)(咖啡|茶|奶茶|牛奶|甜食|辣食|辣椒)(?:了)?', clause)
        if preference:
            aspect, verb, subject = preference.groups()
            negative = verb.startswith('不')
            records.append(dict(kind='semantic', key='preference:' + subject,
                content={'text': f'用户{verb}{subject}', 'subject': subject,
                         'value': not negative, 'expression': verb}, corrected=corrected or bool(aspect) or '不再' in verb))
            continue
        promise = re.fullmatch(r'(?:我们)?(?:约好|约定)(.{1,160})', clause)
        if promise:
            value = promise[1].strip()
            ident = hashlib.sha256(value.encode()).hexdigest()[:24]
            records.append(dict(kind='episodic', key='promise:' + ident,
                                content={'text': f'用户提出约定：{value}', 'value': value}, corrected=corrected))
            continue
        topic = re.fullmatch(r'(?:下次|稍后)聊(.{1,80})', clause)
        if topic:
            records.append(dict(kind='state', key='pending_topic', content={'text': f'待继续话题：{topic[1]}', 'value': topic[1]}, corrected=corrected))
    # Last explicit claim for each key wins within this message.
    return list({r['key']: r for r in records}.values())


def enqueue(message, expected_epoch=None):
    friend = Friend.objects.get(pk=message.friend_id)
    if expected_epoch is not None and friend.memory_epoch != expected_epoch:
        return MemoryJob.objects.get_or_create(message=message, defaults={'friend':friend, 'epoch':expected_epoch,
            'status':'cancelled', 'error_code':'request_epoch_changed'})[0]
    if not friend.memory_enabled or message.pk <= friend.memory_floor:
        return None
    return MemoryJob.objects.get_or_create(message=message, defaults={'friend': friend, 'epoch': friend.memory_epoch})[0]


def claim(job_id):
    instant, token = now(), uuid.uuid4().hex
    MemoryJob.objects.filter(pk=job_id, status='running', lease_until__lte=instant, attempts__gte=3).update(
        status='failed', error_code='lease_retry_exhausted', lease_token='', lease_until=None, update_time=instant)
    eligible = Q(status__in=['pending', 'failed'], retry_at__lte=instant, attempts__lt=3) | Q(status='running', lease_until__lte=instant, attempts__lt=3)
    changed = MemoryJob.objects.filter(pk=job_id).filter(eligible).update(status='running', lease_token=token,
        lease_until=instant + timedelta(seconds=60), attempts=F('attempts') + 1, update_time=instant)
    return token if changed else None


def _change(item, action, source=None, actor='user_message'):
    MemoryChange.objects.create(item=item, version=item.version, action=action, content=item.content,
                                source_message=source, actor=actor)


def apply_job(job_id, token, extractor=extract_explicit):
    job = MemoryJob.objects.select_related('message').get(pk=job_id)
    if job.message.friend_id != job.friend_id:
        MemoryJob.objects.filter(pk=job_id, lease_token=token, status='running').update(
            status='cancelled', lease_token='', lease_until=None, error_code='source_scope_mismatch')
        return False
    # Extraction outside the write transaction; custom extractors still need evidence validation.
    facts = extractor(job.message.user_message)
    if not isinstance(facts, list) or len(facts) > 32:
        raise ValueError('invalid_extraction')
    with transaction.atomic():
        job = MemoryJob.objects.get(pk=job_id)
        if job.status != 'running' or job.lease_token != token or not job.lease_until or job.lease_until <= now():
            return False
        friend = Friend.objects.get(pk=job.friend_id)
        if not friend.memory_enabled or friend.memory_epoch != job.epoch or job.message_id <= friend.memory_floor:
            MemoryJob.objects.filter(pk=job_id, lease_token=token).update(status='cancelled', lease_token='', lease_until=None, update_time=now())
            return False
        # CAS protects even on SQLite, where select_for_update is ineffective.
        changed = Friend.objects.filter(pk=friend.pk, memory_revision=friend.memory_revision,
            memory_epoch=job.epoch, memory_enabled=True).update(memory_revision=F('memory_revision') + 1,
                                                             memory_legacy_retired=True)
        if not changed:
            raise MemoryConflict('revision_changed')
        # A normal request to use a name lives in the existing name record.
        # If that name had a boundary, also update its independent decision.
        for fact in list(facts):
            if (isinstance(fact, dict) and fact.get('key') == 'name' and isinstance(fact.get('content'), dict)
                    and fact['content'].get('address_request')):
                term = fact['content']['value']
                key = address_boundary_key(term)
                if (not any(isinstance(f, dict) and f.get('key') == key for f in facts)
                        and MemoryItem.objects.filter(friend=friend, key=key).exists()):
                    facts.append(_address_fact(term, True))
        for fact in facts:
            if (not isinstance(fact, dict) or fact.get('kind') not in ('semantic', 'episodic', 'state')
                    or not isinstance(fact.get('key'), str) or not 1 <= len(fact['key']) <= 160
                    or not isinstance(fact.get('content'), dict)
                    or not isinstance(fact['content'].get('text'), str) or not 1 <= len(fact['content']['text']) <= 500):
                raise ValueError('invalid_extraction')
            item = MemoryItem.objects.filter(friend=friend, key=fact['key']).first()
            if (fact['key'].startswith(ADDRESS_PREFIX) and fact['content'].get('allowed') is False
                    and MemoryItem.objects.filter(friend=friend, key='name', status='active', content__address_request=True,
                                                  content__value=fact['content']['term'],
                                                  evidence_id__gt=job.message_id).exists()):
                continue
            if item and (job.message_id <= max(item.evidence_id, item.blocked_through_id)
                         or (item.manual and not fact.get('corrected'))):
                continue
            if item is None:
                item = MemoryItem(friend=friend, key=fact['key'], kind=fact['kind'])
                action = 'create'
            else:
                if item.content == fact['content'] and item.status == 'active':
                    # Reaffirmation advances evidence order, otherwise an older
                    # contradictory job could overwrite a newer duplicate fact.
                    item.source_message_id, item.evidence_id, item.update_time = job.message_id, job.message_id, now()
                    if item.kind == 'state':
                        item.expires_at = now() + timedelta(days=7)
                    item.save(update_fields=['source_message', 'evidence_id', 'update_time', 'expires_at'])
                    continue
                item.version += 1
                action = 'correct' if fact.get('corrected') else 'update'
            item.kind, item.content, item.status = fact['kind'], fact['content'], 'active'
            item.source_message_id, item.evidence_id = job.message_id, job.message_id
            item.manual, item.confidence, item.update_time = False, 1.0, now()
            if item.kind == 'state':
                item.expires_at = now() + timedelta(days=7)
            item.save()
            _change(item, action, job.message)
        MemoryJob.objects.filter(pk=job_id, lease_token=token).update(status='done', lease_token='', lease_until=None, error_code='', update_time=now())
    return True


def process_job(job_id):
    try:
        token = claim(job_id)
    except OperationalError:
        return False  # A competing SQLite writer leaves the job ready for recovery.
    if not token:
        return False
    try:
        return apply_job(job_id, token)
    except Exception as exc:
        # No content or exception text in durable errors; transient locks can be retried.
        try:
            MemoryJob.objects.filter(pk=job_id, lease_token=token, status='running').update(status='failed',
                error_code=type(exc).__name__[:32], lease_token='', lease_until=None,
                retry_at=now() + timedelta(seconds=5), update_time=now())
        except OperationalError:
            pass  # If failure recording is locked too, the expired lease remains recoverable.
        return False


def invalidate(friend_id, expected_revision, **values):
    changed = Friend.objects.filter(pk=friend_id, memory_revision=expected_revision).update(
        memory_revision=F('memory_revision') + 1, memory_epoch=F('memory_epoch') + 1, update_time=now(), **values)
    if not changed:
        raise MemoryConflict('stale_revision')
    MemoryJob.objects.filter(friend_id=friend_id, status__in=['pending', 'running', 'failed']).update(
        status='cancelled', lease_token='', lease_until=None, update_time=now())


def forget_items(friend):
    floor = Message.objects.filter(friend=friend).order_by('-pk').values_list('pk', flat=True).first() or friend.memory_floor
    for item in MemoryItem.objects.filter(friend=friend):
        item.content, item.status, item.source_message, item.evidence_id = {}, 'deleted', None, 0
        item.blocked_through_id, item.version, item.update_time = max(floor, item.blocked_through_id), item.version + 1, now()
        item.save()
        item.changes.update(content={}, source_message=None)
        _change(item, 'forget', actor='manual')
    return floor


def edit_item(friend, item, text, expected_revision):
    if not isinstance(text, str) or not text.strip() or len(text) > 500:
        raise ValueError('invalid_memory_text')
    with transaction.atomic():
        invalidate(friend.pk, expected_revision, memory_legacy_retired=True)
        item.refresh_from_db()
        item.content = {'text': text.strip()}
        item.manual, item.status, item.version = True, 'active', item.version + 1
        if item.key.startswith(ADDRESS_PREFIX):
            latest = Message.objects.filter(friend=friend).order_by('-pk').values_list('pk', flat=True).first()
            item.blocked_through_id = max(item.blocked_through_id, latest or 0)
        item.confidence = None
        item.update_time = now()
        item.save()
        _change(item, 'manual_edit', actor='manual')


def delete_item(friend, item, expected_revision):
    with transaction.atomic():
        # Retire legacy summary from injection as it may contain the forgotten fact.
        invalidate(friend.pk, expected_revision, memory_legacy_retired=True)
        item.refresh_from_db()
        floor = Message.objects.filter(friend=friend).order_by('-pk').values_list('pk', flat=True).first() or friend.memory_floor
        Friend.objects.filter(pk=friend.pk).update(memory_floor=max(floor, friend.memory_floor))
        item.content, item.status, item.source_message, item.evidence_id = {}, 'deleted', None, 0
        item.blocked_through_id, item.version = max(floor, item.blocked_through_id), item.version + 1
        item.update_time = now()
        item.save()
        item.changes.update(content={}, source_message=None)
        _change(item, 'forget', actor='manual')


# A bare topic can be a follow-up. Greetings and conversational filler carry no
# topic of their own; avoid scanning older JSON fields on these turns.
MEMORY_FILLER = re.compile(
    r'还记不记得|记不记得|还记得|记得|还记着|之前|以前|上次|我们|咱们|你说过|我说过|'
    r'你提过|我提过|你知道|我想问|是什么|怎么回事|怎么样|你好|您好|谢谢你?|'
    r'早上好|晚上好|早安|晚安|再见|拜拜|在吗|哈哈+|嗯+|好的|好呀|辛苦了')
MEMORY_GENERIC = GENERIC_TERMS | {'用户', '提出', '待续', '一下', '了吗', '的吗', '还要', '记忆'}
HISTORY_QUERY = re.compile(r'记得|记着|记不记|之前|以前|上次|说过|提过|答应|约好|约定|更正|改成|'
                          r'下次|聊过|[?？]|吗|什么|哪个|哪里|哪天|几点|多少')


def _pinned_order():
    return Case(When(key__startswith=ADDRESS_PREFIX, content__allowed=False, then=3),
                When(key='name', then=2), When(key__startswith=ADDRESS_PREFIX, then=1), default=0).desc()


def _recent_candidates(eligible, k):
    rows = list(eligible.exclude(key='name').order_by('-update_time', '-pk')[:100])
    pinned = eligible.filter(Q(key='name') | Q(key__startswith=ADDRESS_PREFIX)).order_by(
        _pinned_order(), '-update_time', '-pk')[:k + 1]
    return list({item.pk: item for item in [*rows, *pinned]}.values())


def _lexical_candidates(eligible, query, k):
    window = max(100, k)
    rows = list(eligible.order_by(_pinned_order(),
                                  '-update_time', '-pk')[:window + 1])
    words = terms(MEMORY_FILLER.sub(' ', query)) - MEMORY_GENERIC
    words = {w for w in words if len(w) > 1 or w == query.strip()}
    # Bound both the number of substring tests and the number of materialized
    # candidates. Use only current MemoryItem text, including manual edits.
    if len(rows) > window and words and (HISTORY_QUERY.search(query) or len(query.strip()) <= 6):
        probes = sorted(words, key=lambda w: (-query.rfind(w), w))[:8]
        matches = Q()
        score = Value(0)
        for word in probes:
            contains = Q(content__text__icontains=word)
            matches |= contains
            score += Case(When(contains, then=1), default=0)
        older = eligible.filter(matches).order_by(score.desc(), '-update_time', '-pk')[:k]
        rows = list({item.pk: item for item in [*rows, *older]}.values())
    return rows, words


def retrieve_memories(friend, query='', k=12):
    if not friend.memory_enabled or k <= 0:
        return []
    eligible = MemoryItem.objects.filter(friend=friend, friend__memory_enabled=True, status='active').filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now()))
    query = query or ''
    lexical = os.getenv('MEMORY_RETRIEVAL_MODE') == 'lexical'
    if lexical:
        query = query[:2000].casefold()
        rows, words = _lexical_candidates(eligible, query, k)
    else:
        rows, words = _recent_candidates(eligible, k), ()

    decisions = {}
    for item in rows:
        term, allowed = item.content.get('term'), item.content.get('allowed')
        if isinstance(term, str) and type(allowed) is bool and item.key == address_boundary_key(term):
            decisions[item.pk] = {'term': term, 'allowed': allowed}
    denied = {d['term'] for d in decisions.values() if not d['allowed']}
    rows = [r for r in rows if r.key != 'name' or r.content.get('value') not in denied]

    def rank(item):
        subject = item.content.get('subject', '')
        if not isinstance(subject, str):
            subject = ''
        if lexical:
            subject = subject.casefold()
        text = item.content.get('text', '').casefold() if words else ''
        blocked = item.pk in decisions and not decisions[item.pk]['allowed']
        return (blocked, item.key == 'name', item.key.startswith(ADDRESS_PREFIX), bool(subject and subject in query),
                sum(w in text for w in words), item.kind == 'state', item.update_time, item.pk)

    rows.sort(key=rank, reverse=True)
    result = []
    for item in rows[:k]:
        if not item.content.get('text'):
            continue
        record = dict(id=f'memory:{item.pk}', text=item.content['text'], kind=item.kind,
                      version=item.version, source_message_id=item.source_message_id)
        if item.pk in decisions:
            record['address_boundary'] = decisions[item.pk]
        elif item.manual and item.key.startswith(ADDRESS_PREFIX):
            # The caller can suppress old nearby declarations without recovering
            # the erased nickname or re-interpreting the user's free-form text.
            record['address_boundary_override'] = {'key': item.key, 'through_message_id': item.blocked_through_id}
        result.append(record)
    return result
