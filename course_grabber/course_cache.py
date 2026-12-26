# -*- coding: utf-8 -*-
"""选课列表**磁盘**缓存（2026-09-14）。

为什么要磁盘缓存（与内存块缓存的分工）：
    内存块缓存（courses.BLOCK_CACHE_TTL=300）只解决「5 分钟内重复浏览」；
    一旦选课期结束或教务不可达，列表接口会失效。而用户需要在**未开放选课**时
    就能浏览课程列表、预先勾选期望课程，等开放后自动批量提交。
    所以需要一份**跨进程、跨选课期**的长期留档。

结构（course_cache.json）：
    {
      "2026|3|01": {"term": "2026-3", "block": "01", "ts": 1789..., "count": 59,
                    "source": "selection",
                    "rows": [ ...原始课程行... ]},
      ...
    }
    键 = "<xnm>|<xqm>|<板块码>"，rows 存**原始教学班行**（与 _fetch_block_rows 同构），
    ts 为采集时间，source 区分本机抓取（selection）、导入（import）和旧留档（legacy）。
    query_version 区分查询口径；旧本机留档只供导出，用户明确导入的历史列表仍可浏览。

并发：Flask 多线程访问，读写都持模块级锁；写盘用「临时文件 + 原子替换」。
"""
import json
import os
import threading
import time
from copy import deepcopy
import hashlib
import re

CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          'course_cache.json')
_lock = threading.RLock()
_cache = None          # 惰性加载：{key: entry}
# 测试开关：置 True 时所有读写短路（单元测试用它隔离，避免测试间互相污染
# 或被真实 course_cache.json 影响而出现假通过/假失败）
DISABLED = False
# 2 表示列表查询不再把板块码误传为 filter_list[0]。
QUERY_VERSION = 2
SAMPLE_SWITCH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             'local', 'diagnostics', 'record')


def _sample_id(value, prefix):
    if not isinstance(value, str) or not re.fullmatch(r'[\w-]{1,128}', value, re.ASCII):
        return ''
    return prefix + hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]


def record_sample(context, block, kind, payload):
    """被动留存最多三组白名单样本，任何记录失败均不影响浏览。"""
    try:
        if not os.path.isdir(SAMPLE_SWITCH):
            return
        year, semester = context['term']
        if (not re.fullmatch(r'\d{4}', year) or semester not in ('3', '12')
                or not isinstance(block, str) or not re.fullmatch(r'\d{1,4}', block)):
            return
        with _lock:
            directory = os.path.join(SAMPLE_SWITCH, 'samples')
            path = os.path.join(directory, '%s-%s-%s.json' % (year, semester, block))
            if os.path.isfile(path):
                with open(path, encoding='utf-8') as file:
                    sample = json.load(file)
            else:
                if kind != 'list':
                    return
                if os.path.isdir(directory) and len(os.listdir(directory)) >= 3:
                    return
                sample = {'version': 1, 'term': [year, semester], 'block': block,
                          'captured_at': time.time(), 'entry': context.get('sample_entry')}
            if kind == 'list':
                if 'list' in sample or not sample['entry'] or not isinstance(payload, dict):
                    return
                raw = payload.get('tmpList')
                if payload.get('flag') not in ('1', 1) or not isinstance(raw, list) or not raw:
                    return
                course = _sample_id(raw[0].get('kch_id') or raw[0].get('kch'), 'course-')
                rows = []
                for row in raw:
                    if not isinstance(row, dict):
                        continue
                    cid = _sample_id(row.get('kch_id') or row.get('kch'), 'course-')
                    jid = _sample_id(row.get('jxb_id'), 'class-')
                    if cid == course and course and jid:
                        rows.append({'kch_id': cid, 'kcmc': '示例课程', 'jxb_id': jid,
                                     'jxbmc': '示例教学班', 'kklxdm': block})
                    if len(rows) == 3:
                        break
                if not rows:
                    return
                sample['list'] = {'flag': '1', 'tmpList': rows}
            elif kind == 'classes':
                if 'classes' in sample or not isinstance(payload, tuple):
                    return
                course_id, raw = payload
                if (_sample_id(course_id, 'course-') != sample['list']['tmpList'][0]['kch_id']
                        or not isinstance(raw, list)):
                    return
                rows = []
                class_ids = {row['jxb_id'] for row in sample['list']['tmpList']}
                for row in raw:
                    if not isinstance(row, dict):
                        continue
                    jid = _sample_id(row.get('do_jxb_id') or row.get('jxb_id'), 'class-')
                    if jid in class_ids:
                        rows.append({'do_jxb_id': jid, 'jxb_id': jid,
                                     'jxbmc': '示例教学班',
                                     'sksj': '星期一第1-2节{1-16周}'})
                        for key in ('jxbrl', 'yxzrs', 'xf'):
                            value = str(row.get(key, ''))
                            if re.fullmatch(r'\d{1,5}(\.\d{1,2})?', value):
                                rows[-1][key] = value
                    if len(rows) == 3:
                        break
                if not rows:
                    return
                sample['classes'] = rows
            else:
                return
            if not os.path.isdir(directory):
                os.mkdir(directory)
            tmp = path + '.tmp'
            try:
                with open(tmp, 'w', encoding='utf-8') as file:
                    json.dump(sample, file, ensure_ascii=False)
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
    except Exception:
        pass


