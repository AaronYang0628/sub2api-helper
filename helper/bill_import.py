"""Admin-only CNY statement import. Only the following column contracts are interpreted:

* Alipay personal transaction export: 交易订单号/交易时间/交易分类/收/支/金额/交易状态.
* WeChat Pay personal statement: 交易单号/交易时间/交易类型/收/支/金额(元)/当前状态.
* 点单助手 single-sheet order export: 订单编号/订单状态/订单类型/订单来源/订单支付时间/
  商品数量/商品金额（元）. Completed lines are unit price × quantity, summed once per order.

No filenames, counterparties, descriptions, raw IDs or uploaded files are persisted. Cashbook
request keys carry the import namespace and a site-scoped digest of the provider identifier.
"""

import asyncio
import codecs
import csv
import hashlib
import io
import re
import secrets
import time
import zipfile
import zlib
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import islice
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Request
from pydantic import Field

from .operations import MAX_AMOUNT, MAX_YEAR, MIN_YEAR, CashbookError, cents, money
from .schemas import Input
from .store import utcnow

MAX_UPLOAD = 4 * 1024 * 1024
MAX_UNPACKED = 16 * 1024 * 1024
MAX_ROWS, MAX_COLS, META_ROWS = 2000, 64, 100
MAX_FIELD = 8192
TTL, MAX_PREVIEWS = 600, 8
INVALID = '文件格式或表头不受支持，请使用原始交易明细导出文件'
TOO_BIG = '账单超过导入限制，请缩小导出的时间范围'
NOT_FINAL = '交易未确认、已退款或不是有效收支，已跳过'
MISSING = '缺少可确认的交易编号、支付时间或人民币金额，已跳过'
CHANGED = '同一编号包含不一致的交易信息，已跳过'
CONFLICT = '账本已有同日同向同额记录或待核对订单，请跳过并在运营流水中核对'
DUPLICATE = '此交易已导入（含后续作废的记录），不再重复入账'
SHANGHAI = ZoneInfo('Asia/Shanghai')
MONEY = re.compile(r'(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,2})?')


def invalid():
    raise CashbookError(INVALID)


def too_big():
    raise CashbookError(TOO_BIG, 413)


class ExcelNumber(str):
    """Keep numeric cells distinguishable from exact text IDs and formatted dates."""


# Never extract members or resolve arbitrary relationship targets. Read only one plain
# worksheet and (if present) its shared string table. Cap XML structure as well as bytes.
class _XMLTree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.count = self.depth = 0

    def start(self, tag, attrs):
        self.count += 1
        self.depth += 1
        if self.count > 160000 or self.depth > 64 or len(attrs) > 64:
            too_big()
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)

    def doctype(self, name, pubid, system):
        invalid()


SS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = '{http://schemas.openxmlformats.org/package/2006/relationships}'


def _xml(archive, name):
    return ET.fromstring(archive.read(name), parser=ET.XMLParser(target=_XMLTree()))


def _string(node):
    # Concatenate rich-text runs, never phonetic annotations or other metadata.
    return ''.join((t.text or '') for t in [*node.findall(SS + 't'), *node.findall(SS + 'r/' + SS + 't')])


