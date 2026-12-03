"""Select special handling only for requests made by the current chat user."""
import re

from langchain_core.messages import HumanMessage
from web.documents.utils.reminder_intent import is_reminder_request


WRITER_MARKER = 'ailover_use_reply_writer'
QUOTED = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|‘[^’]*’|"[^"\n]*"')
REPORTED = re.compile(r'(?:他|她|朋友|同事|老板|老师|室友|妈妈|爸爸|对方|角色|剧本|小说|台词|原文).{0,6}'
                      r'(?:说|写着|写道|提到|问我|告诉我|让我|叫我|要求我)')
LISTEN = re.compile(r'(?:别|不要|不用|先别|不想(?:被|听)).{0,5}(?:损我|挖苦|调侃|笑我|嘲笑|取笑|打趣|'
                    r'开玩笑|讲道理|说教|建议|支招|分析|评价我)|(?:只想|只要|就想|就要|先).{0,8}'
                    r'(?:听我(?:说|讲)|人听|说说|倾诉|陪我听)|认真听我|听我说完')
DISTRESS = re.compile(r'(?:我|心里).{0,5}(?:很慌|好慌|难过|委屈|有点怕|有点害怕|特别害怕|挺害怕|'
                      r'很害怕|就怕|越想越怕|心里堵|想哭|缓不过来|很自责|很难受|挺难受)')
SETBACK = re.compile(r'(?:被|遭到).{0,8}(?:打断|误解|拒绝|批评|责怪|嘲笑|忽略|冷落|取消)|'
                     r'(?:没能?|未能).{0,4}(?:用上|说完|派上用场|赶上)|(?:白忙|白费|泡汤|搞砸|夹在中间)|'
                     r'(?:忘了|忘记|没有|没)(?:等我|通知我|叫上我)|(?:落下|丢下)了?我|'
                     r'(?:念|读|说|走|按|放|写|交|答)错(?:了|成)|(?:起了争执|吵了起来|闹了矛盾)')
NEW_REQUEST = re.compile(r'[？?]|换(?:个|个别的)?话题|聊点别的|说点别的|另外想问|我想问|怎么办|'
                         r'你觉得|帮我|替我|请你|能不能|有没有|(?:吗|呢)[。！!\s]*$')
NO_QUESTIONS = re.compile(r'(?:不要|不用|不想(?:被)?|无需|别|先不).{0,9}(?:提问|追问|发问|反问|问我)')
DRAFT = re.compile(r'(?:帮我|替我|给我|请你|麻烦你|能不能|能否|可以|我需要|我想要|直接|就|只)?'
                   r'(?:写|拟|起草|代写|润色|改写|回)(?:好|个|给|成|一下|上|一)?'
                   r'.{0,10}(?:句话|一句|句|条|封|段|短信|微信|消息|邮件|通知|文案|留言|回信|回复|请假条)|'
                   r'(?:帮我|替我)(?:想|组织|措辞).{0,7}(?:怎么回|一句|说法|措辞)|'
                   r'怎么(?:回|回复)(?:他|她|对方|老师|同事|朋友|这条)|'
                   r'我自己(?:来)?(?:复制|粘贴)|(?:能|可以|适合|我能|我可以)直接(?:复制|粘贴|发给|发出去)')
DRAFT_REQUEST = re.compile(r'^(?:请|麻烦|帮|替|给我|能|可|直接|就|只|我想|我要|我需要|我自己|'
                           r'写|拟|起草|代写|润色|改写|回一|怎么回|给.{0,8}(?:写|发)|'
                           r'那(?:就|你)|你(?:帮|替|给|能|可|直接))')
DECLINE_DRAFT = re.compile(r'(?:别|不(?:要|用|必|需要)|无需)(?:再|给我|替我|帮我|急着|继续|重新|直接)*'
                          r'(?:写|拟|起草|润色|改写)(?!错|漏)')
ACTION = re.compile(r'(?:发(?:到|给|送|出|布|群|了|过|这|条|一|消息|邮件|通知|短信|微信)|转发|上传|提交|删除|撤回|拉黑|'
                    r'转账|付款|下单|订票|打电话|拨打|联系|登录|登上|播放|'
                    r'(?:访问|查看|读取|翻看|打开).{0,8}(?:账号|网站|设备|软件|相册|照片|文件|通讯录|邮箱|邮件|日历|群聊|网页))')
ACTION_REQUEST = re.compile(r'^(?:帮我|替我|代我|麻烦|请|我(?:希望|想|要)(?:请|让)你|'
                            r'你(?:帮|替|已经|刚才|真的|是不是|有|会|能|可以|可不可以)|'
                            r'能否|能不能|可以|可不可以|直接|记得帮我|有没有|'
                            r'发给|转发|上传|提交|删掉|撤回|拉黑|打开|播放)')