def _key(xnm, xqm, block):
    return '%s|%s|%s' % (xnm or '', xqm or '', block or '')


def _load():
    global _cache
    if _cache is not None:
        return _cache
    try:
        with open(CACHE_FILE, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict) or not all(isinstance(e, dict) for e in data.values()):
        raise ValueError('课程缓存格式错误')
    for entry in data.values():
        entry.setdefault('source', 'legacy')
    _cache = data
    return _cache


def _flush_locked(data):
    """原子替换成功后才公布新快照，失败时内存与磁盘仍指向上一次留档。"""
    global _cache
    tmp = CACHE_FILE + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, CACHE_FILE)
    except (OSError, TypeError, ValueError):
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    _cache = data


def _entry(xnm, xqm, block, rows, ts, source):
    return {
        'term': '%s-%s' % (xnm, xqm),
        'block': block,
        'ts': ts,
        'source': source,
        'count': len(rows),
        'rows': deepcopy(rows),
    }


def save_block(xnm, xqm, block, rows):
    """把某板块的原始行落盘。rows 为空时不覆盖已有缓存（避免把好数据擦掉）。"""
    if DISABLED or not rows:
        return False
    with _lock:
        data = _load().copy()
        entry = _entry(xnm, xqm, block, rows, time.time(), 'selection')
        entry['query_version'] = QUERY_VERSION
        data[_key(xnm, xqm, block)] = entry
        try:
            _flush_locked(data)
        except (OSError, TypeError, ValueError):
            return False
        return True


def _offline_entry(entry):
    """导出保留原值。浏览时禁止用历史容量和人数重新推算实时余量。"""
    snapshot = deepcopy(entry)
    for row in snapshot['rows']:
        for field in ('capacity', 'selected', 'remaining'):
            if field in row:
                row[field] = ''
        row.pop('is_full', None)
        row.pop('classes', None)
        if 'detail_loaded' in row:
            row['detail_loaded'] = False
    return snapshot


def _readable(entry):
    # import 是用户明确选择的历史数据，不代表已由新版查询验证完整性。
    return (entry.get('source') == 'import'
            or entry.get('query_version') == QUERY_VERSION)


def get_block(xnm, xqm, block):
    """旧查询留档只供导出；当前版本或用户主动导入返回 (rows, entry)。"""
    if DISABLED:
        return None, None
    with _lock:
        e = _load().get(_key(xnm, xqm, block))
    if not e or not e.get('rows') or not _readable(e):
        return None, None
    e = _offline_entry(e)
    return e['rows'], e


