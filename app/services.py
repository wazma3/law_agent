"""Authorization, orchestration, optional model and persistence policy."""
from datetime import date
import re
from secrets import compare_digest
from time import perf_counter

from agents import make_run
from retrieval import docs
from app.store import Store, utc_now
from app.models import build_model_adapter


class AppError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def text(value, maximum, required=False):
    if not isinstance(value, str) or (required and not value.strip()):
        raise AppError(400, '字段类型错误或必填文本为空。')
    if len(value) > maximum:
        raise AppError(413, f'文本超过 {maximum} 字。')
    return value


def case_key(value):
    if value is not None and (not isinstance(value, str) or not re.fullmatch('[a-z0-9-]{1,48}', value)):
        raise AppError(400, '案件编号格式无效。')
    return value


class Application:
    def __init__(self, settings, store=None):
        self.settings = settings.validate()
        self.model = build_model_adapter(settings)
        self.store = store or Store(settings.database_path)
        self.store.seed_demo()
        self.tokens = settings.issue_tokens()

    def authenticate(self, token):
        if isinstance(token, str) and token.isascii() and 0 < len(token) <= 256:
            for role, expected in self.tokens.items():
                if compare_digest(token, expected):
                    user = self.store.get_user('demo-' + role)
                    if user and user['active'] and user['role'] == role:
                        return user
        raise AppError(401, '请输入当前服务的有效身份口令。')

    def analyze(self, user, payload, request_id):
        try:
            return self._run(user, payload, request_id)
        except PermissionError:
            self.store.audit(user['id'], None, 'run.create', request_id, 'denied')
            raise AppError(403, '当前身份无权在此范围创建任务。') from None
        except AppError:
            raise
        except Exception:
            self.store.audit(user['id'], None, 'run.create', request_id, 'failed')
            raise

    def _run(self, user, p, rid):
        start = perf_counter()
        question = text(p.get('question'), 4000, True).strip()
        material = text(p.get('material', ''), 50000)
        label = text(p.get('label', '本次材料'), 200).strip() or '本次材料'
        files = p.get('files', [])
        if not isinstance(files, list) or len(files) > 8:
            raise AppError(400, '文件列表最多 8 份。')
        total = len(material)
        for item in files:
            if not isinstance(item, dict):
                raise AppError(400, '文件内容格式无效。')
            filename = text(item.get('name'), 200, True)
            if not filename.lower().endswith(('.txt', '.md')):
                raise AppError(400, '仅支持 TXT 或 Markdown 文本。')
            total += len(text(item.get('text'), 50000, True))
        if total > 50000:
            raise AppError(413, '全部材料合计不能超过 5 万字。')
        day = text(p.get('as_of', ''), 20)
        if day:
            try:
                parsed = date.fromisoformat(day)
                if parsed.isoformat() != day or parsed > date.today():
                    raise ValueError
            except ValueError:
                raise AppError(400, '日期需要为 YYYY-MM-DD 且不晚于今天。') from None
        archive, use_model = p.get('archive', False), p.get('use_model', False)
        if type(archive) is not bool or type(use_model) is not bool:
            raise AppError(400, '归档和模型选项必须是布尔值。')
        cid = case_key(p.get('case_id'))
        # A legacy scope may identify A, never grant permission or select A under B.
        if p.get('scope') == 'demo_case_a' and cid is None:
            cid = 'case-a'
        scope = 'demo_case_a' if cid == 'case-a' else 'public'
        if p.get('scope', scope) != scope:
            raise AppError(400, '资料范围与案件不一致。')
        if not self.store.can_access_case(user['id'], cid, write=True):
            raise PermissionError
        report = make_run(question, user['id'], scope, material=material, as_of=day, label=label, files=files)
        model = dict(provider=self.model.name, state='off', ids=[])
        if use_model and self.model.name != 'offline':
            model['state'] = 'skipped'
            if report['sources']:
                try:
                    model.update(ids=self.model.select(question, report['sources']), state='ok')
                except Exception:
                    model['state'] = 'fallback'  # original evidence stays intact
        states = {t['state'] for t in report['tasks']}
        status = next(iter(states)) if len(states) == 1 else 'partial'
        report.update(request_id=rid, case_id=cid, question=question, archived=archive,
                      created_at=utc_now(), model=model, status=status,
                      elapsed_ms=round((perf_counter()-start)*1000, 2))
        self.store.finish(report, question)
        return report

    def cases(self, user):
        return self.store.cases(user['id'])

    def create_case(self, user, payload, rid):
        name = text(payload.get('name'), 60, True).strip()
        return self.store.create_case(user['id'], name, rid)

    def members(self, user, cid, rid, payload=None):
        change = None
        if payload is not None:
            target = text(payload.get('user_id'), 50, True)
            role = payload.get('role')
            if role not in ('viewer', 'editor', 'remove'):
                raise AppError(400, '成员权限无效。')
            change = (target, role)
        return self.store.members(user['id'], case_key(cid), rid, change)

    def list_runs(self, user, case_id=None, limit=20):
        if case_id and not self.store.can_access_case(user['id'], case_key(case_id)):
            raise AppError(403, '无权访问该案件。')
        return self.store.list_runs(user['id'], case_id, limit)

    def get_run(self, user, run_id, rid):
        report = self.store.get_run(run_id, user['id'], rid)
        if report is None:
            raise AppError(404, '未找到可访问的归档。')
        return report

    def list_audit(self, user, limit=100):
        if user['role'] != 'admin':
            raise PermissionError
        return self.store.list_audit(limit)

    def health(self):
        return {**self.store.health(), 'mode': self.model.name, 'documents': len(docs())}
