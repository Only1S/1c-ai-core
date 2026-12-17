"""Снимок структуры формы EDT (.form) без запущенной EDT: дерево элементов со свойствами, реквизиты с колонками и типами,
параметры, команды, обработчики. Инструмент ядра ones-core (перенесён из инструментов точного порта формы экземпляра,
сбор из проектов 06.12.2026; приём — docs/forms/managed-forms-guide.md «Точный порт формы»).

  python form-dump.py <Form.form>                       — снимок
  python form-dump.py --compare <образец.form> <результат.form>  — различия снимков (порт «точь-в-точь»)
  python form-dump.py --self-test
Код возврата: 0 — снимок снят / различий нет, 1 — различия есть, 2 — ошибка.
"""

import sys
import xml.etree.ElementTree as ET

XSI = '{http://www.w3.org/2001/XMLSchema-instance}type'


def local(tag):
    return tag.split('}')[-1]


def child_text(node, name):
    for c in node:
        if local(c.tag) == name:
            return (c.text or '').strip()
    return ''


def types_of(node):
    """Список типов из вложенного valueType (не заходя в columns)."""
    out = []
    for c in node:
        if local(c.tag) == 'valueType':
            for t in c.iter():
                if local(t.tag) == 'types':
                    out.append((t.text or '').strip())
    return out


def dump_items(node, depth, lines):
    for c in node:
        if local(c.tag) != 'items':
            continue
        kind = c.get(XSI, '').split(':')[-1]
        name = child_text(c, 'name')
        extra = []
        t = child_text(c, 'type')
        if t:
            extra.append('type=' + t)
        for prop in (
            'visible',
            'readOnly',
            'showTitle',
            'titleLocation',
            'width',
            'height',
            'horizontalStretch',
            'verticalStretch',
            'group',
            'pagesRepresentation',
            'representation',
            'changeRowSet',
            'changeRowOrder',
        ):
            v = child_text(c, prop)
            if v:
                extra.append('%s=%s' % (prop, v))
        for cc in c:
            if local(cc.tag) == 'dataPath':
                segs = [child_text(cc, 'segments')]
                for s in cc:
                    if local(s.tag) == 'segments' and (s.text or '').strip() not in segs:
                        segs.append((s.text or '').strip())
                path = '.'.join([x for x in segs if x])
                if path:
                    extra.append('dataPath=' + path)
                break
        cmd = child_text(c, 'commandName')
        if cmd:
            extra.append('command=' + cmd.split('.')[-1])
        for cc in c:
            if local(cc.tag) == 'handlers':
                extra.append('on%s=%s' % (child_text(cc, 'event'), child_text(cc, 'name')))
        lines.append('%s%-16s %-55s %s' % ('  ' * depth, kind, name, ' '.join(extra)))
        dump_items(c, depth + 1, lines)


def snapshot(path):
    tree = ET.parse(path)
    root = tree.getroot()
    lines = []

    lines.append('=== FORM PROPERTIES')
    for prop in (
        'title',
        'windowOpeningMode',
        'autoTitle',
        'autoUrl',
        'enterKeyBehavior',
        'autoSaveDataInSettings',
        'saveDataInSettings',
        'group',
        'childItemsWidth',
        'commandBarLocation',
        'verticalScroll',
        'scalingMode',
        'width',
        'height',
    ):
        v = child_text(root, prop)
        if v:
            lines.append('  %s = %s' % (prop, v))

    lines.append('')
    lines.append('=== ITEMS TREE')
    dump_items(root, 1, lines)

    lines.append('')
    lines.append('=== ATTRIBUTES')
    for a in root:
        if local(a.tag) != 'attributes':
            continue
        name = child_text(a, 'name')
        tp = ','.join(types_of(a))
        flags = []
        for prop in ('main', 'savedData', 'save', 'notDefaultUseAlwaysAttributes'):
            v = child_text(a, prop)
            if v:
                flags.append('%s=%s' % (prop, v))
        lines.append('  %-50s %-45s %s' % (name, tp, ' '.join(flags)))
        for c in a:
            if local(c.tag) != 'columns':
                continue
            cn = child_text(c, 'name')
            ct = ','.join(types_of(c))
            lines.append('      . %-44s %s' % (cn, ct))

    lines.append('')
    lines.append('=== PARAMETERS')
    for p in root:
        if local(p.tag) != 'parameters':
            continue
        lines.append(
            '  %-45s %-40s key=%s'
            % (child_text(p, 'name'), ','.join(types_of(p)), child_text(p, 'keyParameter') or 'false')
        )

    lines.append('')
    lines.append('=== FORM COMMANDS')
    for c in root:
        if local(c.tag) != 'formCommands':
            continue
        action = ''
        for cc in c:
            if local(cc.tag) == 'action':
                action = child_text(cc, 'name')
        lines.append('  %-45s action=%s' % (child_text(c, 'name'), action))

    lines.append('')
    lines.append('=== FORM HANDLERS')
    for h in root:
        if local(h.tag) != 'handlers':
            continue
        lines.append('  %-25s %s' % (child_text(h, 'event'), child_text(h, 'name')))

    return lines


