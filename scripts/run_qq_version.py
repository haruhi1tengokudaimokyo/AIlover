"""Start the QQ service with a database separate from the desktop application."""
import argparse
import asyncio
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import sys

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'runtime/qq-data'


@contextmanager
def one_instance():
    with (DATA / 'service.lock').open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DATA / '.env', help='Optional QQ settings file')
    parser.add_argument('--model-env', type=Path, help='Read the existing AIlover model environment file')
    parser.add_argument('--check', action='store_true', help='Check OneBot login without sending any message')
    args = parser.parse_args()
    try:
        if args.model_env:
            if not args.model_env.is_file():
                raise ValueError('指定的模型环境文件不存在')
            load_dotenv(args.model_env)
        load_dotenv(args.config)
        os.environ['AI_LOVER_DATA_DIR'] = str(DATA)
        os.environ['DJANGO_SETTINGS_MODULE'] = 'backend.settings'
        sys.path.insert(0, str(ROOT / 'backend'))
        from web.qq_bridge.config import QQConfig
        config = QQConfig.from_env()
        if not args.check and not (config.private_users or config.groups):
            raise ValueError('至少设置一个 QQ_PRIVATE_USERS 或 QQ_GROUPS 白名单号码')
        import django
        from django.core.management import call_command
        django.setup()
        from web.qq_bridge.service import run
        if args.check:
            asyncio.run(run(config, check=True))
            print('OneBot 连接及登录账号核验通过。')
            return 0
        from web.character_runtime import ROLES, character_route
        if not os.getenv('API_KEY', '').strip() and any(character_route(role) is None for role in ROLES):
            raise ValueError('请提供有效的通用模型或四角色模型配置，例如使用 --model-env')
        logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
        # Avoid logging external model URLs, which may contain provider credentials.
        for name in ('httpx', 'httpcore', 'websockets'):
            logging.getLogger(name).setLevel(logging.WARNING)
        with one_instance():
            call_command('migrate', interactive=False, verbosity=0)
            asyncio.run(run(config))
    except KeyboardInterrupt:
        return 0
    except ValueError as exc:
        print(f'QQ 版配置或账号校验失败：{exc}', file=sys.stderr)
        return 1
    except OSError:
        print('无法打开 QQ 数据目录、连接 OneBot，或 QQ 版已经运行。', file=sys.stderr)
        return 1
    except Exception as exc:
        print(f'QQ 版启动校验失败（{type(exc).__name__}）。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
