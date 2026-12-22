"""Launch the workbench, or check its dependencies without opening a port."""
import argparse
from http.server import ThreadingHTTPServer
from threading import Timer
import webbrowser

from app.api import ApiHandler
from app.config import Settings
from app.services import Application


def create_server(application, port=None):
    settings = application.settings
    address = (settings.host, settings.port if port is None else port)
    server = ThreadingHTTPServer(address, ApiHandler)
    server.application = application
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--open', action='store_true', help='打开浏览器')
    parser.add_argument('--check', action='store_true', help='检查配置、迁移数据库并验证语料')
    args = parser.parse_args()
    app = Application(Settings.from_env())
    try:
        health = app.health()
        if not health['ok']:
            raise SystemExit('数据库状态异常。')
        if args.check:
            print('检查通过：', health)
            return
        url = f'http://127.0.0.1:{app.settings.port}/'
        try:
            server = create_server(app)
        except OSError as exc:
            raise SystemExit(f'无法启动服务：{exc}') from None
        with server:
            print(f'据理 | {url} | {health["documents"]} 条语料 | {health["mode"]} | Ctrl+C 停止')
            if not app.settings.demo_tokens:
                print('以下是本次启动的临时口令，仅用于个人演示，请勿分享终端或日志：')
                for role, token in app.tokens.items():
                    print(f'{role:>8}  {token}', flush=True)
            if args.open:
                Timer(.3, webbrowser.open, args=(url,)).start()
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print('已停止。')
    finally:
        app.store.close()


if __name__ == '__main__':
    main()