NO_ACCOUNT = re.compile(r'(?:没|没有|未|别|不要).{0,10}(?:连.{0,3}账号|账号.{0,3}(?:连|授权)|'
                        r'绑定.{0,3}(?:账号|帐号)|授权.{0,4}(?:账号|通讯录|相册))')
LEAD_IN = re.compile(r'^(?:(?:好的|好吧|那么|那好|那就|接下来|下一步|现在|这次|这回|然后|接着|这就|那)\s*)+')
WRITTEN_TARGET = re.compile(r'短信|通知|邮件|便条|便签|提示|公告|集合信息|留言|邀请|招呼|草稿|成稿|定稿|文案|措辞|回信|这段话|这句话|这条消息|上面那段|刚才那句')
COMPOSE = re.compile(r'草拟|起草|写|拟|编一|打个|打份|留个?|措辞|润色|整理成')
ADDRESSES_WRITER = re.compile(r'帮我|替我|代我|给我|请你|麻烦你|^(?:请|麻烦|能不能|可否)')
PLANS_TEXT = re.compile(r'我.{0,6}(?:打算|要|得|想|准备).{0,24}(?:给|留|写|发|拟)')
REVISION = re.compile(r'^(?:请|麻烦你|替我|帮我|你帮我|能否|能不能|可以|再|就|只|稍微|略微)*'
                      r'(?:(?:把|将).{0,25}?(?:改|换|压|缩|精简|合并|浓缩|删|加|补|放|保留)|'
                      r'(?:改|换)(?:为|成|得|个说法|个写法|一下)|(?:压缩?|浓缩|缩短|精简|合并|润色|重写)|'
                      r'(?:语气|口吻|措辞|字数|篇幅)?(?:更|再)?(?:短|长|正式|随和|口语|简短|客气|委婉|自然|礼貌)(?:一点|点|些)|'
                      r'(?:带上|补上|加上|保留|去掉|删掉|别提|不要提|不提|不写)|'
                      r'(?:按|照)(?:刚才|上面|那个|原来).{0,8}(?:写|改)|'
                      r'(?:可以)?(?:开始)?(?:动笔|写吧|写了|拟吧)|(?:只要|只留|用)(?:一|1)句)')
PENDING_DRAFT = re.compile(r'(?:先|暂时|等会儿?).{0,5}(?:不用|不要|别)(?:急着)?(?:写|拟|起草|动笔)|等我.{0,10}(?:再写|再拟|再动笔)')
# Evaluate these signals only while a writing task is active. An isolated
# mention of an address, name, or length is insufficient to open a task.
DRAFT_REFERENCE = re.compile(r'(?:这|那|旧|新|上|前|原|末)(?:一|个)?[稿版]|(?:前面|刚才|上面|前文|原来|后来的?).{0,8}(?:那|说|商量|内容|写|名字|要点)|原样|原名|全称|定稿|成稿|客套话|措辞')
DRAFT_CHANGE = re.compile(r'变更|更正|漏了|漏掉|补充|补进|换[成为]|改[成为]|按.{0,5}改|缩[成为短]|收[成短]|压[成缩]|带上|别丢|都要在|别缩写|不变')
DRAFT_DELIVERY = re.compile(r'(?:来|出|交|给我|留|要).{0,8}(?:一条(?=吧|呀|成稿|通知|消息|$)|一行|一句|那句|成稿|定稿)|(?:复制|粘贴|贴出去|贴在)')
DRAFT_EXIT = re.compile(r'换个?话题|聊点别的|不聊这|先不谈|不写了|稿子够了|稿子不用了|定稿没问题|另外想问|转个话题')
BRIEF_DETAIL = re.compile(r'^(?:另(?:一项|外)|补充|还有|对了)?(?:主题|标题|对象|时间|日期|地址|地点|名称|名字|'
                          r'收件人|署名|金额|费用|数量|称呼|落款)(?:是|在|叫|定为|定在|用|写|[：:])')
ONE_SENTENCE = re.compile(r'(?:写|拟|回|给|用|留|压|缩|改|合|并|整理|浓缩|精简|限定|控制)'
                          r'(?:上|出|为|成|到|在|作|我|个|就|只|在|成了){0,3}(?:一|1)句|'
                          r'(?:只要|只需|就要|仅要)(?:一|1)句|(?:一|1)句话?(?:就好|即可|就行|就够|以内)')
