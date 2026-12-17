r"""Заметить правку конфигурации файловой базы мимо git: record запоминает поколение (ibcmd generation-id), check сверяет.
Коды: 0 — записано / совпадает / записи нет; 1 — поколение изменилось; 2 — неверные данные или ibcmd не ответил.

    python config-generation.py record|check --base <id> [--project <папка>]
"""

import argparse
import json
import os
import re
import subprocess
import sys


def expand_env_refs(p):
    """%ИМЯ% в пути базы из реестра — значение из окружения (%USERPROFILE%\\…); переменной нет — как есть."""
    return re.sub(r'%([A-Za-z_][\w()]*)%', lambda mm: os.environ.get(mm.group(1), mm.group(0)), p)


def load_base(project, base_id):
    with open(os.path.join(project, '.v8-project.json'), encoding='utf-8-sig') as f:
        reg = json.load(f)
    want = base_id or reg.get('default')
    db = next((d for d in reg.get('databases') or [] if isinstance(d, dict) and d.get('id') == want), None)
    return reg, want, db


def generation(reg, db):
    """Идентификатор поколения конфигурации файловой базы или (None, причина)."""
    if (db.get('type') or 'file').lower() != 'file' or not db.get('path'):
        return None, 'только файловая база с path (серверной ibcmd нужен доступ к СУБД)'
    v8 = db.get('v8path') or reg.get('v8path') or os.environ.get('ONEC_PLATFORM_BIN') or ''
    exe = os.path.join(v8, 'ibcmd.exe')
    if not os.path.isfile(exe):
        return None, 'нет ibcmd.exe в %r (v8path реестра)' % v8
    try:
        r = subprocess.run(
            [exe, 'infobase', 'config', 'generation-id', '--db-path=' + expand_env_refs(db['path'])],
            capture_output=True,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, 'ibcmd не ответил: %s' % e
    out = r.stdout.decode('utf-8', 'replace').strip().splitlines()
    gen = out[-1].strip() if out else ''
    if r.returncode != 0 or not gen or ' ' in gen:
        return None, 'ibcmd: код %s, %s' % (r.returncode, (r.stderr.decode('utf-8', 'replace') or gen).strip()[:200])
    return gen, ''


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description='Поколение конфигурации базы: правка мимо git.')
    ap.add_argument('action', choices=['record', 'check'])
    ap.add_argument('--base', help='id базы из .v8-project.json (по умолчанию default)')
    ap.add_argument('--project', default='.', help='папка проекта с .v8-project.json')
    a = ap.parse_args()
    project = os.path.abspath(a.project)
    try:
        reg, base_id, db = load_base(project, a.base)
    except (OSError, ValueError) as e:
        print('реестр баз не прочитан: %s' % e)
        return 2
    if not db:
        print('база %r не зарегистрирована в .v8-project.json' % base_id)
        return 2
    gen, why = generation(reg, db)
    if not gen:
        print('поколение конфигурации базы %r не получено: %s' % (base_id, why))
        return 2
    state = os.path.join(project, 'logs', 'config-generation', '%s.txt' % base_id)
    if a.action == 'record':
        os.makedirs(os.path.dirname(state), exist_ok=True)
        with open(state, 'w', encoding='utf-8', newline='\n') as f:
            f.write(gen + '\n')
        print('поколение конфигурации базы %r записано: %s' % (base_id, gen))
        return 0
    if not os.path.isfile(state):
        print('записи поколения для базы %r ещё нет — сверять не с чем; после загрузки или выгрузки: record' % base_id)
        return 0
    saved = open(state, encoding='utf-8').read().strip()
    if saved == gen:
        print('поколение конфигурации базы %r не менялось с последней записи ядра — правок мимо git нет' % base_id)
        return 0
    print(
        'поколение конфигурации базы %r изменилось (было %s, стало %s): конфигурацию правили мимо исходников — '
        'сперва выгрузить (db-dump-xml) и закоммитить, иначе загрузка из git затрёт эти правки' % (base_id, saved, gen)
    )
    return 1


if __name__ == '__main__':
    sys.exit(main())