def _xlsx(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = archive.infolist()
        if len(parts) > 128 or sum(p.file_size for p in parts) > MAX_UNPACKED:
            too_big()
        if len({p.filename for p in parts}) != len(parts) or any(
            p.flag_bits & 1 or p.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or 'externallinks/' in p.filename.lower() or p.filename.lower().endswith('vbaproject.bin') for p in parts
        ):
            invalid()
        workbook = _xml(archive, 'xl/workbook.xml')
        sheets = workbook.findall(SS + 'sheets/' + SS + 'sheet')
        if len(sheets) != 1 or sheets[0].get('state', 'visible') != 'visible':
            invalid()
        rid = sheets[0].get('{' + REL + '}id')
        rels = _xml(archive, 'xl/_rels/workbook.xml.rels')
        sheet = [r for r in rels.findall(PKG + 'Relationship') if rid and r.get('Id') == rid]
        if (len(sheet) != 1 or sheet[0].get('Type') != REL + '/worksheet'
                or sheet[0].get('TargetMode', 'Internal') != 'Internal'):
            invalid()
        target = sheet[0].get('Target', '').removeprefix('/xl/')
        if not re.fullmatch(r'worksheets/[A-Za-z0-9_-]+\.xml', target):
            invalid()
        properties = workbook.find(SS + 'workbookPr')
        mode = '0' if properties is None else properties.get('date1904', '0')
        if mode not in ('0', 'false', '1', 'true'):
            invalid()
        strings = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            for si in _xml(archive, 'xl/sharedStrings.xml').findall(SS + 'si'):
                text = _string(si)
                if len(text) > MAX_FIELD or len(strings) > 80000:
                    too_big()
                strings.append(text)
        root = _xml(archive, 'xl/' + target)
        sheet_data = root.find(SS + 'sheetData')
        if sheet_data is None:
            invalid()
        rows = []
        for row in sheet_data.findall(SS + 'row'):
            if len(rows) >= MAX_ROWS + META_ROWS:
                too_big()
            values = []
            for cell in row.findall(SS + 'c'):
                ref = re.fullmatch(r'([A-Z]{1,3})[1-9][0-9]{0,6}', cell.get('r', ''))
                if not ref or cell.find(SS + 'f') is not None:
                    invalid()
                col = 0
                for letter in ref[1]:
                    col = col * 26 + ord(letter) - 64
                if col > MAX_COLS:
                    too_big()
                if col <= len(values):
                    invalid()
                values.extend([''] * (col - 1 - len(values)))
                raw = cell.findtext(SS + 'v', '')
                typ = cell.get('t', 'n')
                if typ == 's':
                    if not re.fullmatch(r'[0-9]{1,6}', raw) or int(raw) >= len(strings):
                        invalid()
                    value = strings[int(raw)]
                elif typ == 'inlineStr':
                    node = cell.find(SS + 'is')
                    value = '' if node is None else _string(node)
                elif typ == 'n':
                    value = ExcelNumber(raw) if raw else ''
                elif typ in ('d', 'str'):
                    value = raw
                else:
                    invalid()
                if len(value) > MAX_FIELD:
                    too_big()
                values.append(value)
            rows.append(values)
        return rows, mode in ('1', 'true')


# Exact identifying columns, not a positional/extension-based guess. Normalise only the
# parentheses in headers and the two amount labels used in Alipay's export revisions.
SCHEMAS = {
    'alipay': {'交易时间', '交易分类', '交易订单号', '交易状态', '收/支', '金额(元)'},
    'wechat': {'交易时间', '交易类型', '交易单号', '当前状态', '收/支', '金额(元)'},
    'ordering_assistant': {'订单编号', '订单状态', '订单类型', '订单来源', '下单时间', '订单支付时间', '商品数量', '商品金额(元)'},
}


def _headers(row):
    titles = [s.strip().replace('（', '(').replace('）', ')') for s in row]
    if '交易订单号' in titles and '金额' in titles:
        titles[titles.index('金额')] = '金额(元)'
    kinds = [name for name, required in SCHEMAS.items() if required <= set(titles)]
    if not kinds:
        return None
    names = [title for title in titles if title]
    if len(kinds) != 1 or len(names) != len(set(names)):
        invalid()
    return kinds[0], titles


def _csv(data):
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode('utf-16')
    else:
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = data.decode('gb18030')
    if '\x00' in text:
        invalid()
    # Identify the delimiter only by a known header, then parse quoted rows (including
    # embedded newlines) with that single dialect. Preambles are not transaction data.
    for delimiter in (',', '\t'):
        reader = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
        try:
            header = next((row for row in islice(reader, META_ROWS)
                           if len(row) <= MAX_COLS and _headers(row)), None)
        except csv.Error:
            continue  # preamble invalid in this dialect
        if header is not None:
            return _table(reader, header, False, csv_file=True)
    invalid()


def _table(rows, header, date1904, *, csv_file=False):
    kind, titles = _headers(header)
    if csv_file and kind == 'ordering_assistant':
        invalid()
    result = []
    for n, row in enumerate(rows):
        if n >= MAX_ROWS + META_ROWS or len(row) > MAX_COLS or any(len(s) > MAX_FIELD for s in row):
            too_big()
        if not any(s.strip() for s in row):
            continue
        if _headers(row):  # concatenated exports are not one statement
            invalid()
        # Alipay may append separators, counts and totals below its transaction table.
        nonempty = [s.strip() for s in row if s.strip()]
        if len(nonempty) == 1 and re.fullmatch(r'(?:[-=]{3,}.*|共\s*\d+\s*笔.*|(?:收入|支出|不计收支|合计)[：:].*)', nonempty[0]):
            continue
        if len(result) >= MAX_ROWS:
            too_big()
        if any(s.strip() for s in row[len(titles):]):
            invalid()
        result.append(dict(zip(titles, row)))
    if not result:
        raise CashbookError('账单没有交易明细')
    return kind, result, date1904


def _amount(value):
    text = value.strip()
    if text.startswith(('¥', '￥')):
        text = text[1:].strip()
    return cents(Decimal(text)) if MONEY.fullmatch(text) else None


def _timestamp(value, date1904):
    try:
        if isinstance(value, ExcelNumber):
            if not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,16})?', value):
                return None
            epoch = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
            parsed = epoch + timedelta(seconds=round(Decimal(value) * 86400))
        else:
            text = value.strip().replace('/', '-').replace('T', ' ')
            if not re.fullmatch(r'[0-9]{4}-[0-9]{1,2}-[0-9]{1,2} [0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?', text):
                return None
            parsed = datetime.strptime(text, '%Y-%m-%d %H:%M:%S' if text.count(':') == 2 else '%Y-%m-%d %H:%M')
        return parsed.replace(tzinfo=SHANGHAI) if MIN_YEAR <= parsed.year <= MAX_YEAR else None
    except (ValueError, OverflowError):
        return None


