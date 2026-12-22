"""Local-only runtime settings. No secrets in defaults, repr or client code."""
from dataclasses import dataclass, field
import os
import re
import secrets
from pathlib import Path

ROLES = ('admin', 'lawyer', 'viewer')


@dataclass(frozen=True)
class Settings:
    host: str = '127.0.0.1'
    port: int = 8765
    database_path: str = 'var/juli.db'
    demo_tokens: str = field(default='', repr=False)
    environment: str = 'development'
    max_body_bytes: int = 1_200_000
    request_timeout_seconds: int = 5
    model_provider: str = 'offline'
    model_name: str = ''
    model_port: int = 11434
    model_timeout: int = 10

    @classmethod
    def from_env(cls):
        if os.getenv('APP_DEMO_TOKEN'):
            raise ValueError('旧单口令配置已停用，请使用 APP_DEMO_TOKENS')
        raw = {name: os.environ['APP_' + name.upper()] for name in cls.__annotations__
               if 'APP_' + name.upper() in os.environ}
        for name, kind in cls.__annotations__.items():
            if kind is int and name in raw:
                try:
                    raw[name] = int(raw[name])
                except ValueError:
                    raise ValueError(f'APP_{name.upper()} 必须是整数') from None
        if os.name == 'nt' and os.getenv('LOCALAPPDATA'):
            raw.setdefault('database_path', str(Path(os.environ['LOCALAPPDATA']) / 'JuLi' / 'juli.db'))
        return cls(**raw)

    def configured_tokens(self):
        values = {}
        if self.demo_tokens:
            for pair in self.demo_tokens.split(','):
                role, _, token = pair.partition(':')
                if (role not in ROLES or role in values or token in values.values()
                        or not re.fullmatch(r'[A-Za-z0-9._~-]{24,256}', token)):
                    raise ValueError('APP_DEMO_TOKENS 需使用唯一角色和至少 24 位独立随机口令')
                values[role] = token
        return values

    def issue_tokens(self):
        return self.configured_tokens() or {r: secrets.token_urlsafe(24) for r in ROLES}

    def validate(self):
        if self.environment not in ('development', 'restricted'):
            raise ValueError('仅支持本地 development / restricted，不支持生产部署')
        if self.host not in ('127.0.0.1', '0.0.0.0') or not 1 <= self.port <= 65535:
            raise ValueError('APP_HOST 或 APP_PORT 不合法')
        if self.environment == 'restricted' and not self.configured_tokens():
            raise ValueError('restricted 必须设置 APP_DEMO_TOKENS')
        self.configured_tokens()
        if not self.database_path or not 1024 <= self.max_body_bytes <= 1_200_000:
            raise ValueError('数据库路径或请求大小限制不合法')
        if not 1 <= self.request_timeout_seconds <= 60 or not 1 <= self.model_timeout <= 60:
            raise ValueError('超时应在 1 至 60 秒之间')
        if self.model_provider not in ('offline', 'openai-compatible'):
            raise ValueError('APP_MODEL_PROVIDER 不受支持')
        if self.model_provider != 'offline' and (not self.model_name.strip() or not 1 <= self.model_port <= 65535):
            raise ValueError('请配置 APP_MODEL_NAME 和本机推理端口 APP_MODEL_PORT')
        return self
