"""单机演示：只暴露工作台、固定文本样例及 JSON 接口。"""
import argparse
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
from threading import Timer
from urllib.parse import urlparse, unquote
import webbrowser

from agents import make_run
from retrieval import docs

ROOT = Path(__file__).resolve().parent
HOST, PORT = '127.0.0.1', 8765


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # 不在控制台记录请求内容

    def reply(self, status, data, mime='application/json'):
        if mime == 'application/json':
            data = json.dumps(data, ensure_ascii=True).encode('ascii')
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        try:
            if path in ('/', '/index.html'):
                return self.reply(200, (ROOT/'index.html').read_bytes(), 'text/html')
            if path == '/api/health':
                return self.reply(200, dict(ok=True, documents=len(docs()), mode='offline'))
            if path == '/sample/采购合同示例.txt':
                return self.reply(200, (ROOT/'data/采购合同示例.txt').read_bytes(), 'text/plain')
        except (OSError, ValueError, KeyError):
            return self.reply(500, {'error':'请检查工作台和 data 目录是否完整。'})
        self.reply(404, {'error':'找不到该资源。'})

    def do_POST(self):
        if urlparse(self.path).path != '/api/analyze':
            return self.reply(404, {'error':'未知接口。'})
        if self.headers.get_content_type() != 'application/json':
            return self.reply(415, {'error':'请使用 JSON 提交。'})
        try:
            n = int(self.headers.get('Content-Length','0'))
            if not 1 <= n <= 1_200_000:
                return self.reply(413, {'error':'请求为空或超过 1.2 MB。'})
            self.connection.settimeout(5)
            body = bytearray()
            while len(body) < n:
                chunk = self.rfile.read(min(65536, n-len(body)))
                if not chunk:
                    return self.reply(400, {'error':'请求体未完整发送。'})
                body.extend(chunk)
            p = json.loads(body)
            if not isinstance(p, dict) or not all(isinstance(p.get(k,''), str) for k in ('question','material','scope','as_of','label')):
                raise ValueError
            for key in ('question','material','scope','as_of','label'):
                if len(p.get(key,'')) > (4000 if key=='question' else 50000 if key=='material' else 200):
                    return self.reply(413, {'error':'请求字段超出允许长度。'})
            q = p.get('question','').strip()
            material = p.get('material','')
            day = p.get('as_of','')
            scope = p.get('scope','public')
            label = p.get('label','').strip()[:100] or '本次材料'
            if not q or len(q)>4000:
                return self.reply(400, {'error':'请输入 1 至 4000 字的问题。'})
            if len(material)>50000:
                return self.reply(413, {'error':'材料超过 5 万字，请分段提交。'})
            if scope not in ('public','demo_case_a'):
                raise ValueError
            if day:
                parsed_day = date.fromisoformat(day)
                if parsed_day.isoformat() != day or parsed_day > date.today():
                    raise ValueError
        except socket.timeout:
            return self.reply(408, {'error':'读取请求超时，请重新提交。'})
        except (ValueError, RecursionError, UnicodeError):
            return self.reply(400, {'error':'请检查 JSON、资料范围及日期，日期不能晚于今天。'})
        try:
            report = make_run(q,'本机演示用户',scope,material=material,as_of=day,label=label)
        except Exception:
            return self.reply(500, {'error':'处理失败，请检查 data/corpus.json 是否完整。'})
        self.reply(200, report)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--open', action='store_true', help='启动后打开本地浏览器')
    args = parser.parse_args()
    count = len(docs())
    try:
        service = ThreadingHTTPServer((HOST,PORT), Handler)
    except OSError:
        raise SystemExit('无法监听 8765 端口，请检查是否已启动。未关闭其他程序。')
    url = f'http://{HOST}:{PORT}/'
    print(f'据理  {url}  |  {count} 条样例  |  按 Ctrl+C 停止', flush=True)
    with service:
        if args.open:
            Timer(.3, webbrowser.open, args=(url,)).start()
        try:
            service.serve_forever()
        except KeyboardInterrupt:
            print('已停止。')


if __name__ == '__main__':
    main()
