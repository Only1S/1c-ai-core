r"""Собрать managed-settings.json организации: запреты из project-deny.json и замок каталога плагинов (без --out — stdout).
Положить (ставит владелец): C:\Program Files\ClaudeCode\, /Library/Application Support/ClaudeCode/ или /etc/claude-code/.

    python plugin/tools/setup/gen-managed-settings.py [--out <файл>]
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MARKETPLACE = 'Only1S/1c-ai-core'  # канал ядра (claude plugin install ones-core --marketplace Only1S/1c-ai-core)
OFFICIAL = 'anthropics/claude-plugins-official'


def build():
    deny = json.load(open(os.path.join(HERE, 'project-deny.json'), encoding='utf-8')).get('deny', [])
    # allowManagedPermissionRulesOnly не ставим: он отбросил бы allow-правила проекта для серверов ядра.
    return {
        '$schema': 'https://json.schemastore.org/claude-code-settings.json',
        'permissions': {'deny': deny},
        'strictKnownMarketplaces': [
            {'source': 'github', 'repo': OFFICIAL},
            {'source': 'github', 'repo': MARKETPLACE},
            {'source': 'skills-dir'},  # иначе skills-directory плагины перестают грузиться
        ],
        'disableSideloadFlags': True,
        'disableCommandPluginSources': True,
    }


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding='utf-8')
        except Exception:
            pass
    ap = argparse.ArgumentParser(description='Собрать managed-settings.json организации из project-deny.json.')
    ap.add_argument('--out', help='файл результата (без него — stdout)')
    args = ap.parse_args()
    text = json.dumps(build(), ensure_ascii=False, indent=2) + '\n'
    if args.out:
        with open(args.out, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        print('собрано: %s (положить в системный путь ClaudeCode, см. шапку скрипта)' % args.out)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
