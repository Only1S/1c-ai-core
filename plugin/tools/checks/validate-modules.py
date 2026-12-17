"""Пакетный validate_module (bsl-context) по изменённым модулям: база git против рабочей копии, наружу — только новое.
Коды: 0 — новых находок нет, 1 — есть, 2 — ошибка запуска.

    python validate-modules.py [--repo <корень>] [--path <подпапка>] [--base HEAD] [--all] [--json <итог.json>] | --self-test
"""

import argparse
import collections
import glob
import json
import os
import subprocess
import sys


def find_exe():
    data = os.environ.get('CLAUDE_PLUGIN_DATA') or ''
    cands = [os.path.join(data, 'bin', 'bsl-context', 'bsl-context-rs.exe')] if data else []
    home = os.path.expanduser('~')
    cands += sorted(
        glob.glob(
            os.path.join(home, '.claude', 'plugins', 'data', 'ones-core*', 'bin', 'bsl-context', 'bsl-context-rs.exe')
        )
    )
    return next((c for c in cands if os.path.isfile(c)), None)


def find_platform():
    plat = (os.environ.get('ONEC_PLATFORM_BIN') or '').rstrip('\\/')
    if not plat:
        found = sorted(glob.glob(r'C:\Program Files\1cv8\8.*\bin'))
        plat = found[-1] if found else ''
    if os.path.basename(plat).lower() == 'bin':
        plat = os.path.dirname(plat)
    return plat


class BslContext:
    """Клиент MCP-сервера bsl-context по stdio (JSON-RPC построчно)."""

    def __init__(self, exe, platform):
        self.p = subprocess.Popen(
            [exe, '--transport', 'stdio', '--platform-path', platform],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.n = 0
        self._rpc(
            'initialize',
            {
                'protocolVersion': '2024-11-05',
                'capabilities': {},
                'clientInfo': {'name': 'ones-core-validate-modules', 'version': '1'},
            },
        )
        self._send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def _send(self, msg):
        self.p.stdin.write((json.dumps(msg, ensure_ascii=False) + '\n').encode('utf-8'))
        self.p.stdin.flush()

    def _rpc(self, method, params):
        self.n += 1
        self._send({'jsonrpc': '2.0', 'id': self.n, 'method': method, 'params': params})
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError('bsl-context закрылся')
            msg = json.loads(line.decode('utf-8'))
            if msg.get('id') == self.n:
                return msg

    def validate(self, source, module_path, level):
        r = self._rpc(
            'tools/call',
            {'name': 'validate_module', 'arguments': {'source': source, 'module_path': module_path, 'level': level}},
        )
        text = ''.join(c.get('text', '') for c in (r.get('result') or {}).get('content', []))
        data = json.loads(text)
        if 'valid' not in data:
            raise RuntimeError('validate_module: неожиданный ответ: %s' % text[:200])
        return [(e.get('kind', '?'), (e.get('message') or '')[:120]) for e in data.get('errors', [])]

    def close(self):
        try:
            self.p.kill()
        except OSError:
            pass


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, '-c', 'core.quotepath=off'] + list(args), capture_output=True)


def module_list(repo, path, base, everything):
    spec = path or '.'
    if everything:
        out = git(repo, 'ls-files', '-z', '--', spec).stdout.decode('utf-8')
    else:
        out = git(repo, 'diff', '--name-only', '-z', base, '--', spec).stdout.decode('utf-8')
    files = [f for f in out.split('\0') if f.lower().endswith('.bsl')]
    new = git(repo, 'ls-files', '-z', '--others', '--exclude-standard', '--', spec).stdout.decode('utf-8')
    files += [f for f in new.split('\0') if f.lower().endswith('.bsl') and f not in files]
    return [f for f in files if os.path.isfile(os.path.join(repo, f))]


