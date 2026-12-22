"""python -B -m unittest -v；无需模型或网络服务。"""
import http.client
import json
import socket
import threading
import unittest
from urllib.parse import quote
from agents import make_run
from retrieval import DATA, document_frequencies, docs, rrf, search, visible
from evaluate_retrieval import evaluate
from server import Application, Settings, create_server

SAMPLE = (DATA/'采购合同示例.txt').read_text(encoding='utf-8')
MIXED = '审阅采购合同延期交付责任，并查找民法典条文和类案。'


def ids(q, **kw):
    return [x['id'] for x in make_run(q, **kw)['sources']]


class Workflow(unittest.TestCase):
    def test_article(self):
        self.assertEqual(ids('检索《民法典》第五百七十七条'), ['MF577'])
        self.assertEqual(ids('中华人民共和国民法典第585条'), ['MF585'])
        self.assertEqual(ids('检索《民法典》第577条'), ['MF577'])

    def test_wrong_title_or_missing(self):
        for query in ['劳动合同法第577条','民法典第577条之一','第577条','民法典第999条']:
            self.assertEqual(ids(query), [])
        r = make_run('民法典第577条和第999条')['results']['law']
        self.assertEqual(r['state'],'partial')
        self.assertIn('未命中',r['summary'])

    def test_time(self):
        self.assertFalse(ids('民法典第577条',as_of='2020-12-31'))
        self.assertEqual(ids('民法典第577条',as_of='2021-01-01'),['MF577'])

    def test_hybrid(self):
        self.assertEqual(ids('违约金太高可以减少吗')[0],'MF585')
        self.assertEqual(ids('对方拖欠货款怎么办')[0],'MF579')
        self.assertIn('C01',ids('晚交设备的类案'))
        self.assertEqual(ids('诉讼时效多久')[0],'MF188')
        self.assertFalse(ids('查询海洋生态保护区'))

    def test_rrf(self):
        self.assertAlmostEqual(rrf([['X','Y'],['Y']])['Y'],1/62+1/61)
        self.assertEqual(len(rrf([list(range(60))])),30)

    def test_document_frequency_counts_documents_not_repeats(self):
        bags={'A':{'term':4,'other':1},'B':{'term':1},'C':{'third':1}}
        self.assertEqual(document_frequencies(bags)['term'],2)
        rows=[
            {'id':'A','title':'','tags':'','text':'赔偿 损失 赔偿 损失'},
            {'id':'B','title':'','tags':'','text':'赔偿 损失'},
            {'id':'C','title':'','tags':'','text':'付款 货款'},
        ]
        results,_=search('赔偿损失',rows,3)
        self.assertEqual(results[0]['id'],'A')

    def test_evaluation_metrics_are_bounded(self):
        report=evaluate(5)
        self.assertEqual(report['queries'],7)
        for key in ('macro_precision_at_k','macro_recall_at_k','mrr'):
            self.assertGreaterEqual(report[key],0)
            self.assertLessEqual(report[key],1)

    def test_corpus_schema_validation(self):
        rows=docs()
        self.assertEqual(len(rows),17)
        broken=[dict(rows[0])]
        broken[0]['scope']='unknown'
        from unittest.mock import patch
        from retrieval import json as retrieval_json
        with patch.object(retrieval_json,'loads',return_value=broken):
            with self.assertRaisesRegex(ValueError,'未知资料范围'):
                docs()

    def test_steps(self):
        for q,i in [('起诉前需要准备哪些材料','P01'),('如何准备举证材料','P02'),('上诉需要哪些材料','P03')]:
            self.assertEqual(ids(q)[0],i)

    def test_scope(self):
        self.assertNotIn('P04', ids('采购交接表'))
        self.assertIn('P04', ids('采购交接表',scope='demo_case_a'))
        self.assertFalse(ids('查询交接表'))
        with self.assertRaises(ValueError):
            make_run('查交接表',scope='invalid')

    def test_chain(self):
        run = make_run(MIXED,material=SAMPLE)
        self.assertEqual([(t['agent'],t['stage']) for t in run['tasks']], [('contract',1),('law',2),('case',2)])
        found = {s['id']:s for s in run['sources']}
        self.assertTrue({'C01','MF577','MF601','MF585'} <= found.keys())
        self.assertNotIn('MF188',found)
        self.assertIn('关联第二条',found['D04']['note'])
        self.assertIn('0.05%',run['summary'])
        for s in run['results']['contract']['evidence']:
            self.assertIn(s['text'],SAMPLE)

    def test_contract_number_is_not_statute(self):
        run = make_run('审阅合同第四条，查相关法律',material=SAMPLE)
        self.assertIn('0.05%',run['summary'])
        self.assertIn('MF585',[r['id'] for r in run['sources']])
        self.assertEqual(run['tasks'][1]['dependency'],'contract')

    def test_isolation(self):
        make_run('审阅合同', material='付款备注：专用样例329')
        self.assertNotIn('专用样例329',str(make_run('审阅合同')))

    def test_blocked(self):
        for kw in ({},dict(material=SAMPLE,injected_fail='contract')):
            r = make_run(MIXED+'也查立案流程', **kw)['results']
            self.assertEqual(r['law']['state'],'blocked')
            self.assertEqual(r['case']['state'],'blocked')
            self.assertEqual(r['procedure']['state'],'success')

    def test_partial_failure(self):
        r = make_run(MIXED,material=SAMPLE,injected_fail='case')
        self.assertEqual(r['results']['law']['state'],'success')
        self.assertEqual(r['results']['case']['state'],'failed')
        self.assertIn('未完整返回',r['summary'])