def _identifier(raw):
    if isinstance(raw, ExcelNumber) and not re.fullmatch(r'[0-9]{1,15}', raw):
        return ''  # long Excel numeric IDs may already have lost precision
    text = raw.strip().removeprefix('`').removeprefix("'")
    return text if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', text) else ''


@dataclass(frozen=True, slots=True)
class Candidate:
    digest: str
    day: str | None
    direction: str | None
    amount: int | None
    state: str
    reason: str = ''
    paid_time: str | None = None

    @property
    def category(self):
        return 'other_' + self.direction if self.direction else None

    def project(self, key):
        return dict(key=key, date=self.day, paid_time=self.paid_time, direction=self.direction, category=self.category,
                    amount=money(self.amount) if self.amount is not None else None, state=self.state, reason=self.reason)


def _parse(data, site, zone):
    if len(data) > MAX_UPLOAD:
        too_big()
    if data.startswith(b'PK'):
        rows, date1904 = _xlsx(data)
        for n, header in enumerate(rows[:META_ROWS]):
            if _headers(header):
                kind, rows, date1904 = _table(rows[n + 1:], header, date1904)
                break
        else:
            invalid()
    else:
        kind, rows, date1904 = _csv(data)
    ordering = kind == 'ordering_assistant'
    grouped, paid_times, unfinished = {}, {}, {}
    for index, row in enumerate(rows):
        id_field = {'alipay': '交易订单号', 'wechat': '交易单号', 'ordering_assistant': '订单编号'}[kind]
        identity = _identifier(row.get(id_field, ''))
        # An orphan product line cannot safely be assigned to (or excluded from) an order.
        if ordering and not identity:
            raise CashbookError('订单编号缺失或可能被表格截断，无法按整单核对')
        raw_paid = row.get('订单支付时间' if ordering else '交易时间', '')
        paid = _timestamp(raw_paid, date1904)
        if ordering:
            # Short merchant order numbers may repeat. Disambiguate by immutable placement
            # time, not payment time (which can be corrected or absent on a refund line).
            placed = _timestamp(row.get('下单时间', ''), date1904)
            if not placed:
                raise CashbookError('下单时间缺失或无效，无法区分重复使用的订单编号')
            identity = f'{identity}|{placed.isoformat()}'
        digest = ('bill:' + kind + ':' + hashlib.sha256(f'{site}\x00{kind}\x00{identity}'.encode()).hexdigest()) if identity else ''
        local = paid.astimezone(zone) if paid else None
        day = local.date().isoformat() if local else None
        # Keep the original booking day calculation. An integral Excel serial may be a date
        # without a clock; only an explicit midnight or a fractional serial confirms a time.
        date_only = paid and isinstance(raw_paid, ExcelNumber) and Decimal(raw_paid) % 1 == 0
        minute = local.strftime('%H:%M') if local and not date_only else None
        direction = 'income' if ordering else {'收入': 'income', '支出': 'expense'}.get(row.get('收/支', '').strip())
        currency_ok = all(row.get(k, 'CNY').strip().upper() in ('CNY', 'RMB', '人民币', '元') for k in ('币种', '货币', '交易币种'))
        if ordering:
            status = row.get('订单状态', '').strip()
            valid = (status == '已完成' and row.get('订单来源', '').strip() == '支付宝' and
                     not re.search('退|取消|撤销', row.get('订单类型', '')))
            if status != '已完成' and '退' not in status and '退' not in row.get('订单类型', ''):
                unfinished.setdefault(identity, Candidate(digest, day, direction, None, 'skipped', NOT_FINAL, minute))
                continue  # an unpaid product contributes nothing, even alongside completed lines
            unit = _amount(row.get('商品金额(元)', ''))
            qty = re.fullmatch(r'([1-9][0-9]{0,11})(?:\.0+)?', row.get('商品数量', '').strip())
            amount = unit * int(qty[1]) if qty and unit is not None else None
            if amount is not None and amount > MAX_AMOUNT * 100:
                amount = None
        else:
            status = row.get('当前状态' if kind == 'wechat' else '交易状态', '').strip()
            final = ('支付成功', '已收钱', '对方已收钱', '已存入零钱', '收款成功', '已到账') if kind == 'wechat' else ('交易成功', '支付成功')
            valid = status in final and not re.search('退|撤销', row.get('交易分类' if kind == 'alipay' else '交易类型', ''))
            amount = _amount(row.get('金额(元)', ''))
        if not valid or not direction:
            state, reason = 'skipped', NOT_FINAL
        elif not currency_ok or not day or not identity or amount is None:
            state, reason = 'skipped', MISSING
        else:
            state, reason = 'ready', ''
        item = Candidate(digest, day, direction, amount, state, reason, minute)
        previous = grouped.get(identity)
        if previous is None:
            grouped[identity or index] = item
            if ordering:
                paid_times[identity] = paid
        elif ordering and paid_times[identity] != paid:
            grouped[identity] = replace(previous, state='skipped', reason=CHANGED, amount=None)
        elif ordering and previous.state == state == 'ready':
            total = previous.amount + amount
            grouped[identity] = replace(previous, amount=total) if total <= MAX_AMOUNT * 100 else replace(previous, state='skipped', amount=None, reason=MISSING)
        elif previous != item:
            grouped[identity] = replace(previous, state='skipped', reason=CHANGED, amount=None)
    for identity, item in unfinished.items():
        grouped.setdefault(identity, item)
    return kind, list(grouped.values())


