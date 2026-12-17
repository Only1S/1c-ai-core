#!/usr/bin/env python3
"""Профиль таблиц xlsx перед загрузкой в 1С: что в файлах и что с данными не так, без свободного текста (в нём бывают ФИО).
Только чтение; код возврата 0 — профиль снят, 2 — ошибка входа.

  python table-profile.py <файл.xlsx | папка> [...] [--md отчёт.md] [--json отчёт.json] [--header-row N] [--samples] | --self-test
"""

import argparse
import collections
import datetime
import decimal
import glob
import hashlib
import json
import os
import re
import sys

import openpyxl

LAT = 'A-Za-z'
CYR = 'А-Яа-яЁёЎўҚқҒғҲҳ'
MIXED = re.compile(r'\b(?=[%s%s]*[%s])(?=[%s%s]*[%s])[%s%s]+\b' % (LAT, CYR, LAT, LAT, CYR, CYR, LAT, CYR))
DATE_TEXT = [
    (re.compile(r'^\d{2}\.\d{2}\.\d{4}$'), 'дд.мм.гггг'),
    (re.compile(r'^\d{4}-\d{2}-\d{2}$'), 'гггг-мм-дд'),
    (re.compile(r'^\d{2}/\d{2}/\d{4}$'), 'дд/мм/гггг'),
    (re.compile(r'^\d{2}\.\d{2}\.\d{2}$'), 'дд.мм.гг'),
]
NUM_TEXT = re.compile(r'^-?\d[\d\s ]*([.,]\d+)?$')
DIGITS = re.compile(r'^\d+$')
FREE_TEXT_LEN = 40
SHOW_TEXT_SAMPLES = False  # образцы текстовых значений — только по ключу --samples
SAMPLE_MAX_DISTINCT = 12
# Латинские буквы, неотличимые на глаз от русских: «OOO» латиницей и «ООО» по-русски — одно название.
HOMO = str.maketrans('ABCEHKMOPTXaceopxy', 'АВСЕНКМОРТХасеорху')
# Колонка-код по названию: у кода ведущие нули значимы, у номера документа или суммы — нет.
CODE_NAME = re.compile(r'код|мфо|бик|инн|кпп|окпо|огрн|счет|счёт|пинфл|pinfl|inn|mfo|code|index|индекс', re.I)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def collect(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            out += sorted(glob.glob(os.path.join(p, '*.xlsx')) + glob.glob(os.path.join(p, '*.xlsm')))
        elif os.path.isfile(p):
            out.append(p)
        else:
            raise SystemExit('нет файла или папки: %s' % p)
    return out


def find_header(rows, forced=None):
    """Номер строки шапки (с 1): первая строка, где не меньше половины непустых ячеек — текст и их не меньше трёх."""
    if forced:
        return forced
    for i, r in enumerate(rows[:30], 1):
        vals = [v for v in r if v not in (None, '')]
        if len(vals) >= 3 and sum(isinstance(v, str) for v in vals) * 2 >= len(vals):
            return i
    return 1


def consecutive(values):
    """Значения — подряд идущие целые (числом или текстом)."""
    try:
        nums = [int(str(v).strip()) for v in values]
    except ValueError:
        return False
    return bool(nums) and nums == list(range(nums[0], nums[0] + len(nums)))


def running_number(parts):
    """Колонка — сквозной номер строки: в каждом файле значения идут подряд, и хотя бы в одном их больше двух."""
    vals = [[v for v in part if v not in (None, '')] for part in parts]
    vals = [v for v in vals if v]
    return bool(vals) and all(consecutive(v) for v in vals) and any(len(v) > 2 for v in vals)


def homo_key(text):
    """Ключ сравнения названий: похожие латинские буквы — русскими, без кавычек, регистра и лишних пробелов."""
    return re.sub(r'\s+', ' ', re.sub(r'["«»`\'.,]', ' ', str(text).translate(HOMO))).strip().upper()


def col_profile(values, name=''):
    p = {}
    nonempty = [v for v in values if v not in (None, '')]
    p['пустых'] = len(values) - len(nonempty)
    p['типы'] = dict(collections.Counter(type(v).__name__ for v in nonempty).most_common())
    strs = [v for v in nonempty if isinstance(v, str)]
    ints = [v for v in nonempty if isinstance(v, int) and not isinstance(v, bool)]
    floats = [v for v in nonempty if isinstance(v, float)]
    p['разных'] = len({str(v) for v in nonempty})
    avg = sum(len(str(v)) for v in nonempty) / len(nonempty) if nonempty else 0
    p['средняя длина'] = round(avg, 1)
    p['свободный текст'] = avg > FREE_TEXT_LEN
    notes = []
    if not nonempty:
        notes.append('колонка всегда пустая')
    num_text = [s for s in strs if NUM_TEXT.match(s.strip())]
    digit_text = [s.strip() for s in strs if DIGITS.match(s.strip())]
    if num_text and len(num_text) == len(strs) and not CODE_NAME.search(name):
        notes.append('числа записаны текстом: %d' % len(num_text))
    for rx, fmt in DATE_TEXT:
        k = sum(1 for s in strs if rx.match(s.strip()))
        if k:
            notes.append('даты текстом (%s): %d' % (fmt, k))
    if digit_text:
        lens = collections.Counter(len(s) for s in digit_text)
        p['длины цифровых кодов'] = dict(sorted(lens.items()))
        lead = sum(1 for s in digit_text if s.startswith('0') and len(s) > 1)
        if lead:
            notes.append('коды с ведущим нулём (текстом): %d' % lead)
        if len(lens) == 1 and len(digit_text) == len(strs):
            notes.append('код фиксированной длины %d' % next(iter(lens)))
    if ints and CODE_NAME.search(name) and not floats and len(ints) >= 0.9 * len(nonempty):
        lens = collections.Counter(len(str(abs(v))) for v in ints)
        if len(lens) > 1:
            notes.append(
                'код хранится числом, длины %s — ведущие нули, вероятно, потеряны' % dict(sorted(lens.items()))
            )
        else:
            notes.append('код хранится числом — при загрузке привести к строке')
    holders = collections.Counter(
        s for s in (str(v).strip() for v in nonempty) if len(s) >= 5 and DIGITS.match(s) and len(set(s)) == 1
    )
    if holders:
        notes.append('заглушки: %s' % ', '.join('%s×%d' % kv for kv in holders.most_common(4)))
    mixed = [m.group(0) for s in strs for m in MIXED.finditer(s)]
    if mixed:
        notes.append('слов со смешением латиницы и кириллицы: %d (разных %d)' % (len(mixed), len(set(mixed))))
        if not p['свободный текст'] and SHOW_TEXT_SAMPLES:
            p['образцы смешения'] = sorted(set(mixed))[:5]
    if strs and not p['свободный текст']:
        groups = collections.defaultdict(set)
        for s_ in strs:
            groups[homo_key(s_)].add(s_)
        twins = [g for g in groups.values() if len(g) > 1 and len({x.translate(HOMO) for x in g}) < len(g)]
        spell = [g for g in groups.values() if len(g) > 1]
        if twins:
            notes.append('значений, совпадающих после замены похожих латинских букв на русские: %d групп' % len(twins))
        if spell:
            notes.append(
                'одно значение разными написаниями (кавычки, регистр, похожие буквы): %d групп, самая большая — %d написаний'
                % (len(spell), max(len(g) for g in spell))
            )
    edge = sum(1 for s in strs if s != s.strip())
    if edge:
        notes.append('пробелы по краям: %d' % edge)
    long_frac = [v for v in floats if decimal.Decimal(repr(v)).as_tuple().exponent < -2]
    if long_frac:
        notes.append('дробных с больше чем 2 знаками: %d' % len(long_frac))
    if strs and (ints or floats):
        notes.append('текст и числа вперемешку (%d / %d)' % (len(strs), len(ints) + len(floats)))
    if nonempty and not p['свободный текст'] and p['разных'] <= SAMPLE_MAX_DISTINCT and (SHOW_TEXT_SAMPLES or not strs):
        p['значения'] = dict(collections.Counter(str(v) for v in nonempty).most_common(SAMPLE_MAX_DISTINCT))
    if nonempty and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in nonempty):
        p['мин'], p['макс'] = min(nonempty), max(nonempty)
        p['сумма'] = str(sum(decimal.Decimal(repr(v)) for v in nonempty))
    p['замечания'] = notes
    return p


