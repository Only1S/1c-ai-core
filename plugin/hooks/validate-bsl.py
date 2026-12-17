"""PostToolUse: автопроверка модуля 1С (.bsl) после правки — анализатор, языковой профиль, бюджет комментариев, гигиена, тесты YAXUnit.

Блокируют (код 2) находки в строках правки, прежние — подсказка; .bsl из Bash видит гейт конца хода; свой сбой — DEGRADED.
"""

import datetime
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter

FALSE_FAMILIES = (
    r'^(QueryToMissingMetadata|UnresolvedMethodCall|MissingCommonModule|UnresolvedField|InvalidCharacterInFile)$'
)
PLATFORM_ABBR = {
    'HTTP',
    'HTTPS',
    'XML',
    'XDTO',
    'JSON',
    'XSD',
    'XSLT',
    'COM',
    'WS',
    'WSDL',
    'SOAP',
    'FTP',
    'FTPS',
    'HTML',
    'XHTML',
    'URI',
    'URL',
    'UUID',
    'GUID',
    'OLE',
    'ZIP',
    'SMTP',
    'POP3',
    'IMAP',
    'TCP',
    'UDP',
    'SSL',
    'TLS',
    'OPENSSL',
    'CSV',
    'DBF',
    'BOM',
    'ODATA',
    'SQL',
    'DOM',
    'SAX',
    'CDATA',
    'DTD',
    'ASCII',
    'UTF8',
    'ANSI',
    'BASE64',
    'MD5',
    'SHA1',
    'SHA256',
    'PDF',
    'EDT',
    # сокращения из контекста платформы 8.3.27 и 8.5.1: типы, глобальные имена, члены типов
    'ACTIVEDOCUMENT',
    'ACTIVEX',
    'BLUETOOTH',
    'BMP',
    'BYTEORDERMARK',
    'CDATADOM',
    'DOMXPATH',
    'FASTINFOSET',
    'HEX',
    'IP',
    'LINUX',
    'MAC',
    'MACOS',
    'MIME',
    'MMS',
    'NDEF',
    'NFC',
    'NSS',
    'OEM',
    'OPENID',
    'OPENIDCONNECT',
    'QR',
    'S3',
    'SMS',
    'SSLIMAP',
    'SSLPOP3',
    'SSLSMTP',
    'WEB',
    'WEBSOCKET',
    'WIFI',
    'WINDOWS',
    'XBASE',
    'XPATH',
    'XPATHXS',
    'XS',
    'XSL',
}
# Имена платформы, чей латинский кусок — обычное слово или короткая метка: целым именем, иначе пройдёт ИмяSource.
# Буква «c» в двух именах ОформлениеВо…клицательныйЗнак — латинская, так они записаны в самой платформе.
PLATFORM_NAMES = {
    x.upper()
    for x in (
        'AppletТеги',
        'AreaТеги',
        'EmbedТеги',
        'FrameТеги',
        'IframeТеги',
        'JavaScriptТеги',
        'LinkТеги',
        'NoembedТеги',
        'ObjectТеги',
        'SourceТеги',
        'StyleТеги',
        'ImportАтрибуты',
        'W3IncludeАтрибуты',
        'ПоведениеКлавишиEnter',
        'ПриНажатииEnter',
        'ТипПоведенияКлавишиEnter',
        'ИгнорироватьЗначенияNULL',
        'PushУведомления',
        'ПсевдоцилиндрическаяПроекцияПутнинаP2',
        'ПсевдоцилиндрическаяПроекцияПутнинаP5',
        'ОформлениеВоcклицательныйЗнак',
        'ОформлениеЗнакВоcклицательныйЗнак',
        'КаноническийXML1_1',
        'КаноническийXML1_1СКомментариями',
    )
}
CYR = 'Ѐ-ӿ'
HERE = os.path.dirname(os.path.abspath(__file__))
INSERT_MARKER = r'^\s*//\s*(<--|-->|\+\+|--)'
UNCHECKED = ' — не считай модуль проверенным: проверь его validate_module и скажи владельцу'
# Хук ограничен 60 с (hooks.json): прогон по правке, текст до правки или образец часового — все в одном сроке от начала main
ANALYZER_BUDGET = 52
DEADLINE = None


def err(text):
    sys.stderr.buffer.write((text + '\n').encode('utf-8'))
    sys.stderr.flush()


SYSTEM, CONTEXT = [], []  # сообщения копятся и выводятся одним JSON в конце: два объекта подряд Claude Code не разберёт


def degraded(text, model=False):
    """Пропуск без проверки — видимо (systemMessage при коде 0), а не только в отладочный журнал; model — и модели."""
    SYSTEM.append(text)
    if model:
        CONTEXT.append(text + UNCHECKED)


def emit(code):
    """При коде 2 до модели доходит только stderr — туда же и накопленное; при коде 0 — один JSON."""
    if code == 2:
        # пометка, ушедшая и модели (degraded model=True), печатается один раз — с хвостом UNCHECKED
        for text in [s for s in SYSTEM if s + UNCHECKED not in CONTEXT] + CONTEXT:
            err(text)
        return
    out = {}
    if SYSTEM:
        out['systemMessage'] = ' | '.join(SYSTEM)
    if CONTEXT:
        out['hookSpecificOutput'] = {'hookEventName': 'PostToolUse', 'additionalContext': ' | '.join(CONTEXT)}
    if out:
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode('utf-8'))
        sys.stdout.flush()


def plugin_data():
    """Папка данных плагина: из переменной плагина, иначе стандартная в профиле пользователя (мастер ядра работает без плагина)."""
    return os.environ.get('CLAUDE_PLUGIN_DATA') or os.path.join(
        os.path.expanduser('~'), '.claude', 'plugins', 'data', 'ones-core-ones-core'
    )


def analyzer_path(root):
    p = os.path.join(plugin_data(), 'bin', 'bsl-analyzer', 'bsl-analyzer.exe')
    if os.path.isfile(p):
        return p
    return os.path.join(root or '', 'tools', 'bsl-analyzer.exe')


def source_roots(root):
    """Исходники проекта: все ONEC_PROJECT_SRC*, configSrc и src расширений реестра баз. Корень проекта сюда не входит."""
    roots = [
        v.strip().strip('"')
        for k, v in sorted(os.environ.items())
        if k.upper().startswith('ONEC_PROJECT_SRC') and v.strip()
    ]
    try:
        with open(os.path.join(root or '', '.v8-project.json'), encoding='utf-8-sig') as f:
            dbs = (json.load(f) or {}).get('databases') or []
        for db in [dbs] if isinstance(dbs, dict) else dbs:
            for p in [db.get('configSrc')] + [e.get('src') for e in db.get('extensions') or [] if isinstance(e, dict)]:
                if isinstance(p, str) and p:
                    roots.append(p if os.path.isabs(p) else os.path.join(root, p))
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return roots


