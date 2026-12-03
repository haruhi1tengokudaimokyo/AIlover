"""Validate the local OneBot connection and explicitly permitted recipients."""
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


def qq_id(value):
    if type(value) is int:
        return value if 0 < value < 2**63 else None
    if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,18}', value):
        return qq_id(int(value))
    return None


def _ids(name):
    raw = os.getenv(name, '').strip()
    values = frozenset(qq_id(value.strip()) for value in raw.split(',')) if raw else frozenset()
    if None in values:
        raise ValueError(f'{name} 需要逗号分隔的 QQ 号或群号')
    return values


def _setting(name, default, lower, upper):
    raw = os.getenv(name, str(default))
    if not re.fullmatch(r'[0-9]{1,6}', raw) or not lower <= int(raw) <= upper:
        raise ValueError(f'{name} 需要 {lower} 至 {upper} 之间的整数')
    return int(raw)


@dataclass(frozen=True)
class QQConfig:
    url: str
    token: str = field(repr=False)
    self_id: int
    private_users: frozenset[int]
    groups: frozenset[int]
    group_interval: int = 60
    group_per_hour: int = 8

    @classmethod
    def from_env(cls):
        address = os.getenv('QQ_ONEBOT_URL', 'ws://127.0.0.1:3001')
        parsed = urlsplit(address)
        if (parsed.scheme not in ('ws', 'wss') or parsed.hostname not in ('127.0.0.1', '::1', 'localhost')
                or not parsed.port or parsed.username is not None or parsed.query or parsed.fragment):
            raise ValueError('QQ_ONEBOT_URL 需要带端口的本机 WebSocket 地址')
        token = os.getenv('QQ_ONEBOT_TOKEN', '')
        if not re.fullmatch(r'[!-~]{16,256}', token):
            raise ValueError('QQ_ONEBOT_TOKEN 需要与本机 OneBot 服务一致，使用至少 16 位非空白字符')
        self_id = qq_id(os.getenv('QQ_BOT_ID'))
        if not self_id:
            raise ValueError('QQ_BOT_ID 需要填写机器人登录的 QQ 号')
        return cls(address, token, self_id, _ids('QQ_PRIVATE_USERS'), _ids('QQ_GROUPS'),
                   _setting('QQ_GROUP_INTERVAL', 60, 10, 3600),
                   _setting('QQ_GROUP_PER_HOUR', 8, 1, 60))
