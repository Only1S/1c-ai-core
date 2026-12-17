"""Сверяет директиву метода модуля формы с флагами контекста вызываемых общих модулей: EDT такой вызов не ловит.
Код возврата: 0 — расхождений нет, 1 — есть, 2 — ошибка запуска.

  python form-call-context.py <модуль формы .bsl> [...] --config <корень исходников> | --self-test
"""

import argparse
import os
import re
import sys

DIRECTIVES = {
    'наклиенте': 'client',
    'atclient': 'client',
    'насервере': 'server',
    'atserver': 'server',
    'насерверебезконтекста': 'server',
    'atservernocontext': 'server',
    'наклиентенасерверебезконтекста': 'both',
    'atclientatservernocontext': 'both',
}
METHOD = re.compile(
    r'^&(?P<dir>[A-Za-zА-Яа-яЁё]+)[^\n]*\n\s*(?:Асинх\s+|Async\s+)?(?:Процедура|Функция|Procedure|Function)\s+'
    r'(?P<name>[\w]+)\s*\((?P<body>.*?)^\s*(?:КонецПроцедуры|КонецФункции|EndProcedure|EndFunction)\b',
    re.M | re.S | re.I,
)
CALL = re.compile(r'(?<![\w.])(?P<mod>[A-Za-zА-Яа-яЁё_][\w]*)\s*\.\s*[A-Za-zА-Яа-яЁё_]\w*\s*\(')
EDT_FLAGS = ('server', 'clientManagedApplication', 'clientOrdinaryApplication', 'serverCall', 'global')
XML_FLAGS = {
    'Server': 'server',
    'ClientManagedApplication': 'clientManagedApplication',
    'ClientOrdinaryApplication': 'clientOrdinaryApplication',
    'ServerCall': 'serverCall',
    'Global': 'global',
}


def strip_comments_and_strings(text):
    out = []
    for line in text.splitlines():
        line = re.sub(r'"(?:[^"]|"")*"', '""', line)
        i = line.find('//')
        out.append(line if i < 0 else line[:i])
    return '\n'.join(out)


def module_flags(config):
    """{имя общего модуля в нижнем регистре: (имя, множество истинных флагов)}."""
    root = os.path.join(config, 'CommonModules')
    flags = {}
    if not os.path.isdir(root):
        return flags
    for entry in os.listdir(root):
        path = os.path.join(root, entry)
        if os.path.isdir(path) and os.path.isfile(os.path.join(path, entry + '.mdo')):
            with open(os.path.join(path, entry + '.mdo'), encoding='utf-8-sig', errors='replace') as f:
                text = f.read()
            on = {k for k in EDT_FLAGS if re.search(r'<%s>\s*true\s*</%s>' % (k, k), text)}
            flags[entry.lower()] = (entry, on)
        elif entry.lower().endswith('.xml') and os.path.isfile(path):
            name = entry[:-4]
            with open(path, encoding='utf-8-sig', errors='replace') as f:
                text = f.read()
            on = {v for k, v in XML_FLAGS.items() if re.search(r'<%s>\s*true\s*</%s>' % (k, k), text)}
            flags[name.lower()] = (name, on)
    return flags


def check_module(path, flags):
    with open(path, encoding='utf-8-sig', errors='replace') as f:
        raw = f.read()
    code = strip_comments_and_strings(raw)
    found = []
    for m in METHOD.finditer(code):
        ctx = DIRECTIVES.get(m.group('dir').lower())
        if not ctx:
            continue
        line = code.count('\n', 0, m.start()) + 1
        # ветки «#Если Клиент … #Иначе …» разводят вызовы по контекстам — такой метод не судим
        if re.search(r'^\s*#\s*(?:Если|If)\b', m.group('body'), re.M | re.I):
            continue
        seen = set()
        for c in CALL.finditer(m.group('body')):
            key = c.group('mod').lower()
            if key not in flags or key in seen:
                continue
            seen.add(key)
            name, on = flags[key]
            client = bool(on & {'clientManagedApplication', 'clientOrdinaryApplication'})
            server = 'server' in on
            bad = None
            if ctx == 'server' and not server:
                bad = 'серверный метод зовёт клиентский модуль %s (нет флага «Сервер»)' % name
            elif ctx == 'client' and not client and 'serverCall' not in on:
                bad = 'клиентский метод зовёт серверный модуль %s без «Вызов сервера»' % name
            elif ctx == 'both' and not (server and (client or 'serverCall' in on)):
                bad = 'метод &НаКлиентеНаСервереБезКонтекста зовёт модуль %s, который есть не в обоих контекстах' % name
            if bad:
                found.append((path, line, m.group('name'), bad))
    return found