def resolve_module_path(j, root):
    """edt-mcp write_module_source даёт modulePath относительно src проекта: ищем свежую запись (до 120 с)."""
    mp = (j.get('tool_input') or {}).get('modulePath')
    if not mp:
        return None
    best, best_time = None, None
    seen = set()
    for r in source_roots(root):
        if r in seen:
            continue
        seen.add(r)
        cand = os.path.join(r, mp.replace('/', os.sep))
        if os.path.isfile(cand):
            tm = os.path.getmtime(cand)
            if best_time is None or tm > best_time:
                best, best_time = cand, tm
    if best and (datetime.datetime.now().timestamp() - best_time) < 120:
        return best
    return None


def not_working_config(f, root, j):
    """Отбор гейта конца хода (stop-guard): служебная зона или временная папка вне проекта — не рабочая конфигурация."""
    n = f.replace('\\', '/').strip().strip('"').lower()
    r = root.replace('\\', '/').lower().rstrip('/')
    inside = bool(r) and n.startswith(r + '/')
    tmp = {tempfile.gettempdir(), os.path.realpath(tempfile.gettempdir())}
    in_tmp = (
        any(n.startswith(t.replace('\\', '/').lower().rstrip('/') + '/') for t in tmp) or '/appdata/local/temp/' in n
    )
    if in_tmp and not inside:
        return True
    try:
        spec = importlib.util.spec_from_file_location('guard_skills', os.path.join(HERE, 'guard-skills.py'))
        gs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gs)
        return bool(gs.exempt(n, j))
    except Exception:
        return False


def outside_src(f, root, j):
    """edit-project-sources-directly: модуль правится вне исходников проекта — подсказка, не отказ; без ONEC_PROJECT_SRC — молчит."""
    src = (os.environ.get('ONEC_PROJECT_SRC') or '').strip().strip('"').rstrip('\\/')
    if not src or not_working_config(f, root, j):
        return
    n = f.replace('\\', '/').lower()
    if any(n.startswith(s.replace('\\', '/').lower().rstrip('/') + '/') for s in source_roots(root)):
        return
    CONTEXT.append(
        'правка %s — вне исходников проекта (ONEC_PROJECT_SRC=%s): по правилу edit-project-sources-directly код и '
        'метаданные правятся прямо в исходниках проекта. Намеренно (вторая выгрузка, внешняя обработка, копия для '
        'сравнения) — скажи об этом в ответе; нет — перенеси правку в исходники' % (f, src)
    )


def arm_gate(j, root, f):
    """Отметить правку в logs/gate-state.json (режим наблюдения; любая ошибка — молча)."""
    try:
        if not root or not_working_config(f, root, j):
            return
        sid = str(j.get('session_id') or '') or 'nosession'
        # CC_GATE_STATE_DIR — для самопроверки: тестовые правки не взводят гейт в настоящем logs/
        gs_dir = os.environ.get('CC_GATE_STATE_DIR') or os.path.join(root, 'logs')
        os.makedirs(gs_dir, exist_ok=True)
        gs_path = os.path.join(gs_dir, 'gate-state.json')
        state = {}
        if os.path.isfile(gs_path):
            try:
                with open(gs_path, encoding='utf-8-sig') as fh:
                    loaded = json.load(fh)
                state = {k: (v if isinstance(v, list) else [v]) for k, v in loaded.items()}
            except (OSError, ValueError, AttributeError):
                state = {}
        armed = list(state.get(sid, []))
        if f.lower().startswith(root.lower()):
            rel = f[len(root) :].lstrip('\\/')
        elif os.path.isabs(f):
            rel = f.replace('\\', '/')  # вне проекта — полный путь: по одному имени файла не понять, что взвело
        else:
            rel = f
        if rel not in armed:
            armed.append(rel)
        state[sid] = [a for a in armed if a]
        with open(gs_path, 'w', encoding='utf-8', newline='\n') as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass


