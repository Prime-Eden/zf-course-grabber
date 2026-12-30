"""Course directory pagination and complete-cache coordination.

The host provides context validity, the existing request policy and task locks.
No submission, grouping or monitor scheduling is implemented here.
"""
import re
import threading

if __package__:
    from . import course_catalog as catalog
    from .selection_context import hidden_inputs as _hidden_inputs
else:
    import course_catalog as catalog
    from selection_context import hidden_inputs as _hidden_inputs


GNMKDM = "N253512"
XK_HEAD    = "/xsxk/zzxkyzb_cxZzxkYzbDisplay.html"      # 补头：返回 hidden 字段合并进 head_data

XK_DISPLAY = "/xsxk/zzxkyzb_cxZzxkYzbPartDisplay.html"  # 课程列表（tmpList）

def _xk_url(path, gnmkdm=GNMKDM):
    """给选课族端点补上 gnmkdm 功能模块码（缺它会被教务误报为「无操作权限」）。

    Args:
        path: 端点路径，如 XK_SELECT。
        gnmkdm: 功能模块码，默认 N253512（学生选课）。

    Returns:
        带查询串的完整路径。path 已带查询串时按 & 追加。
    """
    sep = "&" if "?" in path else "?"
    return f"{path}{sep}gnmkdm={gnmkdm}"

BLOCK_WINDOW_SIZE = 10   # 每窗口跨 10 门课
BLOCK_MAX_WINDOWS = 100   # 单板块最多约 1000 门课，空窗口或无新增时提前结束
BLOCK_CACHE_TTL = 900      # 块缓存 15 分钟
SEARCH_PAGE_SIZE = 10     # 自研分页默认每页课程数（distinct 聚合后计数）

XK_PART_FIELDS = ('bklx_id', 'xqh_id', 'zyfx_id', 'njdm_id', 'bh_id', 'xbm',
                  'xslbdm', 'ccdm', 'xsbj', 'xkxnm', 'xkxqm', 'kkbk', 'rwlx', 'xklc')

XK_CLASS_FIELDS = ('bklx_id', 'xkxnm', 'xkxqm', 'xkkz_id', 'xqh_id', 'zyfx_id',
                   'njdm_id', 'bh_id', 'xbm', 'xslbdm', 'ccdm', 'xsbj',
                   'kklxdm', 'kkbk', 'rwlx', 'xklc', 'zyh_id')


