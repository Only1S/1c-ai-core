"""Проверяет переводы по языкам профиля: многоязычные строки метаданных и форм (EDT и Конфигуратор) и НСтр в модулях.
Код возврата: 0 — расхождений нет, 1 — есть, 2 — ошибка запуска.

  python l10n-check.py <папка исходников> --langs ru,en,uz [--latin en] [--md отчёт.md] [--no-meta] [--no-nstr] | --self-test
"""

import argparse
import collections
import os
import re
import sys

EDT_ITEM = re.compile(
    r'(?P<ind>[ \t]*)<(?P<tag>\w+)>\s*<key>(?P<key>[\w-]+)</key>\s*<value>(?P<val>.*?)</value>\s*</(?P=tag)>', re.S
)
XML_ITEM = re.compile(
    r'<v8:item>\s*<v8:lang>(?P<key>[\w-]+)</v8:lang>\s*<v8:content>(?P<val>.*?)</v8:content>\s*</v8:item>', re.S
)
XML_PROP = re.compile(r'<(?P<tag>[\w:]+)(?:\s[^>]*)?>\s*(?P<body>(?:<v8:item>.*?</v8:item>\s*)+)</(?P=tag)>', re.S)
NSTR = re.compile(r'(?:НСтр|NStr)\s*\(\s*"((?:[^"]|"")*)"', re.S | re.I)
# Фрагмент языка бывает и в двойных кавычках (типовые: uz=""Bank MFO'si"") — апостроф внутри них законен.
SEGMENT = re.compile(r"""\s*([\w-]+)\s*=\s*(?:'((?:[^']|'')*)'|"((?:[^"]|"")*)")\s*(;|$)""", re.S)
PLACEHOLDER = re.compile(r'%[1-9]')
CYR = re.compile(r'[А-Яа-яЁё]')


def edt_groups(text):
    """Группы подряд идущих элементов одного тега (между ними только пробелы) — одна многоязычная строка."""
    out, cur = [], []
    for m in EDT_ITEM.finditer(text):
        if cur and (m.group('tag') != cur[-1].group('tag') or text[cur[-1].end() : m.start()].strip()):
            out.append(cur)
            cur = []
        cur.append(m)
    if cur:
        out.append(cur)
    return [(g[0].group('tag'), {m.group('key'): m.group('val') for m in g}) for g in out]


def xml_groups(text):
    return [
        (m.group('tag'), {i.group('key'): i.group('val') for i in XML_ITEM.finditer(m.group('body'))})
        for m in XML_PROP.finditer(text)
    ]


def scan_meta(root, langs):
    missing, kinds = collections.Counter(), collections.Counter()
    for dirpath, _, files in os.walk(root):
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext not in ('.mdo', '.form', '.xml'):
                continue
            with open(os.path.join(dirpath, f), encoding='utf-8-sig', errors='replace') as fh:
                text = fh.read()
            for tag, keys in edt_groups(text) if ext in ('.mdo', '.form') else xml_groups(text):
                if not keys or not any(k in keys for k in langs):
                    continue
                lack = [k for k in langs if not (keys.get(k) or '').strip()]
                if lack:
                    src = next((keys[k] for k in langs if (keys.get(k) or '').strip()), '')
                    missing[src.strip()] += 1
                    kinds[(ext, tag, 'нет ' + ','.join(lack))] += 1
    return missing, kinds


def literal_text(raw):
    """Текст строкового литерала BSL: продолжения «|» склеиваются, удвоенная кавычка — одна."""
    return re.sub(r'\n[ \t]*\|', '\n', raw).replace('""', '"')


def check_nstr(text, langs, latin):
    """Список (что не так) для одной строки НСтр."""
    issues, segs, pos = [], {}, 0
    while pos < len(text):
        m = SEGMENT.match(text, pos)
        if not m:
            if text[pos:].strip():
                issues.append(
                    'фрагмент не разобран: одинарная кавычка внутри текста не удвоена или нет «;» '
                    '(«%s»)' % text[pos : pos + 30].strip()
                )
            break
        segs[m.group(1)] = m.group(2).replace("''", "'") if m.group(2) is not None else m.group(3).replace('""', '"')
        pos = m.end()
    for k in langs:
        if k not in segs:
            issues.append('нет языка %s' % k)
        elif not segs[k].strip():
            issues.append('язык %s пуст' % k)
    marks = {k: sorted(set(PLACEHOLDER.findall(v))) for k, v in segs.items()}
    if len({tuple(v) for v in marks.values()}) > 1:
        issues.append(
            'подстановки различаются: %s' % ', '.join('%s %s' % (k, ''.join(v) or '—') for k, v in marks.items())
        )
    for k in latin:
        if k in segs and CYR.search(segs[k]):
            issues.append('кириллица в языке %s' % k)
    return issues


def scan_nstr(root, langs, latin):
    found = []
    for dirpath, _, files in os.walk(root):
        for f in files:
            if not f.lower().endswith('.bsl'):
                continue
            path = os.path.join(dirpath, f)
            with open(path, encoding='utf-8-sig', errors='replace') as fh:
                code = fh.read()
            for m in NSTR.finditer(code):
                issues = check_nstr(literal_text(m.group(1)), langs, latin)
                if issues:
                    line = code.count('\n', 0, m.start()) + 1
                    found.append((os.path.relpath(path, root), line, issues))
    return found