def project_config(d):
    """Настройки анализатора проекта: ближайший сверху файл, имена — в порядке поставщика; None — нет."""
    while True:
        for name in ('bsl-analyzer.toml', '.bsl-analyzer.json', '.bsl-language-server.json'):
            if os.path.isfile(os.path.join(d, name)):
                return os.path.join(d, name)
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def run_analyzer(exe, f, text=None):
    """Ошибки и предупреждения файла без семейств ложных срабатываний; text — анализ копии с этим текстом; None — отчёта нет."""
    d = os.path.dirname(f)
    tmp = os.path.join(tempfile.gettempdir(), 'bslhook_%d' % os.getpid())
    shutil.rmtree(tmp, ignore_errors=True)
    src, cfg, changed, mini = d, [], os.path.basename(f), False
    try:
        # модуль формы EDT (Form.form рядом): модуль формы движок узнаёт только по пути Forms/<Ф>/Ext/Form/Module.bsl
        edt_form = os.path.basename(f).lower() == 'module.bsl' and os.path.isfile(os.path.join(d, 'Form.form'))
        obj = object_module(f)
        if obj and obj[0] == 'xml' and os.path.basename(f).lower() == 'objectmodule.bsl':
            # копия описания <Вид>/<Имя>.xml рядом — движок видит свои реквизиты (у набора записей она прячет настоящие переменные)
            # Configuration.xml не копируется: с ним — ложные UnresolvedMetadataPath на чужие объекты
            try:
                mod = os.path.join(tmp, 'src', obj[1], obj[2], 'Ext', os.path.basename(f))
                os.makedirs(os.path.dirname(mod))
                shutil.copyfile(obj[3], os.path.join(tmp, 'src', obj[1], obj[2] + '.xml'))
                if text is None:
                    shutil.copyfile(f, mod)
                else:
                    with open(f, 'rb') as fh:
                        bom = fh.read(3) == b'\xef\xbb\xbf' and not text.startswith('\ufeff')
                    with open(mod, 'wb') as fh:
                        fh.write((b'\xef\xbb\xbf' if bom else b'') + text.encode('utf-8'))
                mini = os.path.isfile(mod)  # несуществующий путь в --changed-files движок молча считает чистым
            except OSError:
                mini = False  # описание не читается — прежняя раскладка, а не сбой всего хука
            if mini:
                src, changed = os.path.join(tmp, 'src'), '/'.join((obj[1], obj[2], 'Ext', os.path.basename(f)))
                conf = project_config(d)
                cfg = ['-c', conf] if conf else []
            else:
                shutil.rmtree(os.path.join(tmp, 'src'), ignore_errors=True)
        if mini:
            pass
        elif edt_form or text is not None:
            # копия — под теми же последними папками пути (по ним движок узнаёт вид модуля), Form.xml формы — уровнем выше
            parts = (
                ['Forms', 'F', 'Ext', 'Form']
                if edt_form
                else [p for p in re.split(r'[\\/]', os.path.splitdrive(d)[1]) if p][-4:]
            )
            src = os.path.join(tmp, 'src', *parts)
            os.makedirs(src)
            if text is None:
                shutil.copyfile(f, os.path.join(src, os.path.basename(f)))
            else:
                with open(f, 'rb') as fh:
                    bom = fh.read(3) == b'\xef\xbb\xbf' and not text.startswith('\ufeff')
                with open(os.path.join(src, os.path.basename(f)), 'wb') as fh:
                    fh.write((b'\xef\xbb\xbf' if bom else b'') + text.encode('utf-8'))
            form_xml = os.path.join(os.path.dirname(d), 'Form.xml')
            if not edt_form and os.path.isfile(form_xml):
                shutil.copyfile(form_xml, os.path.join(os.path.dirname(src), 'Form.xml'))
            conf = project_config(d)
            cfg = ['-c', conf] if conf else []  # копия во временной папке иначе теряет настройки проекта
        left = 55 if DEADLINE is None else max(1, min(55, DEADLINE - time.time()))
        # --changed-files — путь ОТНОСИТЕЛЬНО -s: с абсолютным анализатор молча находит 0 замечаний
        subprocess.run(
            [exe, 'analyze', '--incremental', '-s', src, '--changed-files', changed, '-r', 'sarif', '-o', tmp, '-q']
            + cfg,
            capture_output=True,
            timeout=left,
        )
        rep = os.path.join(tmp, 'bsl-analyzer.sarif')
        if not os.path.isfile(rep):
            return None
        try:
            with open(rep, encoding='utf-8-sig') as fh:
                s = json.load(fh)
        except (OSError, ValueError):
            return None
    except subprocess.TimeoutExpired:
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    leaf = re.escape(os.path.basename(f))
    results = ((s.get('runs') or [{}])[0].get('results')) or []
    errs = []
    for r in results:
        try:
            uri = r['locations'][0]['physicalLocation']['artifactLocation']['uri']
        except (KeyError, IndexError, TypeError):
            uri = ''
        if (
            r.get('level') in ('error', 'warning')
            and not re.search(FALSE_FAMILIES, str(r.get('ruleId') or ''), re.I)
            and re.search(leaf, uri, re.I)
            and not (mini and r.get('ruleId') in METADATA_ONLY)
        ):
            errs.append(r)
    errs, dropped = drop_edt_form_false(f, errs, text)
    if dropped and text is None:
        CONTEXT.append(
            'bsl-analyzer: снято %d находок Unused* по Form.form — обработчики и реквизиты формы EDT, привязку которых '
            'движок не читает (Only1S/1c-ai-core#5)' % dropped
        )
    errs, dropped = drop_object_false(f, errs, text)
    if dropped and text is None:
        CONTEXT.append(
            'bsl-analyzer: снято %d находок Unused* по описанию объекта — свои реквизиты и стандартные свойства, которых '
            'движок без модели конфигурации не знает (C9-4)' % dropped
        )
    return errs


METHOD = re.compile(r'^\s*(?:Асинх\s+|Async\s+)?(?:Процедура|Функция|Procedure|Function)\s+(\w+)\s*\(', re.I)


def bom_first_line(f, text=None):
    """1 — движок считает BOM колонкой строки 1: у файла с BOM колонки находок строки 1 сдвинуты на 1."""
    if text is not None and text.startswith('\ufeff'):
        return 1
    try:
        with open(f, 'rb') as fh:
            return 1 if fh.read(3) == b'\xef\xbb\xbf' else 0
    except OSError:
        return 0


def found_name(e, lines, bom):
    """(строка, имя под находкой в нижнем регистре) по startColumn/endColumn; не разобрано — (0, '')."""
    try:
        r = e['locations'][0]['physicalLocation']['region']
        n = int(r['startLine'])
        shift = bom if n == 1 else 0
        return n, lines[n - 1][int(r['startColumn']) - 1 - shift : int(r['endColumn']) - 1 - shift].strip().lower()
    except (KeyError, IndexError, TypeError, ValueError):
        return 0, ''


def drop_edt_form_false(f, errs, text=None):
    """Модуль формы EDT: снять Unused* по обработчикам и реквизитам из Form.form, который движок не читает; (оставшиеся, снято)."""
    form = os.path.join(os.path.dirname(f), 'Form.form')
    if not errs or os.path.basename(f).lower() != 'module.bsl' or not os.path.isfile(form):
        return errs, 0
    import xml.etree.ElementTree as ET  # здесь, а не в начале: разбор нужен только модулю формы EDT

    try:
        root = ET.parse(form).getroot()
    except (OSError, ET.ParseError):
        return errs, 0
    handlers = {
        (e.findtext('name') or '').strip().lower() for tag in ('handlers', 'handler') for e in root.iter(tag)
    } - {''}
    attrs = {(e.findtext('name') or '').strip().lower() for e in root.findall('attributes')} - {''}
    bom = bom_first_line(f, text)
    if text is None:
        with open(f, encoding='utf-8-sig') as fh:
            text = fh.read()
    lines = text.lstrip('\ufeff').split('\n')

    def ident(e):
        return found_name(e, lines, bom)[1]

    def owner(n):
        for k in range(min(n, len(lines)) - 1, -1, -1):
            mt = METHOD.match(lines[k])
            if mt:
                return mt.group(1).lower()
        return ''

    keep = [
        e
        for e in errs
        if not (
            (e.get('ruleId') == 'UnusedLocalMethod' and ident(e) in handlers)
            or (e.get('ruleId') in ('UnusedLocalVariable', 'UninitializedLocalVariable') and ident(e) in attrs)
            or (e.get('ruleId') == 'UnusedParameters' and owner(error_line(e)) in handlers)
        )
    ]
    return keep, len(errs) - len(keep)


