"""Scoped monthly KPI import and publication for the staff workbench."""
from base64 import b64decode, b64encode
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
import posixpath
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from psycopg.types.json import Jsonb

from business.store import Problem, uid
from .runtime_workbench import CHINA_TZ, day_value


KPI_UPLOAD_LIMIT = 1024 * 1024
WORKBOOK_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
OFFICE_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PACKAGE_REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
REQUIRED_COLUMNS = ('登录账号', 'KPI分数', '考核档', '排名')
REFERENCE_COLUMNS = {'教师姓名', '姓名', '校区', '平均分', '校区平均分', '校区KPI平均分'}
DETAIL_COLUMNS = (
    '营收目标完成率', '招生', '续费', '学员续费率', '学员转化率', '学员出勤率', '满意度反馈',
    '过程执行/交付', '校区运营安全', '教研管理/教学', '考勤与纪律', '录课/3D打印作品',
    '新媒体运营', '课程研发（教研协作）', '奖惩情况', 'KPI基本得分',
)
SAMPLE_LAYOUT = 'detail_and_ranking'
INVISIBLE_TEXT = dict.fromkeys(map(ord, '\u200b\ufeff'))


def kpi_average(scores):
    if not scores:
        return None
    return str((sum(map(Decimal, scores)) / len(scores)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def kpi_month(value):
    if not re.fullmatch(r'20[0-9]{2}-(?:0[1-9]|1[0-2])', value):
        raise Problem(422, 'kpi_month', '请输入有效的考核月份，例如 2026-10')
    return day_value(value + '-01')


def _workbook_xml(archive, path):
    info = archive.getinfo(path)
    if info.file_size > 2 * 1024 * 1024 or info.flag_bits & 1:
        raise ValueError('Oversized or encrypted worksheet')
    raw = archive.read(info).decode('utf-8-sig')
    if '<!' in raw:
        raise ValueError('Unsupported XML declaration')
    return ElementTree.fromstring(raw)


def _xlsx_column(cell):
    ref = cell.get('r', '')
    match = re.fullmatch(r'([A-Z]{1,3})[0-9]+', ref)
    if not match:
        raise ValueError('Invalid cell reference')
    index = 0
    for letter in match[1]:
        index = index * 26 + ord(letter) - 64
    return index


def _percent_styles(archive, namespace):
    if 'xl/styles.xml' not in archive.namelist():
        return {}
    styles = _workbook_xml(archive, 'xl/styles.xml')
    formats = {'9': 0, '10': 2}
    for row in styles.findall(f'{namespace}numFmts/{namespace}numFmt'):
        code = row.get('formatCode', '').split(';', 1)[0]
        match = re.fullmatch(r'[#,0]+(?:\.(0{1,6}))?%', code)
        if match:
            formats[row.get('numFmtId')] = len(match[1] or '')
    return {str(index): formats[row.get('numFmtId')]
            for index, row in enumerate(styles.findall(f'{namespace}cellXfs/{namespace}xf'))
            if row.get('numFmtId') in formats}


def _xlsx_text(cell, namespace, strings, percent_styles):
    kind = cell.get('t')
    value = cell.findtext(namespace + 'v') or ''
    if kind == 'inlineStr':
        return ''.join(node.text or '' for node in cell.iter(namespace + 't')).strip()
    if kind == 's':
        if not value.isdecimal():
            raise ValueError('Invalid shared string')
        return strings[int(value)].strip()
    if kind == 'e' or (cell.find(namespace + 'f') is not None and not value):
        return None
    decimals = percent_styles.get(cell.get('s', '0'))
    if kind in (None, 'n') and value and decimals is not None:
        try:
            number = Decimal(value)
            if number.is_finite() and abs(number) <= 1000000:
                return f'{number:.{decimals}%}'
        except InvalidOperation:
            pass
        return None
    return value.strip()


def _workbook_rows(content, *, expand_merges=False, metadata=None):
    ns = '{' + WORKBOOK_NS + '}'
    with ZipFile(BytesIO(content)) as archive:
        files = archive.namelist()
        if len(files) > 200 or len(files) != len(set(files)):
            raise ValueError('Unexpected archive entries')
        workbook = _workbook_xml(archive, 'xl/workbook.xml')
        sheets = workbook.findall(f'{ns}sheets/{ns}sheet')
        sheet = next((entry for entry in sheets if entry.get('name') == 'KPI'), sheets[0])
        if metadata is not None:
            metadata['sheet'] = sheet.get('name') or 'KPI'
        relationship = sheet.get('{' + OFFICE_REL_NS + '}id')
        links = _workbook_xml(archive, 'xl/_rels/workbook.xml.rels')
        link = next(row for row in links.findall('{' + PACKAGE_REL_NS + '}Relationship')
                    if row.get('Id') == relationship)
        if link.get('TargetMode') == 'External' or not link.get('Type', '').endswith('/worksheet'):
            raise ValueError('Invalid worksheet relationship')
        target = link.attrib['Target']
        path = posixpath.normpath(target.lstrip('/') if target.startswith('/') else 'xl/' + target)
        if not path.startswith('xl/worksheets/') or not path.endswith('.xml'):
            raise ValueError('Invalid worksheet path')
        worksheet = _workbook_xml(archive, path)
        shared = _workbook_xml(archive, 'xl/sharedStrings.xml') if 'xl/sharedStrings.xml' in files else ()
        strings = [''.join(node.text or '' for node in item.iter(ns + 't')) for item in shared]
        percent_styles = _percent_styles(archive, ns)
        rows = {}
        for row in worksheet.findall(f'{ns}sheetData/{ns}row'):
            fields = {_xlsx_column(cell): _xlsx_text(cell, ns, strings, percent_styles)
                      for cell in row.findall(ns + 'c')}
            if any(value not in ('', None) for value in fields.values()):
                rows[row.get('r', '?')] = fields
        if expand_merges and len(rows) <= 255:
            merges = worksheet.findall(f'{ns}mergeCells/{ns}mergeCell')
            if len(merges) > 510:
                raise ValueError('Too many merged ranges')
            for merge in merges:
                match = re.fullmatch(r'([BD])([0-9]+):\1([0-9]+)', merge.get('ref', ''))
                if not match:
                    continue
                column, start, end = ord(match[1]) - 64, int(match[2]), int(match[3])
                value = rows.get(str(start), {}).get(column)
                if value:
                    for number, fields in rows.items():
                        if number.isdecimal() and start < int(number) <= end and not fields.get(column):
                            fields[column] = value
        yield from rows.items()


def _clean_cell(value):
    return value.translate(INVISIBLE_TEXT).strip() if value else value


def _header_cells(cells):
    return {index: re.sub(r'\s+', '', _clean_cell(value))
            for index, value in sorted(cells.items()) if _clean_cell(value)}


def _score(value):
    result = Decimal(value)
    if not result.is_finite() or abs(result) > 1000000:
        raise InvalidOperation
    return result


def _validate_kpi_result(values, row_number):
    if any(value is None or len(value) > 60 for value in values):
        raise Problem(422, 'kpi_value', f'请核对第 {row_number} 行的单元格，单项内容最多 60 个字符')
    try:
        _score(values[0])
        rank = _score(values[2])
        if rank < 1 or rank != rank.to_integral_value() or not values[1]:
            raise InvalidOperation
    except InvalidOperation:
        raise Problem(422, 'kpi_value', f'请核对第 {row_number} 行的 KPI 分数、考核档和排名') from None


def _kpi_errors(issues):
    for issue in issues:
        number = str(issue['row'])
        issue['row'] = int(number) if number.isdecimal() and len(number)<=7 else '?'
    issues.sort(key=lambda issue:issue['row'] if issue['row']!='?' else 10_000_000)
    summary = '。'.join(f"第 {i['row']} 行 {i['column']} · {i['message']}" for i in issues[:4])
    error = Problem(422,issues[0]['code'],f"共 {len(issues)} 处需核对。"+summary)
    error.kpi_issues = issues
    raise error


def _read_sample_layout(rows, header_index, issues):
    if len(rows) - header_index - 1 > 250:
        raise Problem(422, 'kpi_rows', '请填写 1 至 250 位教师的考核结果')
    _, raw_header = rows[header_index]
    header = _header_cells(raw_header)
    left_headers = ('序号', '校区', '教师姓名', *DETAIL_COLUMNS, '平均分')
    right_headers = ('名次', '考核档', 'KPI分数', '校区', '姓名')
    if (tuple(header.get(i) for i in range(1, 21)) != left_headers
            or tuple(header.get(i) for i in range(22, 27)) != right_headers
            or any(i == 21 or i > 26 for i in header)):
        raise Problem(422, 'kpi_headers', '请按模板保留左侧分数明细表及右侧排名表的列标题')
    details, rankings = {}, {}
    def flag(row, column, value, message, code='kpi_value'):
        issues.append(dict(row=row,column=column,value=str(value or '')[:80],message=message,code=code))
    campus = ''
    for row_number, raw in rows[header_index + 1:]:
        cells = {column: _clean_cell(value) for column, value in raw.items()}
        if any(value and (index==21 or index>26) for index,value in cells.items()):
            flag(row_number,'U / AA+','','请移除明细和排名区域以外的内容','kpi_headers')
        if any(cells.get(i) for i in range(1,21)):
            campus = cells.get(2) or campus
            name = cells.get(3)
            key = campus,name
            values = [cells.get(i,'') for i in range(4,20)]
            if not all(key) or any(len(v)>80 for v in key):
                flag(row_number,'B/C',name,'请补全明细校区和姓名，单项不超过 80 字','kpi_identity')
            elif key in details:
                flag(row_number,'B/C',name,'明细中的校区和姓名重复，请保留一条','kpi_identity')
            else:
                details[key] = dict(campus=campus,name=name,row=row_number,values=values)
            for index,value in enumerate(values,4):
                if value is None or len(value)>60:
                    flag(row_number,chr(64+index),value,'请核对公式结果，单项不得超过 60 字')
            try:
                _score(values[-1])
            except (InvalidOperation,TypeError):
                flag(row_number,'S',values[-1],'请填写有效的 KPI 基本得分')
        if any(cells.get(i) for i in range(22,27)):
            key = cells.get(25),cells.get(26)
            result = [cells.get(i,'') for i in (24,23,22)]
            if not all(key) or any(len(v)>80 for v in key) or key in rankings:
                flag(row_number,'Y/Z',key[1],'请补全排名校区和姓名并去重','kpi_identity')
            else:
                rankings[key] = row_number,result,len(rankings)
            for column,value in zip('XWV',result):
                try:
                    if not value or len(value)>60:
                        raise InvalidOperation
                    if column!='W':
                        score = _score(value)
                        if column=='V' and (score<1 or score!=score.to_integral_value()):
                            raise InvalidOperation
                except InvalidOperation:
                    flag(row_number,column,value,{'X':'请填写有效的 KPI 分数','W':'请填写考核档','V':'名次须为正整数'}[column])
    if not details and not issues:
        raise Problem(422,'kpi_rows','请填写 1 至 250 位教师的考核结果')
    for key,row in details.items():
        if key not in rankings:
            flag(row['row'],'B/C',' · '.join(key),'排名表缺少对应教师，请核对两侧校区和姓名','kpi_identity')
            continue
        _,result,position = rankings[key]
        row['values'] = result+row['values']
        row['ranking_position'] = position
    for key,(number,_,_) in rankings.items():
        if key not in details:
            flag(number,'Y/Z',' · '.join(key),'明细表缺少对应教师，请核对两侧校区和姓名','kpi_identity')
    return [*REQUIRED_COLUMNS[1:], *DETAIL_COLUMNS], list(details.values()), SAMPLE_LAYOUT


def read_kpi_workbook(content, *, diagnostics=None):
    info = diagnostics if diagnostics is not None else {}
    issues = info.setdefault('issues',[])
    if not 0 < len(content) <= KPI_UPLOAD_LIMIT:
        raise Problem(422, 'kpi_file_size', '请选择不超过 1 MB 的 Excel 文件')
    try:
        rows = list(_workbook_rows(content, expand_merges=True,metadata=info))
    except (BadZipFile, ElementTree.ParseError, RuntimeError, ValueError, KeyError, IndexError, StopIteration,
            NotImplementedError, OSError, OverflowError):
        raise Problem(422, 'kpi_workbook', '无法读取 Excel，请使用 KPI 模板并保存为 .xlsx') from None
    for index, (_, cells) in enumerate(rows[:5]):
        header = _header_cells(cells)
        if header.get(3) == '教师姓名' and ('KPI基本得分' in header.values() or header.get(22) == '名次'):
            result = _read_sample_layout(rows,index,issues)
            if issues and diagnostics is None:
                _kpi_errors(issues)
            return result
    if len(rows) < 2 or len(rows) > 251:
        raise Problem(422, 'kpi_rows', '请填写 1 至 250 位教师的考核结果')
    _, header = rows[0]
    titles = {'总分': 'KPI分数', '名次': '排名', '考核等级': '考核档'}
    header = _header_cells(header)
    header = {index: titles.get(value, value) for index, value in header.items()}
    if (not set(REQUIRED_COLUMNS) <= set(header.values()) or len(header) > 32
            or len(header.values()) != len(set(header.values()))
            or any(len(title) > 32 for title in header.values())):
        raise Problem(422, 'kpi_headers', '请核对表头：登录账号、KPI分数、考核档、排名必须填写，列名不能重复')
    positions = {title: index for index, title in header.items()}
    columns = [title for title in REQUIRED_COLUMNS[1:]]
    columns += [title for title in header.values()
                if title not in REQUIRED_COLUMNS and title not in REFERENCE_COLUMNS]
    parsed = []
    seen = set()
    for row_number, cells in rows[1:]:
        login = cells.get(positions['登录账号'], '')
        if not login or not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{2,63}', login):
            raise Problem(422, 'kpi_account', f'请核对第 {row_number} 行的教师登录账号')
        if login in seen:
            raise Problem(422, 'kpi_account', f'第 {row_number} 行的教师账号重复')
        seen.add(login)
        if any(value and index not in header for index, value in cells.items()):
            raise Problem(422, 'kpi_headers', f'请补全第 {row_number} 行有内容的列标题')
        values = [cells.get(positions[title], '') for title in columns]
        _validate_kpi_result(values, row_number)
        parsed.append({'login': login, 'row': row_number, 'values': values})
    used = [index for index, column in enumerate(columns)
            if column in REQUIRED_COLUMNS or any(row['values'][index] for row in parsed)]
    for row in parsed:
        row['values'] = [row['values'][index] for index in used]
    return [columns[index] for index in used], parsed, None


class KpiReports:
    @staticmethod
    def _require_kpi_reader(actor):
        if not {'teacher', 'campus_admin', 'performance_reviewer', 'owner'} & actor['roles']:
            raise Problem(403, 'kpi_scope', '当前工作身份无法查看 KPI 考核结果')

    @staticmethod
    def _kpi_image_scope(db, actor):
        if {'owner', 'performance_reviewer'} & actor['roles']:
            return {'kind': 'school'}
        if 'campus_admin' in actor['roles'] and actor['campus_id']:
            return dict(kind='campus', id=actor['campus_id'], name=actor['staff_campus_name'])
        campus = db.execute("""SELECT c.id,c.name FROM teacher_campuses tc
            JOIN campuses c ON c.org_id=tc.org_id AND c.id=tc.campus_id
            WHERE tc.org_id=%s AND tc.user_id=%s""", (actor['org_id'], actor['id'])).fetchone()
        return dict(kind='campus', **campus) if campus else {'kind': 'no_campus'}

    @staticmethod
    def _kpi_image_bytes(image):
        if not 4 <= len(image) <= KPI_UPLOAD_LIMIT or not image.startswith(b'\xff\xd8\xff') or not image.endswith(b'\xff\xd9'):
            raise Problem(422, 'kpi_image', '总表图片生成失败，请重新预览')

    @staticmethod
    def _kpi_published_receipt(db, actor, draft_id):
        return db.execute("""SELECT to_char(month,'YYYY-MM') AS month,revision FROM workbench_kpi_reports
            WHERE org_id=%s AND published_by=%s AND publication_id=%s""",
            (actor['org_id'], actor['id'], draft_id)).fetchone()

    def workbench_kpi(self, token, selected=None):
        month = kpi_month(selected) if selected is not None else None

        def run(db, actor):
            self._require_kpi_reader(actor)
            org_id = actor['org_id']
            months = db.execute("""SELECT to_char(month,'YYYY-MM') AS month,revision,updated_at
                FROM workbench_kpi_reports WHERE org_id=%s ORDER BY month DESC""", (org_id,)).fetchall()
            chosen = selected or (months[0]['month'] if months else None)
            report = next((row for row in months if row['month'] == chosen), None)
            scope = self._kpi_image_scope(db, actor)
            can_view_personal = scope['kind'] != 'school'
            personal = None
            if report and can_view_personal:
                personal = db.execute("""SELECT payload->'columns' AS columns,
                    p.item-'user_id'-'campus_id'-'ranking_position' AS result
                    FROM workbench_kpi_reports r CROSS JOIN LATERAL jsonb_array_elements(r.payload->'items') p(item)
                    WHERE r.org_id=%s AND r.month=%s AND r.revision=%s AND p.item->>'user_id'=%s
                      AND (p.item->>'campus_id'=%s OR (%s AND p.item->>'campus_id' IS NULL))
                    ORDER BY p.item->>'campus_id' NULLS LAST LIMIT 1""",
                    (org_id, month or kpi_month(chosen), report['revision'], actor['id'], scope.get('id'),
                     'teacher' in actor['roles'] and 'campus_admin' not in actor['roles'])).fetchone()
            scope['available'] = bool(report and scope['kind'] == 'school')
            if report and scope['kind'] == 'campus':
                scope['available'] = bool(db.execute("""SELECT 1 FROM workbench_kpi_campus_images i
                    JOIN workbench_kpi_reports r ON r.org_id=i.org_id AND r.month=i.month
                    WHERE i.org_id=%s AND i.month=%s AND i.campus_id=%s AND r.revision=%s""",
                    (org_id, month or kpi_month(chosen), scope['id'], report['revision'])).fetchone())
                scores = db.execute("""SELECT CASE WHEN r.payload->>'layout'=%s
                    THEN p.item->'values'->>(jsonb_array_length(r.payload->'columns')-1)
                    ELSE p.item->'values'->>0 END AS score FROM workbench_kpi_reports r
                    CROSS JOIN LATERAL jsonb_array_elements(r.payload->'items') p(item)
                    WHERE r.org_id=%s AND r.month=%s AND r.revision=%s AND p.item->>'campus_id'=%s""",
                    (SAMPLE_LAYOUT, org_id, month or kpi_month(chosen), report['revision'], scope['id'])).fetchall()
                scope['average_score'] = kpi_average([row['score'] for row in scores])
            scope.pop('id', None)
            if report and 'performance_reviewer' in actor['roles']:
                report['history'] = db.execute("""SELECT created_at,detail->>'revision' AS revision,
                    detail->>'reason' AS reason,detail->'changes' AS changes FROM audit_log
                    WHERE org_id=%s AND action='workbench_kpi_published' AND detail->>'month'=%s
                    ORDER BY seq DESC LIMIT 20""",(org_id,chosen)).fetchall()
            return dict(months=months, month=chosen, report=report, personal=personal, image_scope=scope,
                        can_publish='performance_reviewer' in actor['roles'], is_teacher='teacher' in actor['roles'],
                        can_view_personal=can_view_personal)
        return self.command(token, 'user', run)

    @staticmethod
    def _kpi_staff_directory(db, org_id, layout, match_values):
        if layout == SAMPLE_LAYOUT:
            staff = db.execute("""SELECT u.id,u.display_name,c.name AS campus,c.id AS campus_id
                FROM users u JOIN (
                    SELECT tc.org_id,tc.user_id,tc.campus_id FROM teacher_campuses tc
                    JOIN roles r ON r.org_id=tc.org_id AND r.user_id=tc.user_id AND r.role='teacher'
                    UNION
                    SELECT org_id,user_id,campus_id FROM effective_campus_admin_access
                ) a ON a.org_id=u.org_id AND a.user_id=u.id
                JOIN campuses c ON c.org_id=a.org_id AND c.id=a.campus_id
                WHERE u.org_id=%s AND u.display_name=ANY(%s)""", (org_id, match_values)).fetchall()
        else:
            staff = db.execute("""SELECT u.id,u.login,u.display_name,c.name AS campus,c.id AS campus_id
                FROM users u
                LEFT JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
                LEFT JOIN teacher_campuses tc ON tc.org_id=r.org_id AND tc.user_id=r.user_id
                LEFT JOIN organization_staff_access a ON a.org_id=u.org_id AND a.user_id=u.id AND a.role='campus_admin'
                LEFT JOIN campuses c ON c.org_id=u.org_id AND c.id=COALESCE(tc.campus_id,a.campus_id)
                WHERE u.org_id=%s AND u.login=ANY(%s) AND (r.user_id IS NOT NULL OR a.user_id IS NOT NULL)""",
                (org_id, match_values)).fetchall()
        directory = {}
        for account in staff:
            key = (account['campus'], account['display_name']) if layout == SAMPLE_LAYOUT else account['login']
            directory.setdefault(key, []).append(account)
        return directory

    def import_workbench_kpi(self, token, month, content):
        selected = kpi_month(month)

        def run(db, actor):
            self._require_payroll_reviewer(actor)
            now = self.clock()
            if selected > datetime.fromtimestamp(now, CHINA_TZ).date().replace(day=1):
                raise Problem(422, 'kpi_month', '请选择本月或往期的考核月份')
            info = {}
            columns, rows, layout = read_kpi_workbook(content,diagnostics=info)
            org_id = actor['org_id']
            match_values = [row['name'] if layout == SAMPLE_LAYOUT else row['login'] for row in rows]
            directory = self._kpi_staff_directory(db, org_id, layout, match_values)
            former_staff = {}
            if layout == SAMPLE_LAYOUT:
                confirmed = db.execute("""SELECT c.name AS campus,f.campus_id,f.display_name
                    FROM workbench_kpi_former_staff f
                    JOIN campuses c ON c.org_id=f.org_id AND c.id=f.campus_id
                    WHERE f.org_id=%s AND f.month=%s""", (org_id, selected)).fetchall()
                former_staff = {(row['campus'], row['display_name']): row for row in confirmed}
            items = []
            errors = info['issues']
            for row in rows:
                key = (row['campus'], row['name']) if layout == SAMPLE_LAYOUT else row['login']
                matches = directory.get(key, [])
                former = former_staff.get(key)
                if former:
                    account = former
                elif len(matches) == 1:
                    account = matches[0]
                else:
                    identity = ' · '.join(key) if isinstance(key, tuple) else key
                    message = '匹配到多个同名账号' if matches else '未找到匹配的教师或校区管理员账号'
                    errors.append(dict(row=row['row'],column='B/C' if layout==SAMPLE_LAYOUT else '登录账号',
                        value=identity,message=message+'，请核对校区、姓名或历史归属',code='kpi_account'))
                    continue
                item = dict(user_id=account.get('id'), name=account['display_name'],
                            campus=account['campus'] or '未设置校区', campus_id=account['campus_id'],
                            values=row['values'])
                if former:
                    item['former_staff'] = True
                if layout == SAMPLE_LAYOUT:
                    if 'ranking_position' not in row:
                        continue
                    item['ranking_position'] = row['ranking_position']
                items.append(item)
            if errors:
                for issue in errors:
                    issue['sheet'] = info['sheet']
                _kpi_errors(errors)
            scores_by_campus = {}
            for item in items:
                if item['campus_id']:
                    score = item['values'][-1] if layout == SAMPLE_LAYOUT else item['values'][0]
                    scores_by_campus.setdefault(item['campus_id'], []).append(score)
            averages = {campus:kpi_average(scores) for campus,scores in scores_by_campus.items()}
            draft_id = uid()
            report = db.execute('SELECT revision,payload,updated_at FROM workbench_kpi_reports WHERE org_id=%s AND month=%s',
                                (org_id, selected)).fetchone()
            revision = report['revision'] if report else 0
            def indexed(records):
                return {(entry.get('campus_id'),entry.get('user_id') or entry['name']):entry for entry in records}
            old = indexed(report['payload']['items']) if report else {}
            new = indexed(items)
            changes = []
            for key in dict.fromkeys([*old,*new]):
                entry = new.get(key) or old[key]
                if key not in new:
                    kind = '移除'
                elif key not in old:
                    kind = '新增'
                elif (old[key].get('values')!=entry['values'] or report['payload']['columns']!=columns
                      or old[key].get('ranking_position')!=entry.get('ranking_position')
                      or old[key]['name']!=entry['name'] or old[key]['campus']!=entry['campus']):
                    kind = '变更'
                else:
                    continue
                changes.append(dict(kind=kind,name=entry['name'],campus=entry['campus'],
                                    before=old[key]['values'][0] if key in old else None,
                                    after=new[key]['values'][0] if key in new else None))
            payload = Jsonb(dict(columns=columns,items=items,layout=layout,changes=changes))
            db.execute("""INSERT INTO workbench_kpi_drafts(org_id,user_id,id,month,revision,payload,expires_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(org_id,user_id) DO UPDATE
                SET id=EXCLUDED.id,month=EXCLUDED.month,revision=EXCLUDED.revision,
                    payload=EXCLUDED.payload,expires_at=EXCLUDED.expires_at,campus_images='{}'""",
                (org_id, actor['id'], draft_id, selected, revision, payload, now + 7200))
            return dict(draft_id=draft_id, month=month, revision=revision, columns=columns, layout=layout,
                        changes=changes,previous_at=report['updated_at'] if report else None,
                        items=[dict({key: value for key, value in item.items() if key != 'user_id'},
                                    campus_average=averages.get(item['campus_id'])) for item in items])
        return self.command(token, 'user', run)

    def stage_workbench_kpi_campus_image(self, token, draft_id, campus_id, image):
        def run(db, actor):
            self._require_payroll_reviewer(actor)
            self._kpi_image_bytes(image)
            org, user = actor['org_id'], actor['id']
            draft = db.execute("""SELECT payload FROM workbench_kpi_drafts
                WHERE org_id=%s AND user_id=%s AND id=%s AND expires_at>%s FOR UPDATE""",
                (org, user, draft_id, self.clock())).fetchone()
            if not draft:
                if self._kpi_published_receipt(db, actor, draft_id):
                    return {'received': True}
                raise Problem(409, 'kpi_preview_expired', '导入预览已过期，请重新选择 Excel')
            if campus_id not in {item.get('campus_id') for item in draft['payload']['items']}:
                raise Problem(422, 'kpi_campus_scope', '该校区不在本期导入名单中')
            db.execute("""UPDATE workbench_kpi_drafts
                SET campus_images=jsonb_set(campus_images,ARRAY[%s],to_jsonb(%s::text))
                WHERE org_id=%s AND user_id=%s AND id=%s""",
                (campus_id, b64encode(image).decode('ascii'), org, user, draft_id))
            return {'received': True}
        return self.command(token, 'user', run)

    def publish_workbench_kpi(self, token, draft_id, image, reason=''):
        def run(db, actor):
            self._require_payroll_reviewer(actor)
            self._kpi_image_bytes(image)
            org_id, now = actor['org_id'], self.clock()
            draft = db.execute("""SELECT month,revision,payload,campus_images FROM workbench_kpi_drafts
                WHERE org_id=%s AND user_id=%s AND id=%s AND expires_at>%s FOR UPDATE""",
                (org_id, actor['id'], draft_id, now)).fetchone()
            if not draft:
                prior = self._kpi_published_receipt(db, actor, draft_id)
                if prior:
                    return prior
                raise Problem(409, 'kpi_preview_expired', '导入预览已过期，请重新选择 Excel')
            month = draft['month']
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                       (f'workbench-kpi:{org_id}:{month}',))
            prior = db.execute('SELECT revision FROM workbench_kpi_reports WHERE org_id=%s AND month=%s',
                               (org_id, month)).fetchone()
            revision = draft['revision']
            if revision != (prior['revision'] if prior else 0):
                raise Problem(409, 'kpi_changed', '这一期已更新，请重新导入并核对后发布')
            if revision and (not reason.strip() or len(reason)>200 or '\x00' in reason):
                raise Problem(422,'kpi_revision_reason','替换已发布结果须填写 1 至 200 字的订正原因')
            items = draft['payload']['items']
            if any('campus_id' not in item for item in items):
                raise Problem(409, 'kpi_preview_expired', '请重新导入 Excel 以生成校区总表')
            campuses = {item['campus_id'] for item in items if item['campus_id']}
            if campuses != draft['campus_images'].keys():
                raise Problem(409, 'kpi_campus_images_missing', '校区总表图片尚未生成完成，请重新发布')
            db.execute("""INSERT INTO workbench_kpi_reports
                (org_id,month,revision,payload,image,published_by,publication_id,updated_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(org_id,month) DO UPDATE
                SET revision=EXCLUDED.revision,payload=EXCLUDED.payload,image=EXCLUDED.image,
                    published_by=EXCLUDED.published_by,publication_id=EXCLUDED.publication_id,updated_at=EXCLUDED.updated_at""",
                (org_id, month, revision + 1, Jsonb(draft['payload']), image, actor['id'], draft_id, now))
            db.execute('DELETE FROM workbench_kpi_campus_images WHERE org_id=%s AND month=%s', (org_id, month))
            if campuses:
                with db.cursor() as cursor:
                    cursor.executemany("""INSERT INTO workbench_kpi_campus_images(org_id,month,campus_id,image)
                        VALUES(%s,%s,%s,%s)""",
                        [(org_id, month, campus, b64decode(draft['campus_images'][campus])) for campus in campuses])
            db.execute('DELETE FROM workbench_kpi_drafts WHERE org_id=%s AND user_id=%s AND id=%s',
                       (org_id, actor['id'], draft_id))
            self._audit(db, actor, 'workbench_kpi_published', draft_id,
                        dict(month=month.isoformat()[:7], revision=revision + 1, teachers=len(items),
                             reason=reason.strip() if revision else '',changes=draft['payload'].get('changes',[])), now)
            return dict(month=month.isoformat()[:7], revision=revision + 1)
        return self.command(token, 'user', run)

    def workbench_kpi_image(self, token, month, revision):
        selected = kpi_month(month)

        def run(db, actor):
            self._require_kpi_reader(actor)
            scope = self._kpi_image_scope(db, actor)
            if scope['kind'] == 'school':
                report = db.execute("""SELECT image FROM workbench_kpi_reports
                    WHERE org_id=%s AND month=%s AND revision=%s""",
                    (actor['org_id'], selected, revision)).fetchone()
            elif scope['kind'] == 'campus':
                report = db.execute("""SELECT i.image FROM workbench_kpi_campus_images i
                    JOIN workbench_kpi_reports r ON r.org_id=i.org_id AND r.month=i.month
                    WHERE i.org_id=%s AND i.month=%s AND r.revision=%s AND i.campus_id=%s""",
                    (actor['org_id'], selected, revision, scope['id'])).fetchone()
            else:
                report = None
            if not report:
                raise Problem(404, 'kpi_image_missing', '未找到可查看的总表图片，请刷新后重试')
            return report['image']
        return self.command(token, 'user', run)

    def workbench_kpi_template(self, token):
        return self.command(token, 'user', lambda _db, actor: self._require_payroll_reviewer(actor))