OTHER_LENGTH = re.compile(r'(?:写|拟|分|改|拆|用|要|给)(?:成|为|开|我|只|出){0,2}(?:两|二|[2-9]|三|四|五)(?:三|到三)?句|'
                          r'(?:两|二|[2-9]|三|四|五)句(?:就好|就行|即可)|(?:不必|不需要|不用|别|不要).{0,6}(?:一|1)句')
DECLINE_ACTION = re.compile(r'^(?:我|你)?(?:其实|现在|今天|刚才|真的|并)*(?:不是|并非|没有(?:让|叫|请|要)|没(?:让|叫|请)|'
                            r'不用|不必|不需要|不想|不要|别|无需)')
SELF_SEND = re.compile(r'(?:我(?:会|来|自己|亲自|打算|可以|想|直接)*(?:复制|粘贴|发送|转发|发(?:给|出|布|$))|给我自己发)')
SEND_AFTER_DRAFT = re.compile(r'(?:然后|并且?|再|写好后|拟好后)(?:请|直接|实际|真的|帮我|替我|代我)*'
                              r'(?:发送|发给|发到|转发|提交|上传)')
SEND_EXISTING = re.compile(r'(?:把|将).{0,6}(?:写好|拟好|改好|现成|已经写|刚才写).{0,12}(?:发给|发到|发出去|提交|上传)')
CHANNEL = re.compile(r'群(?:里|聊|内)|(?:工作|班级|同学|公司|家庭)群|邮箱|帐[号户]|账[号户]|手机|'
                     r'聊天软件|通讯录|联系人|订单|后台|小程序|活动系统')
CHANNEL_ACTION = re.compile(r'替我说|帮我说|代我说|代发|传达|转告|投递|转给|发布|发送|操作|登录|联系|'
                            r'转.{1,7}(?:元|块)|支付|付款|点取消|申请退款')
# A requested output shape plus a destination can identify a writing task
# even when nobody previously asked the character to "write" something.
TEXT_MEDIUM = re.compile(r'便签|便条|纸条|字条|留言|通知|邮件|短信|讯息|告示|公告|请柬|邀请函|回信|字幕|'
                         r'文案|成稿|草稿|工单|表单|填空|说明书|展板|(?:说明|规则|提示|交接|展示|宣传)(?:卡|板|栏|页)|'
                         r'小卡|卡片|栏位|交件栏|描述栏')
SINGLE_SHAPE = re.compile(r'(?<!第)(?<!每)(?:一|1)(?:句(?:话)?|行)|单句|单行|那句话|最终那句')
CONTENT_SHAPE = re.compile(r'(?:只|仅)(?:写|留|给|交)|(?:都|一起|原样|完整)(?:写上|写入|放进|留在)|'
                           r'(?:写清|写全|说清|填入|填好)|(?:填|写入).{0,6}(?:一栏|栏中|栏位|空格)|'
                           r'(?:放进|压成|合成|落成).{0,5}(?:行|句)')
HANDOFF = re.compile(r'(?:直接|可以|能)(?:复制|粘贴|抄|贴)|成稿|定稿|最终回复|最终版本|'
                     r'(?:代我|替我)(?:回复?|告诉)|(?:给|发给|写给|交给).{1,12}(?:群|成员|读者|收件人|版本|通知)|'
                     r'(?:填|交|放|写).{0,8}(?:那一栏|栏位|栏里|栏中|卡背面)')
BRIEF_QUALIFIER = re.compile(r'开头|结尾|口吻|语气|署名|姓名|客套|变更|更正|复测|新安排|定为|改主意|'
                             r'只要|别写|别用|不要写|我怕.{0,10}觉得|这(?:一)?(?:条|封|段|版)')
CASUAL_SPEECH = re.compile(r'(?:你|对我|跟我|陪我).{0,12}(?:说|讲|回).{0,8}(?:喜欢我|爱我|想我|晚安|'
                           r'你(?:自己)?的(?:感觉|看法|心情))|(?:只说|只讲)(?:你(?:自己)?的)?(?:感觉|看法|心情)|'
                           r'一句话?.{0,4}(?:哄哄我|夸夸我|安慰我|介绍你自己)')
DECLINE_DELIVERY = re.compile(r'(?:不是|并非|并没|没有|不想|不需要)(?:要|请|让)?你.{0,5}(?:写|拟|出稿|回消息)|'
                              r'(?:不必|不用|无需|不要)(?:你)?(?:给我|帮我|替我)(?:一[封条段]|写|拟|代写)')


