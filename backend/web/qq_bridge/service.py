"""Reply to admitted QQ events and enforce per-room cooldown and hourly caps."""
import asyncio
import logging
import time
from collections import OrderedDict, defaultdict, deque

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from .config import qq_id
from .conversation import ROLE_ALIASES, ROLE_NAMES, current_role, generate_answer, save_answer
from .events import parse_event
from .onebot import OneBot, OneBotError


logger = logging.getLogger(__name__)
ROLES = '、'.join(ROLE_NAMES.values())
HELP = f'发送 /角色 查看角色，发送 /角色 萤 切换；可选 {ROLES}。'


class QQBot:
    def __init__(self, config, *, clock=time.monotonic):
        self.config = config
        self.clock = clock
        self.rooms = set()
        self.attempts = defaultdict(deque)
        self.seen = OrderedDict()
        self.tasks = set()

    def receive(self, packet, peer):
        message = parse_event(packet, self.config)
        if message is None:
            return
        now = self.clock()
        while self.seen and next(iter(self.seen.values())) <= now - 600:
            self.seen.popitem(last=False)
        if message.event_key in self.seen:
            return
        if len(self.seen) >= 4096:
            self.seen.popitem(last=False)
        self.seen[message.event_key] = now
        if message.room in self.rooms or len(self.rooms) >= 4:
            return
        if message.group_id:
            attempts = self.attempts[message.group_id]
            while attempts and attempts[0] <= now - 3600:
                attempts.popleft()
            if attempts and (now - attempts[-1] < self.config.group_interval
                             or len(attempts) >= self.config.group_per_hour):
                return
        self.rooms.add(message.room)
        task = asyncio.create_task(self.reply(message, peer))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def reply(self, message, peer):
        try:
            answer = None
            text = message.text
            if len(text) > 2000:
                reply = '这条消息太长了，请发不超过 2000 字的文字。'
            elif text in ('/帮助', '/help'):
                reply = HELP
            elif (words := text.split(maxsplit=1))[0] in ('/角色', '/role'):
                if len(words) == 1:
                    reply = f'当前角色：{ROLE_NAMES[await current_role(message)]}。{HELP}'
                elif new_role := ROLE_ALIASES.get(words[1].casefold()):
                    reply = f'已切换到{ROLE_NAMES[await current_role(message, new_role)]}。'
                else:
                    reply = f'可选角色：{ROLES}。例如 /角色 萤。'
            else:
                try:
                    async with asyncio.timeout(40):
                        answer = await generate_answer(message)
                    reply = answer.text
                except Exception as exc:
                    logger.warning('QQ text generation failed (%s)', type(exc).__name__)
                    reply = '我现在没能生成回复，稍后再聊吧。'
            if message.group_id:
                self.attempts[message.group_id].append(self.clock())
            await peer.send_text(message, reply)
            if answer:
                await save_answer(message, answer)
        except Exception as exc:
            logger.warning('QQ reply or history write failed (%s)', type(exc).__name__)
        finally:
            self.rooms.discard(message.room)

    async def disconnect(self):
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run(config, *, check=False):
    bot = QQBot(config)
    delay = 2
    while True:
        reader = None
        try:
            async with connect(config.url, additional_headers={'Authorization': f'Bearer {config.token}'},
                               proxy=None, open_timeout=8, close_timeout=3, max_size=256 * 1024) as socket:
                logged_in = False

                def receive(packet):
                    if logged_in:
                        bot.receive(packet, peer)

                peer = OneBot(socket, receive)
                reader = asyncio.create_task(peer.read())
                identity = await peer.call('get_login_info')
                if qq_id(identity.get('user_id')) != config.self_id:
                    raise ValueError('OneBot 实际登录的账号与 QQ_BOT_ID 不同')
                if check:
                    return
                logged_in = True
                delay = 2
                logger.info('OneBot connected. Private allowlist: %s. Group allowlist: %s.',
                            len(config.private_users), len(config.groups))
                await reader
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 403):
                raise ValueError('OneBot 拒绝鉴权，请检查 QQ_ONEBOT_TOKEN') from exc
            if check:
                raise
            logger.warning('OneBot handshake failed (%s)', exc.response.status_code)
        except (OneBotError, OSError, TimeoutError, WebSocketException) as exc:
            if check:
                raise
            logger.warning('OneBot connection unavailable (%s)', type(exc).__name__)
        finally:
            await bot.disconnect()
            if reader:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)
