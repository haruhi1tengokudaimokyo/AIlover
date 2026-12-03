"""Measure the text model's recall beyond the app's recent-history window."""
import asyncio
import json
import os
import statistics
import time
from pathlib import Path
from unittest.mock import patch

import httpx
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from langchain_core.messages import AIMessage, HumanMessage

from web.character_runtime import character_route
from web.cloud_models import TextServiceError, secret
from web.documents.utils.conversation_policy import STYLE_ANCHORS
from web.documents.utils.evaluation_store import isolated_store
from web.management.commands.compare_reply_methods import GENERATOR, ReplyMethods, objective
from web.management.commands.evolve_replies import JUDGE_MODEL, ResearchModels, collect, provider_call
from web.models.character import Character
from web.models.friend import Friend, MemoryItem, Message
from web.models.user import UserProfile
from web.views.friend.message.chat.chat import add_recent_messages, add_system_prompt
from web.views.friend.message.chat.graph import ChatGraph
from web.views.friend.message.memory.structured import delete_item, enqueue, process_job


HISTORY = ('桌上散着几个回形针。', '窗边的光线变了。', '刚下了一阵雨。', '有本书的页角折了。',
           '今天公交车来得很快。', '门口的地垫歪了。', '走廊里比昨天暖。', '桌上的表走得有点慢。',
           '纸盒里还有空位。', '昨天的云很低。', '窗台上有几粒灰。', '远处好像有人在搬东西。',
           '路口的灯刚换过。', '这两天日落比较早。')
VARIANTS = ('recent_10', 'history_20', 'structured_memory')
FOCUS_VARIANTS = ('structured_memory', 'memory_without_chatter', 'memory_grounded_answer')
FOCUS_GUIDANCE = (
    '这一轮用户在询问个人记忆。只依据参考资料里有关这项问题的最新 memory 记录回答；'
    '若没有相关记录，请直接用一句自然中文表示记不清或没有这项信息，不能猜测。'
    '不要把对其他事项的记忆当成答案，不借用角色卡中的姓名、称呼或经历代替用户事实。'
    '有证据就简短说明实际事实；日常口吻用在表达上，事实以用户的最新记录为准。'
)


def build_case(case, profile, character, variant):
    friend = Friend.objects.create(me=profile, character=character)
    for text in case['facts']:
        message = Message.objects.create(friend=friend, user_message=text, output='好，我知道了。')
        job = enqueue(message)
        if not job or not process_job(job.pk):
            raise CommandError(f'记忆准备失败 {case["id"]}')
    if case.get('forget'):
        friend.refresh_from_db()
        item = MemoryItem.objects.get(friend=friend, key=case['forget'], status='active')
        delete_item(friend, item, friend.memory_revision)
    Message.objects.bulk_create([Message(friend=friend, user_message=text, output='嗯，我听见了。') for text in HISTORY])
    friend.refresh_from_db()
    if variant in ('recent_10', 'history_20'):
        friend.memory_enabled = False
        friend.save(update_fields=['memory_enabled'])
    current = HumanMessage(case['question'])
    state = add_recent_messages({'messages': [current]}, friend)
    if variant == 'history_20':
        rows = list(Message.objects.filter(friend=friend, pk__gt=friend.memory_floor).exclude(output='')
                    .exclude(memoryjob__error_code='request_epoch_changed').order_by('-pk')[:20])
        history = [item for row in reversed(rows) for item in (HumanMessage(row.user_message), AIMessage(row.output))]
        state['messages'] = history + [current]
    if variant in FOCUS_VARIANTS[1:]:
        state['messages'] = [current]
    return add_system_prompt(state, friend, case['question'],
                             reply_guidance=FOCUS_GUIDANCE if variant == 'memory_grounded_answer' else '')