# без модели конфигурации движок считает присваивание реквизиту или стандартному свойству голым именем неиспользуемой переменной
# свойства только для чтения в STD_PROPS не входят: голое присваивание им — настоящая ошибка
OBJECT_MODULES = ('objectmodule.bsl', 'recordsetmodule.bsl', 'valuemanagermodule.bsl', 'managermodule.bsl')
STD_PROPS = {
    ('catalogs', 'objectmodule.bsl'): (
        'Владелец Owner ИмяПредопределенныхДанных PredefinedDataName Код Code Наименование Description '
        'ПометкаУдаления DeletionMark Родитель Parent'
    ),
    ('documents', 'objectmodule.bsl'): 'Дата Date Номер Number ПометкаУдаления DeletionMark Проведен Posted',
    ('chartsofcharacteristictypes', 'objectmodule.bsl'): (
        'ИмяПредопределенныхДанных PredefinedDataName Код Code Наименование Description ПометкаУдаления '
        'DeletionMark Родитель Parent ТипЗначения ValueType'
    ),
    ('chartsofaccounts', 'objectmodule.bsl'): (
        'Вид Type Забалансовый OffBalance ИмяПредопределенныхДанных PredefinedDataName Код Code '
        'Наименование Description ПометкаУдаления DeletionMark Порядок Order Родитель Parent'
    ),
    ('chartsofcalculationtypes', 'objectmodule.bsl'): (
        'ИмяПредопределенныхДанных PredefinedDataName Код Code Наименование Description '
        'ПериодДействияБазовый ActionPeriodIsBasic ПометкаУдаления DeletionMark'
    ),
    ('exchangeplans', 'objectmodule.bsl'): (
        'Код Code Наименование Description НомерОтправленного SentNo НомерПринятого ReceivedNo '
        'ПометкаУдаления DeletionMark ЭтотУзел ThisNode'
    ),
    ('businessprocesses', 'objectmodule.bsl'): (
        'ВедущаяЗадача HeadTask Дата Date Завершен Completed Номер Number ПометкаУдаления DeletionMark '
        'Стартован Started'
    ),
    ('tasks', 'objectmodule.bsl'): (
        'БизнесПроцесс BusinessProcess Выполнена Executed Дата Date Наименование Description Номер Number '
        'ПометкаУдаления DeletionMark ТочкаМаршрута RoutePoint'
    ),
    ('dataprocessors', 'objectmodule.bsl'): '',
    ('reports', 'objectmodule.bsl'): 'СхемаКомпоновкиДанных DataCompositionSchema',
    ('informationregisters', 'recordsetmodule.bsl'): 'Записывать Write РасширенныеРежимыЗамещения ExtendedReplaceMode',
    ('accumulationregisters', 'recordsetmodule.bsl'): (
        'БлокироватьДляИзменения LockForUpdate Записывать Write РасширенныеРежимыЗамещения ExtendedReplaceMode'
    ),
    ('accountingregisters', 'recordsetmodule.bsl'): 'БлокироватьДляИзменения LockForUpdate Записывать Write',
    ('calculationregisters', 'recordsetmodule.bsl'): 'Записывать Write',
    ('constants', 'valuemanagermodule.bsl'): 'Значение Value',
}
# свои реквизиты из описания объекта, которые модуль объекта видит голым именем: элементы .mdo верхнего уровня и ChildObjects .xml
OWN_MDO = ('attributes', 'tabularSections', 'accountingFlags', 'addressingAttributes')
OWN_XML = ('Attribute', 'TabularSection', 'AccountingFlag', 'AddressingAttribute')
# замечания движка к именам метаданных из копии описания объекта: о метаданных, а не о правленом коде
METADATA_ONLY = ('ForbiddenMetadataName', 'SameMetadataObjectAndChildNames')
# обработчики, которые движок без модели не узнаёт: UnusedParameters по ним ложные
OBJECT_HANDLERS = {('reports', 'objectmodule.bsl'): ('прикомпоновкерезультата', 'oncomposeresult')}
END_METHOD = re.compile(r'^\s*(?:КонецПроцедуры|КонецФункции|EndProcedure|EndFunction)\b', re.I)
VAR_LINE = re.compile(r'^\s*(?:Перем|Var)\s+([^;]*)', re.I)


def object_module(f):
    """Модуль объекта рядом со своим описанием (.xml Конфигуратора или .mdo EDT): ('xml'|'edt', вид, имя, путь описания) или None."""
    if os.path.basename(f).lower() not in OBJECT_MODULES:
        return None
    d = os.path.dirname(f)
    if os.path.basename(d).lower() == 'ext':
        obj = os.path.dirname(d)
        desc = os.path.join(os.path.dirname(obj), os.path.basename(obj) + '.xml')
        if os.path.isfile(desc):
            return 'xml', os.path.basename(os.path.dirname(obj)), os.path.basename(obj), desc
    desc = os.path.join(d, os.path.basename(d) + '.mdo')  # объект EDT, в том числе с именем «Ext»
    if not os.path.isfile(desc):
        return None
    return 'edt', os.path.basename(os.path.dirname(d)), os.path.basename(d), desc


def own_names(fmt, desc):
    """Имена своих реквизитов и табличных частей из описания объекта; описание не разобрано — None (ничего не снимать)."""
    import xml.etree.ElementTree as ET  # здесь, а не в начале: разбор нужен только модулям объектов

    try:
        root = ET.parse(desc).getroot()
    except (OSError, ET.ParseError):
        return None
    if fmt == 'edt':
        return {(e.findtext('name') or '').strip().lower() for e in root if e.tag in OWN_MDO} - {''}

    def local(e):
        return e.tag.rsplit('}', 1)[-1]

    obj = next(
        iter(root), None
    )  # <Catalog>, <Document>… — сам объект; колонки его ТЧ лежат глубже и в контекст не входят
    kids = next((c for c in obj if local(c) == 'ChildObjects'), None) if obj is not None else None
    return {
        (p.text or '').strip().lower()
        for e in (kids if kids is not None else ())
        if local(e) in OWN_XML
        for props in e
        if local(props) == 'Properties'
        for p in props
        if local(p) == 'Name'
    } - {''}


