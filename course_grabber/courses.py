# Course module - domain model for course monitoring and sniping
import contextlib
import json, re, time, threading, random
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

if __package__:
    from . import course_catalog as catalog
else:  # run.py 和本地工具从 course_grabber 目录直接导入
    import course_catalog as catalog

course_group_of = catalog.course_group_of
parse_weeks = catalog.parse_weeks

GNMKDM = "N253512"

# ⚠️ 所有选课族端点都必须带 ?gnmkdm=N253512，缺了教务会回**误导性错误**。
# 这是本项目最贵的坑，2026-09-11 选课期实测定位：
#
#   端点                      不带 gnmkdm                带 ?gnmkdm=N253512
#   ----------------------    ------------------------   ------------------------
#   XK_SELECT（选课提交）     {"msg":"无操作权限！"}      {"flag":"1"}=成功
#                                                        或真实业务报错（时间冲突等）
#   XK_DROP（退课提交）       "无操作权限！"              "1"=成功
#   XK_HEAD（补头）           500                        hidden 字段正常
#
# 教务不会回「缺参数」——它回的是「无操作权限！」，完全指向权限问题，
# 让人误以为账号没资格 / 不在选课名单 / 培养方案不对，实际只是少了功能模块码。
# 排查任何一个"看起来像权限问题"的教务报错，**先确认 URL 带了 gnmkdm**。
XK_INDEX   = "/xsxk/zzxkyzb_cxZzxkYzbIndex.html"
XK_HEAD    = "/xsxk/zzxkyzb_cxZzxkYzbDisplay.html"      # 补头：返回 hidden 字段合并进 head_data
XK_DISPLAY = "/xsxk/zzxkyzb_cxZzxkYzbPartDisplay.html"  # 课程列表（tmpList）
XK_CLASSES = "/xsxk/zzxkyzbjk_cxJxbWithKchZzxkYzb.html"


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


# 选课提交端点：两版参考实现不一致（zfn_api 无 jk，VanceCoursePro 有 jk）。
# 2026-09-11 选课期实测：无 jk 版 + gnmkdm 实测返回 {"flag":"1"}（选课成功），
# 故沿用无 jk 版；jk 版保留为备选（若某校路由只认带 jk 的端点再切换）。
XK_SELECT_CANDIDATES = (
    "/xsxk/zzxkyzb_xkBcZyZzxkYzb.html",     # 现用（zfn_api，选课期实测成功）
    "/xsxk/zzxkyzbjk_xkBcZyZzxkYzb.html",   # 备选（VanceCoursePro）
)
XK_SELECT = XK_SELECT_CANDIDATES[0]
XK_DROP = "/xsxk/zzxkyzb_tuikBcZzxkYzb.html"

# 非选课期提示（教务文案，用于区分"没开放"和"接口坏了"）
NODATA_MESSAGE = "对不起，当前不属于选课阶段"

# 选课请求闸门：并发上限 + 最小间隔，防止多任务轮询打爆教务接口。
# ponytail: 单进程内存闸门即可；需要跨进程时再换文件锁/redis。
XK_MAX_CONCURRENT = 2
XK_MIN_INTERVAL = 0.30   # 秒
XK_MAX_RETRY = 2         # 仅查询遇到网络异常或限流时重试
XK_TIMEOUT = 10          # ponytail: 抢课场景宁可快速失败重试，不要长阻塞

# 课程列表补齐班级信息的默认上限。
# 教师/时间/地点/余量只在班级列表接口（每门课一次请求），而教务限流严格，
# 全量补 59 门会把用户卡在加载上。默认只补前 N 门，前端可按需再查单门详情。
LIMITED_ENRICH_MAX = 12

# ---- 课程块抓取 + 自研分页（2026-09-11 升级，借鉴 cookie9 的 cache 形态）----
# kspage/jspage 的真实语义是「10 门课一个窗口」（不是 10 条一页，见
# search_courses docstring §2 实测表）。旧实现只查第一个窗口，板块里
# 第 11 门之后的课全部漏掉（「数据结构」系列在板块 01 的第 2/3 窗）。
BLOCK_WINDOW_SIZE = 10   # 每窗口跨 10 门课
BLOCK_MAX_WINDOWS = 10    # 单板块最多抓 10 个窗口（≈100 门课），保险丝防失控
# TTL 300s（2026-09-11 高峰期反馈「每次点击都在抓全板块」后由 60 加长）：
# 列表仅用于浏览/板块反查，实时余量走班级详情与监控热路径，不受此缓存影响。
# 前端有手动「刷新」按钮可强制绕过（refresh=True）。
BLOCK_CACHE_TTL = 900      # 块缓存 15 分钟：选课期内课程列表几乎不变，
                           # 原 300s 太短，翻页/重查常撞上"整板块重抓"（2~3 秒卡顿）
SEARCH_PAGE_SIZE = 10     # 自研分页默认每页课程数（distinct 聚合后计数）
# 班级列表缓存：详情/补齐用（use_cache=True），监控热路径不缓存保持实时。
# 高峰期页内 10 门课连发 10 个班级请求必触发教务限流（连续 >5 次被拒），
# 缓存 + 限流早停是「容量不可查」的解药。
CLASS_CACHE_TTL = 30

# 说明：rwlx/xklc 默认值取自 VanceCoursePro 的成功抓包（HAR），是"请求"参数。
# 学长 2026/1 缓存里观测到的 rwlx=1/xklc=2 是"响应"字段，不代表请求该这么发。
# 真正权威的是页面 hidden 值：_context_fields 会用 info.get('rwlx') 覆盖这里的默认。
CLASS_LIST_DEFAULTS = {
    "rwlx": "2", "xkly": "0", "bklx_id": "0", "sfkkjyxdxnxq": "0",
    "kzkcgs": "0", "xqh_id": "1", "jg_id": "28",
    "zyfx_id": "wfx", "txbsfrl": "0",
    "bh_id": "",                       # 班号，参考实现从 head_data 取，此处先占位
    "xbm": "1", "xslbdm": "421", "mzm": "01", "xz": "4", "ccdm": "3",
    "xsbj": "1", "sfkknj": "0", "gnjkxdnj": "0", "sfkkzy": "0", "kzybkxy": "0",
    "sfznkx": "0", "zdkxms": "0", "sfkxq": "1", "sfkcfx": "0",
    "bbhzxjxb": "0", "kkbk": "0", "kkbkdj": "0", "bklbkcj": "0",
    "xkxskcgskg": "1",
    "rlkz": "0", "cdrlkz": "0", "rlzlkz": "1",
    "jxbzcxskg": "0", "xklc": "1", "cxbj": "0", "fxbj": "0",
}

SELECT_DEFAULTS = {
    "rwlx": "2",
    "rlkz": "0",
    "cdrlkz": "0",
    "rlzlkz": "1",
    "sxbj": "1",
    "xxkbj": "0",
    "qz": "0",
    "cxbj": "0",
    "xklc": "1",
    "jcxx_id": "",
}

DROP_DEFAULTS = {
    "txbsfrl": "0",
}

# ---- 列表类请求的 payload 白名单（2026-09-10 实测得出）----
# 教务对 payload 字段数敏感：发送全量 student_info（134 字段）会被直接拒绝，
# 返回 HTML 错误页「出错啦！系统运行异常，请稍后再试」；按白名单精简后正常返回 tmpList。
#   课程列表：13 字段 + kklxdm + filter_list[0] + kspage + jspage = 17 -> 59 门
#   班级列表：16 字段 + kch_id = 17 -> 14 条
# 另注意 filter_list[0] 必传，缺它课程列表会超时/无响应。
XK_PART_FIELDS = ('bklx_id', 'xqh_id', 'zyfx_id', 'njdm_id', 'bh_id', 'xbm',
                  'xslbdm', 'ccdm', 'xsbj', 'xkxnm', 'xkxqm', 'kkbk', 'rwlx')

XK_CLASS_FIELDS = ('bklx_id', 'xkxnm', 'xkxqm', 'xkkz_id', 'xqh_id', 'zyfx_id',
                   'njdm_id', 'bh_id', 'xbm', 'xslbdm', 'ccdm', 'xsbj',
                   'kklxdm', 'kkbk', 'rwlx', 'zyh_id')


# ---- 选课请求闸门：限流 + 重试 + 错误分类 ----
# 仅选课链路使用（CourseManager._xk_req），auth._req 及其他模块行为不受影响。

_xk_sem = threading.BoundedSemaphore(XK_MAX_CONCURRENT)
_xk_last = [0.0]
_xk_lock = threading.Lock()