def parse_bill(data, site, zone):
    try:
        return _parse(data, site, zone)
    except (ValueError, UnicodeError, csv.Error, KeyError, OSError, EOFError, zipfile.BadZipFile,
            ET.ParseError, zlib.error, NotImplementedError) as exc:
        raise CashbookError(INVALID) from None


class Choice(Input):
    key: str = Field(min_length=1, max_length=32)
    amount: str | None = Field(default=None, max_length=16)


class Confirmation(Input):
    preview_id: str = Field(min_length=1, max_length=64)
    rows: list[Choice] = Field(min_length=1, max_length=MAX_ROWS)


class BillImports:
    def __init__(self, book):
        self.book = book
        self.previews = OrderedDict()
        self.parse_lock = asyncio.Lock()
        # Both import and later sync look for possible matches. Without these indexes a
        # 2,000-row statement would repeatedly scan the site's historical orders.
        with book._lock, book._db:
            book._db.execute('CREATE INDEX IF NOT EXISTS idx_bill_entry_match ON cashbook_entries(scope,date,direction,amount,state)')
            book._db.execute('CREATE INDEX IF NOT EXISTS idx_bill_order_match ON cashbook_orders(scope,paid_date,amount)')

    def _check(self, site, kind, item):
        if item.state != 'ready':
            return item
        db = self.book._db
        if db.execute('SELECT 1 FROM cashbook_entries WHERE scope=? AND request_key=?', (site, item.digest)).fetchone():
            return replace(item, state='duplicate', reason=DUPLICATE)
        # A match by date+amount is NOT proof of identity. Keep the existing booking,
        # neither silently link nor add a second one. Distinct IDs within one provider's
        # namespace are distinct transactions (a merchant order ID is its own namespace).
        if item.amount is not None and (
            db.execute("""SELECT 1 FROM cashbook_entries WHERE scope=? AND date=? AND direction=? AND amount=? AND state='valid'
                          AND (source<>'import' OR request_key IS NULL OR substr(request_key,1,?)<>?) LIMIT 1""",
                       (site, item.day, item.direction, item.amount, len('bill:' + kind + ':'), 'bill:' + kind + ':')).fetchone()
            or (item.direction == 'income' and db.execute('SELECT 1 FROM cashbook_orders WHERE scope=? AND paid_date=? AND amount=? LIMIT 1',
                                                          (site, item.day, item.amount)).fetchone())
        ):
            return replace(item, state='skipped', reason=CONFLICT)
        return item

    def _scope(self, site, zone):
        if self.book._site() != site or self.book._zone() != zone:
            raise CashbookError('站点或时区已切换，请重新预览', 409)

    async def preview(self, data, site, zone):
        if self.parse_lock.locked():
            raise CashbookError('正在解析另一份账单，请稍后再试', 429)
        async with self.parse_lock:
            kind, items = await asyncio.to_thread(parse_bill, data, site, zone)
        self._scope(site, zone)
        now = time.monotonic()
        while self.previews and (next(iter(self.previews.values()))[0] <= now or len(self.previews) >= MAX_PREVIEWS):
            self.previews.popitem(last=False)
        with self.book._lock:
            choices = {secrets.token_urlsafe(9): self._check(site, kind, item) for item in items}
        token = secrets.token_urlsafe(24)
        self.previews[token] = (now + TTL, site, zone, kind, choices)
        return {'format': kind, 'preview_id': token, 'rows': [row.project(key) for key, row in choices.items()]}

    def confirm(self, value):
        preview = self.previews.get(value.preview_id)
        if not preview or preview[0] <= time.monotonic():
            self.previews.pop(value.preview_id, None)
            raise CashbookError('账单预览已失效，请重新上传', 409)
        _, site, zone, kind, choices = preview
        self._scope(site, zone)
        book = self.book
        with book._lock, book._db:
            book._db.execute('BEGIN IMMEDIATE')
            seen = set()
            now = utcnow()
            for choice in value.rows:
                item = choices.get(choice.key)
                if choice.key in seen or item is None or item.state != 'ready':
                    raise CashbookError('只能选择预览中可导入的交易，且不可重复选择')
                seen.add(choice.key)
                if choice.amount is not None and _amount(choice.amount) != item.amount:
                    raise CashbookError('账单已提供实际收支金额，不能修改')
                checked = self._check(site, kind, item)
                if checked.state != 'ready':
                    raise CashbookError(checked.reason + '；本次选择均未入账', 409)
                icon = 'wechat' if kind == 'wechat' else 'alipay'
                entry_id = book._insert(site, {'date': item.day, 'paid_time': item.paid_time, 'direction': item.direction, 'category': item.category,
                    'amount': item.amount, 'person_raw': None, 'payment_icon': icon,
                    'payment_method': '微信支付' if icon == 'wechat' else '支付宝', 'note': '', 'reference': '',
                    'source': 'import', 'order_id': None}, now, item.digest)
                book._revise(book._entry(entry_id), 'import', None, now)
            book._audit('cashbook.import', 'operations', f'format={kind} count={len(seen)}')
        del self.previews[value.preview_id]
        return {'imported': len(seen)}


def install_bill_import(admin_api, book, admin, bound_site, limit):
    imports = BillImports(book)
    management = [Depends(admin), Depends(bound_site)]

    @admin_api.post('/operations/import/preview', dependencies=management)
    async def bill_preview(request: Request):
        limit(request, 'operations.import.preview', 6)
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/octet-stream':
            raise HTTPException(415, '请直接上传原始账单文件')
        try:
            site, zone = book._site(), book._zone()
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_UPLOAD:
                    too_big()
                data.extend(chunk)
            return await imports.preview(bytes(data), site, zone)
        except CashbookError as exc:
            raise HTTPException(exc.status, exc.detail) from None

    @admin_api.post('/operations/import/confirm', dependencies=management)
    async def bill_confirm(value: Confirmation, request: Request):
        limit(request, 'operations.import.confirm', 12)
        try:
            return imports.confirm(value)
        except CashbookError as exc:
            raise HTTPException(exc.status, exc.detail) from None