def profile(paths, forced_header=None):
    files = collect(paths)
    rep = {
        'снят': datetime.datetime.now().isoformat(timespec='seconds'),
        'файлы': [],
        'дубли файлов': [],
        'шапки': {},
        'колонки': {},
        'повторы строк': {},
    }
    by_hash = collections.defaultdict(list)
    sheets = []
    for path in files:
        h = sha256(path)
        by_hash[h].append(os.path.basename(path))
        f = {'файл': os.path.basename(path), 'байт': os.path.getsize(path), 'sha256': h[:16], 'листы': []}
        if len(by_hash[h]) > 1:
            f['дубль'] = by_hash[h][0]
            rep['файлы'].append(f)
            continue
        wb_f = openpyxl.load_workbook(path, data_only=False)
        wb_v = openpyxl.load_workbook(path, data_only=True)
        for ws_f, ws_v in zip(wb_f.worksheets, wb_v.worksheets):
            formulas = sum(
                1 for row in ws_f.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith('=')
            )
            rows = [list(r) for r in ws_v.iter_rows(values_only=True)]
            hr = find_header(rows, forced_header)
            head = [
                str(v).strip() if v not in (None, '') else 'колонка %d' % (i + 1)
                for i, v in enumerate(rows[hr - 1] if rows else [])
            ]
            data = [r for r in rows[hr:] if any(v not in (None, '') for v in r)]
            s = {
                'лист': ws_v.title,
                'видимость': ws_v.sheet_state,
                'размер': ws_v.dimensions,
                'объединений': len(ws_f.merged_cells.ranges),
                'формул': formulas,
                'строка шапки': hr,
                'строк данных': len(data),
            }
            if formulas and any(v is None for r in data for v in r):
                s['замечание'] = (
                    'есть формулы: значения взяты из сохранённого расчёта; файл, записанный не Excel, может их не иметь'
                )
            f['листы'].append(s)
            sheets.append((f['файл'], ws_v.title, head, data))
        rep['файлы'].append(f)
    rep['дубли файлов'] = [v for v in by_hash.values() if len(v) > 1]

    heads = collections.OrderedDict()
    for fn, sh, head, _ in sheets:
        heads.setdefault(tuple(head), []).append('%s/%s' % (fn, sh))
    rep['шапки'] = {'разных': len(heads), 'варианты': [{'колонки': list(h), 'где': w} for h, w in heads.items()]}
    if len(heads) > 1:
        base = set(next(iter(heads)))
        rep['шапки']['расхождения'] = [
            {'где': w, 'нет': sorted(base - set(h)), 'лишние': sorted(set(h) - base)}
            for h, w in list(heads.items())[1:]
        ]

    cols = collections.OrderedDict()
    for fn, sh, head, data in sheets:
        for i, name in enumerate(head):
            cols.setdefault(name, []).append([r[i] if i < len(r) else None for r in data])
    run_cols = set()
    for name, parts in cols.items():
        allv = [v for part in parts for v in part]
        prof = col_profile(allv, name)
        if running_number(parts):
            prof['замечания'] = [
                'сквозной номер строки' + (' — в каждом файле начинается заново' if len(parts) > 1 else '')
            ]
            prof.pop('длины цифровых кодов', None)
            run_cols.add(name)
        types = [
            frozenset(collections.Counter(type(v).__name__ for v in part if v not in (None, ''))) for part in parts
        ]
        if len(set(types)) > 1:
            prof['замечания'].append('тип колонки разный в разных файлах')
        rep['колонки'][name] = prof

    seen = collections.defaultdict(list)
    for fn, sh, head, data in sheets:
        keep = [i for i, n in enumerate(head) if n not in run_cols]
        for k, r in enumerate(data):
            key = hashlib.sha1(
                json.dumps([str(r[i]) if i < len(r) else '' for i in keep], ensure_ascii=False).encode('utf-8')
            ).hexdigest()
            seen[key].append('%s/%s:%d' % (fn, sh, k + 1))
    rep['повторы строк'] = {
        'групп': sum(1 for v in seen.values() if len(v) > 1),
        'примеры': [v for v in seen.values() if len(v) > 1][:10],
    }
    return rep


