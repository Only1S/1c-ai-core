"""Общий фоновый индексатор кода (code-index), один на машину: список выгрузок, ссылка на индекс вне исходников, запуск.
Коды: 0 — сделано; 1 — сбой; 2 — неверные входные данные; 3 — выгрузку ведёт другой индексатор.

    python code-index-daemon.py --plugin-data <папка> add|remove|autostart|start|stop|restart|status|reload|reindex [...]
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time


def is_junction(p):
    """Ссылка-соединение (junction): os.path.isjunction есть только с Python 3.12, а README обещает 3.8+."""
    f = getattr(os.path, 'isjunction', None)
    if f is not None:
        return f(p)
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return bool(getattr(st, 'st_file_attributes', 0) & 0x400) and not os.path.islink(p)  # FILE_ATTRIBUTE_REPARSE_POINT


STARTUP_NAME = 'ones-core code-index.vbs'
TOML_HEAD = (
    '# Общий фоновый индексатор кода ones-core: список выгрузок. Пишет /ones-core:setup (code-index-daemon.py add).\n'
    '[daemon]\nhttp_port = 0\nmax_concurrent_initial = 1\n'
)


def home_of(data):
    return os.path.join(os.path.abspath(data), 'code-index')


def bin_of(data):
    return os.path.join(os.path.abspath(data), 'bin', 'code-index', 'bsl-indexer.exe')


PATH_RE = re.compile(r'^\s*path\s*=\s*(?:\'([^\']*)\'|"((?:[^"\\]|\\.)*)")')


def toml_str(s):
    return "'%s'" % s if "'" not in s else '"%s"' % s.replace('\\', '\\\\')


def read_list(toml_path):
    """Список выгрузок: (шапка до первой [[paths]], записи [[путь, [прочие строки записи]]], таблицы после записей)."""
    if not os.path.isfile(toml_path):
        return TOML_HEAD, [], ''
    with open(toml_path, encoding='utf-8') as f:
        lines = f.read().splitlines()
    head, blocks, tail, cur = [], [], [], None
    for line in lines:
        s = line.strip()
        if s == '[[paths]]':
            cur = [None, []]
            blocks.append(cur)
            continue
        if s.startswith('[') and blocks:
            cur = 'tail'
        if cur is None:
            head.append(line)
        elif cur == 'tail':
            tail.append(line)
        else:
            m = PATH_RE.match(line)
            if m and cur[0] is None:
                cur[0] = m.group(1) if m.group(1) is not None else m.group(2).replace('\\\\', '\\')
            elif s:
                cur[1].append(s)
    head_text = '\n'.join(head).rstrip('\n') + '\n' if head else TOML_HEAD
    tail_text = '\n'.join(tail).strip('\n')
    return head_text, [b for b in blocks if b[0] is not None], tail_text


def read_paths(toml_path):
    return [p for p, _ in read_list(toml_path)[1]]


def write_list(toml_path, head, blocks, tail):
    parts = [head]
    for p, extra in blocks:
        parts.append('\n[[paths]]\npath = %s\n' % toml_str(p) + ''.join(x + '\n' for x in extra))
    if tail:
        parts.append('\n' + tail + '\n')
    os.makedirs(os.path.dirname(toml_path), exist_ok=True)
    with open(toml_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(''.join(parts))


def git_keys(src):
    """Ключи git записи выгрузки: git = true в рабочем дереве git, git_path — корень дерева, если он выше выгрузки."""
    try:
        r = subprocess.run(['git', '-C', src, 'rev-parse', '--show-toplevel'], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return []
    top = r.stdout.decode('utf-8', 'replace').strip()
    if r.returncode != 0 or not top:
        return []
    top = os.path.normpath(top)
    return ['git = true'] + ([] if same(top, src) else ['git_path = %s' % toml_str(top)])


def same(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def run_bin(data, *args, timeout=30):
    env = dict(os.environ, CODE_INDEX_HOME=home_of(data))
    try:
        r = subprocess.run([bin_of(data)] + list(args), capture_output=True, env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', 'replace')


def running(data):
    rc, out = run_bin(data, 'daemon', 'status', '--json')
    if rc != 0:
        return False
    try:
        return bool(json.loads(out[out.index('{') :]).get('status') in ('ok', 'running', 'ready'))
    except ValueError:
        return 'ok' in out.lower()


def daemon_procs():
    """Процессы `daemon run` индексатора [(pid, программа)]; вывод PowerShell в UTF-8, иначе путь с кириллицей не совпадёт."""
    ps = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-CimInstance Win32_Process -Filter \"Name='bsl-indexer.exe' OR Name='code-index.exe'\" | "
        "Where-Object { $_.CommandLine -match 'daemon\\s+run' } | ForEach-Object { '{0}|{1}' -f $_.ProcessId, $_.ExecutablePath }"
    )
    try:
        r = subprocess.run(['powershell', '-NoProfile', '-Command', ps], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in r.stdout.decode('utf-8', 'replace').splitlines():
        pid, _, exe = line.strip().partition('|')
        if pid.isdigit() and exe:
            out.append((int(pid), exe))
    return out


def is_own_exe(data, exe):
    """Своя программа индексатора — и прежняя копия code-index.old-*: на ней доживает процесс после обновления программы."""
    if same(exe, bin_of(data)):
        return True
    d = os.path.dirname(exe)
    return (
        os.path.basename(exe).lower() == 'bsl-indexer.exe'
        and os.path.basename(d).startswith('code-index.old-')
        and same(os.path.dirname(d), os.path.join(os.path.abspath(data), 'bin'))
    )


def own_pids(data):
    return [pid for pid, exe in daemon_procs() if is_own_exe(data, exe)]


def other_daemons(data):
    """Чужие запущенные индексаторы [(программа, выгрузки)]; daemon.toml прежних копий ядра лежит рядом с программой."""
    return [
        (exe, read_paths(os.path.join(os.path.dirname(exe), 'daemon.toml')))
        for _, exe in daemon_procs()
        if not is_own_exe(data, exe)
    ]


def link_target(link):
    try:
        t = os.readlink(link)
    except OSError:
        return None
    return t[4:] if t.startswith('\\\\?\\') else t


def cmd_add(a):
    src = os.path.abspath(a.src)
    proj = os.path.abspath(a.project)
    if not os.path.isdir(src):
        print('Нет папки выгрузки: %s' % src)
        return 2
    for exe, watched in other_daemons(a.plugin_data):
        if any(same(p, src) for p in watched):
            print(
                'Выгрузку %s уже ведёт другой запущенный индексатор (%s). Писатель индекса должен быть один: сначала '
                'остановите тот индексатор и снимите его автозапуск (план перевода проекта), затем повторите.'
                % (src, exe)
            )
            return 3
    link = os.path.join(src, '.code-index')
    want = os.path.abspath(a.index_dir) if a.index_dir else os.path.join(proj, '.code-index')
    actions = []
    if is_junction(link):
        t = link_target(link)
        if t and same(t, want):
            pass
        elif t and re.search(r'[\\/]tools[\\/]code-index[\\/]', t, re.I):
            print(
                'Выгрузку ведёт индексатор прежней схемы «копия ядра»: ссылка %s ведёт в %s. Сначала остановите тот '
                'индексатор и перенесите индекс в %s (план перевода проекта), затем повторите.' % (link, t, want)
            )
            return 3
        else:
            actions.append('ссылка %s уже ведёт в %s — оставляю' % (link, t))
    elif os.path.isdir(link):
        actions.append('в выгрузке своя папка индекса %s (не ссылка) — оставляю как есть' % link)
    else:
        actions.append('папка индекса %s и ссылка на неё из выгрузки %s' % (want, link))
        if not a.dry_run:
            os.makedirs(want, exist_ok=True)
            r = subprocess.run(['cmd', '/c', 'mklink', '/J', link, want], capture_output=True)
            if r.returncode != 0 or not is_junction(link):
                print('Не удалось создать ссылку %s: %s' % (link, r.stdout.decode('cp866', 'replace').strip()))
                return 1
    # ссылка — до записи в список: индексатор, увидевший выгрузку без ссылки, заводит индекс внутри исходников
    toml = os.path.join(home_of(a.plugin_data), 'daemon.toml')
    head, blocks, tail = read_list(toml)
    mine = next((b for b in blocks if same(b[0], src)), None)
    keys = git_keys(src)
    changed = False
    if mine is None:
        actions.append('выгрузка в списке индексатора %s%s' % (toml, ' (с git-инструментами)' if keys else ''))
        blocks.append([src, keys])
        changed = True
    elif keys and not any(re.match(r'git\s*=', x) for x in mine[1]):
        actions.append('у выгрузки включены git-инструменты: %s' % ', '.join(keys))
        mine[1].extend(keys)
        changed = True
    if changed and not a.dry_run:
        write_list(toml, head, blocks, tail)
        if running(a.plugin_data):
            rc, out = run_bin(a.plugin_data, 'daemon', 'reload')
            actions.append(
                'индексатор перечитал список' if rc == 0 else 'индексатор не перечитал список: %s' % out.strip()[:200]
            )
    print(
        ('Что будет сделано' if a.dry_run else 'Сделано') + (':' if actions else ': ничего — выгрузка уже подключена')
    )
    for x in actions:
        print('  - ' + x)
    return 0


def startup_dir(a):
    if a.startup_dir:
        return a.startup_dir
    return os.path.join(os.environ.get('APPDATA', ''), 'Microsoft', 'Windows', 'Start Menu', 'Programs', 'Startup')


def cmd_autostart(a):
    path = os.path.join(startup_dir(a), STARTUP_NAME)
    if a.state == 'off':
        if os.path.isfile(path):
            if not a.dry_run:
                os.remove(path)
            print('Автозапуск индексатора снят: %s' % path)
        else:
            print('Автозапуска индексатора нет — снимать нечего')
        return 0
    home, exe = home_of(a.plugin_data), bin_of(a.plugin_data)
    if not os.path.isfile(exe):
        print('Нет программы индексатора %s — сначала установщик программ' % exe)
        return 2
    vbs = (
        "' ones-core: общий фоновый индексатор кода. Ставит /ones-core:setup, снять — code-index-daemon.py autostart off\r\n"
        'Set sh = CreateObject("WScript.Shell")\r\n'
        'sh.Environment("Process")("CODE_INDEX_HOME") = "%s"\r\n'
        'sh.Run """%s"" daemon run", 0, False\r\n'
    ) % (home, exe)
    print('Автозапуск индексатора при входе в Windows: %s' % path)
    if not a.dry_run:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-16') as f:  # WSH читает UTF-16 с BOM: в пути профиля бывает кириллица
            f.write(vbs)
    return 0