SAMPLE = '''<?xml version="1.0" encoding="UTF-8"?>
<form:Form xmlns:form="http://g5.1c.ru/v8/dt/form" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <items xsi:type="form:FormField">
    <name>Наименование</name>
    <dataPath xsi:type="form:DataPath"><segments>Объект.Наименование</segments></dataPath>
    <visible>true</visible>
    <handlers><event>OnChange</event><name>НаименованиеПриИзменении</name></handlers>
  </items>
  <items xsi:type="form:FormGroup">
    <name>Группа</name>
    <items xsi:type="form:Button"><name>Кнопка</name><commandName>Form.Command.Заполнить</commandName></items>
  </items>
  <attributes><name>Объект</name><valueType><types>CatalogObject.Товары</types></valueType><main>true</main></attributes>
  <formCommands><name>Заполнить</name><action xsi:type="form:FormCommandHandlerContainer"><name>Заполнить</name></action></formCommands>
  <handlers><event>OnCreateAtServer</event><name>ПриСозданииНаСервере</name></handlers>
</form:Form>
'''


def self_test():
    import os
    import tempfile

    fails = []

    def check(cond, what):
        print('[ OK ]' if cond else '[FAIL]', what)
        if not cond:
            fails.append(what)

    d = tempfile.mkdtemp(prefix='form-dump-')
    try:
        a = os.path.join(d, 'a.form')
        b = os.path.join(d, 'b.form')
        with open(a, 'w', encoding='utf-8') as f:
            f.write(SAMPLE)
        with open(b, 'w', encoding='utf-8') as f:
            f.write(
                SAMPLE.replace('CatalogObject.Товары', 'CatalogObject.Номенклатура').replace(
                    '<visible>true</visible>', ''
                )
            )
        snap = '\n'.join(snapshot(a))
        check(
            'dataPath=Объект.Наименование' in snap and 'onOnChange=НаименованиеПриИзменении' in snap,
            'снимок: путь к данным и обработчик элемента',
        )
        check(
            'command=Заполнить' in snap and 'CatalogObject.Товары' in snap and 'ПриСозданииНаСервере' in snap,
            'снимок: команда кнопки, тип основного реквизита, обработчик формы',
        )
        diff = compare(a, b)
        check(
            any('CatalogObject.Номенклатура' in ln for ln in diff) and any('visible=true' in ln for ln in diff),
            'сравнение: чужой тип основного реквизита и пропавшее свойство видны',
        )
        check(not compare(a, a), 'сравнение одинаковых форм — различий нет')
    finally:
        import shutil

        shutil.rmtree(d, ignore_errors=True)
    print('FAIL=%d' % len(fails))
    return 1 if fails else 0


def compare(left, right):
    import difflib

    return [
        ln
        for ln in difflib.unified_diff(snapshot(left), snapshot(right), 'образец', 'результат', lineterm='', n=0)
        if not ln.startswith(('---', '+++', '@@'))
    ]


def main(argv):
    sys.stdout.reconfigure(encoding='utf-8')
    if argv[:1] == ['--self-test']:
        return self_test()
    if argv[:1] == ['--compare'] and len(argv) == 3:
        diff = compare(argv[1], argv[2])
        print('\n'.join(diff) if diff else 'Различий в снимках нет.')
        return 1 if diff else 0
    if len(argv) == 1:
        print('\n'.join(snapshot(argv[0])))
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