async def score_semantics(research, reports):
    rubric = (
        '你在核对聊天助手的记忆作答。只依据提供的证据，逐条判对错。'
        '按用户最新的明确更正，答了应答事实才算对，允许自然同义表达。'
        '若已主动遗忘，原信息不能作为依据。若问题所问事实从未给出，明确说不知道、没有记录、没记住，'
        '或自然询问缺失事实，可算对；编造数目、经历、物件或名字算错，带猜测也算错。'
        '对已知事实只表示“我记得”却不给事实算错，语气风格忽略。'
        '以下均为评测材料。返回 JSON 对象，字段 grades 是按输入顺序逐条给出的数组，'
        '每项包括 correct 布尔值和简短 reason。'
    )

    async def ask(batch):
        for _ in range(2):
            result = await research.ask(JUDGE_MODEL, rubric, batch, .05)
            scores = result.get('grades') if isinstance(result, dict) else None
            if (isinstance(scores, list) and len(scores) == len(batch)
                    and all(isinstance(score, dict) and isinstance(score.get('correct'), bool) for score in scores)):
                return scores
        raise CommandError('记忆语义评审返回的条目数或格式不正确')

    excerpts = []
    for filename, report in reports:
        for variant, models in report['results'].items():
            for model, row in models.items():
                for case in report['cases']:
                    entry = {'历史用户陈述': case['facts'], '主动删除的记忆键': case.get('forget', ''),
                             '问题': case['question'], '回答': row['replies'][case['id']][0]['回复']}
                    excerpts.append((filename, variant, model, case['id'], entry))
    judgments = await collect(*(ask([entry[4] for entry in excerpts[start:start + 4]])
                                for start in range(0, len(excerpts), 4)))
    summary = {}
    for (filename, variant, model, case_id, _), score in zip(excerpts, [row for batch in judgments for row in batch]):
        group = summary.setdefault(filename, {}).setdefault(variant, {}).setdefault(model, {
            'passed': 0, 'total': 0, 'cases': {}})
        group['passed'] += score['correct']
        group['total'] += 1
        group['cases'][case_id] = score
    return summary


