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

并发：Flask 多线程访问，读写都持模块级锁；写盘用「临时文件 + 原子替换」。
"""
import json
import os
import threading
import time
from copy import deepcopy

CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          'course_cache.json')
_lock = threading.RLock()
_cache = None          # 惰性加载：{key: entry}
# 测试开关：置 True 时所有读写短路（单元测试用它隔离，避免测试间互相污染
# 或被真实 course_cache.json 影响而出现假通过/假失败）
DISABLED = False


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
        data[_key(xnm, xqm, block)] = _entry(xnm, xqm, block, rows, time.time(), 'selection')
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


def get_block(xnm, xqm, block):
    """取某板块的磁盘缓存，返回 (rows, entry) 或 (None, None)。"""
    if DISABLED:
        return None, None
    with _lock:
        e = _load().get(_key(xnm, xqm, block))
    if not e or not e.get('rows'):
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
                 if k.startswith('%s|%s|' % (xnm or '', xqm or ''))]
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
    return _entry(xnm, xqm, block, rows, ts, 'import')


def merge_dump(dump):
    """导入（合并）外部缓存：**同键取 ts 较新者**，避免旧数据覆盖新数据。

    返回实际合并（新增/更新）的板块数。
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
            if old and (old.get('ts') or 0) >= entry['ts']:
                continue
            c[k] = entry
            n += 1
        if n:
            _flush_locked(c)
    return n