class CourseDirectory:
    """Shared directory state and read-only catalog operations.

    Context, clock, request and enrichment hooks remain on the host manager.
    Inherited methods preserve existing call sites and test interception seams.
    """

    _parse_list = staticmethod(catalog.parse_list)
    _group_by_course = staticmethod(catalog.group_by_course)
    _filter_courses_by_keyword = staticmethod(catalog.filter_courses_by_keyword)

    def __init__(self):
        self._block_cache = {}
        self._block_cache_lock = threading.RLock()
        self._block_source = {}
        self._block_ts = {}

    def _block_scope(self, context):
        return self._round(context), tuple((c['kklxdm'], c['xkkz_id']) for c in context['categories'])

    def _load_block_fields(self, kk, context):
        """首板块已随入口补头。其他板块独立读取，不能改变监控的入口快照。"""
        categories = context['categories']
        cat = next((c for c in categories if c['kklxdm'] == kk), None)
        if not cat or not cat.get('xkkz_id'):
            return '当前入口无此板块'
        if not self._context_current(context) or context['phase_error']:
            return '板块入口已失效或轮次不明'
        first = context['fields']
        if not first.get('xklc') or not first.get('rwlx'):
            return '缺少入口轮次'
        if cat is categories[0]:
            return ''
        ok, text, error = self._xk_req(_xk_url(XK_HEAD) + '&layout=default',
            data={'xkkz_id': cat['xkkz_id'], 'xszxzt': '1', 'kspage': '0'}, retry=False)
        if not ok:
            return error or '板块补头失败'
        head = _hidden_inputs(text) if isinstance(text, str) else {}
        year, semester = context['term']
        expected = {'xkxnm': year, 'xkxqm': semester, 'kklxdm': kk, 'xkkz_id': cat['xkkz_id'],
                    'xklcmc': first.get('xklcmc')}
        if (not head.get('rwlx', '').strip() or head.get('xklc') != first['xklc']
                or any(v and head.get(k) and head[k] != v for k, v in expected.items())):
            return '板块补头缺失或与当前学期、轮次、板块不符'
        if not self._context_current(context):
            return '补头期间上下文已变化'
        context['block_fields'][kk] = {
            k: head.get(k, context['entry_fields'].get(k, '')) for k in XK_PART_FIELDS + XK_CLASS_FIELDS}
        return ''

    def _list_payload(self, kk, kspage, jspage, context=None):
        """构造 XK_DISPLAY 课程列表请求体（白名单 + 板块 + 窗口）。

        只发白名单字段 —— 全量 student_info（134 字段）会被教务判为异常
        并返回「出错啦！系统运行异常」错误页（见 XK_PART_FIELDS 注释）。

        ⚠️ 关键词（kcm）绝不进这里：块缓存必须用**无关键词的规范请求**构建，
        否则缓存会绑死首次查询的关键词（教务实测忽略 kcm，但不能赌它永远忽略）。
        """
        context = context or self._read_context()
        info = context['block_fields'].get(kk, context['fields'])
        data = {k: info.get(k, '') for k in XK_PART_FIELDS}
        data.update({
            "xkxnm": context["term"][0], "xkxqm": context["term"][1],
            "kklxdm": kk,
            "kspage": str(kspage),
            "jspage": str(jspage),
        })
        return data

    def _record_browse_sample(self, context, block, kind, payload):
        try:
            if self._context_current(context):
                import course_cache
                course_cache.record_sample(context, block, kind, payload)
        except Exception:
            pass

    @staticmethod
    def _collect_class_flags(flags, raw, kk, term, fields):
        year, semester = term
        expected = {'xkxnm': year, 'xkxqm': semester, 'kklxdm': kk,
                    'xklc': fields['xklc'], 'rwlx': fields['rwlx']}
        for row in raw:
            if any(row.get(k) not in (None, '') and str(row[k]) != v for k, v in expected.items()):
                raise ValueError('课程列表与当前板块、学期或轮次不符')
            cid = str(row.get('kch_id') or row.get('kch') or '')
            if not cid:
                continue
            pair = (row.get('cxbj'), row.get('fxbj'))
            # 同一课程跨窗口、跨班级必须一致。缺项或冲突后不再用后续行覆盖。
            if (any(type(v) not in (str, int, float) or not str(v).strip() for v in pair)
                    or flags.get(cid, pair) != pair):
                flags[cid] = None
            else:
                flags[cid] = pair

    def _fetch_block_rows(self, kk, max_windows=BLOCK_MAX_WINDOWS, context=None, sample=False):
        """抓取某板块**全部**课程行：按 10 门课一个窗口步进，跨窗口并集去重。

        2026-09-11 升级前 search_courses 只查第一个窗口（kspage=1,jspage=10），
        板块里第 11 门之后的课程全部漏掉（「数据结构」系列在板块 01 的第
        2/3 窗，关键词搜索恒 0 条——真实的用户可见缺陷）。

        教务不返回真实总数（totalResult 恒 0，见 search_courses docstring §1），
        无法预知窗口数，只能步进到「空窗口 / 无新行」为止；max_windows 是
        保险丝，防止教务行为变化时失控打爆接口。

        Returns:
            (rows, err)：rows 为去重后的行（沿用 _parse_list 键名，含 kklxdm）；
            仅正常空窗口结束时 err 为空。重复窗口不能证明已完整读取。
            出错时 rows 可能只有已抓到的部分（调用方判断后决定是否用旧缓存兜底）。
        """
        context = context or self._read_context()
        rows, seen = [], set()
        flags = {}
        sample_payload = None
        err = self._load_block_fields(kk, context)
        if err:
            if self._context_current(context):
                context['class_flags'].pop(kk, None)
                context['block_fields'].pop(kk, None)
            return [], err
        fields = context['block_fields'].get(kk, context['fields'])
        for w in range(1, max_windows + 1):
            if not self._context_current(context):
                return [], '查询期间上下文已变化'
            kspage = (w - 1) * BLOCK_WINDOW_SIZE + 1
            jspage = w * BLOCK_WINDOW_SIZE
            try:
                ok, payload, err = self._xk_req(
                    f"{XK_DISPLAY}?gnmkdm={GNMKDM}", method="POST",
                    data=self._list_payload(kk, kspage, jspage, context), expect_json=True, retry=False)
                if not ok:
                    break
                raw = payload.get('tmpList') if isinstance(payload, dict) else None
                flag = str(payload.get('flag', '1')) if isinstance(payload, dict) else ''
                if not isinstance(raw, list) or not (flag == '1' or (flag == '-1' and not raw and not payload.get('msg'))):
                    err = '课程列表响应异常，未完整读取'
                    break
                result = self._parse_list(payload)
                self._collect_class_flags(flags, raw, kk, context['term'], fields)
                if sample and w == 1:
                    sample_payload = payload
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                break
            rows_w = result.get("courses") or []
            if not rows_w:
                break                       # 空窗口 = 到底
            before = len(rows)
            for row in rows_w:
                key = (row.get('course_id'), row.get('class_id'))
                if not all(type(v) in (str, int) and str(v).strip() for v in key):
                    err = '课程列表缺少标识或板块不符'
                    break
                if key not in seen:
                    row['kklxdm'] = kk
                    seen.add(key)
                    rows.append(row)
            if err or len(rows) == before:
                err = err or '课程列表窗口重复，无法确认已完整读取'
                break
        else:
            err = '课程列表达到窗口上限，结果未完整，请稍后重试'
        with self._task_lock:
            if self._context_current(context):
                if not err:
                    context['class_flags'][kk] = flags
                else:
                    context['class_flags'].pop(kk, None)
        if sample and rows and not err:
            self._record_browse_sample(context, kk, 'list', sample_payload)
        return rows, err

    def _get_block_rows(self, kk, force=False, context=None, sample=False):
        context = context or self._read_context()
        term = context['term']
        key = (*term, kk or '')
        with self._block_cache_lock:
            old = self._block_cache.get(key)
            scope = self._block_scope(context)
            changed = old and old['scope'] != scope
            if changed:
                old = None
            if old and not force and self._now() - old['ts'] < BLOCK_CACHE_TTL:
                if self._block_source.get(key) != 'disk':
                    self._block_source[key] = 'memory'
                return old['rows'], '' if self._context_current(context) else '入口上下文已过期，显示历史数据'
            if not kk:
                rows, errors, times = [], [], []
                for category in context['categories']:
                    block = category['kklxdm']
                    values, error = self._get_block_rows(block, force=force, context=context, sample=sample)
                    rows.extend(values)
                    if error:
                        errors.append(error)
                        if not self._context_current(context):
                            return [], error
                        if error in ('throttle', 'session', 'verification'):
                            break
                    timestamp = self._block_ts.get((*term, block))
                    if timestamp is not None:
                        times.append(timestamp)
                child_keys = [(*term, category['kklxdm']) for category in context['categories']]
                if self._context_current(context):
                    self._block_source[key] = ('disk' if any(self._block_source.get(k) == 'disk' for k in child_keys) else 'live')
                    self._block_ts[key] = min(times) if times else None
                else:
                    return [], '查询期间上下文已变化'
                return rows, '; '.join(dict.fromkeys(errors))
            import course_cache
            # 磁盘留档没有轮次，已知切轮时不得把上一轮的留档当成当前结果。
            disk_rows, entry = (None, None) if changed else course_cache.get_block(*term, kk)
            if not force and not old and disk_rows:
                self._block_cache[key] = {'rows': disk_rows, 'ts': self._now(), 'scope': scope}
                self._block_source[key] = 'disk'
                self._block_ts[key] = entry.get('ts')
                return disk_rows, ''
            if not self._context_current(context):
                return (old['rows'] if old else disk_rows or []), '入口上下文已过期，显示历史数据'
            if sample:
                rows, error = self._fetch_block_rows(kk, context=context, sample=True)
            else:
                rows, error = self._fetch_block_rows(kk, context=context)
            if not self._context_current(context):
                return [], '查询期间上下文已变化，已丢弃旧结果'
            if not error:
                if force:
                    # 手动同步板块后，下一次展开班级也要取新明细。
                    for detail_key in list(self._class_cache):
                        if detail_key[1:4] == key:
                            del self._class_cache[detail_key]
                self._block_cache[key] = {'rows': rows, 'ts': self._now(), 'scope': scope}
                self._block_source[key] = 'live'
                self._block_ts[key] = self._now()
                if rows:
                    course_cache.save_block(*term, kk, rows)
                return rows, ''
            # Partial results cannot replace a complete cache from this term.
            if old:
                return old['rows'], error
            if disk_rows:
                self._block_source[key] = 'disk'
                self._block_ts[key] = entry.get('ts')
                return disk_rows, error
            return rows, error

    def _catalog_context(self, refresh):
        # 刷新列表时保留本次入口的人工学期确认。刷新入口仍会使旧确认失效。
        context = self._selection_context
        if not (self._context_current(context) and context['source'] == 'manual'):
            self._init_selection(force=refresh)
        return self._read_context()

    def snapshot_catalog(self):
        """只从本次完整的全板块查询生成离线目录。空板块允许，失败回落的旧行不混入。"""
        if self.status == 'running':
            raise ValueError('请先停止监控，再同步完整目录')
        context = self._catalog_context(refresh=True)
        if not self._context_current(context) or context['closed'] or not context['categories']:
            raise ValueError('当前没有可同步的课程板块，已有本地目录仍可使用')
        rows, error = self._get_block_rows('', force=True, context=context)
        if error or not rows or not self._context_current(context):
            raise ValueError('课程列表未完整更新，保留上次目录。' + (error or '请核对当前学期和开放状态'))
        return catalog.planning_catalog(rows, context['term'], context['categories'])

    def clear_block_cache(self):
        """清空课程块缓存（换轮次/学期或需要强制新鲜时用）。"""
        with self._block_cache_lock:
            self._block_cache.clear()
            self._block_source.clear()
            self._block_ts.clear()
            if self._selection_context:
                self._selection_context['class_flags'].clear()
                self._selection_context['block_fields'].clear()

    def search_courses(self, keyword="", category_kklxdm=None, page=1,
                       enrich=False, distinct=True, page_size=SEARCH_PAGE_SIZE,
                       refresh=False):
        """查询可选课程：整板块抓取 → 本地过滤聚合 → 自研分页。

        注意：接口返回的 tmpList 是**教学班**列表，同一门课会有多条
        （实测 59 条 = 10 门课，大学物理实验 28 个班、线性代数 14 个班）。
        因此默认 distinct=True 按课程号聚合，避免前端出现大量重复行；
        原始教学班明细保留在每条的 classes 字段里。

        enrich=True 时顺带补齐教师/时间/地点/余量（逐门课查班级列表，
        受教务限流约束，只补**当前页**前 LIMITED_ENRICH_MAX 门）。

        ⚠️⚠️ 分页与关键词：2026-09-11 实测定论，**别再按"bug"去修** ⚠️⚠️

        1) **教务不返回真实总数**。`totalResult`/`pageTotal` 并不在响应顶层，
           而是塞在 tmpList **每一条行内**，且恒为假值（`totalResult='0'`、
           `pageTotal=0`）；行内 `queryModel` 的 `totalCount`/`totalPage`/
           `totalResult` 同样全是 0。
           → 靠教务算「总页数」在物理上不可能，只能靠「返回条数 < 请求条数」
             或「本次返回为空」判定到底。

        2) **`kspage`/`jspage` 不是干净的 10 条一页窗口**。实测同一板块：
             kspage=1,  jspage=10  → 59 条（head=101177 tail=B15011）
             kspage=11, jspage=20  → 14 条（head=C15012 tail=301306）
             kspage=21, jspage=30  → 23 条（head=301386 tail=303315）
             kspage=1,  jspage=20  → 73 条
           数值随窗口变化，但既不等于窗口大小也不是稳定切片 ——
           教务内部另有排序/去重，**不要试图用算术预测条数**。
           → 升级方案：整板块逐窗口抓取并集（_fetch_block_rows），
             本地分页（page/page_size/total/has_more，借鉴 cookie9 cache 形态）。

        3) **关键词过滤在本接口不可用**。`kcm` / `kch` / `kcmc` / `kcmc_like`
           / `kch_like` / `keyword` / `searchKey` 全部无效（实测传
           `kcm='线性代数'` 与不传完全同结果：59 条、head/tail 一致）。
           **传教务不认识的参数名反而会让它返回 0 条**（实测 `page` /
           `rows` / `limit` / `offset` / `start` / `pageNum` / `currentPage`
           / `pageIndex` 一律 0 条）—— 参数污染效应。
           → 关键词过滤**只在本地区做**（_filter_courses_by_keyword）。
             升级后 kcm 不再发给教务：块缓存必须与关键词无关（规范请求），
             否则同一份缓存会绑死首次查询的关键词。
        """
        context = self._catalog_context(refresh)
        page = max(1, int(page or 1))
        # page_size<=0 => **不分页**（返回全部课程，由前端本地切页 → 翻页零请求）。
        # ⚠️ 不能用 `page_size or SEARCH_PAGE_SIZE`：0 会被 `or` 吞成默认值。
        try:
            _ps = int(page_size) if page_size is not None else SEARCH_PAGE_SIZE
        except (TypeError, ValueError):
            _ps = SEARCH_PAGE_SIZE
        page_size = 0 if _ps <= 0 else max(1, _ps)
        info = context['fields']
        cat = context['categories'][0] if context['categories'] else {}
        # 板块参数的哨兵语义（2026-09-11 修正）：
        #   None      -> 未指定：hidden kklxdm（实测空串）回落 tab[0]，即板块 01
        #   ''        -> 前端「全部」tab 的显式语义：全板块并集（_get_block_rows('')）。
        #                旧版这里会静默回落板块 01，"全部"名不副实（其他板块的课搜不到）
        #   '01' 等   -> 指定板块
        if category_kklxdm is None:
            kk = info.get('kklxdm') or cat.get('kklxdm', '')
        else:
            kk = category_kklxdm

        rows, err = self._get_block_rows(kk, force=refresh, context=context, sample=True)
        result = {"kklxdm": kk, "raw_total": len(rows), "courses": [],
                  "term": {"xnm": context["term"][0], "xqm": context["term"][1]},
                  "generation": context["generation"], "browse_id": context["browse_id"]}
        cache_key = (*context["term"], kk or "")
        result["source"] = self._block_source.get(cache_key, "memory")
        result['cache_ts'] = self._block_ts.get(cache_key)
        # 数据来自磁盘长期缓存（选课期已结束/教务不可达）时明确标注，
        # 前端显示「离线缓存 · 最后更新于 …」，用户仍可浏览并预先勾选期望课程。
        if self._block_source.get(cache_key) == 'disk':
            result["from_disk"] = True
            result["cache_ts"] = self._block_ts.get(cache_key)
        if err and not rows:
            # 一条数据都没有：如实报错（session/throttle/network），不装作"没课"
            result["error"] = err
            return result
        if err:
            # 有旧缓存兜底但刷新失败：标注，前端可提示"数据可能不是最新"
            result["stale"] = True
            result["error"] = err

        # 本地关键词过滤（教务侧不生效，此步是唯一真正起作用的过滤）
        if keyword:
            matches = self._filter_courses_by_keyword(rows, keyword)
            if distinct:
                # 同门课程可有多个公开课号。命中一个班时仍展示这门课的全部班级。
                ids = {row['course_id'] for row in matches}
                rows = [row for row in rows if row['course_id'] in ids]
            else:
                rows = matches
            result["keyword"] = keyword

        courses = self._group_by_course(rows) if distinct else rows
        if keyword:
            result["filtered_total"] = len(courses)

        # 自研分页：聚合后的条数本地可知，直接切片并回传分页元信息。
        # page_size==0 => 返回**全部**课程（前端本地切页 → 翻页零请求）。
        total = len(courses)
        if page_size == 0:
            page_rows = courses
            result.update({
                "page": 1, "page_size": 0, "total": total, "count": total,
                "pages": 1, "has_more": False, "courses": page_rows,
            })
        else:
            start = (page - 1) * page_size
            page_rows = courses[start:start + page_size]
            result.update({
                "page": page,
                "page_size": page_size,
                "total": total,
                "count": total,                               # cookie9 风格别名
                "pages": (total + page_size - 1) // page_size,
                "has_more": (start + page_size) < total,
                "courses": page_rows,
            })

        # 补齐班级信息（教师/时间/地点/余量）——只补当前页，enrich_courses
        # 内部自带 LIMITED_ENRICH_MAX 上限与限流闸门。
        # 全量模式仅展示列表，页面展开单门时再查询详情。
        if enrich and page_rows and page_size != 0:
            ids = [c["course_id"] for c in page_rows]
            # 每门课用**自己的板块码**查班级列表：通识选修课在板块 10，
            # 用默认 01 查会返回 0 条（前端「余量待查」，而官网能看到）。
            # kklxdm 取自课程行（教务返回自带），零额外请求。
            kk_map = {c["course_id"]: (c.get("kklxdm") or None) for c in page_rows}
            detail = self.enrich_courses(ids, kklxdm_map=kk_map, context=context)
            for c in page_rows:
                d = detail.get(c["course_id"])
                if not d or d.get("error"):
                    continue
                for k in ("teacher", "time", "location", "weeks",
                          "capacity", "selected", "remaining", "is_full"):
                    if d.get(k) not in (None, ""):
                        c[k] = d[k]
                c["classes"] = d.get("classes") or []
                c["class_count"] = len(c["classes"])
                c["detail_loaded"] = True
        return result

    def find_course_category(self, course_id, max_pages=1, context=None):
        context = context or self._read_context()
        key = (*context['term'], context['generation'], str(course_id).strip())
        if key in self._course_category:
            return self._course_category[key]
        for cat in context['categories']:
            rows, error = self._get_block_rows(cat['kklxdm'], context=context)
            if error:
                continue
            if any(str(row.get('course_id')) == str(course_id) for row in rows):
                if self._context_current(context):
                    self._course_category[key] = cat
                return cat
        fallback = context['categories'][0] if context['categories'] else {}
        if self._context_current(context):
            self._course_category[key] = fallback
        return fallback