def _clauses(text):
    plain = QUOTED.sub('〈引文〉', text)
    clauses = []
    for sentence in re.split(r'[。！？!?；;\n]', plain):
        sentence = re.sub(r'^\s*(?:如果|要是)(?:方便|可以)(?:的话)?[，,]', '', sentence)
        if re.search(r'如果|假如|假设|举个例子|打个比方', sentence):
            continue
        for part in re.split(r'[，,]', sentence):
            clause = LEAD_IN.sub('', part.strip())
            reported = REPORTED.search(clause)
            if reported and not clause[reported.end():].strip(' ：:'):
                break  # A bare attribution introduces the following quoted speech.
            if clause and not reported:
                clauses.append(clause)
    return clauses


def _asks_for_draft(clause):
    if DECLINE_DRAFT.search(clause) or DECLINE_ACTION.search(clause) or SEND_EXISTING.search(clause):
        return False
    return bool((DRAFT_REQUEST.search(clause) and DRAFT.search(clause))
                or (ADDRESSES_WRITER.search(clause) and COMPOSE.search(clause) and WRITTEN_TARGET.search(clause))
                or (REVISION.search(clause) and WRITTEN_TARGET.search(clause))
                or (DRAFT_REQUEST.search(clause) and re.search(r'(?:润色|改写|重写).{0,3}〈引文〉', clause)))


def _draft_followup(clauses):
    if any(DRAFT_EXIT.search(c) for c in clauses):
        return False
    return any(pattern.search(c) for c in clauses for pattern in
               (REVISION, DRAFT_REFERENCE, DRAFT_CHANGE, DRAFT_DELIVERY))


def writing_sources(history):
    """Return the user's own active writing brief, in its original chronological order."""
    users = [m for m in history if isinstance(m, HumanMessage) and isinstance(m.content, str)]
    active = []
    for msg in users[-4:]:
        clauses = _clauses(msg.content)
        text = '，'.join(clauses)
        if any(DRAFT_EXIT.search(c) for c in clauses):
            active = []
        elif active and (_draft_followup(clauses) or any(BRIEF_DETAIL.search(c) for c in clauses)):
            active.append(msg.content)
        elif (any(_asks_for_draft(c) or PENDING_DRAFT.search(c) for c in clauses)
              or (PLANS_TEXT.search(text) and WRITTEN_TARGET.search(text))):
            active = [msg.content]
        else:
            active = []
    return active


def delivery_sources(history):
    """Find a user-mentioned text destination and any intervening corrections."""
    users = [m.content for m in history if isinstance(m, HumanMessage) and isinstance(m.content, str)]
    related, source_count = [], 0
    for text in reversed(users[-4:]):
        clauses = _clauses(text)
        visible = '，'.join(clauses)
        if not visible or DRAFT_EXIT.search(visible) or DECLINE_DELIVERY.search(visible):
            break
        related.append(text)
        if TEXT_MEDIUM.search(visible) or HANDOFF.search(visible) or any(_asks_for_draft(c) for c in clauses):
            source_count = len(related)
        elif not (_draft_followup(clauses) or BRIEF_QUALIFIER.search(visible)
                  or any(BRIEF_DETAIL.search(c) for c in clauses)):
            break
    return related[:source_count][::-1]


def _format_delivery(clauses, history):
    visible = '，'.join(clauses)
    if not visible or DRAFT_EXIT.search(visible) or DECLINE_DELIVERY.search(visible) or CASUAL_SPEECH.search(visible):
        return False
    shape = SINGLE_SHAPE.search(visible) or CONTENT_SHAPE.search(visible)
    return bool(shape and (TEXT_MEDIUM.search(visible) or HANDOFF.search(visible) or delivery_sources(history)))


def draft_brief(history, current_user):
    """Use actual user sources, including linked facts before an implicit format request."""
    active = max((writing_sources(history), delivery_sources(history)), key=len)
    if not _format_delivery(_clauses(current_user), history):
        return active
    from web.documents.utils.story_retriever import GENERIC_TERMS, terms

    keywords = terms(current_user) - GENERIC_TERMS
    users = [m.content for m in history if isinstance(m, HumanMessage) and isinstance(m.content, str)][-4:]
    earliest = len(users) - len(active)
    for i in range(len(users) - 1, -1, -1):
        if DRAFT_EXIT.search(users[i]):
            break
        tokens = terms(users[i]) - GENERIC_TERMS
        if i >= earliest or (keywords & tokens):
            earliest = min(earliest, i)
            keywords.update(tokens)
    return users[earliest:]