def get_any_block(xnm, xqm):
    """按板块码聚合**全部**磁盘缓存（用于「全部板块」离线渲染）。

    Returns: (rows, entries) —— rows 已按 class_id 去重合并。
    """
    if DISABLED:
        return None, []
    with _lock:
        items = [_offline_entry(e) for k, e in _load().items()
                 if k.startswith('%s|%s|' % (xnm or '', xqm or ''))
                 and _readable(e) and e.get('rows')]
    if not items:
        return None, []
    seen, out = set(), []
    for e in items:
        for r in e.get('rows') or []:
            cid = str(r.get('class_id') or '') or id(r)
            if cid in seen:
                continue
            seen.add(cid)
            out.append(r)
    return out, items


def status(xnm=None, xqm=None):
    """缓存概况（供前端显示「数据缓存于 …」）：按时间倒序。"""
    with _lock:
        items = list(_load().items())
    prefix = '%s|%s|' % (xnm or '', xqm or '') if xnm else None
    out = []
    for k, e in items:
        if prefix and not k.startswith(prefix):
            continue
        out.append({
            'key': k,
            'term': e.get('term'),
            'block': e.get('block'),
            'count': e.get('count'),
            'ts': e.get('ts'),
            'source': e['source'],
            'query_version': e.get('query_version'),
            'readable': _readable(e),
            'saved_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(e.get('ts') or 0)),
        })
    out.sort(key=lambda x: x.get('ts') or 0, reverse=True)
    return out


def clear(xnm=None, xqm=None):
    """清空（可只清某学期）。返回清掉的条数。"""
    with _lock:
        c = _load()
        prefix = '%s|%s|' % (xnm or '', xqm or '') if xnm else None
        kept = {k: v for k, v in c.items() if prefix and not k.startswith(prefix)}
        if len(kept) != len(c):
            _flush_locked(kept)
        return len(c) - len(kept)


def raw_dump(xnm=None, xqm=None):
    """导出缓存原始结构（供 /api/cache/export 下载到本地）。"""
    with _lock:
        c = _load()
        prefix = '%s|%s|' % (xnm or '', xqm or '') if xnm else None
        return {k: deepcopy(v) for k, v in c.items()
                if (not prefix or k.startswith(prefix)) and v.get('rows')}


def _import_entry(key, value):
    """兼容旧导出缺省的元数据，拒绝错期、错板块或残缺的留档。"""
    parts = key.split('|') if isinstance(key, str) else []
    if len(parts) != 3 or not all(parts) or not isinstance(value, dict):
        return None
    xnm, xqm, block = parts
    term = '%s-%s' % (xnm, xqm)
    if value.get('term', term) != term or value.get('block', block) != block:
        return None
    rows, ts = value.get('rows'), value.get('ts')
    if not isinstance(rows, list) or not rows or value.get('count', len(rows)) != len(rows):
        return None
    for row in rows:
        if not isinstance(row, dict) or not row.get('class_id'):
            return None
        if any(type(row.get(k, '')) not in (str, int) for k in ('class_id', 'course_id')):
            return None
    if type(ts) not in (int, float) or ts <= 0:
        return None
    try:
        time.localtime(ts)  # 与 status 一致，拒绝非有限或超出可显示范围的时间
    except (OverflowError, OSError, ValueError):
        return None
    entry = _entry(xnm, xqm, block, rows, ts, 'import')
    if type(value.get('query_version')) is int and value['query_version'] > 0:
        entry['query_version'] = value['query_version']
    return entry


def merge_dump(dump):
    """导入（合并）外部缓存：**同键取 ts 较新者**，避免旧数据覆盖新数据。

    同时间的旧查询留档可由用户明确导入启用。返回实际合并的板块数。
    """
    if not isinstance(dump, dict):
        return 0
    n = 0
    with _lock:
        c = _load().copy()
        for k, v in dump.items():
            entry = _import_entry(k, v)
            if entry is None:
                continue
            old = c.get(k)
            if old:
                old_ts = old.get('ts') or 0
                if old_ts > entry['ts'] or (old_ts == entry['ts'] and _readable(old)):
                    continue
            c[k] = entry
            n += 1
        if n:
            _flush_locked(c)
    return n