def report(missing, kinds, nstr, langs):
    out = ['# Переводы по языкам профиля (%s)' % ', '.join(langs), '']
    if missing is not None:
        out += [
            '## Метаданные и формы',
            '',
            'Мест без языка: %d, уникальных текстов: %d.' % (sum(missing.values()), len(missing)),
            '',
        ]
        for (ext, tag, lack), n in kinds.most_common():
            out.append('- %s `%s`: %s — %d' % (ext, tag, lack, n))
        if missing:
            out += ['', 'Тексты для перевода (уникальные):', '']
            out += ['- %s' % t.replace('\n', ' ')[:200] for t in sorted(missing)[:500]]
    if nstr is not None:
        out += ['', '## НСтр в модулях', '', 'Строк с расхождениями: %d.' % len(nstr), '']
        out += ['- %s:%d — %s' % (p, line, '; '.join(i)) for p, line, i in nstr]
    return '\n'.join(out) + '\n'


def self_test():
    import shutil
    import tempfile

    fails = []

    def check(cond, what):
        print('[ OK ]' if cond else '[FAIL]', what)
        if not cond:
            fails.append(what)

    d = tempfile.mkdtemp(prefix='l10n-test-')
    try:
        with open(os.path.join(d, 'Obj.mdo'), 'w', encoding='utf-8') as f:
            f.write(
                '<mdclass:Catalog>\n  <synonym>\n    <key>ru</key>\n    <value>Товары</value>\n  </synonym>\n'
                '  <synonym>\n    <key>en</key>\n    <value>Products</value>\n  </synonym>\n'
                '  <toolTip>\n    <key>ru</key>\n    <value>Подсказка</value>\n  </toolTip>\n</mdclass:Catalog>\n'
            )
        with open(os.path.join(d, 'Obj.xml'), 'w', encoding='utf-8') as f:
            f.write(
                '<MetaDataObject><Synonym><v8:item><v8:lang>ru</v8:lang><v8:content>Склад</v8:content></v8:item>'
                '</Synonym></MetaDataObject>\n'
            )
        with open(os.path.join(d, 'Module.bsl'), 'w', encoding='utf-8') as f:
            f.write(
                'А = НСтр("ru = \'Файл %1 не найден\'; en = \'File %1 not found\'");\n'
                'Б = НСтр("ru = \'Файл %1 из %2\'; en = \'File %1\'");\n'
                'В = НСтр("ru = \'Текст\'; en = \'Текст\'");\n'
                'Г = НСтр("ru = \'Пример\'; en = \'User\'s file\'");\n'
                'Д = НСтр("ru = \'Пример\'; en = \'User\'\'s file\'");\n'
                'Е = НСтр("ru = \'Только русский\'");\n'
                'Ж = НСтр("ru = \'Банк\'; en = ""Bank\'s code""");\n'
            )
        missing, kinds = scan_meta(d, ['ru', 'en'])
        check(
            'Подсказка' in missing and 'Склад' in missing and 'Товары' not in missing,
            'метаданные: подсказка без en (EDT) и синоним без en (Конфигуратор) найдены, полный синоним — нет',
        )
        nstr = {line: issues for _, line, issues in scan_nstr(d, ['ru', 'en'], ['en'])}
        check(1 not in nstr, 'НСтр с одинаковыми подстановками — без замечаний')
        check(any('подстановки различаются' in i for i in nstr.get(2, [])), 'НСтр: потерянная подстановка найдена')
        check(any('кириллица в языке en' in i for i in nstr.get(3, [])), 'НСтр: кириллица в en найдена')
        check(any('не удвоена' in i for i in nstr.get(4, [])), 'НСтр: неудвоенный апостроф найден')
        check(5 not in nstr, 'НСтр: удвоенный апостроф — без замечаний')
        check(any('нет языка en' in i for i in nstr.get(6, [])), 'НСтр: отсутствующий язык найден')
        check(7 not in nstr, 'НСтр: язык в двойных кавычках с апострофом внутри — без замечаний')
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print('FAIL=%d' % len(fails))
    return 1 if fails else 0


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description='Переводы по языкам профиля: метаданные, формы и НСтр.')
    ap.add_argument('root', nargs='?')
    ap.add_argument('--langs', default='', help='языки профиля через запятую, например ru,en,uz')
    ap.add_argument('--latin', default='en', help='языки на латинице (кириллица в них — ошибка)')
    ap.add_argument('--md', default='')
    ap.add_argument('--no-meta', action='store_true')
    ap.add_argument('--no-nstr', action='store_true')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.root or not os.path.isdir(a.root) or not a.langs:
        print('Ошибка: нужна папка исходников и --langs (языки профиля, строка «Языковой профиль» в CLAUDE.md проекта)')
        return 2
    langs = [x.strip() for x in a.langs.split(',') if x.strip()]
    latin = [x.strip() for x in a.latin.split(',') if x.strip()]
    missing = kinds = nstr = None
    if not a.no_meta:
        missing, kinds = scan_meta(a.root, langs)
    if not a.no_nstr:
        nstr = scan_nstr(a.root, langs, latin)
    md = report(missing, kinds, nstr, langs)
    if a.md:
        with open(a.md, 'w', encoding='utf-8', newline='\n') as f:
            f.write(md)
        print('Отчёт: %s' % a.md)
    else:
        sys.stdout.write(md)
    bad = (sum(missing.values()) if missing else 0) + (len(nstr) if nstr else 0)
    print('Итог: %s' % ('расхождений нет' if not bad else 'расхождений: %d' % bad))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