def cmd_start(a):
    if running(a.plugin_data):
        print('Индексатор уже работает')
        return 0
    home, exe = home_of(a.plugin_data), bin_of(a.plugin_data)
    if not os.path.isfile(os.path.join(home, 'daemon.toml')):
        print('Нет списка выгрузок %s — сначала add' % os.path.join(home, 'daemon.toml'))
        return 2
    log = open(os.path.join(home, 'daemon.log'), 'ab')
    flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    subprocess.Popen(
        [exe, 'daemon', 'run'],
        env=dict(os.environ, CODE_INDEX_HOME=home),
        stdout=log,
        stderr=log,
        stdin=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    for _ in range(15):
        time.sleep(1)
        if running(a.plugin_data):
            print('Индексатор запущен (журнал — %s)' % os.path.join(home, 'daemon.log'))
            return 0
    print('Индексатор не ответил за 15 с — см. %s' % os.path.join(home, 'daemon.log'))
    return 1


def cmd_stop(a, wait=30):
    pids = own_pids(a.plugin_data)
    if not pids and not running(a.plugin_data):
        print('Индексатор не работает')
        return 0
    run_bin(a.plugin_data, 'daemon', 'stop')
    # `daemon stop` возвращается раньше выхода процесса
    for _ in range(wait):
        if not own_pids(a.plugin_data):
            print('Индексатор остановлен')
            return 0
        time.sleep(1)
    print(
        'Индексатор не вышел за %d с (процесс %s) — файлы индекса ещё заняты'
        % (wait, ', '.join(map(str, own_pids(a.plugin_data))))
    )
    return 1


def cmd_restart(a):
    rc = cmd_stop(a)
    return rc if rc else cmd_start(a)


def cmd_remove(a):
    src = os.path.abspath(a.src)
    toml = os.path.join(home_of(a.plugin_data), 'daemon.toml')
    head, blocks, tail = read_list(toml)
    left = [b for b in blocks if not same(b[0], src)]
    if len(left) == len(blocks):
        print('Выгрузки %s в списке индексатора нет — убирать нечего' % src)
        return 0
    was = running(a.plugin_data) or bool(own_pids(a.plugin_data))
    print(('Что будет сделано' if a.dry_run else 'Сделано') + ':')
    print('  - выгрузка убрана из списка индексатора %s' % toml)
    if was:
        print('  - индексатор перезапущен: reload не отпускает файл индекса убранной выгрузки')
    print('  - ссылка %s и сам индекс остались — убрать их или нет, решает владелец' % os.path.join(src, '.code-index'))
    if a.dry_run:
        return 0
    write_list(toml, head, left, tail)
    return cmd_restart(a) if was else 0


def cmd_reindex(a):
    """Полный проход index --force по выгрузкам списка (или одной --src) при остановленном индексаторе."""
    paths = read_paths(os.path.join(home_of(a.plugin_data), 'daemon.toml'))
    if a.src:
        paths = [p for p in paths if same(p, os.path.abspath(a.src))]
        if not paths:
            print('Выгрузки %s нет в списке индексатора — сначала add' % a.src)
            return 2
    if not paths:
        print('Список выгрузок пуст — переиндексировать нечего')
        return 0
    if a.dry_run:
        print(
            'Что будет сделано: остановка индексатора, index --force по %d выгрузкам, запуск индексатора, если работал:'
            % len(paths)
        )
        for p in paths:
            print('  - %s' % p)
        return 0
    was = running(a.plugin_data) or bool(own_pids(a.plugin_data))
    if was and cmd_stop(a):
        return 1
    failed = []
    for p in paths:
        if not os.path.isdir(p):
            print('  - %s: папки нет — уберите выгрузку из списка (remove)' % p)
            failed.append(p)
            continue
        t0 = time.time()
        rc, out = run_bin(a.plugin_data, 'index', p, '--force', timeout=a.timeout)
        last = re.sub(r'\x1b\[[0-9;]*m', '', out).strip().splitlines()[-1:] or ['']
        print(
            '  - %s: %s за %d с'
            % (p, 'готово' if rc == 0 else 'сбой (код %d): %s' % (rc, last[0][:200]), time.time() - t0)
        )
        if rc != 0:
            failed.append(p)
        sys.stdout.flush()
    rc_start = cmd_start(a) if was else 0
    print('Итог: переиндексировано %d из %d' % (len(paths) - len(failed), len(paths)))
    return 1 if failed or rc_start else 0


def cmd_status(a):
    rc, out = run_bin(a.plugin_data, 'daemon', 'status')
    print(out.strip() or ('индексатор не отвечает (код %d)' % rc))
    print('список выгрузок:', read_paths(os.path.join(home_of(a.plugin_data), 'daemon.toml')) or 'пуст')
    return 0 if rc == 0 else 1


def cmd_reload(a):
    rc, out = run_bin(a.plugin_data, 'daemon', 'reload')
    print(out.strip() or ('код %d' % rc))
    return 0 if rc == 0 else 1


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description='Общий фоновый индексатор кода ones-core')
    ap.add_argument('--plugin-data', required=True, help='папка данных плагина (${CLAUDE_PLUGIN_DATA})')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('add')
    p.add_argument('--src', required=True)
    p.add_argument('--project', default=os.getcwd())
    p.add_argument('--index-dir', help='папка индекса, на которую ведёт ссылка (по умолчанию <проект>/.code-index)')
    p.add_argument('--dry-run', action='store_true')
    p = sub.add_parser('remove')
    p.add_argument('--src', required=True)
    p.add_argument('--dry-run', action='store_true')
    p = sub.add_parser('autostart')
    p.add_argument('state', choices=['on', 'off'])
    p.add_argument('--startup-dir')
    p.add_argument('--dry-run', action='store_true')
    p = sub.add_parser('reindex')
    p.add_argument('--src', help='только эта выгрузка из списка')
    p.add_argument('--timeout', type=int, default=3600, help='предел на одну выгрузку, с')
    p.add_argument('--dry-run', action='store_true')
    for name in ('start', 'stop', 'restart', 'status', 'reload'):
        sub.add_parser(name)
    a = ap.parse_args()
    return {
        'add': cmd_add,
        'remove': cmd_remove,
        'autostart': cmd_autostart,
        'start': cmd_start,
        'stop': cmd_stop,
        'restart': cmd_restart,
        'status': cmd_status,
        'reload': cmd_reload,
        'reindex': cmd_reindex,
    }[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
