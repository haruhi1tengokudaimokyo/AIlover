"""Multiplex authenticated OneBot 11 message events and correlated action replies."""
import asyncio
import json
from itertools import count

from .events import onebot_message_id


class OneBotError(RuntimeError):
    pass


class OneBot:
    def __init__(self, socket, on_event):
        self.socket = socket
        self.on_event = on_event
        self.sequence = count(1)
        self.pending = {}

    async def read(self):
        try:
            async for raw in self.socket:
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get('post_type') == 'message':
                    self.on_event(event)
                    continue
                echo = event.get('echo')
                waiter = self.pending.get(echo) if isinstance(echo, str) else None
                if waiter and not waiter.done():
                    waiter.set_result(event)
        finally:
            for waiter in self.pending.values():
                if not waiter.done():
                    waiter.set_exception(OneBotError('OneBot disconnected'))

    async def call(self, action, params=None, *, timeout=12):
        echo = str(next(self.sequence))
        waiter = self.pending[echo] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout):
                await self.socket.send(json.dumps({'action': action, 'params': params or {}, 'echo': echo},
                                                   ensure_ascii=False))
                event = await waiter
            if event.get('status') != 'ok' or event.get('retcode') != 0:
                raise OneBotError(f'OneBot {action} failed')
            result = event.get('data')
            return result if isinstance(result, dict) else {}
        finally:
            self.pending.pop(echo, None)
            if not waiter.done():
                waiter.cancel()

    async def send_text(self, message, text):
        field, target = ('group_id', message.group_id) if message.group_id else ('user_id', message.user_id)
        action = 'send_group_msg' if message.group_id else 'send_private_msg'
        result = await self.call(action, {field: target, 'message': [{'type': 'text', 'data': {'text': text}}]})
        return onebot_message_id(result.get('message_id'))