@contextlib.contextmanager
def xk_gate(urgent=False):
    """限流闸门：并发上限 + 最小间隔（预约制，避免多线程同时放行）。

    urgent=True 用于"发现余量 → 立即提交"，跳过排队但仍受并发上限约束，
    保证抢课响应不被轮询拖慢。
    """
    with _xk_sem:
        if not urgent:
            with _xk_lock:
                now = time.time()
                slot = max(now, _xk_last[0] + XK_MIN_INTERVAL)
                _xk_last[0] = slot
                wait = slot - now
            if wait > 0:
                time.sleep(wait)
        yield


def _write_receipt(payload):
    """兼容教务返回的 JSON、纯文本状态码和已解析的回执。"""
    if isinstance(payload, str):
        try:
            return json.loads(payload)
        except json.JSONDecodeError:
            return payload.strip()
    return payload


def _write_status(receipt):
    """只接受明确且一致的状态。flag 允许数字和字符串，不能把布尔值当成 1。"""
    if 'flag' in receipt:
        status = {'1': True, '0': False, '-1': False}.get(str(receipt['flag']))
        if 'ok' in receipt and receipt['ok'] is not status:
            return None
        return status
    ok = receipt.get('ok')
    return ok if isinstance(ok, bool) else None


def _write_error(err, detail=None):
    if err == 'cancelled':
        return {'err': err, 'msg': '操作已取消，未发送请求'}
    reason = detail or {
        'network': '网络异常',
        'throttle': '教务系统限流',
        'session': '会话已过期，请重新登录',
    }.get(err, '未收到有效回执')
    return {'err': err, 'outcome_unknown': True,
            'msg': f'{reason}，操作结果未知，请先复核已选列表'}


def _hidden_inputs(html):
    """收集页面全部 hidden input（与 work/capture_xk_fixture.py 同逻辑）。"""
    out = {}
    for tag in re.findall(r'<input[^>]*type=["\']?hidden["\']?[^>]*>', html or '', re.I):
        name = re.search(r'name=["\']([^"\']+)["\']', tag)
        value = re.search(r'value=["\']([^"\']*)["\']', tag)
        if name:
            out[name.group(1)] = value.group(1) if value else ''
    return out


class TaskStatus(Enum):
    IDLE = "idle"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    STOPPED = "stopped"


class CourseInfo:
    def __init__(self, course_id, name="", teacher="", time="", location="", weeks="", credit="", category="", classes=None):
        self.course_id = course_id
        self.name = name
        self.teacher = teacher
        self.time = time
        self.location = location
        self.weeks = weeks
        self.credit = credit
        self.category = category
        self.classes = classes or []

    def to_dict(self):
        return {
            "id": self.course_id,
            "name": self.name,
            "teacher": self.teacher,
            "time": self.time,
            "location": self.location,
            "weeks": self.weeks,
            "credit": self.credit,
            "category": self.category,
            "classes": [c.to_dict() for c in self.classes],
        }


@dataclass
class GrabTask:
    task_id: str
    course: CourseInfo
    target_jxb_id: str = ""
    interval: float = 2.0
    status: TaskStatus = TaskStatus.IDLE
    attempt_count: int = 0
    last_message: str = ""
    last_result: str = ""
    last_checked_at: float = field(default_factory=time.time)
    added_at: float = field(default_factory=time.time)
    # 默认跟随当前选课学期 2026-2027-1（xqm: 3=第一学期, 12=第二学期）
    xnm: str = '2026'
    xqm: str = '3'
    log: list = field(default_factory=list)

    def add_log(self, msg):
        ts = time.strftime("%H:%M:%S")
        self.log.append(f"[{ts}] {msg}")
        if len(self.log) > 200:
            self.log = self.log[-200:]

    def to_dict(self):
        return {
            "task_id": self.task_id,
            "course_id": self.course.course_id,
            "course_name": self.course.name,
            "target_jxb_id": self.target_jxb_id,
            "interval": self.interval,
            "status": self.status.value,
            "attempts": self.attempt_count,
            "last_msg": self.last_message,
            "last_result": self.last_result,
            "last_checked_at": self.last_checked_at,
            "log": self.log,
        }


