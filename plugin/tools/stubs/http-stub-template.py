"""Шаблон локальной HTTP-заглушки внешнего сервиса (только 127.0.0.1) со сбоями по команде; в проекте заменить «Предметную часть».
Сбои: POST /_stub/scenario {"drop", "silent", "delay_ms", "fail": [код, N], "error_in_body"}; GET /_stub/state; POST /_stub/reset.

  python http-stub-template.py [--port 8790] [--state файл.json] | --self-test
"""

import argparse
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

LOCK = threading.RLock()
STATE = {}
STATE_FILE = None


def reset():
    STATE.clear()
    STATE.update(items={}, log=[], scenario={"drop": 0, "silent": 0, "delay_ms": 0, "fail": [0, 0], "error_in_body": 0})


def save():
    if STATE_FILE:
        tmp = STATE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({"items": STATE["items"]}, f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)


def load():
    reset()
    if STATE_FILE and os.path.isfile(STATE_FILE):
        with open(STATE_FILE, encoding='utf-8') as f:
            STATE["items"] = json.load(f).get("items", {})


# --- Предметная часть: заменить на методы своего API ---------------------------------------------------------


def handle_api(method, path, body):
    """(код, тело) ответа предметной части."""
    parts = path.strip('/').split('/')
    if method == 'POST' and parts == ['api', 'items']:
        item_id = str((body or {}).get('id') or '')
        if not item_id:
            return 400, {"error": {"code": "no-id", "message": "нет id"}}
        if item_id not in STATE["items"]:
            STATE["items"][item_id] = dict(body, created=time.strftime('%H:%M:%S'))
            save()
        return 201, STATE["items"][item_id]
    if method == 'GET' and len(parts) == 3 and parts[:2] == ['api', 'items']:
        item = STATE["items"].get(parts[2])
        return (200, item) if item else (404, {"error": {"code": "not-found"}})
    return 404, {"error": {"code": "no-route"}}


# --- Транспорт и сценарий сбоев --------------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def drop(self):
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def handle_any(self, method):
        started = time.time()
        path = urlparse(self.path).path
        size = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(size) if size else b''
        try:
            body = json.loads(raw.decode('utf-8')) if raw else None
        except ValueError:
            body = None
        with LOCK:
            if path == '/_stub/scenario' and method == 'POST':
                STATE["scenario"].update(body or {})
                return self.reply(200, STATE["scenario"])
            if path == '/_stub/state':
                return self.reply(200, STATE)
            if path == '/_stub/reset' and method == 'POST':
                reset()
                save()
                return self.reply(200, {"ok": True})
            sc = STATE["scenario"]
            code = None
            if sc["drop"] > 0:
                sc["drop"] -= 1
                code = 'drop'
            elif sc["fail"][1] > 0:
                sc["fail"][1] -= 1
                code, out = sc["fail"][0], {"error": {"code": "stub-fail"}}
            else:
                code, out = handle_api(method, path, body)
                if sc["silent"] > 0:
                    sc["silent"] -= 1
                    code = 'silent'
                elif sc["error_in_body"] > 0 and code < 300:
                    sc["error_in_body"] -= 1
                    out = {"error": {"code": "business", "message": "отказ в теле при HTTP 200"}}
                    code = 200
            STATE["log"].append(
                {"method": method, "path": path, "code": code, "ms": int((time.time() - started) * 1000)}
            )
            delay = sc["delay_ms"]
        if delay:
            time.sleep(delay / 1000)
        if code in ('drop', 'silent'):
            return self.drop()
        return self.reply(code, out)

    def do_GET(self):
        self.handle_any('GET')

    def do_POST(self):
        self.handle_any('POST')


def serve(port):
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    return server


def self_test():
    """Самопроверка на порту 0: каждый сценарий сбоя ведёт себя так, как описано. Код 0 — всё верно."""
    import urllib.error
    import urllib.request

    global STATE_FILE
    fails = []

    def check(cond, what):
        print('[ OK ]' if cond else '[FAIL]', what)
        if not cond:
            fails.append(what)

    STATE_FILE = None
    load()
    server = serve(0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = 'http://127.0.0.1:%d' % port

    def call(method, path, body=None, timeout=3):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(
            base + path, data=data, method=method, headers={'Content-Type': 'application/json'} if data else {}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode('utf-8') or 'null')
        except (urllib.error.URLError, ConnectionError, socket.timeout, OSError):
            return None, None

    try:
        check(call('POST', '/api/items', {"id": "1", "sum": 10})[0] == 201, 'создание — 201')
        check(
            call('POST', '/api/items', {"id": "1", "sum": 10})[1].get('sum') == 10 and len(STATE["items"]) == 1,
            'повтор с тем же id — тот же ответ, дубля нет',
        )
        call('POST', '/_stub/scenario', {"silent": 1})
        check(
            call('POST', '/api/items', {"id": "2"})[0] is None and "2" in STATE["items"],
            'silent: ответа нет, а запрос выполнен',
        )
        call('POST', '/_stub/scenario', {"drop": 1})
        check(
            call('POST', '/api/items', {"id": "3"})[0] is None and "3" not in STATE["items"],
            'drop: ответа нет и запрос не выполнен',
        )
        call('POST', '/_stub/scenario', {"fail": [503, 2]})
        codes = [call('GET', '/api/items/1')[0] for _ in range(3)]
        check(codes == [503, 503, 200], 'fail [503, 2]: два отказа, затем успех (получено %s)' % codes)
        call('POST', '/_stub/scenario', {"error_in_body": 1})
        st, body = call('GET', '/api/items/1')
        check(st == 200 and body and 'error' in body, 'error_in_body: HTTP 200 с отказом в теле')
        st, state = call('GET', '/_stub/state')
        check(
            st == 200 and len(state["log"]) >= 7 and all('?' not in e["path"] for e in state["log"]),
            'журнал запросов отдаётся, путь без параметров',
        )
        call('POST', '/_stub/scenario', {"delay_ms": 300})
        t0 = time.time()
        call('GET', '/api/items/1')
        check(time.time() - t0 >= 0.3, 'delay_ms: ответ задержан')
    finally:
        server.shutdown()
        server.server_close()
    print('FAIL=%d' % len(fails))
    return 1 if fails else 0


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description='Локальная HTTP-заглушка со сбоями по команде (только 127.0.0.1).')
    ap.add_argument('--port', type=int, default=8790)
    ap.add_argument('--state', default='', help='файл состояния — переживает перезапуск')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    global STATE_FILE
    STATE_FILE = a.state or None
    load()
    server = serve(a.port)
    print('Заглушка слушает http://127.0.0.1:%d (Ctrl+C — остановить)' % server.server_address[1])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