def compare(client, repo, files, path, base, level):
    before, after, fresh = collections.Counter(), collections.Counter(), []
    for f in files:
        mp = f[len(path.rstrip('/')) + 1 :] if path and f.startswith(path.rstrip('/') + '/') else f
        old_raw = git(repo, 'show', '%s:%s' % (base, f))
        old = old_raw.stdout.decode('utf-8-sig') if old_raw.returncode == 0 else None
        with open(os.path.join(repo, f), encoding='utf-8-sig') as fh:
            new = fh.read()
        ko = client.validate(old, mp, level) if old is not None else []
        kn = client.validate(new, mp, level)
        before.update(k for k, _ in ko)
        after.update(k for k, _ in kn)
        co, cn = collections.Counter(k for k, _ in ko), collections.Counter(k for k, _ in kn)
        for k in cn:
            if cn[k] > co[k]:
                fresh.append(
                    {'module': f, 'kind': k, 'added': cn[k] - co[k], 'examples': [m for kk, m in kn if kk == k][:3]}
                )
    return before, after, fresh


def self_test():
    exe, plat = find_exe(), find_platform()
    if not exe or not plat:
        print('[SKIP] нет bsl-context-rs.exe или платформы 1С — самопроверка не выполнялась')
        return 0
    client = BslContext(exe, plat)
    fails = []
    try:
        good = 'Процедура А()\n\tСтрока = Строка(1);\nКонецПроцедуры\n'
        bad = 'Процедура А()\n\tМассив = Новый Массив;\n\tМассив.НетТакогоМетода();\nКонецПроцедуры\n'
        g, b = (
            client.validate(good, 'CommonModules/Тест/Ext/Module.bsl', 1),
            client.validate(bad, 'CommonModules/Тест/Ext/Module.bsl', 1),
        )
        for cond, what in (
            (not g, 'чистый модуль — находок нет'),
            (bool(b), 'несуществующий метод массива — находка есть'),
        ):
            print('[ OK ]' if cond else '[FAIL]', what)
            if not cond:
                fails.append(what)
    finally:
        client.close()
    print('FAIL=%d' % len(fails))
    return 1 if fails else 0


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(
        description='Пакетный validate_module по изменённым модулям: база git против рабочей копии.'
    )
    ap.add_argument('--repo', default='.')
    ap.add_argument('--path', default='', help='подпапка исходников (путь модуля для bsl-context считается от неё)')
    ap.add_argument('--base', default='HEAD')
    ap.add_argument('--level', type=int, default=1)
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--json', default='')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    exe, plat = find_exe(), find_platform()
    if not exe:
        print('Ошибка: нет bsl-context-rs.exe (установщик программ плагина: tools/setup/install-tools.py)')
        return 2
    if not plat:
        print('Ошибка: не задана ONEC_PLATFORM_BIN — папка bin платформы 1С')
        return 2
    repo = os.path.abspath(a.repo)
    files = module_list(repo, a.path.replace('\\', '/'), a.base, a.all)
    if not files:
        print('Изменённых модулей нет — проверять нечего (это не «чисто»: проверка не выполнялась).')
        return 0
    client = BslContext(exe, plat)
    try:
        before, after, fresh = compare(client, repo, files, a.path.replace('\\', '/'), a.base, a.level)
    finally:
        client.close()
    print('Модулей: %d | находок в базе %s: %s | в рабочей копии: %s' % (len(files), a.base, dict(before), dict(after)))
    for x in fresh:
        print('НОВОЕ: %s — %s +%d: %s' % (x['module'], x['kind'], x['added'], '; '.join(x['examples'])))
    if a.json:
        with open(a.json, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(
                {'modules': len(files), 'before': before, 'after': after, 'new': fresh}, f, ensure_ascii=False, indent=1
            )
    print('Итог: %s' % ('новых находок нет' if not fresh else 'новых находок: %d' % len(fresh)))
    return 1 if fresh else 0


if __name__ == '__main__':
    sys.exit(main())