class CourseManager:
    _parse_list = staticmethod(catalog.parse_list)
    _parse_classes = staticmethod(catalog.parse_classes)
    _class_item = staticmethod(catalog.class_item)
    _group_by_course = staticmethod(catalog.group_by_course)
    _filter_courses_by_keyword = staticmethod(catalog.filter_courses_by_keyword)

    def __init__(self, session):
        self.session = session
        # 启停和轮询结果写回共用一把锁，查询、提交及等待都在锁外。
        self._task_lock = threading.RLock()
        self._writes = {}
        self._drops = {}
        self._write_sequence = 0
        self._start_generation = 0
        self.tasks: dict[str, GrabTask] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._stop_events: dict[str, threading.Event] = {}
        self.status = "idle"
        self.last_global_result = None
        self.max_tasks = 10
        self._initialized = False
        self._categories = []
        self._filters = {}
        # 2026-2027-1 学期（第三阶段选课目标学期）。此前为 2025/12（上学期），
        # 学期不对会导致提交/查询全部落空。xqm: 3=第一学期, 12=第二学期。
        self.xnm = '2026'
        self.xqm = '3'
        # 选课期状态（供上层区分"没开放"和"接口坏了"，不再静默返回空）
        self.selection_open = False
        self.selection_state = ''        # open / not_open / session / throttle / network
        self.selection_message = ''
        # 提交端点（端点有 jk/无 jk 两版分歧，验证后可切换，见 XK_SELECT_CANDIDATES）
        # 必须带 gnmkdm，否则教务回误导性的「无操作权限！」
        self._select_url = _xk_url(XK_SELECT)
        # 补头失败留痕（见 _init_selection）：轮次码拿不到时上层应提示用户
        self._head_error = ''
        # 轮次码是否用了硬编码兜底（True 表示 rwlx/xklc 不可信）
        self._rwlx_xklc_fallback = False
        # 课程号 -> 所属板块 tab 的缓存（见 find_course_category）
        self._course_category = {}
        # 抢课自动化提交前的风险确认门（借鉴 cookie9 accept-risk，见 /api/monitor/start）
        self.risk_accepted = False
        # 课程块缓存 {kklxdm 或 ''(全部板块): {'rows': [...], 'ts': float}}，见 _get_block_rows
        self._block_cache = {}
        # ''（全部板块）聚合会递归取各板块缓存，需可重入锁
        self._block_cache_lock = threading.RLock()
        # 块缓存的数据来源：'live'（本次抓取）/ 'disk'（回落磁盘长期缓存）。
        # 选课期结束或教务不可达时用磁盘缓存兜底，前端据此提示「离线数据」。
        self._block_source = {}
        self._block_ts = {}
        # 班级列表缓存 {(course_id, xnm, xqm, kklxdm): {'data':..., 'ts':...}}
        # 仅 use_cache=True 的调用方（详情/补齐）读写；监控热路径不缓存保持实时。
        # 高峰期页内 10 门课连发 10 个班级请求必触发教务限流（连续 >5 次被拒）。
        self._class_cache = {}

    def _now(self):
        return time.time()

    # -- 选课请求层：闸门 + 重试 + 错误分类 --

    @staticmethod
    def _looks_logged_out(text):
        return isinstance(text, str) and any(
            k in text for k in ('login_slogin', '用户登录', '会话已过期', '重新登录')
        )

    @staticmethod
    def _looks_throttled(text):
        return isinstance(text, str) and any(
            k in text for k in ('访问过于频繁', '操作过于频繁', '系统繁忙', '请稍后再试')
        )

    def _xk_req(self, path, method="POST", data=None, expect_json=False, urgent=False,
                  *, operation: Literal['read', 'write'] = 'read', stop_event=None, before_send=None):
        """选课链路统一请求入口：限流 + 退避重试 + 错误分类。

        查询可退避重试，写入至多发送一次。urgent 只影响排队。
        返回 (ok, payload, err_kind)，cancelled 表示发送前已取消。
        """
        retries = XK_MAX_RETRY if operation == 'read' else 0
        for attempt in range(retries + 1):
            try:
                with xk_gate(urgent=urgent):
                    if before_send is not None and not before_send():
                        return False, None, 'cancelled'
                    # 排队期间任务可能已停止或重启，只检查本轮传入的原事件。
                    if before_send is None and stop_event is not None and stop_event.is_set():
                        return False, None, 'cancelled'
                    text = self.session._req(path, method=method, data=data)
            except Exception as exc:
                # session._req 对 HTTP 错误先调用 raise_for_status()。
                status = getattr(getattr(exc, 'response', None), 'status_code', None)
                if status == 401:
                    return False, None, 'session'
                text = None
                err = 'throttle' if status == 429 else 'network'
            else:
                if self._looks_logged_out(text):
                    return False, text, 'session'
                if self._looks_throttled(text):
                    err = 'throttle'
                elif not expect_json:
                    return True, text, ''
                else:
                    try:
                        return True, json.loads(text), ''
                    except (TypeError, ValueError):
                        return False, text, 'network'

            if attempt == retries:
                return False, text, err
            delay, jitter = (1.0, 0.3) if err == 'throttle' else (0.5, 0.2)
            time.sleep(delay * (2 ** attempt) + random.uniform(0, jitter))

    # -- Init / page context --

    def _init_selection(self, force=False):
        """进入选课页并收集 head_data：板块 tab + 全部 hidden + Display 补头。

        链路与 work/capture_xk_fixture.py 一致（该脚本已用真实会话验证过）。
        失败时把原因写进 selection_state / selection_message，不再静默返回空。

        force=True 强制重新拉取。**必须提供这个入口**，因为：
          - rwlx / xklc（选课轮次）会随阶段切换而变（第一轮 1/1 → 第三轮 1/3），
            一直用首次解析的缓存值会让提交静默失败（报「不在选课时间内」）；
          - 板块开放状态、选课时间窗口也可能变（课表接口就是"有时开有时不开"）。
        2026-09-11 前这里只认 _initialized 缓存，是「数据不实时」的根因之一。
        """
        if self._initialized and not force:
            return True, self._categories
        if force:
            self._initialized = False
            self._rwlx_xklc_fallback = False

        ok, resp, err = self._xk_req(_xk_url(XK_INDEX) + "&layout=default", method='GET')
        if not ok:
            self.selection_open = False
            self.selection_state = err or 'network'
            self.selection_message = '无法进入选课页，请检查网络或重新登录'
            return False, []

        # 选课期检测：iskxk=0 或页面出现非选课期提示
        m = re.search(r'name="iskxk"\s+id="iskxk"\s+value="(\d+)"', resp)
        plain = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', resp))
        if (m and m.group(1) == '0') or NODATA_MESSAGE in plain:
            self.selection_open = False
            self.selection_state = 'not_open'
            self.selection_message = NODATA_MESSAGE
            self._categories = []
            return False, []
        self.selection_open = True

        # 全部 hidden input 作为 head_data 基底（含 bklx_id/bh_id/xqh_id/rwlx/xklc…）
        for name, value in _hidden_inputs(resp).items():
            self.session.student_info[name] = value

        # 兼容部分学校把关键 ID 放在无 name 的 input 上（沿用原有处理）
        for key in ('firstXkkzId', 'firstNjdmId', 'firstZyhId', 'firstKklxdm'):
            km = re.search(rf'id="{re.escape(key)}"\s+value="([^"]*)"', resp)
            if km:
                self.session.student_info[key] = km.group(1)
                canonical = key.replace('first', '').replace('Id', '_id')
                if not self.session.student_info.get(canonical):
                    self.session.student_info[canonical] = km.group(1)

        # 板块 tab：a[role=tab] 的 onclick 形如
        #   queryCourse(this,'01','<xkkz_id>','2025','0212','')
        # 参数依次为 (kklxdm, xkkz_id, xnm, xqm)。
        # 坑：onclick 值用双引号包裹、内部参数用单引号，故属性值不能用 [^"\']+ 截取
        # ——会在第一个单引号处断开，得到 'queryCourse(this,' 且取不到任何参数，
        # 导致 categories 恒为空、前端没有板块可选（抢课链路整体失效）。
        self._categories = []
        for a in re.finditer(r'<a[^>]*role=["\']tab["\'][^>]*>(.*?)</a>', resp, re.I | re.S):
            oc = (re.search(r'onclick="([^"]+)"', a.group(0))
                  or re.search(r"onclick='([^']+)'", a.group(0)))
            if not oc:
                continue
            raw = oc.group(1)
            vals = re.findall(r"'([^']*)'", raw) or re.findall(r'"([^"]*)"', raw)
            if len(vals) < 2:
                continue
            label = re.sub(r'<[^>]+>', '', a.group(1)).strip()
            self._categories.append({
                'kklxdm': vals[0].strip(),
                'xkkz_id': vals[1].strip(),
                # tab 携带的学期仅作参考（实测页面上是上一学年），
                # 不覆盖 self.xnm/self.xqm —— 后者才是本次选课的目标学期
                'xnm': vals[2].strip() if len(vals) > 2 else '',
                'xqm': vals[3].strip() if len(vals) > 3 else '',
                'name': label or vals[0].strip(),
            })

        # Display 补头：合并该页 hidden 字段（参考实现与抓包脚本均有此步）
        #
        # ⚠️ 2026-09-11 实测认定：这一步是 rwlx / xklc 的唯一来源，缺它整条抢课链路失效。
        #   - XK_INDEX 页面里**根本不存在** xklc / rwlx（正则零命中），
        #     XK_HEAD 补头才是它们出现的地方（实测 98 个 hidden，含 xklc='3' / xklcmc='第3轮'）。
        #   - 此前这里的 URL **漏了 gnmkdm**，教务直接 500，ok2=False 后整块被静默跳过，
        #     于是 _context_fields() 回落到硬编码默认 rwlx='2' / xklc='1'，
        #     提交时教务判定「不在选课时间内」—— 报错信息完全指向错误的方向。
        #   - 参数必须带 gnmkdm + layout：实测缺 layout 也是 500（同 XK_INDEX 的坑）。
        if self._categories:
            xkkz_id = (self._categories[0]['xkkz_id']
                       or self.session.student_info.get('xkkz_id', ''))
            ok2, resp2, _ = self._xk_req(
                _xk_url(XK_HEAD) + "&layout=default", method='POST',
                data={'xkkz_id': xkkz_id, 'xszxzt': '1', 'kspage': '0'},
            )
            if ok2:
                for name, value in _hidden_inputs(resp2).items():
                    self.session.student_info[name] = value
            else:
                # 不再静默吞掉：补头失败会直接导致轮次码错误，必须留痕
                self._head_error = '补头失败，轮次码(xklc/rwlx)可能不准'

        self._filters = {k: v for k, v in self.session.student_info.items()
                         if k.startswith('filter_list')}
        self._initialized = True
        self.selection_state = 'open'
        return True, self._categories

    def get_categories(self):
        ok, cats = self._init_selection()
        return cats if ok else []

    def get_selected_courses(self, xnm='2026', xqm='3'):
        """Fetch courses already chosen by the student (works outside selection period)."""
        url = '/xsxk/zzxkyzb_cxZzxkYzbChoosedDisplay.html?gnmkdm=N253512'
        try:
            data = self.session._req(
                url,
                method='POST',
                data={'xkxnm': str(xnm), 'xkxqm': str(xqm)},
                expect_json=True,
            )
        except Exception as e:
            return {'courses': [], 'error': str(e)}
        if not isinstance(data, list):
            return {'courses': [], 'error': 'unexpected response'}
        # isInxksj 是官方"是否在选课时间"标记（实测 2026-08-28 非选课期返回 "0"），
        # 比页面文案正则可靠，且该接口在选课期外也能访问。
        if data and isinstance(data[0], dict) and 'isInxksj' in data[0]:
            self.selection_open = str(data[0].get('isInxksj')) == '1'
            self.selection_state = 'open' if self.selection_open else 'not_open'
        return catalog.parse_selected(data)

    # -- Course search / class detail --

    def _list_payload(self, kk, kspage, jspage):
        """构造 XK_DISPLAY 课程列表请求体（白名单 + 板块 + 窗口）。

        只发白名单字段 —— 全量 student_info（134 字段）会被教务判为异常
        并返回「出错啦！系统运行异常」错误页（见 XK_PART_FIELDS 注释）。

        ⚠️ 关键词（kcm）绝不进这里：块缓存必须用**无关键词的规范请求**构建，
        否则缓存会绑死首次查询的关键词（教务实测忽略 kcm，但不能赌它永远忽略）。
        """
        info = self.session.student_info
        data = {k: info.get(k, '') for k in XK_PART_FIELDS}
        data.update({
            "kklxdm": kk,
            "filter_list[0]": kk,   # 必传：缺它课程列表无响应/超时
            "kspage": str(kspage),
            "jspage": str(jspage),
        })
        return data

    def _fetch_block_rows(self, kk, max_windows=BLOCK_MAX_WINDOWS):
        """抓取某板块**全部**课程行：按 10 门课一个窗口步进，跨窗口并集去重。

        2026-09-11 升级前 search_courses 只查第一个窗口（kspage=1,jspage=10），
        板块里第 11 门之后的课程全部漏掉（「数据结构」系列在板块 01 的第
        2/3 窗，关键词搜索恒 0 条——真实的用户可见缺陷）。

        教务不返回真实总数（totalResult 恒 0，见 search_courses docstring §1），
        无法预知窗口数，只能步进到「空窗口 / 无新行」为止；max_windows 是
        保险丝，防止教务行为变化时失控打爆接口。

        Returns:
            (rows, err)：rows 为去重后的行（沿用 _parse_list 键名，含 kklxdm）；
            err 为致命错误文本（网络/会话/非 JSON），'' 表示正常到底。
            出错时 rows 可能只有已抓到的部分（调用方判断后决定是否用旧缓存兜底）。
        """
        rows, seen = [], set()
        err = ''
        for w in range(1, max_windows + 1):
            kspage = (w - 1) * BLOCK_WINDOW_SIZE + 1
            jspage = w * BLOCK_WINDOW_SIZE
            try:
                payload = self.session._req(
                    f"{XK_DISPLAY}?gnmkdm={GNMKDM}", method="POST",
                    data=self._list_payload(kk, kspage, jspage), expect_json=True)
                result = self._parse_list(payload)
            except Exception as e:
                # 会话过期/限流页/网络错误都会走到这里（_req 抛异常或非 JSON）
                err = f"{type(e).__name__}: {e}"
                break
            rows_w = result.get("courses") or []
            if not rows_w:
                break                       # 空窗口 = 到底
            new = [r for r in rows_w
                   if r.get("class_id") and r["class_id"] not in seen]
            seen.update(r["class_id"] for r in rows_w if r.get("class_id"))
            rows.extend(new)
            if not new:
                break                       # 全是重复行：教务在原地打转，到此为止
        # 落盘长期留档（course_cache.json）：选课期结束后列表接口会关闭，
        # 届时靠这份缓存继续浏览课程、预先勾选期望课程。
        # 只在「完整抓取且无错」时写，避免部分数据覆盖已有的完整缓存。
        if rows and not err:
            try:
                import course_cache
                course_cache.save_block(self.xnm, self.xqm, kk, rows)
            except Exception:
                pass
        return rows, err

    def _get_block_rows(self, kk, force=False):
        """取某板块的课程行（带 TTL 缓存）。kk='' 表示全部板块（逐板块并集）。

        - TTL 内直接回缓存（前端翻页/反复搜索零教务请求）
        - force=True 跳过缓存强制刷新（前端「刷新」入口）
        - 出错且无数据时**不缓存**，下次调用会重试；正常空板块缓存住，防打爆
        - 全部板块 '' 的缓存基于各板块的缓存/抓取结果聚合

        Returns:
            (rows, err)，同 _fetch_block_rows。
        """
        key = kk or ''
        with self._block_cache_lock:
            if not force:
                c = self._block_cache.get(key)
                if c and (time.time() - c['ts']) < BLOCK_CACHE_TTL:
                    return c['rows'], ''
                # 内存里没有该板块（进程刚启动/换轮次）：先用**磁盘留档**立即返回，
                # 不让用户干等整板块重抓（2~3 秒）。前端据 from_disk 提示来源；
                # 用户点「刷新」（force=True）才会走真实抓取。
                if c is None and key:
                    try:
                        import course_cache
                        _dr, _ent = course_cache.get_block(self.xnm, self.xqm, key)
                    except Exception:
                        _dr, _ent = None, None
                    if _dr:
                        self._block_cache[key] = {'rows': _dr, 'ts': time.time()}
                        self._block_source[key] = 'disk'
                        self._block_ts[key] = (_ent or {}).get('ts')
                        return _dr, ''
            if not kk:
                # 全部板块：逐板块聚合（各板块自己有缓存，重复调用零成本）
                rows, err = [], ''
                for cat in self._categories:
                    r, e = self._get_block_rows(cat.get('kklxdm', ''), force=force)
                    rows.extend(r)
                    if e and not err:
                        err = e
                self._block_cache[''] = {'rows': rows, 'ts': time.time()}
                # 任一子板块来自磁盘缓存即视为离线数据（前端显示「离线缓存」提示）
                self._block_source[''] = (
                    'disk' if any(
                        self._block_source.get(c.get('kklxdm', '')) == 'disk'
                        for c in self._categories) else 'live')
                return rows, err
            rows, err = self._fetch_block_rows(kk)
            if rows or not err:
                # 有数据，或"正常到底"的空板块 -> 缓存
                self._block_cache[kk] = {'rows': rows, 'ts': time.time()}
                self._block_source[kk] = 'live'
                return rows, err
            # 抓取失败且无数据 -> 回落**磁盘长期缓存**：
            # 选课期已结束 / 教务不可达时，仍能浏览课程列表并预先勾选期望课程。
            try:
                import course_cache
                disk_rows, ent = course_cache.get_block(self.xnm, self.xqm, kk)
            except Exception:
                disk_rows, ent = None, None
            if disk_rows:
                self._block_cache[kk] = {'rows': disk_rows, 'ts': time.time()}
                self._block_source[kk] = 'disk'
                self._block_ts[kk] = (ent or {}).get('ts')
                return disk_rows, ''
            return rows, err

    def clear_block_cache(self):
        """清空课程块缓存（换轮次/学期或需要强制新鲜时用）。"""
        with self._block_cache_lock:
            self._block_cache.clear()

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
        self._init_selection()
        page = max(1, int(page or 1))
        # page_size<=0 => **不分页**（返回全部课程，由前端本地切页 → 翻页零请求）。
        # ⚠️ 不能用 `page_size or SEARCH_PAGE_SIZE`：0 会被 `or` 吞成默认值。
        try:
            _ps = int(page_size) if page_size is not None else SEARCH_PAGE_SIZE
        except (TypeError, ValueError):
            _ps = SEARCH_PAGE_SIZE
        page_size = 0 if _ps <= 0 else max(1, _ps)
        info = self.session.student_info
        cat = self._categories[0] if self._categories else {}
        # 板块参数的哨兵语义（2026-09-11 修正）：
        #   None      -> 未指定：hidden kklxdm（实测空串）回落 tab[0]，即板块 01
        #   ''        -> 前端「全部」tab 的显式语义：全板块并集（_get_block_rows('')）。
        #                旧版这里会静默回落板块 01，"全部"名不副实（其他板块的课搜不到）
        #   '01' 等   -> 指定板块
        if category_kklxdm is None:
            kk = info.get('kklxdm') or cat.get('kklxdm', '')
        else:
            kk = category_kklxdm

        rows, err = self._get_block_rows(kk, force=refresh)
        result = {"kklxdm": kk, "raw_total": len(rows), "courses": []}
        # 数据来自磁盘长期缓存（选课期已结束/教务不可达）时明确标注，
        # 前端显示「离线缓存 · 最后更新于 …」，用户仍可浏览并预先勾选期望课程。
        if self._block_source.get(kk or '') == 'disk':
            result["from_disk"] = True
            result["cache_ts"] = self._block_ts.get(kk or '')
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
            rows = self._filter_courses_by_keyword(rows, keyword)
            result["keyword"] = keyword
            result["filtered_total"] = len(rows)

        courses = self._group_by_course(rows) if distinct else rows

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
        # ⚠️ 全量模式（page_size==0）**绝不** enrich：100 门逐个查班级列表必被限流；
        # 余量由前端按当前页异步补（enrichCurrentPage）。
        if enrich and page_rows and page_size != 0:
            ids = [c["course_id"] for c in page_rows]
            # 每门课用**自己的板块码**查班级列表：通识选修课在板块 10，
            # 用默认 01 查会返回 0 条（前端「余量待查」，而官网能看到）。
            # kklxdm 取自课程行（教务返回自带），零额外请求。
            kk_map = {c["course_id"]: (c.get("kklxdm") or None) for c in page_rows}
            detail = self.enrich_courses(ids, kklxdm_map=kk_map)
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

    def get_course_detail(self, course_id, kklxdm=None):
        """课程详情 = 该课程的全部教学班。

        2026-09-11：此前这里自己拼 payload（CLASS_LIST_DEFAULTS + context，
        44 字段）且 URL 上带 kch_id —— 两者都会被教务拒绝，返回空班级列表
        （表现为前端「班级详情」永远 0 条）。现统一委托给 _fetch_class_list，
        它已按实测结论做了白名单精简 + kch_id 只放 body。

        2026-09-11 二次修复（B4）：班级列表按板块鉴权，必须传课程所属的 kklxdm。
        未指定时自动反查（走负缓存，热路径安全）。

        2026-09-11 三修（高峰期 UX）：走 30s 缓存（use_cache=True），同一门课
        页内重复点开 / 翻页回来不再重复打教务。
        """
        return self._fetch_class_list(
            course_id, kklxdm=kklxdm or self._category_code(course_id), use_cache=True
        )

    def _context_fields(self, xnm=None, xqm=None, kklxdm=None):
        """构造选课族请求的上下文（板块 / 轮次 / 学期）。

        ⚠️ kklxdm 必须与课程所属板块一致（B4，2026-09-11 实测定位）：
        此前这里固定回落 _categories[0]（板块 01 主修课程），导致查非 01 板块
        的课程时教务返回 **空班级列表**（表现为前端「这门课没有教学班」），
        提交时也会被拒。实测对照（同一门板块 10 的课，kch_id=201237）：
            kklxdm='10' -> 班级 1 条   |   kklxdm='01' -> 班级 0 条

        Args:
            xnm: 学年，None 用 manager 级 self.xnm。
            xqm: 学期码，None 用 manager 级 self.xqm。
            kklxdm: 课程板块码。调用方知道时必须传（用 find_course_category 反查）。
                None 时回落 student_info → 最后才用板块 01。
        """
        info = self.session.student_info
        # 页面 hidden 里 kklxdm / xkkz_id 实测为空串（value=""），必须回落到已解析的
        # 板块 tab；否则列表与提交都会带空板块被教务拒绝（班级列表退化为纯文本 "0"）。
        if kklxdm:
            # 调用方指定板块：取该板块的 tab，拿到配对的 xkkz_id。
            # 找不到就把 kklxdm 用上（xkkz_id 再回落），好过静默用错板块。
            cat = next((c for c in self._categories if c.get('kklxdm') == kklxdm), None)
        else:
            cat = self._categories[0] if self._categories else {}
        # ⚠️ rwlx / xklc 是「选课轮次」码，每个阶段取值不同。
        # 2026-09-11 实测：第三阶段页面真实值为 rwlx='1' / xklc='3'（xklcmc='第3轮'），
        # 而这里的硬编码默认是 rwlx='2' / xklc='1' —— 用错就直接被教务判定
        # 「不在选课时间内」，且报错信息完全不指向轮次码，极难排查。
        # 因此：优先用补头拿到的 hidden 值；拿不到就**显式记录**，不再假装成功。
        rwlx = info.get('rwlx')
        xklc = info.get('xklc')
        if not rwlx or not xklc:
            self._rwlx_xklc_fallback = True
            rwlx = rwlx or CLASS_LIST_DEFAULTS['rwlx']
            xklc = xklc or CLASS_LIST_DEFAULTS['xklc']
        return {
            "xkkz_id": (cat or {}).get('xkkz_id', '') or info.get('xkkz_id') or '',
            "njdm_id": info.get('njdm_id', ''),
            "zyh_id": info.get('zyh_id', ''),
            "bh_id": info.get('bh_id', ''),  # 参考实现从 head_data 取，此前缺失
            "kklxdm": kklxdm or info.get('kklxdm') or (cat or {}).get('kklxdm', '') or '01',
            "rwlx": rwlx,
            "xklc": xklc,
            "xkxnm": str(xnm) if xnm else self.xnm,
            "xkxqm": str(xqm) if xqm else self.xqm,
        }

    # -- Task management --

    def add_course(self, course_id, course_name="", target_jxb_id="", interval=2.0,
                   xnm=None, xqm=None, kklxdm=None):
        # 兜底跟随当前选课学期（self.xnm/self.xqm），不再写死 2025/12。
        # xqm 兼容两种写法：'1'/'2'（第几学期）与 '3'/'12'（教务学期码）。
        task_xnm = str(xnm) if xnm else self.xnm
        task_xqm = ('3' if str(xqm) == '1' else ('12' if str(xqm) == '2'
                    else (str(xqm) if xqm else self.xqm)))
        with self._task_lock:
            if len(self.tasks) >= self.max_tasks:
                return False, f"最多添加 {self.max_tasks} 个监控任务"
            if not course_id:
                return False, "课程编号为空"
            if course_id in self.tasks:
                return False, "该课程已在监控中"
            course = CourseInfo(course_id=course_id, name=course_name or course_id)
            task = GrabTask(
                task_id=self._new_task_id(course_id),
                course=course,
                target_jxb_id=target_jxb_id,
                interval=interval,
                xnm=task_xnm,
                xqm=task_xqm,
            )
            self.tasks[course_id] = task
            task.add_log("已加入监控队列")

        # 板块配对：提交要求 kklxdm 与 xkkz_id 严格配对（见 _submit_select）。
        # 若调用方给了 kklxdm，直接按它解析出配对的 tab 并缓存；
        # 否则在**加入任务这一刻**反查一次（此时用户还没在抢课，多几个请求无妨），
        # 把结果缓存进 _course_category，让后续轮询热路径零额外开销。
        if kklxdm:
            cat = next((c for c in self._categories if c.get('kklxdm') == kklxdm), None)
            if cat:
                self._course_category[str(course_id)] = cat
        elif str(course_id) not in self._course_category:
            self.find_course_category(course_id)
        return True, "已加入"

    def remove_course(self, course_id):
        with self._task_lock:
            self.stop_task(course_id)
            task = self.tasks.pop(course_id, None)
            if task:
                task.add_log("已移出监控队列")
            self._stop_events.pop(course_id, None)
            self._threads.pop(course_id, None)

    def start_monitoring(self):
        with self._task_lock:
            if not self.tasks:
                return False, "没有可监控的任务"
            self._start_generation += 1
            generation = self._start_generation
            tasks = list(self.tasks.items())
        self._init_selection()
        with self._task_lock:
            if generation != self._start_generation:
                return False, "启动已取消"
            for cid, task in tasks:
                if self.tasks.get(cid) is task:
                    self.start_task(cid)
            return True, f"已启动 {len(self.tasks)} 个任务"

    def stop_monitoring(self):
        with self._task_lock:
            self._start_generation += 1
            for cid in self.tasks:
                self.stop_task(cid)
            self.status = "idle"
        return True, "已停止"

    def start_task(self, course_id):
        with self._task_lock:
            task = self.tasks.get(course_id)
            thread = self._threads.get(course_id)
            if not task or (task.status == TaskStatus.RUNNING and thread and thread.is_alive()):
                return
            # 同一任务重启时复用 GrabTask，每轮独立的停止事件也标识该轮线程。
            ev = threading.Event()
            self._stop_events[course_id] = ev
            task.status = TaskStatus.RUNNING
            self.status = "running"
            task.add_log("开始监控")
            t = threading.Thread(target=self._watch_loop, args=(course_id, ev), daemon=True)
            self._threads[course_id] = t
            t.start()

    def stop_task(self, course_id):
        with self._task_lock:
            self._start_generation += 1
            ev = self._stop_events.get(course_id)
            if ev:
                ev.set()
            task = self.tasks.get(course_id)
            if task:
                task.status = TaskStatus.STOPPED
                task.add_log("停止监控")
                if self.status == "running" and not any(
                    t.status == TaskStatus.RUNNING for t in self.tasks.values()
                ):
                    self.status = "idle"

    def _new_task_id(self, course_id):
        return f"task_{course_id}_{int(time.time()*1000)}"

    # -- Core monitor / sniping logic --

    def _is_current_run(self, course_id, stop_event):
        return self._stop_events.get(course_id) is stop_event and not stop_event.is_set()

    def _watch_loop(self, course_id, stop_event):
        with self._task_lock:
            if not self._is_current_run(course_id, stop_event):
                return
            task = self.tasks[course_id]
        # 错峰：多个任务同时启动时打散首次请求，避免瞬间打出 N 个并发请求
        delay = random.uniform(0, min(1.0, task.interval))
        while not stop_event.wait(delay):
            delay = task.interval
            try:
                result = self._check_course(course_id, stop_event=stop_event)
            except Exception as e:
                with self._task_lock:
                    if not self._is_current_run(course_id, stop_event):
                        return
                    task.last_message = str(e)[:120]
                    task.add_log(f"异常：{task.last_message}")
                continue

            with self._task_lock:
                if not self._is_current_run(course_id, stop_event):
                    return
                task.attempt_count += 1
                task.last_checked_at = self._now()
                task.last_result = result.get("summary", "")
                if result.get("outcome_unknown"):
                    self.stop_task(course_id)
                    task.last_message = task.last_result
                    task.add_log(task.last_message)
                    return
                if result.get("grabbed"):
                    task.status = TaskStatus.SUCCESS
                    task.last_message = "抢课成功"
                    task.add_log("抢课成功")
                    self.last_global_result = result
                    self.status = "grabbed"
                    for cid in self.tasks:
                        if cid != course_id:
                            self.stop_task(cid)
                    return
                task.last_message = result.get("summary", "暂无结果")
                if result.get("log"):
                    task.add_log(result.get("log"))
                elif task.attempt_count % 5 == 0:
                    task.add_log(f"尝试 #{task.attempt_count}：{task.last_message}")

    def _check_course(self, course_id, stop_event=None):
        task = self.tasks.get(course_id)
        cancelled = {"grabbed": False, "summary": "监控已停止"}
        if stop_event is not None and stop_event.is_set():
            return cancelled
        # 查询与提交必须用同一学期：此前查询走 manager 级默认、提交走 task 级，两者会不一致
        class_payload = self._fetch_class_list(
            course_id,
            xnm=task.xnm if task else None,
            xqm=task.xqm if task else None,
        )
        if stop_event is not None and stop_event.is_set():
            return cancelled
        classes = class_payload.get("classes", [])
        if not classes:
            err = class_payload.get('error', '') or ''
            if err in ('session', 'throttle', 'network') or 'login' in err.lower():
                summary = {'session': '会话已过期，请重新登录',
                           'throttle': '请求过于频繁，已自动降速',
                           'network': '网络异常，正在重试'}.get(err, err)
                return {"grabbed": False, "summary": summary, "log": summary}
            return {"grabbed": False, "summary": "未获取到班级信息", "log": "班级列表为空"}

        selected_class = self._select_target_class(classes, task.target_jxb_id if task else "")
        if not selected_class:
            return {"grabbed": False, "summary": "未找到指定教学班，等待刷新", "log": ""}

        remaining = selected_class.get("remaining", 0)
        if remaining <= 0:
            if task and task.attempt_count in (1, 5, 15, 30):
                return {
                    "grabbed": False,
                    "summary": f"仍无余量，当前剩余 {remaining}",
                    "log": f"班级 {selected_class.get('jxb_id')} 剩余 {remaining}",
                }
            return {"grabbed": False, "summary": f"当前剩余 {remaining}", "log": ""}

        # 提交必须用「该课程所属板块」的 kklxdm + xkkz_id 配对（见 _submit_select）。
        # 用 tab[0] 会让非主修板块的课提交失败，且报错文案误导（实测回「无操作权限！」）。
        #
        # 板块来源优先级：① 调用方/任务已写入的缓存 → ② _category_code 反查。
        # 反查走 find_course_category 的**正负缓存**，命中缓存时零额外请求；
        # 首次未命中会扫板块，但 add_course 冷路径已预热，且结果会被负缓存住，
        # 不会每轮重试都打 6 个请求（教学班轮询间隔 ≥2s，教务限流阈值为连续 >5 次）。
        cat = self._course_category.get(str(course_id))
        kk = (cat or {}).get('kklxdm') or self._category_code(course_id)
        if stop_event is not None and stop_event.is_set():
            return cancelled
        submit_kwargs = {"stop_event": stop_event} if stop_event is not None else {}
        select_payload = self._submit_select(
            course_id, selected_class,
            task.xnm if task else self.xnm, task.xqm if task else self.xqm,
            kklxdm=kk, **submit_kwargs,
        )
        if select_payload.get("outcome_unknown"):
            return {
                "grabbed": False,
                "outcome_unknown": True,
                "summary": "选课结果未知，请人工复核已选课程；当前会话禁止重复提交",
            }
        flag = select_payload.get("flag")
        msg = select_payload.get("msg", str(select_payload))
        if flag == "1" or flag == 1:
            return {
                "grabbed": True,
                "summary": "已抢到课程",
                "log": f"选课成功：{msg}",
                "raw": str(select_payload),
            }
        if "冲突" in str(msg) or "conflict" in str(msg).lower():
            return {
                "grabbed": False,
                "summary": "时间冲突",
                "log": f"选课失败：{msg}",
                "raw": str(select_payload),
            }
        if "过期" in str(msg) or "login" in str(msg).lower() or "slogin" in str(msg).lower():
            return {
                "grabbed": False,
                "summary": "会话可能过期",
                "log": f"选课失败：{msg}",
                "raw": str(select_payload),
            }
        # ⚠️「无操作权限！」的真实含义（2026-09-11 选课期实测修正）：
        #   - 缺 gnmkdm      -> 回「无操作权限！」（误导！实际是 URL 少了功能模块码）
        #   - 已选过该课      -> 回「无操作权限！」（同样误导）
        #   - 真正无资格      -> 也是这句
        # 历史上这里把它解释为「非选课期」，是**被漏 gnmkdm 的 bug 污染的结论**。
        # 现在 URL 已修（_xk_url），再出现此文案时更可能是"已选过"或"确无资格"，
        # 故改为如实报告并提示复核，不再断言周期问题。
        if "无操作权限" in str(msg) or "不属于选课" in str(msg):
            return {
                "grabbed": False,
                "summary": "教务拒绝（已选过 / 无该课资格）",
                "log": f"教务拒绝了提交：{msg}（请核对是否已选过该课）",
                "raw": str(select_payload),
            }
        return {
            "grabbed": False,
            "summary": msg or "未成功",
            "log": f"选课未成功：{msg}",
            "raw": str(select_payload),
        }

    def _category_code(self, course_id):
        """反查课程所属板块码（kklxdm），供班级列表 / 提交使用。

        为什么要单独方法：_fetch_class_list 是热路径（enrich 会批量调），
        而 find_course_category 有正负缓存，重复调用零额外请求。

        Returns:
            板块码字符串；反查不到时返回 None（调用方回落 _context_fields 默认）。
        """
        cat = self.find_course_category(course_id)
        return (cat or {}).get('kklxdm') or None

    def _fetch_class_list(self, course_id, xnm=None, xqm=None, kklxdm=None, use_cache=False):
        """拉取班级列表。传入 xnm/xqm 时用任务级学期，否则用 manager 级学期。

        只发 XK_CLASS_FIELDS 白名单：实测 44 字段（CLASS_LIST_DEFAULTS + context）
        会被教务拒绝（班级列表退化为纯文本 "0"），17 字段可正常返回 14 条。
        xkkz_id / kklxdm 必须为**该课程所属板块**的值（B4 实测：用错板块返回 0 条）。

        Args:
            course_id: 课程号。
            xnm: 学年，None 用 manager 级。
            xqm: 学期码，None 用 manager 级。
            kklxdm: 课程板块码。None 时回落默认板块，可能查不到班级（见 _context_fields）。
            use_cache: 详情/补齐用 30s 缓存（CLASS_CACHE_TTL）。默认 False ——
                监控热路径必须实时，绝不走缓存。
                限流/网络失败时若存在旧缓存，回落旧值并标 stale=True（高峰期救急）；
                会话失效不救，必须让上层明确知道要重登。
        """
        cache_key = (str(course_id), xnm, xqm, kklxdm)
        if use_cache:
            with self._block_cache_lock:
                ent = self._class_cache.get(cache_key)
            if ent and self._now() - ent["ts"] < CLASS_CACHE_TTL:
                return ent["data"]

        ctx = self._context_fields(xnm=xnm, xqm=xqm, kklxdm=kklxdm)
        info = self.session.student_info
        data = {k: (ctx.get(k) or info.get(k, '') or ('0' if k == 'bklx_id' else ''))
                for k in XK_CLASS_FIELDS}
        data["kch_id"] = course_id
        ok, payload, err = self._xk_req(
            # 注意：kch_id 只能放在 POST body。实测 URL 里带 &kch_id= 会让班级列表
            # 退化为空数组（同一门课带参数 0 个班、不带 14 个班）。
            _xk_url(XK_CLASSES),
            method="POST",
            expect_json=True,
            data=data,
        )
        if not ok:
            # 限流/网络是瞬时失败，旧数据聊胜于无（前端标「缓存余量」）；
            # 会话失效必须如实上报，否则用户不知道该重登。
            if use_cache and err in ("throttle", "network"):
                with self._block_cache_lock:
                    ent = self._class_cache.get(cache_key)
                if ent:
                    stale = dict(ent["data"])
                    stale["stale"] = True
                    return stale
            return {"classes": [], "error": err}
        result = {"classes": self._parse_classes(payload)["classes"]}
        if use_cache:
            with self._block_cache_lock:
                self._class_cache[cache_key] = {"data": result, "ts": self._now()}
        return result

    def _invalidate_class_cache(self, course_id):
        """选课/退课成功后清掉该课程的班级缓存 —— 余量已变，旧值会误导。"""
        cid = str(course_id)
        with self._block_cache_lock:
            for key in [k for k in self._class_cache if k[0] == cid]:
                self._class_cache.pop(key, None)

    def find_course_category(self, course_id, max_pages=1):
        """反查课程属于哪个板块，返回该板块的 {kklxdm, xkkz_id, name}。

        为什么需要：提交接口要求 kklxdm 与 xkkz_id **严格配对**（见 _submit_select）。
        直接用 tab[0]（板块 01 主修课程）会让「通识选修课」等板块的课程提交失败
        ——而且失败文案是误导性的「不在选课时间内」，极难排查。

        性能约束（重要）：本方法会在轮询循环里被调用，绝不能每轮都打 6 个板块。
          - 命中结果进 _course_category 正缓存
          - **未命中也要进负缓存**，否则每轮重试 6 次请求，抢课场景必被教务限流
        教务限流严格（连续 >5 次即拒），这是硬约束而非优化。
        """
        self._init_selection()
        cid = str(course_id)
        if cid in self._course_category:
            return self._course_category[cid]
        for cat in self._categories:
            kk = cat.get('kklxdm', '')
            if not kk:
                continue
            # 在整板块的课程行里找（含第 2/3 窗的课）。2026-09-11 升级前只扫
            # 第一个窗口，后面的课反查不到 → 被误挂到 tab[0] → 提交板块配错。
            # 块缓存热时零教务请求；冷时逐板块全量抓一次，结果进块缓存。
            rows, _err = self._get_block_rows(kk)
            for row in rows:
                if str(row.get("course_id")) == cid:
                    self._course_category[cid] = cat
                    return cat
        # 负缓存：查不到就记 tab[0]，避免每轮重复扫 6 个板块
        fallback = self._categories[0] if self._categories else {}
        self._course_category[cid] = fallback
        return fallback

    @staticmethod
    def _select_target_class(classes, target_jxb_id):
        if target_jxb_id:
            return next((c for c in classes if c.get("jxb_id") == target_jxb_id), None)
        for cls in classes:
            if not cls.get("is_full", True):
                return cls
        return classes[0] if classes else None

    def enrich_courses(self, course_ids, max_courses=None, kklxdm_map=None):
        """批量补齐课程的班级信息（教师 / 时间 / 地点 / 余量）。

        课程列表接口不含这些字段（见 _parse_list 注释），必须逐门课查班级列表。
        教务限流严格（连续 >5 次请求会被拒），因此：
          - 走 _xk_req 的闸门（并发上限 + 最小间隔）
          - 走 30s 班级缓存（2026-09-11：翻页回来 / 重复补齐不再重复打教务）
          - 限流/会话失效**立即早停**：剩余课程直接标 error 不再发请求，
            避免火上浇油（此前 10 门连发必触发限流，表现为「容量不可查」）
          - 默认最多补 LIMITED_ENRICH_MAX 门，避免一次拖太久
          - 单门失败不影响其余（返回 error 字段）

        返回 {course_id: {teacher, time, location, capacity, selected,
                        remaining, is_full, classes: [...]}}

        Args:
            kklxdm_map: {course_id: kklxdm}。**非默认板块的课必须传** ——
                通识选修课在板块 10，用默认板块 01 查班级列表会返回 0 条，
                前端表现为「余量待查」（官网却能看到）。
                search_courses 会用课程行自带的 kklxdm 填这里（零额外请求）。
        """
        ids = [c for c in (course_ids or []) if c]
        if max_courses is None:
            max_courses = LIMITED_ENRICH_MAX
        ids = ids[:max_courses]
        kklxdm_map = kklxdm_map or {}

        out = {}
        fatal_err = ''
        for cid in ids:
            if fatal_err:
                # 早停标记：不发请求，前端据此显示统一的失败原因
                out[cid] = {"error": fatal_err, "classes": []}
                continue
            try:
                r = self._fetch_class_list(cid, kklxdm=kklxdm_map.get(cid),
                                           use_cache=True)
            except Exception as e:
                out[cid] = {"error": f"{type(e).__name__}: {e}", "classes": []}
                continue
            if r.get("error"):
                err = r["error"]
                out[cid] = {"error": err, "classes": []}
                if err in ("throttle", "session"):
                    fatal_err = err
                continue
            classes = r.get("classes") or []
            # 汇总口径：取「余量最多的班」，让用户一眼看到这门课还有没有位置
            best = None
            for c in classes:
                if best is None or (c.get("remaining", 0) > best.get("remaining", 0)):
                    best = c
            if best:
                out[cid] = {
                    "teacher": best.get("teacher", ""),
                    "time": best.get("time", ""),
                    "location": best.get("location", ""),
                    "weeks": best.get("weeks", ""),
                    "capacity": best.get("capacity", ""),
                    "selected": best.get("selected", ""),
                    "remaining": best.get("remaining", 0),
                    "is_full": best.get("is_full", True),
                    "extra": best.get("extra", {}),
                    "classes": classes,
                }
            else:
                out[cid] = {"classes": [], "empty": True}
        return out

    @staticmethod
    def _selection_key(xnm, xqm, course_id):
        xnm, xqm, course_id = str(xnm).strip(), str(xqm).strip(), str(course_id).strip()
        return xnm, {'1': '3', '2': '12'}.get(xqm, xqm), course_id

    def _submit_select(self, course_id, cls, xnm='2026', xqm='3', kklxdm=None, *, stop_event=None):
        # The key is also the actual wire identity; teaching-class changes cannot bypass it.
        cls = {'jxb_id': cls.get('jxb_id', '')}
        key = xnm, xqm, course_id = self._selection_key(xnm, xqm, course_id)
        with self._task_lock:
            if stop_event is not None and stop_event.is_set():
                return {'flag': '-1', **_write_error('cancelled')}
            blocked = self._drops.get(key) or self._writes.get(key)
            if blocked is not None:
                return {'flag': '-1', 'outcome_unknown': True,
                        'write_id': blocked['write_id'],
                        'msg': '该课程已有选退写入记录，禁止重复提交，请人工复核'}
            self._write_sequence += 1
            write_id = self._write_sequence
            record = {'write_id': write_id, 'xnm': xnm, 'xqm': xqm,
                      'course_id': course_id, 'state': 'pending', '_jxb_id': cls.get('jxb_id', '')}
            self._writes[key] = record

        def commit_send():
            # Stop and the send commitment have one ordering, without locking network IO.
            with self._task_lock:
                if self._writes.get(key) is not record or record['write_id'] != write_id:
                    return False
                if stop_event is not None and stop_event.is_set():
                    return False
                record['state'] = 'sent'
                return True

        result = {'flag': '-1', **_write_error('network')}
        try:
            result = self._send_select(course_id, cls, xnm, xqm, kklxdm,
                                       stop_event=stop_event, before_send=commit_send)
            return {**result, 'write_id': record['write_id']}
        finally:
            with self._task_lock:
                if self._writes.get(key) is record and record['write_id'] == write_id:
                    status = _write_status(result)
                    if result.get('err') == 'cancelled' or (
                        not result.get('outcome_unknown') and status is False
                    ):
                        self._writes.pop(key)
                    else:
                        record['state'] = 'success' if status is True else 'unknown'

    def _send_select(self, course_id, cls, xnm='2026', xqm='3', kklxdm=None, *, stop_event=None, before_send=None):
        """提交选课。

        stop_event 在发送前生效。outcome_unknown=True 表示需人工复核，不应自动重提。

        ⚠️ 2026-09-11 实测认定的两个致命字段（缺任一都会报「不在选课时间内！」）：

        1. **xkkz_id 必传** —— 教务靠它定位「这是哪个板块的选课轮次」。
            缺它时教务不回「参数错误」，而是回 {"msg":"不在选课时间内！","flag":"0"}，
            文案完全误导，让人以为选课没开放（而教务自己 hidden 里 isinxksj=1）。
            实测对照：同一个伪造 jxb_id，
              - 不带 xkkz_id -> {"msg":"不在选课时间内！"}
              - 带 xkkz_id   -> {}（校验层通过，只因 jxb_id 伪造而无法继续）
        2. **kklxdm 必须与 xkkz_id 配对** —— 两者来自同一个板块 tab，
            混搭（如用板块 01 的课程配板块 10 的 xkkz_id）会退化为空响应。

        csrftoken 实测**非必需**（带上与不带上响应一致），故不加。

        jxb_id 与 do_jxb_id 在本校班级列表里**取值完全相同**，故沿用 jxb_id 即可。
        """
        info = self.session.student_info
        # kklxdm / xkkz_id 必须成对：调用方未指定板块时，用已解析的 tab[0]
        cat = None
        if kklxdm:
            cat = next((c for c in self._categories if c.get('kklxdm') == kklxdm), None)
        if cat is None:
            cat = self._categories[0] if self._categories else {}
        kk = kklxdm or info.get('kklxdm') or cat.get('kklxdm', '') or '10'
        xkkz = info.get('xkkz_id') or cat.get('xkkz_id', '')

        data = {
            "jxb_ids": cls.get("jxb_id", ""),
            "kch_id": course_id,
            "qz": "0",
            "xkxnm": str(xnm),
            "xkxqm": str(xqm),
            "njdm_id": info.get('njdm_id', ''),
            "zyh_id": info.get('zyh_id', ''),
            "kklxdm": kk,
            # 必传，见 docstring：缺它会被误报为「不在选课时间内」
            "xkkz_id": xkkz,
            **SELECT_DEFAULTS,
        }
        # rwlx/xklc 是「当前选课轮次」，每个阶段取值不同。
        # 2026-09-11 实测第三阶段为 rwlx='1' / xklc='3'（xklcmc='第3轮'）。
        # 之前硬编码 rwlx='2'/xklc='1' 且补头接口漏 gnmkdm 导致取不到真值，
        # 整条链路静默失效（见 _init_selection 与 _context_fields 的注释）。
        data['rwlx'] = info.get('rwlx') or SELECT_DEFAULTS['rwlx']
        data['xklc'] = info.get('xklc') or SELECT_DEFAULTS['xklc']
        # urgent: 发现余量后要立刻提交，不排轮询的队
        # _select_url 已含 ?gnmkdm=，缺了会被教务误报为「无操作权限！」（见模块常量注释）
        ok, payload, err = self._xk_req(
            self._select_url, method="POST", data=data, urgent=True,
            operation='write', stop_event=stop_event, before_send=before_send,
        )
        if not ok:
            return {"flag": "-1", **_write_error(err)}
        receipt = _write_receipt(payload)
        detail = None
        if isinstance(receipt, dict):
            if not receipt:
                return {"flag": "-1", "raw_empty": True, **_write_error('invalid_response')}
            if 'flag' in receipt and _write_status(receipt) is not None:
                return receipt
            detail = receipt.get('msg')
        return {"flag": "-1", **_write_error('invalid_response', detail)}

    def _stop_selection_runs(self, key):
        # Called under _task_lock, including while a monitor start is initializing.
        self._start_generation += 1
        for cid, task in self.tasks.items():
            if self._selection_key(task.xnm, task.xqm, task.course.course_id) == key:
                self.stop_task(cid)

    def drop_course(self, jxb_ids, kch_id, kklxdm=None):
        """退课。

        Args:
            jxb_ids: 教学班 ID（do_jxb_id / jxb_id 同值）。
            kch_id: 课程号。
            kklxdm: 课程所属板块码。**强烈建议传**——教务按板块校验权限，
                缺失时其默认值（板块 10）会让非通识课的退课失败。
                None 时回落 student_info，最后才用 '10'。
        """
        info = self.session.student_info
        data = {
            "kch_id": kch_id,
            "jxb_ids": jxb_ids,
            "xkxnm": info.get('xkxnm', '2026'),
            "xkxqm": info.get('xkxqm', '3'),
            **DROP_DEFAULTS,
            "njdm_id": info.get('njdm_id', ''),
            "zyh_id": info.get('zyh_id', ''),
            "kklxdm": kklxdm or info.get('kklxdm') or '10',
        }
        key = self._selection_key(data['xkxnm'], data['xkxqm'], data['kch_id'])
        data['xkxnm'], data['xkxqm'], data['kch_id'] = key
        binding = None
        with self._task_lock:
            record = self._writes.get(key)
            blocked = self._drops.get(key)
            if blocked is None and record is not None and record['state'] in ('pending', 'sent'):
                blocked = record
            if blocked is not None:
                return {'ok': False, 'outcome_unknown': True, 'write_id': blocked['write_id'],
                        'msg': '该课程已有未决选退操作，禁止重复提交，请人工复核'}
            if (record is not None and record['state'] == 'success'
                    and isinstance(jxb_ids, str) and jxb_ids.strip() and ',' not in jxb_ids
                    and record['_jxb_id'] == jxb_ids):
                binding = (record, record['write_id'])
            self._write_sequence += 1
            write_id = self._write_sequence
            drop = {'write_id': write_id, 'xnm': key[0], 'xqm': key[1],
                    'course_id': key[2], 'state': 'pending'}
            self._drops[key] = drop
            self._stop_selection_runs(key)

        def commit_send():
            with self._task_lock:
                if self._drops.get(key) is not drop or drop['write_id'] != write_id:
                    return False
                drop['state'] = 'sent'
                return True

        result = {'ok': False, **_write_error('network')}
        try:
            result = self._send_drop(data, before_send=commit_send)
            return {**result, 'write_id': write_id}
        finally:
            with self._task_lock:
                if self._drops.get(key) is drop and drop['write_id'] == write_id:
                    if result.get('outcome_unknown') or not isinstance(result.get('ok'), bool):
                        drop['state'] = 'unknown'
                    else:
                        # Stop starts made while the drop was in flight before reopening the key.
                        self._stop_selection_runs(key)
                        if result['ok'] and binding is not None:
                            record, selected_id = binding
                            current = self._writes.get(key)
                            if (current is record and current['write_id'] == selected_id
                                    and current['state'] == 'success'
                                    and current['_jxb_id'] == data['jxb_ids']
                                    and (current['xnm'], current['xqm'], current['course_id']) == key):
                                self._writes.pop(key)
                        self._drops.pop(key)

    def _send_drop(self, data, *, before_send):
        # 同 XK_SELECT：必须带 gnmkdm，否则教务回误导性的「无操作权限！」
        ok, payload, err = self._xk_req(
            _xk_url(XK_DROP), method="POST", data=data, urgent=True, operation='write',
            before_send=before_send,
        )
        if not ok:
            return {"ok": False, "raw": payload, **_write_error(err)}

        # 教务常返回 1 或 "1"。只认完整状态，避免误判「退课未成功」。
        receipt = _write_receipt(payload)
        msg = None
        if isinstance(receipt, dict):
            msg = receipt.get('msg')
            ok = _write_status(receipt)
        else:
            text = str(receipt).strip().lower()
            if text in ('1', '成功', '退课成功', 'success', 'true'):
                ok = True
            elif text in ('0', '失败', '退课失败', 'false'):
                ok = False
            else:
                ok = None
        if ok is None:
            return {"ok": False, "raw": payload, **_write_error('invalid_response', msg)}
        return {"ok": ok, "msg": msg or ("退课成功" if ok else "退课失败"), "raw": payload}

    def get_status(self):
        with self._task_lock:
            writes = [dict({k: v for k, v in record.items() if k != '_jxb_id'}, operation='select',
                           message='禁止重复提交；仅已成功记录可凭同班同学期明确退课成功解除；未知结果保持阻断')
                      for record in self._writes.values()]
            writes.extend(dict(record, operation='drop', message='退课未决或未知，禁止重选和重复退课，请人工复核')
                          for record in self._drops.values())
            return {
                "writes": writes,
                "status": self.status,
                "tasks": [t.to_dict() for t in self.tasks.values()],
                "categories": self._categories,
                "initialized": self._initialized,
            }

    def health(self, force=True):
        """会话与选课状态体检 —— 供前端准确区分三种"用不了"的情形。

        2026-09-11 加：此前前端把所有失败都显示成「session 已过期，请登录」，
        但实际可能是「选课未开放」「教务限流」「网络不通」，误导用户反复重登。

        返回：
            {
              ok: bool,                 总体可用（已登录 + 能进选课页）
              logged_in: bool,          会话是否有效
              error_kind: str,          '' / session / throttle / network / not_open
              message: str,             面向用户的中文说明
              selection: {...},         选课期状态
              round: {rwlx, xklc, xklcmc, xkkssj, xkjssj, isinxksj},
              categories: [...],
            }
        """
        out = {
            "ok": False, "logged_in": False, "error_kind": "",
            "message": "", "selection": {}, "round": {}, "categories": [],
        }
        try:
            ok, cats = self._init_selection(force=force)
        except Exception as e:
            out["error_kind"] = "network"
            out["message"] = f"无法连接教务系统：{e}"
            return out

        info = self.session.student_info
        out["categories"] = cats or []
        out["logged_in"] = bool(getattr(self.session, "logged_in", False))
        out["selection"] = {
            "open": self.selection_open,
            "state": self.selection_state,
            "message": self.selection_message,
        }
        out["round"] = {
            "rwlx": info.get("rwlx", ""),
            "xklc": info.get("xklc", ""),
            "xklcmc": info.get("xklcmc", ""),
            "xkkssj": info.get("xkkssj", ""),
            "xkjssj": info.get("xkjssj", ""),
            "isinxksj": info.get("isinxksj", ""),
            "fallback_used": self._rwlx_xklc_fallback,
        }

        if not ok:
            kind = self.selection_state or "network"
            out["error_kind"] = kind
            if kind == "session":
                out["message"] = "登录状态已失效，请重新登录"
            elif kind == "throttle":
                out["message"] = "教务系统请求过于频繁，请稍候重试"
            elif kind == "not_open":
                out["message"] = self.selection_message or NODATA_MESSAGE
            else:
                out["message"] = "无法进入选课页，请检查网络或重新登录"
            return out

        out["ok"] = True
        info_xkx = f"第{info.get('xklc', '?')}轮"
        out["message"] = (
            f"选课已开放（{info.get('xklcmc') or info_xkx}）"
            f"，时段 {info.get('xkkssj', '?')} ~ {info.get('xkjssj', '?')}"
        )
        if self._rwlx_xklc_fallback:
            out["message"] += "；警告：轮次码取自默认值，提交可能失败"
        return out
