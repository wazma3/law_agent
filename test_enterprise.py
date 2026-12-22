"""Integration checks against disposable SQLite databases and loopback HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
import json
import secrets
import sqlite3
import unittest

from app.config import Settings
from app.services import AppError, Application
from app.store import SCHEMA_VERSION, Store
from server import create_server


@contextmanager
def running(server):
    with server:
        thread = Thread(target=server.serve_forever, args=(.03,), daemon=True)
        thread.start()
        try:
            yield server.server_address
        finally:
            server.shutdown()
            thread.join()


class Storage(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = Settings(database_path=str(Path(temp.name) / 'data.db'))
        self.app = Application(self.settings)
        self.user = self.app.authenticate(self.app.tokens['lawyer'])
        self.addCleanup(self.app.store.close)

    def test_migration_restart_and_revocation(self):
        app = self.app
        report = app.analyze(self.user, {'question': '查民法典第577条', 'archive': True, 'case_id': 'case-a'}, 'r')
        with app.store.connection() as db:
            db.execute('DROP INDEX members_user')
            db.execute('DROP TABLE app_meta')
            db.execute('PRAGMA user_version=1')
            db.execute("DELETE FROM case_members WHERE user_id='demo-viewer'")
        for _ in range(2):
            restored = Application(self.settings)
            self.assertEqual(restored.health()['schema_version'], SCHEMA_VERSION)
            self.assertFalse(restored.store.cases('demo-viewer'))
            self.assertEqual(restored.get_run(self.user, report['id'], 'new')['sources'][0]['id'], 'MF577')
            restored.store.close()

    def test_future_database_refused(self):
        with self.app.store.connection() as db:
            db.execute('PRAGMA user_version=999')
        with self.assertRaises(RuntimeError):
            Store(self.settings.database_path)

    def test_concurrent_reports(self):
        def save(i):
            return self.app.analyze(self.user, {'question':'民法典第577条', 'archive':True}, str(i))['id']
        with ThreadPoolExecutor(max_workers=4) as threads:
            ids = set(threads.map(save, range(10)))
        self.assertEqual(len(ids), 10)
        self.assertEqual(ids, {r['id'] for r in self.app.list_runs(self.user)})
        self.assertEqual(ids, {e['resource_id'] for e in self.app.store.list_audit()})

    def test_archive_and_event_commit_together(self):
        with patch.object(self.app.store, 'event', side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.app.analyze(self.user, {'question':'上诉材料', 'archive':True}, 'r')
        self.assertEqual(self.app.list_runs(self.user), [])

    def test_model_only_selects_existing_references(self):
        responses = ['["MF577"]', '["UNKNOWN"]', 'malformed']
        requests = []

        class MockChat(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                result = {'choices':[{'message':{'content':responses.pop(0)}}]}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

            def log_message(self, *_):
                pass

        with running(ThreadingHTTPServer(('127.0.0.1',0), MockChat)) as (_, port):
            app = Application(Settings(model_provider='openai-compatible', model_name='fixture',
                                       model_port=port), self.app.store)
            question = {'question':'民法典第577条'}
            self.assertEqual(app.analyze(self.user, question, 'r')['model']['state'], 'off')
            question['use_model'] = True
            self.assertEqual(app.analyze(self.user, question, 'r')['model']['ids'], ['MF577'])
            for _ in range(2):
                report = app.analyze(self.user, question, 'r')
                self.assertEqual(report['model']['state'], 'fallback')
                self.assertEqual([r['id'] for r in report['sources']], ['MF577'])
            self.assertEqual(app.analyze(self.user, dict(question,question='民法典第999条'), 'r')['model']['state'], 'skipped')
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0][0], '/v1/chat/completions')
        self.assertNotIn('demo-lawyer', json.dumps(requests))

    def test_settings(self):
        key = secrets.token_urlsafe(24)
        for invalid in [dict(environment='restricted'), dict(environment='production'),
                        dict(request_timeout_seconds=0), dict(model_provider='openai-compatible'),
                        dict(demo_tokens=f'admin:{key},lawyer:{key}'), dict(demo_tokens='viewer:short')]:
            with self.assertRaises(ValueError):
                Settings(**invalid).validate()
        cfg = Settings(environment='restricted', demo_tokens='viewer:'+key).validate()
        self.assertNotIn(key, repr(cfg))
        self.assertEqual(cfg.issue_tokens(), {'viewer':key})


class Routes(unittest.TestCase):
    def setUp(self):
        self.app = Application(Settings(database_path=':memory:'))
        self.addCleanup(self.app.store.close)
        ctx = running(create_server(self.app, port=0))
        self.address = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def api(self, path, payload=None, role='lawyer', status=200):
        conn = HTTPConnection(*self.address, timeout=5)
        headers = {'Content-Type': 'application/json'}
        if role:
            headers['Authorization'] = 'Bearer ' + self.app.tokens[role]
        body = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
        try:
            conn.request('POST' if body else 'GET', '/api/'+path, body, headers)
            response = conn.getresponse()
            data = json.loads(response.read())
            self.assertEqual(response.status, status, data)
            self.assertEqual(response.getheader('X-Request-ID'), data['request_id'])
            return data
        finally:
            conn.close()

    def test_authentication_and_disabled_user(self):
        for path, body in [('v1/me', None), ('v1/runs', None), ('v1/runs', {}), ('analyze', {})]:
            self.api(path, body, role=None, status=401)
        self.api('v1/audit', status=403)
        self.api('v1/me')
        with self.app.store.connection() as db:
            db.execute("UPDATE users SET active=0 WHERE id='demo-lawyer'")
        self.api('v1/me', status=401)

    def test_scope_and_case(self):
        p = {'question':'采购争议交接表'}
        self.api('v1/runs', dict(p, case_id='case-b'), status=403)
        self.api('v1/runs', dict(p, case_id='case-b',scope='demo_case_a'), role='admin',status=400)
        self.api('analyze', dict(p,scope='demo_case_a'), role='viewer', status=403)
        for cid in (None, 'case-a','case-b'):
            r = self.api('v1/runs', dict(p,case_id=cid), role='admin')['run']
            self.assertEqual('P04' in [item['id'] for item in r['sources']], cid=='case-a')

    def test_private_and_shared_runs(self):
        p = {'question':'民法典第577条', 'archive':True}
        personal = self.api('v1/runs',p)['run']
        self.api('v1/runs/'+personal['id'],role='admin',status=404)
        shared = self.api('v1/runs',dict(p,case_id='case-a'))['run']
        self.assertEqual(self.api('v1/runs',role='viewer')['runs'][0]['id'],shared['id'])
        self.api('v1/runs/'+shared['id'],role='viewer')
        self.api('v1/cases/case-a/members',{'user_id':'demo-lawyer','role':'remove'},role='admin')
        self.api('v1/runs/'+shared['id'],status=404)
        self.assertEqual([r['id'] for r in self.api('v1/runs')['runs']], [personal['id']])
        self.api('v1/runs',dict(p,scope='demo_case_a'), status=403)

    def test_create_and_manage(self):
        self.api('v1/cases',{'name':'样例'},'viewer',403)
        cid = self.api('v1/cases',{'name':'测试案'})['case']['id']
        members = 'v1/cases/'+cid+'/members'
        self.api(members,role='admin',status=403)
        self.api(members,{'user_id':'demo-viewer','role':'editor'},status=403)
        self.api(members,{'user_id':'demo-admin','role':'viewer'})
        self.api('v1/runs',{'case_id':cid,'question':'举证'},'admin',403)
        self.api(members,{'user_id':'demo-admin','role':'editor'})
        self.api('v1/runs',{'case_id':cid,'question':'举证'},'admin')

    def test_no_default_archive_or_raw_audit(self):
        r=self.api('v1/runs',{'question':'审阅合同标记8841','material':'支付货款99867'})['run']
        self.assertIn('99867', str(r))
        self.assertEqual(self.api('v1/runs')['runs'], [])
        events = self.api('v1/audit', role='admin')['events']
        self.assertEqual(events[0]['request_id'], r['request_id'])
        for private in ('标记8841','货款99867',self.app.tokens['lawyer']):
            self.assertNotIn(private, str(events))

    def test_input_validation(self):
        for invalid in [{'as_of':False}, {'archive':'false'}, {'material':[]}, {'files':['text']},
                        {'case_id':0}, {'files':[{'name':'x.pdf','text':'x'}]}]:
            self.api('v1/runs',dict(invalid,question='查法条'),status=400)
        self.api('v1/runs',{'question':'审阅合同','material':'x'*50000,
                           'files':[{'name':'a.md','text':'x'}]},status=413)
        self.api('v1/runs?limit=oops',status=400)

    def test_file_boundaries(self):
        files = [{'name':'甲.txt','text':'第一条 明日交付。'},
                 {'name':'乙.md','text':'第二条 违反第一条应支付违约金。'}]
        refs=self.api('v1/runs',{'question':'审阅合同','files':files})['run']['sources']
        self.assertEqual([r['title'] for r in refs],['甲.txt','乙.md'])
        self.assertEqual([r['id'] for r in refs],['D01','D02'])
        self.assertIn('未唯一定位',refs[1]['note'])
        self.assertIn('第 1 行',refs[1]['location'])