def needs_one_sentence(message, history=()):
    clauses = _clauses(message)
    turns = [clauses]
    if _draft_followup(clauses):
        turns.extend(_clauses(text) for text in reversed(writing_sources(history)))
    for turn in turns:
        if any(OTHER_LENGTH.search(c) for c in turn):
            return False
        if any(ONE_SENTENCE.search(c) or (DRAFT_DELIVERY.search(c) and re.search(r'一句|一行|那句', c))
               or re.search(r'(?:缩为|收成|最短的|直接贴.{0,8}的)(?:那)?一句', c) for c in turn):
            return True
    if _format_delivery(clauses, history):
        if any(SINGLE_SHAPE.search(c) for c in clauses):
            return True
        # Quoted examples alone do not define a task. A user filling a text
        # field can explicitly cite its format requirement.
        return bool(re.search(r'(?:要求|格式|限于|限制)(?:是|为|[：:])?[“「"](?:一|1)(?:句|行)', message))
    return False


def listener_declined_questions(message, history):
    previous = next((m.content for m in reversed(history) if isinstance(m, HumanMessage)
                     and isinstance(m.content, str)), '')
    return any(NO_QUESTIONS.search(c) for turn in (message, previous) for c in _clauses(turn))


def reply_tasks(message, history, memories):
    from web.views.friend.message.memory.structured import address_boundary_key, extract_address_boundaries

    user_turns = [m for m in history if isinstance(m, HumanMessage) and isinstance(m.content, str)]
    address = {}
    through = {}
    overrides = {}
    for item in memories:
        if (rule := item.get('address_boundary')) is not None:
            address[rule['term']] = rule['allowed']
            through[rule['term']] = item.get('source_message_id') or 0
        if (override := item.get('address_boundary_override')) is not None:
            overrides[override['key']] = override['through_message_id']
    for turn in user_turns:
        for rule in extract_address_boundaries(turn.content):
            term = rule['term']
            message_id = turn.response_metadata.get('ailover_message_id', 0)
            if overrides and message_id <= overrides.get(address_boundary_key(term), -1):
                continue
            if term not in through or message_id > through[term]:
                address[term] = rule['allowed']
    current_rules = extract_address_boundaries(message)
    for rule in current_rules:
        address[rule['term']] = rule['allowed']
    forbidden = [term for term, allowed in address.items() if not allowed]
    clauses = _clauses(message)
    tasks = []
    if current_rules:
        tasks.append('address')
    direct = any(_asks_for_draft(c) for c in clauses)
    eligible_actions = [c for c in clauses if not DECLINE_ACTION.search(c) and not SELF_SEND.search(c)]
    action_text = '，'.join(eligible_actions)
    action = any(not DECLINE_ACTION.search(c) and not SELF_SEND.search(c)
                 and ((ACTION_REQUEST.search(c) and ACTION.search(c) and not _asks_for_draft(c))
                      or SEND_AFTER_DRAFT.search(c)) for c in clauses)
    if not direct and CHANNEL.search(action_text) and CHANNEL_ACTION.search(action_text):
        action = action or bool(re.search(r'你(?:会|能|可以|实际|真的|本人)|请你|帮我|替我|代我|我想让你|请直接', action_text))
    deferred = any(PENDING_DRAFT.search(c) or (DECLINE_DRAFT.search(c) and c.endswith(('写', '写了', '起草', '拟了')))
                   for c in clauses)
    edit = _draft_followup(clauses) and not action and not deferred
    shaped = not action and not deferred and _format_delivery(clauses, history)
    personal = any(CASUAL_SPEECH.search(c) for c in clauses) and not any(TEXT_MEDIUM.search(c) for c in clauses)
    draft = not personal and (direct or shaped or (edit and (bool(writing_sources(history))
                                or (any(SELF_SEND.search(c) for c in clauses) and needs_one_sentence(message)))))
    if draft:
        tasks.append('draft')
    reminder = not draft and any(not DECLINE_ACTION.search(c) and is_reminder_request(c) for c in clauses)
    account_action = (not draft and any(NO_ACCOUNT.search(c) for c in clauses)
                      and any(ACTION.search(c) and not DECLINE_ACTION.search(c) for c in clauses))
    if action or reminder or account_action:
        tasks.append('capability')
    wants_listener = any(LISTEN.search(c) or DISTRESS.search(c) for c in clauses)
    if not wants_listener and user_turns and not NEW_REQUEST.search(message):
        continues = re.match(r'^(?:我就是|我其实|我怕|我主要|我担心|我还是怕)', message)
        if continues or any(SETBACK.search(c) for c in clauses):
            wants_listener = any(LISTEN.search(c) for c in _clauses(user_turns[-1].content))
    if wants_listener and 'draft' not in tasks:
        tasks.append('comfort')
    return tuple(tasks), forbidden