def self_test():
    import shutil
    import tempfile

    fails = []

    def check(cond, what):
        print('[ OK ]' if cond else '[FAIL]', what)
        if not cond:
            fails.append(what)

    d = tempfile.mkdtemp(prefix='fcc-test-')
    try:
        edt = os.path.join(d, 'edt', 'CommonModules')
        for name, body in (
            ('МойКлиент', '<clientManagedApplication>true</clientManagedApplication>'),
            ('МойСервер', '<server>true</server>'),
            ('МойВызовСервера', '<server>true</server>\n<serverCall>true</serverCall>'),
            ('МойКлиентСервер', '<server>true</server>\n<clientManagedApplication>true</clientManagedApplication>'),
        ):
            os.makedirs(os.path.join(edt, name))
            with open(os.path.join(edt, name, name + '.mdo'), 'w', encoding='utf-8') as f:
                f.write('<mdclass:CommonModule>\n%s\n</mdclass:CommonModule>\n' % body)
        xml = os.path.join(d, 'xml', 'CommonModules')
        os.makedirs(xml)
        with open(os.path.join(xml, 'МойКлиент.xml'), 'w', encoding='utf-8') as f:
            f.write(
                '<Properties><Server>false</Server><ClientManagedApplication>true</ClientManagedApplication>'
                '<ServerCall>false</ServerCall></Properties>'
            )
        form = os.path.join(d, 'Module.bsl')
        with open(form, 'w', encoding='utf-8') as f:
            f.write(
                '&НаСервере\nПроцедура А()\n\tКлюч = МойКлиент.Ключ(); // МойСервер.Нет() в комментарии\nКонецПроцедуры\n\n'
                '&НаКлиенте\nПроцедура Б()\n\tМойСервер.Сделать();\n\tМойВызовСервера.Сделать();\n\tМойКлиент.Показать();\nКонецПроцедуры\n\n'
                '&НаКлиентеНаСервереБезКонтекста\nФункция В()\n\tВозврат МойКлиентСервер.Значение() + МойСервер.Значение();\nКонецФункции\n\n'
                '&НаСервере\nПроцедура Г()\n\tС = "МойКлиент.Строка()";\n\tМойСервер.Сделать();\nКонецПроцедуры\n'
            )
        res = {
            (meth, bad.split(' ')[0]) for _, _, meth, bad in check_module(form, module_flags(os.path.join(d, 'edt')))
        }
        msgs = [bad for _, _, _, bad in check_module(form, module_flags(os.path.join(d, 'edt')))]
        check(
            any('МойКлиент' in b and 'серверный метод' in b for b in msgs), 'EDT: клиентский модуль в &НаСервере найден'
        )
        check(
            any('МойСервер' in b and 'без «Вызов сервера»' in b for b in msgs),
            'EDT: серверный модуль без вызова сервера с клиента найден',
        )
        check(not any('МойВызовСервера' in b for b in msgs), 'EDT: модуль с «Вызов сервера» с клиента — законно')
        check(any(meth == 'В' for meth, _ in res), '&НаКлиентеНаСервереБезКонтекста: модуль только серверный — найден')
        check(not any(meth == 'Г' for meth, _ in res), 'вызов в строке и в комментарии не считается')
        xml_msgs = [b for _, _, _, b in check_module(form, module_flags(os.path.join(d, 'xml')))]
        check(
            any('МойКлиент' in b and 'серверный метод' in b for b in xml_msgs),
            'Конфигуратор: клиентский модуль в &НаСервере найден',
        )
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print('FAIL=%d' % len(fails))
    return 1 if fails else 0


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description='Директива метода формы против флагов вызываемых общих модулей.')
    ap.add_argument('modules', nargs='*', help='модули форм .bsl')
    ap.add_argument('--config', default='', help='корень исходников (там CommonModules)')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.modules or not a.config:
        print('Ошибка: нужны модули форм и --config <корень исходников>')
        return 2
    flags = module_flags(a.config)
    if not flags:
        print('Ошибка: в %s нет CommonModules — флаги общих модулей не прочитаны' % a.config)
        return 2
    found = []
    for path in a.modules:
        found += check_module(path, flags)
    for path, line, meth, bad in found:
        print('%s:%d %s — %s' % (path, line, meth, bad))
    print('Итог: %s' % ('расхождений нет' if not found else 'расхождений: %d' % len(found)))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