def to_md(rep):
    out = ['# Профиль таблиц', '', 'Снят: %s. Только статистика: свободный текст не показывается.' % rep['снят'], '']
    out += ['## Файлы', '', '| Файл | Байт | SHA-256 | Листы |', '|---|---|---|---|']
    for f in rep['файлы']:
        lst = (
            'дубль файла «%s»' % f['дубль']
            if 'дубль' in f
            else '; '.join(
                '%s (%s, шапка в строке %d, строк данных %d%s%s)'
                % (
                    s['лист'],
                    s['видимость'],
                    s['строка шапки'],
                    s['строк данных'],
                    ', формул %d' % s['формул'] if s['формул'] else '',
                    ', объединений %d' % s['объединений'] if s['объединений'] else '',
                )
                for s in f['листы']
            )
        )
        out.append('| %s | %d | `%s` | %s |' % (f['файл'], f['байт'], f['sha256'], lst))
    out += ['', '## Шапки', '', 'Разных шапок: %d.' % rep['шапки']['разных']]
    for d in rep['шапки'].get('расхождения', []):
        out.append('- %s: нет %s, лишние %s' % (', '.join(d['где'][:3]), d['нет'], d['лишние']))
    out += ['', '## Колонки', '', '| Колонка | Типы | Пустых | Разных | Замечания |', '|---|---|---|---|---|']
    for name, p in rep['колонки'].items():
        notes = list(p['замечания'])
        if 'значения' in p:
            notes.append('значения: ' + ', '.join('%s×%d' % kv for kv in list(p['значения'].items())[:6]))
        if 'длины цифровых кодов' in p:
            notes.append('длины кодов: %s' % p['длины цифровых кодов'])
        if p['свободный текст']:
            notes.append('свободный текст, средняя длина %s — содержимое не показано' % p['средняя длина'])
        out.append(
            '| %s | %s | %d | %d | %s |'
            % (
                name.replace('|', '/'),
                ', '.join('%s %d' % kv for kv in p['типы'].items()),
                p['пустых'],
                p['разных'],
                '; '.join(notes).replace('|', '/') or '—',
            )
        )
    out += [
        '',
        '## Повторы строк',
        '',
        'Групп полностью одинаковых строк (без сквозного номера): %d.' % rep['повторы строк']['групп'],
    ]
    for g in rep['повторы строк']['примеры']:
        out.append('- ' + ', '.join(g))
    return '\n'.join(out) + '\n'