class API(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Application(Settings(database_path=':memory:'))
        cls.server = create_server(cls.app, port=0)
        cls.auth = 'Bearer ' + cls.app.tokens['lawyer']
        cls.worker = threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join()
        cls.app.store.close()

    def call(self, path, data=None):
        conn = http.client.HTTPConnection(*self.server.server_address,timeout=5)
        try:
            if data is None:
                conn.request('GET',path)
            else:
                conn.request('POST',path,json.dumps(data),{'Content-Type':'application/json','Authorization':self.auth})
            res = conn.getresponse()
            return res.status,res.read().decode('utf-8')
        finally:
            conn.close()

    def test_sample(self):
        status,body = self.call(quote('/sample/采购合同示例.txt'))
        self.assertEqual(status,200)
        self.assertEqual(body.splitlines(),SAMPLE.splitlines())
        status,body = self.call('/api/analyze',{'question':MIXED,'material':body})
        self.assertEqual(status,200)
        self.assertEqual(json.loads(body)['results']['case']['state'],'success')

    def test_fields(self):
        for p in [[],{'question':None},{'question':'   '},{'question':'x','as_of':'not-a-date'}, {'question':'x','as_of':'2021-02-30'}, {'question':'x','scope':'none'}]:
            self.assertEqual(self.call('/api/analyze',p)[0],400)
        self.assertEqual(self.call('/api/analyze',{'question':'x','as_of':'2021-01-01'})[0],200)
        self.assertEqual(self.call('/api/analyze',{'question':'x','material':'X'*50001})[0],413)
        self.assertEqual(self.call('/api/analyze',{'question':'x'*50000})[0],413)

    def test_truncated_body_returns_400(self):
        host,port=self.server.server_address
        conn=socket.create_connection((host,port),timeout=3)
        try:
            conn.sendall(b'POST /api/analyze HTTP/1.1\r\nHost: localhost\r\nAuthorization: '+self.auth.encode()+b'\r\nContent-Type: application/json\r\nContent-Length: 20\r\nConnection: close\r\n\r\n{"question":"x"}')
            conn.shutdown(socket.SHUT_WR)
            response=conn.recv(4096)
            self.assertIn(b'400 Bad Request',response)
        finally:
            conn.close()

    def test_response_security_headers(self):
        c = http.client.HTTPConnection(*self.server.server_address,timeout=5)
        try:
            c.request('GET','/')
            response = c.getresponse(); response.read()
            self.assertIn("frame-ancestors 'none'", response.getheader('Content-Security-Policy'))
            self.assertEqual(response.getheader('X-Content-Type-Options'),'nosniff')
        finally:
            c.close()

    def test_media_and_body_limit(self):
        c = http.client.HTTPConnection(*self.server.server_address,timeout=5)
        try:
            c.request('POST','/api/analyze','{}',{'Content-Type':'text/plain'})
            self.assertEqual(c.getresponse().status,415)
            c.close()
            c = http.client.HTTPConnection(*self.server.server_address,timeout=5)
            c.request('POST','/api/analyze',b'{}',{'Content-Type':'application/json','Authorization':self.auth,'Content-Length':'1200001'})
            self.assertEqual(c.getresponse().status,413)
        finally:
            c.close()