def drop_object_false(f, errs, text=None):
    """Модуль объекта, набора записей, менеджера значения: снять ложные Unused*/Uninitialized* по реквизитам и свойствам вида."""
    obj = object_module(f) if errs else None
    key = (obj[1].lower(), os.path.basename(f).lower()) if obj else None
    if key not in STD_PROPS:
        return errs, 0
    own = own_names(obj[0], obj[3]) if key[1] == 'objectmodule.bsl' else set()
    if own is None:
        return errs, 0
    names = own | {x.lower() for x in STD_PROPS[key].split()}
    bom = bom_first_line(f, text)
    if text is None:
        with open(f, encoding='utf-8-sig') as fh:
            text = fh.read()
    lines = text.lstrip('\ufeff').split('\n')
    spans, start = [], None
    for i, ln in enumerate(lines, 1):
        mt = METHOD.match(ln)
        if start is None and mt:
            start = (i, mt.group(1).lower())
        elif start is not None and END_METHOD.match(ln):
            spans.append((start[0], i, start[1]))
            start = None

    def declared(rng):
        """Имена из «Перем … ;» в строках rng, объявление может идти на нескольких строках."""
        out, buf = set(), None
        for i in rng:
            ln = lines[i - 1].split('//', 1)[0]
            if buf is None:
                m = VAR_LINE.match(ln)
                if not m:
                    continue
                buf = ln[m.start(1) :]
            else:
                buf += ' ' + ln
            if ';' in buf:
                out |= {
                    re.sub(r'\s+(Экспорт|Export)\s*$', '', x.strip(), flags=re.I).lower()
                    for x in buf.split(';', 1)[0].split(',')
                }
                buf = None
        return out

    inside = {i for s, e, _ in spans for i in range(s, e + 1)}
    module_vars = declared(i for i in range(1, len(lines) + 1) if i not in inside)
    handlers = OBJECT_HANDLERS.get(key, ())
    keep = []
    for e in errs:
        rule = e.get('ruleId')
        line = error_line(e)
        span = next(((s, en, n) for s, en, n in spans if s <= line <= en), None)
        if rule in ('UnusedLocalVariable', 'UninitializedLocalVariable'):
            nm = found_name(e, lines, bom)[1]
            in_method = nm in declared(range(span[0], span[1] + 1)) if span else False
            if (
                nm
                and not in_method
                and (
                    nm in names and nm not in module_vars or rule == 'UninitializedLocalVariable' and nm in module_vars
                )
            ):
                continue
        if rule == 'UnusedParameters' and span and span[2] in handlers:
            continue
        keep.append(e)
    return keep, len(errs) - len(keep)


# часовой: «замечаний нет» верно, только если анализатор находит ошибку образца; провал не помнится — проверит следующая правка
SENTINEL_TEXT = 'Процедура ЧасовойАнализатора() Экспорт\n\tЕсли Тогда\nКонецПроцедуры\n'
SENTINEL_TTL = 6 * 3600


def analyzer_alive(exe, state_dir, sid):
    """True — анализатор нашёл ошибку образца (или нашёл её раньше в этой сессии), False — молчит."""
    try:
        st = os.stat(exe)
        # размер и время движка меняет смена версии, mtime хука — правка вызова анализатора посреди сессии
        key = '%s|%d|%d|%d' % (sid, st.st_size, int(st.st_mtime), int(os.path.getmtime(__file__)))
    except OSError:
        key = ''
    path = os.path.join(state_dir, 'analyzer-sentinel.json')
    try:
        with open(path, encoding='utf-8-sig') as fh:
            saved = json.load(fh)
        if (
            key
            and saved.get('key') == key
            and saved.get('ok')
            and time.time() - float(saved.get('ts') or 0) < SENTINEL_TTL
        ):
            return True
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    d = tempfile.mkdtemp(prefix='bslsentinel_')
    try:
        sample = os.path.join(d, 'Module.bsl')
        with open(sample, 'wb') as fh:
            fh.write(b'\xef\xbb\xbf' + SENTINEL_TEXT.encode('utf-8'))
        ok = bool(run_analyzer(exe, sample))
    finally:
        shutil.rmtree(d, ignore_errors=True)
    if ok and key:
        try:
            os.makedirs(state_dir, exist_ok=True)
            with open(path, 'w', encoding='utf-8', newline='\n') as fh:
                json.dump({'key': key, 'ok': True, 'ts': time.time()}, fh, ensure_ascii=False)
        except OSError:
            pass
    return ok


def error_line(e):
    try:
        return int(e['locations'][0]['physicalLocation']['region']['startLine'])
    except (KeyError, IndexError, TypeError, ValueError):
        return 0


class _Nothing(frozenset):
    """Правка ничего не записала: кусок правки без строк «+» (только удаление), Write без изменений, удаление через EDT."""


NOTHING = _Nothing()


def written_lines(j, f):
    """Номера строк, записанных правкой: None — файл новый, NOTHING — ничего не записала, пустое множество — неизвестно."""
    resp = j.get('tool_response')
    if isinstance(resp, dict):
        if resp.get('type') == 'create':
            return None
        patch = resp.get('structuredPatch')
        if resp.get('type') == 'update' and patch == []:
            return NOTHING  # Write того же содержимого: кусков нет, а не «весь файл»
        if isinstance(patch, list) and patch:
            added = set()
            for hunk in patch:
                n = int((hunk or {}).get('newStart') or 1)
                for line in (hunk or {}).get('lines') or []:
                    if line.startswith('+'):
                        added.add(n)
                        n += 1
                    elif not line.startswith(('-', '\\')):
                        n += 1
            return added or NOTHING  # без «+» правка ничего не записала, а не «определить нельзя»
    ti = j.get('tool_input') or {}
    # запись EDT (write_module_source): source — как new_string, кроме mode=replace (весь модуль); searchReplace — режим по умолчанию
    if (
        ti.get('oldSource')
        and not str(ti.get('source') or '').strip()
        and (ti.get('mode') or 'searchReplace') == 'searchReplace'
    ):
        return NOTHING
    # файл читается в текстовом режиме (CRLF → LF): source с CRLF иначе не нашёлся бы и судился бы весь файл
    new = str(ti.get('new_string') or (ti.get('source') if ti.get('mode') != 'replace' else '') or '').replace(
        '\r\n', '\n'
    )
    if new.strip():
        with open(f, encoding='utf-8-sig') as fh:
            text = fh.read()
        at = text.find(new)
        if at >= 0:
            first = text.count('\n', 0, at) + 1
            return set(range(first, first + new.count('\n') + 1))
    return set()


def replaced_text(j):
    """Текст, который правка заменила: снятые строки кусков правки, old_string и oldSource записи EDT."""
    resp = j.get('tool_response') if isinstance(j.get('tool_response'), dict) else {}
    gone = [
        ln[1:]
        for hunk in resp.get('structuredPatch') or []
        for ln in (hunk or {}).get('lines') or []
        if ln.startswith('-')
    ]
    ti = j.get('tool_input') or {}
    return '\n'.join(gone + [str(ti.get('old_string') or ''), str(ti.get('oldSource') or '')])