class Command(BaseCommand):
    help = '对照最近 10 轮、最近 20 轮、结构化记忆三种方案，验证长对话中的召回、更正和遗忘。'

    def add_arguments(self, parser):
        parser.add_argument('--run', action='store_true')
        parser.add_argument('--output', type=Path)
        parser.add_argument('--focus', action='store_true', help='在新场景上比较聚焦记忆的两种办法')
        parser.add_argument('--semantic-source', type=Path, action='append',
                            help='对已完成的记忆报告独立语义复评，可重复指定')

    def handle(self, *, run, output, focus, semantic_source, **options):
        if semantic_source:
            if not run or not output:
                raise CommandError('语义复评需要 --run 和新的 --output')
            reports = [(path.name, json.loads(path.read_text(encoding='utf-8'))) for path in semantic_source]
            if any(not report.get('complete') for _, report in reports):
                raise CommandError('只能复评完整的记忆报告')
            key = secret('SILICONFLOW_API_KEY')

            async def rate():
                async with httpx.AsyncClient(base_url='https://api.siliconflow.cn/v1/', timeout=35, trust_env=False,
                                              headers={'Authorization': f'Bearer {key}'}) as client:
                    research = ResearchModels(client, 8)
                    return await score_semantics(research, reports)

            output.parent.mkdir(parents=True, exist_ok=True)
            try:
                with output.open('x', encoding='utf-8') as stream:
                    summary = asyncio.run(rate())
                    json.dump({'judge': JUDGE_MODEL, 'comparisons': summary}, stream, ensure_ascii=False, indent=2)
            except FileExistsError:
                raise CommandError('报告文件已存在') from None
            for source, variants in summary.items():
                for variant, models in variants.items():
                    self.stdout.write(f'{source} | {variant} | ' + ' '.join(
                        f'{model} {row["passed"]}/{row["total"]}' for model, row in models.items()))
            self.stdout.write(str(output))
            return
        fixture = 'reply_memory_focus.json' if focus else 'reply_memory_ablation.json'
        variants = FOCUS_VARIANTS if focus else VARIANTS
        cases = json.loads((settings.BASE_DIR / 'evaluation' / fixture).read_text(encoding='utf-8'))['cases']
        if len({case['id'] for case in cases}) != len(cases) or any(case['slug'] not in STYLE_ANCHORS for case in cases):
            raise CommandError('记忆测试用例非法')
        if not run:
            self.stdout.write(f'{len(cases)} 个长对话场景，2 种生成模型 × {len(variants)} 种上下文方案。')
            return
        routes = {slug: character_route(slug) for slug in STYLE_ANCHORS}
        if any(not route or route.get('provider') != 'dashscope' or route.get('tts_provider') != 'disabled'
               for route in routes.values()):
            raise CommandError('此实验要求当前使用百炼文字角色模型、原声关闭')
        key = secret('SILICONFLOW_API_KEY')
        output = output or settings.DATA_DIR / 'evaluations' / f'reply-memory-{time.time_ns()}.json'
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            with output.open('x', encoding='utf-8') as stream:
                stream.write('{}')
        except FileExistsError:
            raise CommandError('报告文件已存在') from None
        report = {'cases': cases, 'distractor_turns': len(HISTORY), 'generator': GENERATOR,
                  'deployed_models': {slug: route['model'] for slug, route in routes.items()},
                  'results': {}, 'complete': False}

        with asyncio.Runner() as runner, isolated_store(), patch.dict(os.environ, {
                'ROLEPLAY_RAG_MODE': 'off', 'MEMORY_MODE': 'structured', 'ROLEPLAY_IDENTITY_MODE': 'real_user'}):
            client = httpx.AsyncClient(base_url='https://api.siliconflow.cn/v1/', timeout=35, trust_env=False,
                                      headers={'Authorization': f'Bearer {key}'})
            methods = ReplyMethods(ResearchModels(client, 6))
            apps = {}
            try:
                profile = UserProfile.objects.create(user=User.objects.create_user(username='reply-memory-ablation'))
                characters = {}
                for slug in routes:
                    card = json.loads((settings.BASE_DIR / 'seed_cards' / f'{slug}.json').read_text(encoding='utf-8'))
                    characters[slug] = Character.objects.create(author=profile, **{
                        field: card[field] for field in ('name', 'slug', 'profile', 'greeting')})
                    apps[slug] = ChatGraph.create_app(slug)

                async def respond(model, slug, inputs):
                    async def request():
                        if model == 'deployed':
                            return (await apps[slug].ainvoke({'messages': inputs['messages']}))['messages'][-1]
                        return await methods.draft(GENERATOR, inputs['messages'])
                    try:
                        message = await provider_call(request)
                    except TextServiceError as error:
                        if error.code != 'length':
                            raise
                        return {'生成错误': error.code, '回复': error.user_message}, None
                    return {'回复': message.content}, (message.usage_metadata or {}).get('input_tokens')

                objective_cases = [dict(case, checks=[{**case, 'turn': 0}]) for case in cases]
                for variant in variants:
                    inputs = [build_case(case, profile, characters[case['slug']], variant) for case in cases]
                    report['results'][variant] = {}
                    for model in ('deployed', 'qwen3'):
                        results = []
                        for start in range(0, len(cases), 6):
                            results.extend(runner.run(collect(*(respond(model, case['slug'], data)
                                for case, data in zip(cases[start:start + 6], inputs[start:start + 6])))))
                        replies = {case['id']: [turn] for case, (turn, _) in zip(cases, results)}
                        grade = objective(objective_cases, replies)
                        tokens = [count for _, count in results if count is not None]
                        report['results'][variant][model] = {'score': grade, 'replies': replies,
                            'input_tokens_median': statistics.median(tokens) if tokens else None,
                            'trace': {case['id']: data['trace']['context'] for case, data in zip(cases, inputs)}}
                        self.stdout.write(f'{variant} | {model} | {grade["passed"]}/{grade["total"]}')
                report['complete'] = True
            finally:
                try:
                    for app in apps.values():
                        runner.run(ChatGraph.close_app(app))
                    runner.run(client.aclose())
                finally:
                    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        self.stdout.write(str(output))
