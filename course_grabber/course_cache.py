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
                    "rows": [ ...原始课程行... ]},
      ...
    }
    键 = "<xnm>|<xqm>|<板块码>"，rows 存**原始教学班行**（与 _fetch_block_rows 同构），
    这样磁盘缓存与网络抓取走完全相同的下游聚合/筛选逻辑，不存在两套解析。

并发：Flask 多线程访问，读写都持模块级锁；写盘用「临时文件 + 原子替换」。
"""
import json
import os
import threading
import time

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
        _cache = data if isinstance(data, dict) else {}
    except Exception:
        _cache = {}
    return _cache


def _flush_locked():
    """原子写盘：先写 .tmp 再 os.replace，避免中断产生半截文件。"""
    tmp = CACHE_FILE + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(_cache, f, ensure_ascii=False)
        os.replace(tmp, CACHE_FILE)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def save_block(xnm, xqm, block, rows):
    """把某板块的原始行落盘。rows 为空时不覆盖已有缓存（避免把好数据擦掉）。"""
    if DISABLED or not rows:
        return False
    with _lock:
        c = _load()
        k = _key(xnm, xqm, block)
        c[k] = {
            'term': '%s-%s' % (xnm or '', xqm or ''),
            'block': block or '',
            'ts': time.time(),
            'count': len(rows),
            'rows': rows,
        }
        return _flush_locked()


def get_block(xnm, xqm, block):
    """取某板块的磁盘缓存，返回 (rows, entry) 或 (None, None)。"""
    if DISABLED:
        return None, None
    with _lock:
        e = _load().get(_key(xnm, xqm, block))
    if not e or not e.get('rows'):
        return None, None
    return e['rows'], e


def get_any_block(xnm, xqm):
    """按板块码聚合**全部**磁盘缓存（用于「全部板块」离线渲染）。

    Returns: (rows, entries) —— rows 已按 class_id 去重合并。
    """
    if DISABLED:
        return None, []
    with _lock:
        items = [e for k, e in _load().items()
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
            'saved_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(e.get('ts') or 0)),
        })
    out.sort(key=lambda x: x.get('ts') or 0, reverse=True)
    return out


def clear(xnm=None, xqm=None):
    """清空（可只清某学期）。返回清掉的条数。"""
    global _cache
    with _lock:
        c = _load()
        prefix = '%s|%s|' % (xnm or '', xqm or '') if xnm else None
        keys = [k for k in c if (not prefix or k.startswith(prefix))]
        for k in keys:
            c.pop(k, None)
        _flush_locked()
        return len(keys)


def raw_dump(xnm=None, xqm=None):
    """导出缓存原始结构（供 /api/cache/export 下载到本地）。"""
    with _lock:
        c = _load()
        prefix = '%s|%s|' % (xnm or '', xqm or '') if xnm else None
        return {k: v for k, v in c.items()
                if (not prefix or k.startswith(prefix)) and v.get('rows')}


def merge_dump(dump):
    """导入（合并）外部缓存：**同键取 ts 较新者**，避免旧数据覆盖新数据。

    返回实际合并（新增/更新）的板块数。
    """
    if not isinstance(dump, dict):
        return 0
    n = 0
    with _lock:
        c = _load()
        for k, v in dump.items():
            if not isinstance(v, dict) or not v.get('rows'):
                continue
            old = c.get(k)
            if old and (old.get('ts') or 0) >= (v.get('ts') or 0):
                continue
            c[k] = v
            n += 1
        if n:
            _flush_locked()
    return n
