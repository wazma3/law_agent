"""SQLite persistence and schema migrations for the local enterprise skeleton."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
from uuid import uuid4

SCHEMA_VERSION = 2


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


class Store:
    def __init__(self, path):
        self.path = str(path)
        self._memory_uri = f'file:juli-{uuid4().hex}?mode=memory&cache=shared' if self.path == ':memory:' else None
        self._keeper = sqlite3.connect(self._memory_uri, uri=True) if self._memory_uri else None
        if self.path != ':memory:':
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    @contextmanager
    def connection(self):
        if self._memory_uri:
            db = sqlite3.connect(self._memory_uri, uri=True, timeout=5)
        else:
            db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=5000')
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def migrate(self):
        with self.connection() as db:
            if not self._memory_uri:
                db.execute('PRAGMA journal_mode=WAL')
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('PRAGMA user_version').fetchone()[0]
            if current > SCHEMA_VERSION:
                raise RuntimeError(f'Database schema {current} is newer than supported {SCHEMA_VERSION}')
            if current < 1:
                schema = '''
                    CREATE TABLE users (
                        id TEXT PRIMARY KEY,
                        display_name TEXT NOT NULL,
                        role TEXT NOT NULL CHECK(role IN ('admin','lawyer','viewer')),
                        active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE cases (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        created_by TEXT NOT NULL REFERENCES users(id),
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE case_members (
                        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        role TEXT NOT NULL CHECK(role IN ('owner','editor','viewer')),
                        created_at TEXT NOT NULL,
                        PRIMARY KEY(case_id,user_id)
                    );
                    CREATE TABLE runs (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL REFERENCES users(id),
                        case_id TEXT REFERENCES cases(id),
                        question TEXT NOT NULL,
                        scope TEXT NOT NULL,
                        as_of TEXT NOT NULL,
                        status TEXT NOT NULL,
                        report_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX runs_user_created ON runs(user_id,created_at DESC);
                    CREATE INDEX runs_case_created ON runs(case_id,created_at DESC);
                    CREATE TABLE audit_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT,
                        case_id TEXT,
                        action TEXT NOT NULL,
                        resource_type TEXT NOT NULL,
                        resource_id TEXT,
                        outcome TEXT NOT NULL,
                        request_id TEXT,
                        metadata_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX audit_case_created ON audit_events(case_id,created_at DESC);
                    CREATE INDEX audit_user_created ON audit_events(user_id,created_at DESC);
                '''
                for statement in schema.split(';'):
                    if statement.strip():
                        db.execute(statement)
                db.execute('PRAGMA user_version=1')
            if current < 2:
                db.execute('CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
                db.execute('CREATE INDEX members_user ON case_members(user_id,case_id)')
                db.execute('PRAGMA user_version=2')

    def seed_demo(self):
        now = utc_now()
        with self.connection() as db:
            if not db.execute("INSERT OR IGNORE INTO app_meta VALUES('seeded','1')").rowcount:
                return
            if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                return  # Do not recreate revoked memberships when upgrading an existing database.
            db.execute("INSERT OR IGNORE INTO users(id,display_name,role,created_at) VALUES('demo-admin','本地演示管理员','admin',?)", (now,))
            db.execute("INSERT OR IGNORE INTO users(id,display_name,role,created_at) VALUES('demo-lawyer','演示律师','lawyer',?)", (now,))
            db.execute("INSERT OR IGNORE INTO users(id,display_name,role,created_at) VALUES('demo-viewer','只读演示用户','viewer',?)", (now,))
            db.execute("INSERT OR IGNORE INTO cases(id,name,created_by,created_at) VALUES('case-a','演示案件 A','demo-admin',?)", (now,))
            db.execute("INSERT OR IGNORE INTO case_members(case_id,user_id,role,created_at) VALUES('case-a','demo-admin','owner',?)", (now,))
            db.execute("INSERT OR IGNORE INTO case_members(case_id,user_id,role,created_at) VALUES('case-a','demo-lawyer','editor',?)", (now,))
            db.execute("INSERT OR IGNORE INTO case_members(case_id,user_id,role,created_at) VALUES('case-a','demo-viewer','viewer',?)", (now,))

            db.execute("INSERT INTO cases VALUES('case-b','案件 B · 内部复核','demo-admin',?)", (now,))
            db.execute("INSERT INTO case_members VALUES('case-b','demo-admin','owner',?)", (now,))

    def close(self):
        if self._keeper is not None:
            self._keeper.close()
            self._keeper = None

    def get_user(self, user_id):
        with self.connection() as db:
            row = db.execute('SELECT id,display_name,role,active FROM users WHERE id=?', (user_id,)).fetchone()
            return dict(row) if row else None

    def cases(self, uid):
        with self.connection() as db:
            rows = db.execute("""SELECT c.id,c.name,m.role FROM cases c
                JOIN case_members m ON c.id=m.case_id JOIN users u ON u.id=m.user_id
                WHERE m.user_id=? AND u.active=1 ORDER BY c.created_at,c.id""", (uid,))
            return [dict(row) for row in rows]

    @staticmethod
    def permitted(db, uid, case_id, write=False):
        row = db.execute("""SELECT u.role AS account, m.role AS membership FROM users u
            LEFT JOIN case_members m ON m.user_id=u.id AND m.case_id=?
            WHERE u.id=? AND u.active=1""", (case_id, uid)).fetchone()
        if not row or (write and row['account'] == 'viewer'):
            return False
        return case_id is None or row['membership'] in (('owner','editor') if write else ('owner','editor','viewer'))

    def can_access_case(self, user_id, case_id, write=False):
        with self.connection() as db:
            return self.permitted(db, user_id, case_id, write)

    @staticmethod
    def event(db, uid, cid, action, rid, outcome='ok', resource='', **details):
        db.execute("""INSERT INTO audit_events(user_id,case_id,action,resource_type,resource_id,
            outcome,request_id,metadata_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
            (uid, cid, action, action.split('.')[0], resource, outcome, rid,
             json.dumps(details, ensure_ascii=False), utc_now()))

    def audit(self, *args, **kwargs):
        with self.connection() as db:
            self.event(db, *args, **kwargs)

    def create_case(self, uid, name, rid):
        cid = uuid4().hex[:16]
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self.permitted(db, uid, None, True):
                raise PermissionError
            db.execute('INSERT INTO cases VALUES(?,?,?,?)', (cid, name, uid, utc_now()))
            db.execute("INSERT INTO case_members VALUES(?,?,'owner',?)", (cid, uid, utc_now()))
            self.event(db, uid, cid, 'case.create', rid, resource=cid)
        return dict(id=cid, name=name, role='owner')

    def members(self, uid, cid, rid, change=None):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE' if change else 'BEGIN')
            owner = db.execute("""SELECT 1 FROM case_members m JOIN users u ON m.user_id=u.id
                WHERE case_id=? AND user_id=? AND m.role='owner' AND u.active=1 AND u.role!='viewer'""", (cid, uid))
            if not owner.fetchone():
                raise PermissionError
            if change:
                target, role = change
                account = db.execute('SELECT role FROM users WHERE id=? AND active=1', (target,)).fetchone()
                if not account or target == uid or (account['role'] == 'viewer' and role == 'editor'):
                    raise PermissionError
                if role == 'remove':
                    db.execute('DELETE FROM case_members WHERE case_id=? AND user_id=?', (cid, target))
                else:
                    db.execute("""INSERT INTO case_members VALUES(?,?,?,?) ON CONFLICT(case_id,user_id)
                        DO UPDATE SET role=excluded.role""", (cid, target, role, utc_now()))
                self.event(db, uid, cid, 'case.member', rid, resource=target, role=role)
            rows = db.execute("""SELECT u.id,u.display_name,u.role AS account,m.role FROM users u
                LEFT JOIN case_members m ON m.user_id=u.id AND m.case_id=?
                WHERE u.active=1 ORDER BY u.id""", (cid,))
            return [dict(r) for r in rows]

    def finish(self, report, question):
        uid, cid, rid = report['principal'], report['case_id'], report['request_id']
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self.permitted(db, uid, cid, True):
                raise PermissionError
            if report['archived']:
                db.execute("""INSERT INTO runs(id,user_id,case_id,question,scope,as_of,status,report_json,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""", (report['id'], uid, cid, question, report['scope'],
                    report['as_of'], report['status'], json.dumps(report, ensure_ascii=False), report['created_at']))
            self.event(db, uid, cid, 'run.create', rid, resource=report['id'], archived=report['archived'],
                       states={t['agent']:t['state'] for t in report['tasks']}, elapsed_ms=report['elapsed_ms'],
                       model=report['model']['state'])

    # Personal reports are private. Case reports are shared only with current members.
    _visible = """FROM runs r JOIN users u ON u.id=? AND u.active=1
        LEFT JOIN case_members m ON m.case_id=r.case_id AND m.user_id=u.id
        WHERE ((r.case_id IS NULL AND r.user_id=u.id) OR m.user_id IS NOT NULL)"""

    def list_runs(self, uid, cid=None, limit=20):
        sql = 'SELECT r.id,r.user_id,r.case_id,r.question,r.scope,r.as_of,r.status,r.created_at ' + self._visible
        params = [uid]
        if cid:
            sql += ' AND r.case_id=?'
            params.append(cid)
        with self.connection() as db:
            return [dict(r) for r in db.execute(sql + ' ORDER BY r.created_at DESC,r.rowid DESC LIMIT ?', (*params,limit))]

    def get_run(self, run_id, uid, rid):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT r.case_id,r.question,r.report_json ' + self._visible + ' AND r.id=?', (uid,run_id)).fetchone()
            if not row:
                return None
            self.event(db, uid, row['case_id'], 'run.read', rid, resource=run_id)
            return dict(json.loads(row['report_json']), question=row['question'], archived=True)

    def list_audit(self, limit=100):
        with self.connection() as db:
            rows = db.execute('SELECT * FROM audit_events ORDER BY id DESC LIMIT ?', (limit,))
            items = [dict(row) for row in rows]
            for item in items:
                item['metadata'] = json.loads(item.pop('metadata_json'))
            return items

    def health(self):
        with self.connection() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            db.execute('SELECT id FROM runs LIMIT 1').fetchone()
            return {'ok': version == SCHEMA_VERSION, 'schema_version': version}