def before_text(j, f):
    """Текст модуля до правки: originalFile ответа инструмента, иначе обратное наложение кусков правки; None — не восстановить."""
    resp = j.get('tool_response')
    if not isinstance(resp, dict) or resp.get('type') == 'create':
        return None
    if isinstance(resp.get('originalFile'), str):
        return resp['originalFile']
    patch = resp.get('structuredPatch')
    if not isinstance(patch, list):
        return None
    with open(f, encoding='utf-8-sig') as fh:
        lines = fh.read().split('\n')
    # с конца файла: куски выше не сдвигаются; newLines=0 — строки «до» встают перед строкой newStart
    for hunk in sorted(
        (h for h in patch if isinstance(h, dict)), key=lambda h: int(h.get('newStart') or 1), reverse=True
    ):
        at = max(int(hunk.get('newStart') or 1) - 1, 0)
        lines[at : at + int(hunk.get('newLines') or 0)] = [
            ln[1:].rstrip('\r') for ln in hunk.get('lines') or [] if ln.startswith((' ', '-'))
        ]
    return '\n'.join(lines)


TEST_CHECKS = re.compile(r'ОжидаетЧто|Добавить\w*Тест\s*\(')
TEST_SKIP = re.compile(r'ЮТест\.Пропустить\s*\(')


def weakened_test(j, f):
    """Модуль YAXUnit: правка сняла утверждения или регистрацию тестов либо добавила ЮТест.Пропустить."""
    with open(f, encoding='utf-8-sig') as fh:
        if 'ИсполняемыеСценарии' not in fh.read():
            return False
    resp = j.get('tool_response') if isinstance(j.get('tool_response'), dict) else {}
    patch = resp.get('structuredPatch')
    if isinstance(patch, list) and patch:
        lines = [ln for hunk in patch for ln in (hunk or {}).get('lines') or []]
        gone, put = (
            '\n'.join(ln[1:] for ln in lines if ln.startswith('-')),
            '\n'.join(ln[1:] for ln in lines if ln.startswith('+')),
        )
    else:
        ti = j.get('tool_input') or {}
        gone, put = str(ti.get('old_string') or ''), str(ti.get('new_string') or '')
    return len(TEST_CHECKS.findall(gone)) > len(TEST_CHECKS.findall(put)) or len(TEST_SKIP.findall(put)) > len(
        TEST_SKIP.findall(gone)
    )


def comment_budget(j, f):
    """Нарушения бюджета комментариев в строках, записанных правкой; описание метода — своё, если правка задела шапку."""
    mine = written_lines(j, f)
    # строки правки неизвестны (запись EDT целиком, mode=replace) — не проверяется: своё от поставщика не отличить
    if mine is not None and not mine:
        return []
    tool_path = os.path.join(HERE, '..', 'tools', '1c', 'bsl-comment-audit.py')
    if not os.path.isfile(tool_path):
        degraded('validate-bsl: DEGRADED — нет tools/1c/bsl-comment-audit.py, бюджет комментариев НЕ проверен')
        return []
    spec = importlib.util.spec_from_file_location('bsl_comment_audit', tool_path)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    with open(f, encoding='utf-8-sig') as fh:
        lines = fh.read().split('\n')
    found = []
    before = replaced_text(j)
    for number, kind, detail in tool.audit(f):
        if kind == 'комментарий в теле метода':
            # хвостовой комментарий, бывший до правки, записала не она: иначе правка кода получала бы отказ за чужое пояснение
            if re.match(INSERT_MARKER, detail) or (
                detail in before and not lines[number - 1].lstrip().startswith('//')
            ):
                continue
            span = {number}
        else:
            span = set(range(tool.header_range(lines, number - 1) + 1, number))
        if mine is None or span & mine:
            found.append('строка %d: %s (%s)' % (number, kind, detail))
    return found


SUPPRESS = re.compile(
    r'//\s*(@skip-check\b[^\r\n]*|@skip-warning\b[^\r\n]*|BSLLS(?::\w+)?-off\b|(?:ACC|CAC|APK|АПК):\s*\d+[^\r\n]*)',
    re.I,
)


def new_suppressions(j, f):
    """Директивы подавления диагностики, записанные этой правкой: [(строка, директива)]; перенос прежней не считается."""
    mine = written_lines(j, f)
    if mine is not None and not mine:
        return []
    with open(f, encoding='utf-8-sig') as fh:
        lines = fh.read().split('\n')
    before = replaced_text(j)
    found = []
    for number, line in enumerate(lines, 1):
        if mine is not None and number not in mine:
            continue
        mt = SUPPRESS.search(line)
        if mt and mt.group(1).strip() not in before:
            found.append((number, mt.group(1).strip()))
    return found


# гигиена файла: управляющие и невидимые символы, тире вместо минуса в коде вне строк и комментариев
CONTROL = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]')
DASHES = re.compile('[\u2013\u2014\u2212]')


def blank_strings_and_comments(src):
    """Строковые литералы (с продолжением «|») и комментарии — пробелами; переводы строк внутри сохраняются."""
    return re.sub(r'"(?:[^"]|"")*"|//[^\r\n]*', lambda x: re.sub(r'[^\r\n]', ' ', x.group(0)), src)