def self_test():
    """Самопроверка на синтетических книгах: каждый случай — отдельное замечание профиля. Код 0 — всё верно."""
    import shutil
    import tempfile

    global SHOW_TEXT_SAMPLES
    fails = []

    def check(cond, what):
        print('[ OK ]' if cond else '[FAIL]', what)
        if not cond:
            fails.append(what)

    d = tempfile.mkdtemp(prefix='tp-test-')
    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Данные'
        ws['A1'] = 'Отчёт за период'
        ws.merge_cells('A1:E1')
        ws.append([])
        ws.append(['№', 'Дата', 'Код МФО', 'Контрагент', 'Сумма'])
        ws.append([1, '01.02.2025', 1095, 'ООО Ромашка', '1 500,50'])
        ws.append([2, '02.02.2025', 959, 'OOO Ромашка', '200'])
        ws.append([3, '02.02.2025', 959, 'OOO Ромашка', '200'])
        ws.append([4, '03.02.2025', 14, ' ИП Пример ', '=E4+1'])
        ws.append([5, '04.02.2025', 1095, 'Pомашка', '10'])
        hid = wb.create_sheet('Служебный')
        hid.sheet_state = 'hidden'
        hid.append(['a', 'b', 'c'])
        p1 = os.path.join(d, 'one.xlsx')
        wb.save(p1)
        wb2 = openpyxl.Workbook()
        ws2 = wb2.active
        ws2.append(['№', 'Дата', 'Код МФО', 'Контрагент', 'Валюта'])
        ws2.append([1, '05.02.2025', 1095, 'ООО Ромашка', 'UZS'])
        wb2.save(os.path.join(d, 'two.xlsx'))
        shutil.copy2(p1, os.path.join(d, 'one-copy.xlsx'))

        SHOW_TEXT_SAMPLES = False
        rep = profile([d])
        files = {f['файл']: f for f in rep['файлы']}
        check(
            rep['дубли файлов'] and set(rep['дубли файлов'][0]) == {'one.xlsx', 'one-copy.xlsx'},
            'побайтный дубль файла найден',
        )
        first = next(f for n, f in files.items() if n.startswith('one') and 'дубль' not in f)
        check(
            sum(1 for n in ('one.xlsx', 'one-copy.xlsx') if 'дубль' in files[n]) == 1,
            'из двух одинаковых файлов дублем назван ровно один',
        )
        s1 = first['листы'][0]
        check(
            s1['строка шапки'] == 3, 'шапка под заголовком отчёта найдена в строке 3 (получено %s)' % s1['строка шапки']
        )
        check(s1['формул'] == 1 and s1['объединений'] == 1, 'формула и объединённая ячейка посчитаны')
        check(any(s['видимость'] == 'hidden' for s in first['листы']), 'скрытый лист назван')
        check(
            rep['шапки']['разных'] >= 2 and any('Валюта' in x['лишние'] for x in rep['шапки'].get('расхождения', [])),
            'расхождение шапок: лишняя колонка «Валюта» названа',
        )
        col = rep['колонки']
        check(
            any('ведущие нули' in n for n in col['Код МФО']['замечания']),
            'код числом разной длины — потеря ведущих нулей',
        )
        check(any('даты текстом' in n for n in col['Дата']['замечания']), 'даты текстом найдены')
        check(
            any('смешением' in n for n in col['Контрагент']['замечания']),
            'смешение латиницы и кириллицы в одном слове найдено',
        )
        check(
            any('похожих латинских букв' in n for n in col['Контрагент']['замечания']),
            '«OOO Ромашка» и «ООО Ромашка» — одно название',
        )
        check(any('пробелы по краям' in n for n in col['Контрагент']['замечания']), 'пробелы по краям найдены')
        check(
            any('числа записаны текстом' in n or 'текст и числа' in n for n in col['Сумма']['замечания']),
            'суммы текстом найдены',
        )
        check(any('сквозной номер' in n for n in col['№']['замечания']), 'сквозной номер строки узнан')
        check(rep['повторы строк']['групп'] >= 1, 'повтор строки без сквозного номера найден')
        md = to_md(rep)
        check('Ромашка' not in md and 'Пример' not in md, 'без --samples текстовые значения в отчёт не попадают')
        SHOW_TEXT_SAMPLES = True
        check('Ромашка' in to_md(profile([d])), 'с --samples образцы текстовых значений показываются')
    finally:
        SHOW_TEXT_SAMPLES = False
        shutil.rmtree(d, ignore_errors=True)
    print('FAIL=%d' % len(fails))
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description='Профиль таблиц xlsx перед загрузкой в 1С (только чтение).')
    ap.add_argument('paths', nargs='*')
    ap.add_argument(
        '--samples', action='store_true', help='показывать образцы текстовых значений (только для обезличенных данных)'
    )
    ap.add_argument('--self-test', action='store_true', help='самопроверка на синтетических книгах')
    ap.add_argument('--md')
    ap.add_argument('--json')
    ap.add_argument('--header-row', type=int)
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.paths:
        ap.error('нужен файл или папка')
    global SHOW_TEXT_SAMPLES
    SHOW_TEXT_SAMPLES = a.samples
    try:
        rep = profile(a.paths, a.header_row)
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 2
    md = to_md(rep)
    if a.json:
        with open(a.json, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(rep, f, ensure_ascii=False, indent=1, default=str)
    if a.md:
        with open(a.md, 'w', encoding='utf-8', newline='\n') as f:
            f.write(md)
    if not a.md and not a.json:
        sys.stdout.buffer.write(md.encode('utf-8'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
