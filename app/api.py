"""Local HTTP transport. All research routes share one authentication path."""
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4
import json
import re
import sqlite3

from app.services import AppError

ROOT = Path(__file__).resolve().parents[1]
STATIC = {'/': ('index.html', 'text/html'), '/index.html': ('index.html', 'text/html'),
          '/sample/采购合同示例.txt': ('data/采购合同示例.txt', 'text/plain')}


def limit(query, default=20):
    value = query.get('limit', [str(default)])[0]
    if not re.fullmatch('[1-9][0-9]{0,2}', value) or int(value) > 100:
        raise AppError(400, 'limit 应为 1 至 100。')
    return int(value)


class ApiHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # do not log queries, credentials or material

    @property
    def app(self):
        return self.server.application

    def reply(self, status, data, mime='application/json'):
        if mime == 'application/json':
            data = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Request-ID', self.rid)
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if status == 401:
            self.send_header('WWW-Authenticate', 'Bearer')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        cfg = self.app.settings
        raw = self.headers.get('Content-Length', '')
        if not re.fullmatch('[0-9]{1,10}', raw):
            raise AppError(400, '请求长度无效。')
        size = int(raw)
        if not 1 <= size <= cfg.max_body_bytes:
            raise AppError(413, '请求体为空或超过限制。')
        self.connection.settimeout(cfg.request_timeout_seconds)
        body = self.rfile.read(size)
        if len(body) != size:
            raise AppError(400, '请求体未完整发送。')
        try:
            value = json.loads(body.decode('utf-8'))
            json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, RecursionError):
            raise AppError(400, '请提交 UTF-8 的 JSON 对象。') from None

    def route(self, path, query):
        app, rid = self.app, self.rid
        post = self.command == 'POST'
        if post and self.headers.get_content_type() != 'application/json':
            raise AppError(415, '请使用 JSON 提交。')
        scheme, _, token = self.headers.get('Authorization', '').partition(' ')
        try:
            user = app.authenticate(token.strip() if scheme.lower() == 'bearer' else '')
        except AppError:
            app.store.audit(None, None, 'auth.check', rid, 'denied')
            raise
        self.uid = user['id']
        payload = self.read_json() if post else None
        if path == '/api/v1/cases':
            if post:
                return {'case': app.create_case(user, payload, rid)}
            return {'cases': app.cases(user)}
        member = re.fullmatch('/api/v1/cases/([a-z0-9-]+)/members', path)
        if member:
            return {'members': app.members(user, member[1], rid, payload)}
        if post and path in ('/api/v1/runs', '/api/analyze'):
            report = app.analyze(user, payload, rid)
            return report if path == '/api/analyze' else {'run': report}
        if not post:
            if path == '/api/v1/me':
                return {'user': user, 'cases': app.cases(user), 'model': app.model.name}
            if path == '/api/v1/runs':
                return {'runs': app.list_runs(user, query.get('case_id', [None])[0], limit(query))}
            if re.fullmatch('/api/v1/runs/[^/]+', path):
                return {'run': app.get_run(user, path.split('/')[-1], rid)}
            if path == '/api/v1/audit':
                return {'events': app.list_audit(user, limit(query, 100))}
        raise AppError(404, '找不到该接口。')

    def dispatch(self):
        self.rid, self.uid = uuid4().hex, None
        try:
            url = urlsplit(self.path)
            path = unquote(url.path)
            if self.command == 'GET':
                if path in STATIC:
                    file, mime = STATIC[path]
                    return self.reply(200, (ROOT / file).read_bytes(), mime)
                if path in ('/api/health', '/api/v1/health'):
                    try:
                        data = self.app.health()
                    except Exception:
                        data = {'ok': False}
                    return self.reply(200 if data['ok'] else 503, data)
            if not path.startswith('/api/v1/') and path != '/api/analyze':
                raise AppError(404, '找不到该资源。')
            data = self.route(path, parse_qs(url.query, keep_blank_values=True))
            return self.reply(200, dict(data, request_id=self.rid))
        except AppError as exc:
            status, message = exc.status, exc.message
        except PermissionError:
            try:
                self.app.store.audit(self.uid, None, 'access.check', self.rid, 'denied')
                status, message = 403, '当前身份没有此权限。'
            except sqlite3.Error:
                status, message = 503, '本地存储暂不可用。'
        except TimeoutError:
            status, message = 408, '读取请求超时。'
        except (BrokenPipeError, ConnectionResetError):
            return
        except sqlite3.Error:
            status, message = 503, '本地存储暂不可用。'
        except Exception:
            status, message = 500, '内部处理失败，请核对本地服务和语料。'
        self.reply(status, {'error': message, 'request_id': self.rid})

    do_GET = do_POST = dispatch