def head_had_bom(f):
    """У версии файла в HEAD его git-репозитория был BOM; None — файла в HEAD нет или git недоступен."""
    try:
        r = subprocess.run(
            [
                'git',
                '--no-optional-locks',
                '-C',
                os.path.dirname(f),
                'cat-file',
                'blob',
                'HEAD:./' + os.path.basename(f),
            ],
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.startswith(b'\xef\xbb\xbf') if r.returncode == 0 else None


def head_eol_switch(f):
    """Файл целиком сменил переводы строк против HEAD — «CRLF → LF»; HEAD — с --filters: в репозитории LF, в копии CRLF."""
    try:
        r = subprocess.run(
            [
                'git',
                '--no-optional-locks',
                '-C',
                os.path.dirname(f),
                'cat-file',
                '--filters',
                'HEAD:./' + os.path.basename(f),
            ],
            capture_output=True,
            timeout=15,
        )
        with open(f, 'rb') as fh:
            now = fh.read()
    except (OSError, subprocess.SubprocessError):
        return None

    def style(b):
        n = b.count(b'\n')
        return None if not n else 'CRLF' if b.count(b'\r\n') * 2 > n else 'LF'

    was, cur = (style(r.stdout), style(now)) if r.returncode == 0 else (None, None)
    return '%s → %s' % (was, cur) if was and cur and was != cur else None


def hygiene(f, mine):
    """Нарушения гигиены: [(строка, что)]; mine — строки правки (None — файл новый, весь свой)."""
    with open(f, 'rb') as fh:
        raw = fh.read()
    had_bom = raw.startswith(b'\xef\xbb\xbf')
    text = raw.decode('utf-8-sig', 'replace')
    lines = text.split('\n')
    found = []

    def mine_line(n):
        return mine is not NOTHING and (mine is None or not mine or n in mine)

    for n, line in enumerate(lines, 1):
        if not mine_line(n):
            continue
        mt = CONTROL.search(line.rstrip('\r'))
        if mt:
            found.append((n, 'управляющий или невидимый символ U+%04X' % ord(mt.group(0))))
    code = blank_strings_and_comments(text).split('\n')
    for n, line in enumerate(code, 1):
        if mine_line(n) and DASHES.search(line):
            found.append((n, 'тире «%s» в коде вместо минуса «-»' % DASHES.search(line).group(0)))
    ends = ['crlf' if ln.endswith('\r') else 'lf' for ln in lines[:-1]]
    if 'crlf' in ends and 'lf' in ends:
        major = 'crlf' if ends.count('crlf') >= ends.count('lf') else 'lf'
        odd = [k + 1 for k, e in enumerate(ends) if e != major and mine_line(k + 1)]
        if odd:
            other, usual = ('CRLF', 'LF') if major == 'lf' else ('LF', 'CRLF')
            found.append(
                (
                    odd[0],
                    'перевод строки %s в файле на %s (строк: %d) — смешанные переводы строк' % (other, usual, len(odd)),
                )
            )
    if not had_bom and mine is not NOTHING and head_had_bom(f):
        found.append((1, 'у модуля в HEAD был BOM, сейчас его нет — верни BOM (UTF-8 с BOM, как в выгрузке)'))
    return found


def mixed_identifiers(f):
    with open(f, 'rb') as fh:
        src = fh.read().decode('utf-8-sig', 'replace')
    # строки и комментарии — одним проходом; переводы строк внутри сохраняются, чтобы номер строки находки был верным
    src = re.sub(r'"(?:[^"]|"")*"|//[^\r\n]*', lambda x: '\n' * x.group(0).count('\n') or ' ', src)
    found = []
    for mt in re.finditer(
        r'\b[0-9A-Za-z_' + CYR + r']*(?:[A-Za-z][' + CYR + r']|[' + CYR + r'][A-Za-z])[0-9A-Za-z_' + CYR + r']*', src
    ):
        if mt.group(0).upper() in PLATFORM_NAMES:
            continue
        for seg in re.findall(r'[A-Za-z][A-Za-z0-9]*', mt.group(0)):
            if seg.upper() not in PLATFORM_ABBR:
                found.append((src.count('\n', 0, mt.start()) + 1, mt.group(0)))
                break
    return found


def declared_in_head(f, name):
    """Метод с этим именем объявлен в HEAD репозитория файла: новое незакоммиченное объявление исключения не даёт."""
    if not re.fullmatch(r'[0-9A-Za-z_' + CYR + r']+', name):
        return False
    pattern = r'(Процедура|Функция|Procedure|Function)[[:space:]]+' + name + r'[[:space:]]*\('
    try:
        r = subprocess.run(
            [
                'git',
                '--no-optional-locks',
                '-C',
                os.path.dirname(f),
                'grep',
                '-q',
                '-i',
                '-E',
                pattern,
                'HEAD',
                '--',
                '*.bsl',
            ],
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def grown(exe, f, before, errs, new, old):
    """Прежние находки, которых до правки было меньше (ключ — правило и текст); None — текст до правки не разобран."""
    prev = run_analyzer(exe, f, before)
    if prev is None:
        return None

    def key(e):
        # числа из текста убраны: у MethodSize и подобных в сообщении длина, она меняется от любой правки внутри метода
        return str(e.get('ruleId')), re.sub(r'\d+', '#', str((e.get('message') or {}).get('text')))

    was, now, inline = Counter(map(key, prev)), Counter(map(key, errs)), Counter(map(key, new))
    out = []
    for e in old:
        if now[key(e)] - was[key(e)] - inline[key(e)] > 0:
            out.append(e)
            inline[key(e)] += 1
    return out


def main():
    global DEADLINE
    DEADLINE = time.time() + ANALYZER_BUDGET
    try:
        return check()
    finally:
        DEADLINE = None


def check():
    raw = sys.stdin.buffer.read().decode('utf-8', 'replace').lstrip('\ufeff')
    try:
        j = json.loads(raw)
    except ValueError:
        degraded('validate-bsl: DEGRADED — вход не разобран как JSON, правка пропущена без проверки')
        return 0
    root = os.environ.get('CLAUDE_PROJECT_DIR', '')
    resp = j.get('tool_response')
    # ответ MCP-инструмента (write_module_source) — список текстовых блоков, не словарь
    f = (j.get('tool_input') or {}).get('file_path') or (resp.get('filePath') if isinstance(resp, dict) else None)
    if not f:
        f = resolve_module_path(j, root)
        if not f and 'write_module_source' in str(j.get('tool_name') or ''):
            degraded(
                'validate-bsl: DEGRADED — запись через EDT, модуль на диске не найден (нет modulePath, его нет в исходниках '
                'проекта или файл не менялся последние 120 с) — модуль НЕ проверен',
                model=True,
            )
            return 0
    if not f or not re.search(r'\.bsl$', f, re.I) or not os.path.isfile(f):
        return 0

    arm_gate(j, root, f)
    outside_src(f, root, j)
    # кодировка — до всех чтений текста: модуль не в UTF-8 ронял хук во «внутреннюю ошибку» без единой проверки
    with open(f, 'rb') as fh:
        data = fh.read()
    try:
        data.decode('utf-8')
    except UnicodeDecodeError as e:
        err(
            'гигиена файла: %s не в UTF-8 (байт 0x%02X в позиции %d) — модуль 1С сохраняется в UTF-8 с BOM. Пересохрани файл '
            'в UTF-8; остальные проверки этой правки не выполнены.' % (f, data[e.start], e.start)
        )
        return 2
    # блокируют только находки в строках правки: прежние ошибки старого модуля — подсказка
    mine = written_lines(j, f)

    def ours(line):
        return mine is not NOTHING and (mine is None or not mine or line in mine)

    # все блокирующие находки правки — разом: ранний отказ прятал остальные, и узкая починка одной переводила их в «прежние»
    block = False
    # подавление не блокирует: оно бывает законным, но решает его владелец
    sup = new_suppressions(j, f)
    if sup:
        CONTEXT.append(
            'подавление диагностики в строках этой правки %s: %s — исправь код, а не прячь замечание. Подавить '
            'можно только после «да» владельца (спроси окном вариантов, назови диагностику и почему она ложная); '
            'BSLLS:…-off к тому же обрывает bsl-analyzer на кириллице — ложный зелёный (bug-diagnosis-loop Ф5)'
            % (os.path.basename(f), '; '.join('строка %d: %s' % (n, d) for n, d in sup[:3]))
        )
    if weakened_test(j, f):
        CONTEXT.append(
            'тест YAXUnit %s ослаблен этой правкой (снято утверждение ЮТест.ОжидаетЧто или регистрация теста либо '
            'добавлен ЮТест.Пропустить): красный тест чинится правкой кода, тест правится только после «да» владельца '
            '(bug-diagnosis-loop Ф5). Перенос утверждения или согласованная правка теста — скажи об этом в ответе'
            % os.path.basename(f)
        )

    # только Write: он переписывает модуль с CRLF целиком на LF, а Edit стиль файла сохраняет
    eol = head_eol_switch(f) if j.get('tool_name') == 'Write' else None
    if eol:
        CONTEXT.append(
            '%s: переводы строк сменились целиком (%s) относительно последнего коммита — git покажет изменённым весь '
            'файл, слияние веток усложнится. Верни стиль файла: существующий модуль правь Edit, Write переписывает '
            'его с LF (не блокирует)' % (os.path.basename(f), eol)
        )
    dirty = hygiene(f, mine)
    if dirty:
        err(
            'гигиена файла: %d нарушений в %s — %s. Исправь до продолжения: тире в коде — на минус «-», управляющие и '
            'невидимые символы убрать, переводы строк — как у файла, BOM — вернуть (по мотивам 1c-quality-gate).'
            % (
                len(dirty),
                f,
                '; '.join('строка %d: %s' % x for x in dirty[:5])
                + (' и ещё %d' % (len(dirty) - 5) if len(dirty) > 5 else ''),
            )
        )
        block = True

    exe = analyzer_path(root)
    if os.path.isfile(exe):
        errs = run_analyzer(exe, f)
        if errs is None:
            degraded(
                'validate-bsl: DEGRADED — bsl-analyzer не дал отчёта по %s, синтаксис НЕ проверен (сбой или таймаут анализатора)'
                % f,
                model=True,
            )
        elif not errs:
            state_dir = os.environ.get('CC_GATE_STATE_DIR') or (
                os.path.join(root, 'logs') if root else tempfile.gettempdir()
            )
            if not analyzer_alive(exe, state_dir, str(j.get('session_id') or '') or 'nosession'):
                text = (
                    'validate-bsl: DEGRADED — часовой: bsl-analyzer не нашёл заведомую ошибку в образце, анализатор не работает; '
                    'его «замечаний нет» по %s недостоверно' % os.path.basename(f)
                )
                degraded(text)
                CONTEXT.append(
                    text + ' — не считай модуль проверенным анализатором: проверь validate_module и скажи владельцу, '
                    'что bsl-analyzer молчит (версия: bsl-analyzer --version)'
                )
        new = [e for e in errs or [] if ours(error_line(e))]
        old = [e for e in errs or [] if e not in new]
        # находка вне строк правки, которой до правки не было, — от правки: удаление «КонецЕсли;» ломает чужую строку
        before = before_text(j, f) if old else None
        more = grown(exe, f, before, errs, new, old) if before is not None else []
        if more is None:
            degraded(
                'validate-bsl: DEGRADED — bsl-analyzer не дал отчёта по тексту %s до правки: прежние находки не сверены, '
                'находка от удаления могла уйти подсказкой' % os.path.basename(f),
                model=True,
            )
        elif more:
            moved = {id(e) for e in more}
            new += more
            old = [e for e in old if id(e) not in moved]
        if old:
            CONTEXT.append(
                'bsl-analyzer: в %s %d прежних ошибок и предупреждений вне строк этой правки (%s) — не блокирует, но '
                'пропускать нельзя: свой код исправь отдельным шагом этой же задачи; объект поставщика на поддержке — '
                'назови владельцу списком (full-checker-set-before-done)'
                % (os.path.basename(f), len(old), ', '.join(dict.fromkeys(str(e.get('ruleId')) for e in old)))
            )
        if new:
            rules = ', '.join(dict.fromkeys('%s (%s)' % (e.get('ruleId'), e.get('level')) for e in new))
            err(
                'bsl-analyzer: %d error(s)/warning(s) in written lines of %s%s - rules: %s - fix the code before continuing, '
                'warnings too (work-through-tools p.5)'
                % (
                    len(new),
                    f,
                    ' (%d of them outside written lines, absent before the edit)' % len(more) if more else '',
                    rules,
                )
            )
            block = True
    else:
        degraded(
            'validate-bsl: DEGRADED — bsl-analyzer.exe не найден, контур 1 (bsl-analyzer) мёртв, синтаксис %s НЕ проверен. '
            'Установи: python tools/setup/install-tools.py --dest <папка данных плагина> (docs/tools/installed-tools-and-servers.md)'
            % os.path.basename(f),
            model=True,
        )

    mix = mixed_identifiers(f)
    mix_new = [name for line, name in mix if ours(line)]
    if len(mix_new) < len(mix):
        CONTEXT.append(
            'в %s %d прежних имён со смешением алфавитов вне строк этой правки — не блокирует'
            % (os.path.basename(f), len(mix) - len(mix_new))
        )
    if mix_new:
        # вызов метода поставщика со смешением алфавитов повторяет имя буква в букву — это не новое смешение
        vendor = sorted({n for n in mix_new if declared_in_head(f, n)})
        if vendor:
            CONTEXT.append(
                'в %s имена со смешением алфавитов %s — методы, объявленные в закоммиченном коде (повтор имени '
                'поставщика буква в букву) — не блокирует' % (os.path.basename(f), ', '.join(vendor[:3]))
            )
            mix_new = [n for n in mix_new if n not in vendor]
    if mix_new:
        err(
            'mixed-language identifiers (%d) in written lines of %s - language-profile violation, use ONE language per project profile. Samples: %s'
            % (len(mix_new), f, ', '.join(mix_new[:3]))
        )
        block = True

    found = comment_budget(j, f)
    if found:
        err(
            'comment-budget: %d нарушений бюджета комментариев в записанных строках %s — %s. Описание метода — одна строка, '
            'без абзацев прозы в шапке и без пояснений в теле; «почему так» — в журнал работы (docs-project/changelog.md), '
            'не в код (docs/code/comment-budget.md). Директивы анализаторов и маркеры вставок в типовые не считаются.'
            % (len(found), f, '; '.join(found[:5]) + (' и ещё %d' % (len(found) - 5) if len(found) > 5 else ''))
        )
        block = True
    return 2 if block else 0


if __name__ == '__main__':
    try:
        code = main()
    except Exception as e:
        degraded('validate-bsl: DEGRADED — внутренняя ошибка, правка пропущена без проверки: %s' % e, model=True)
        code = 0
    emit(code)
    sys.exit(code)
