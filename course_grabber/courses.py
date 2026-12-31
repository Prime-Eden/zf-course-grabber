# Course module - domain model for course monitoring and sniping
import contextlib
import json, re, time, threading, random
from collections import Counter
from concurrent.futures import Future
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from enum import Enum
from uuid import uuid4
from typing import Literal

if __package__:
    from .cache_retention import select_evictions
    from .watch_policy import watch_snapshot
    from . import course_catalog as catalog
    from . import selection_context as selection
    from .course_directory import (
        CourseDirectory, GNMKDM, XK_HEAD, XK_DISPLAY, BLOCK_WINDOW_SIZE,
        BLOCK_MAX_WINDOWS, BLOCK_CACHE_TTL, SEARCH_PAGE_SIZE, XK_PART_FIELDS,
        XK_CLASS_FIELDS, _xk_url)
else:  # run.py 和本地工具从 course_grabber 目录直接导入
    from cache_retention import select_evictions
    from watch_policy import watch_snapshot
    import course_catalog as catalog
    import selection_context as selection
    from course_directory import (
        CourseDirectory, GNMKDM, XK_HEAD, XK_DISPLAY, BLOCK_WINDOW_SIZE,
        BLOCK_MAX_WINDOWS, BLOCK_CACHE_TTL, SEARCH_PAGE_SIZE, XK_PART_FIELDS,
        XK_CLASS_FIELDS, _xk_url)

course_group_of = catalog.course_group_of
parse_weeks = catalog.parse_weeks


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
XK_CLASSES = "/xsxk/zzxkyzbjk_cxJxbWithKchZzxkYzb.html"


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
NODATA_MESSAGE = selection.NODATA_MESSAGE

# 选课请求闸门：并发上限 + 最小间隔，防止多任务轮询打爆教务接口。
# ponytail: 单进程内存闸门即可；需要跨进程时再换文件锁/redis。
XK_MAX_CONCURRENT = 2
SELECTION_REFRESH_INTERVAL = 30
OPENING_REFRESH_INTERVAL = 0.75  # 等待阶段时共享入口和补头两次读，独立于写入资格有效期
XK_MIN_INTERVAL = 0.10   # 暂定的本地读间隔（秒），待第一阶段实测
MONITOR_MIN_INTERVAL = XK_MIN_INTERVAL
XK_MAX_RETRY = 2         # 仅查询遇到网络异常或限流时重试
XK_TIMEOUT = 10          # ponytail: 抢课场景宁可快速失败重试，不要长阻塞

# 课程列表补齐班级信息的默认上限。
# 教师/时间/地点/余量只在班级列表接口（每门课一次请求），而教务限流严格，
# 全量补 59 门会把用户卡在加载上。默认只补前 N 门，前端可按需再查单门详情。
LIMITED_ENRICH_MAX = 12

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

VERIFICATION_MESSAGE = '教务拒绝访问或要求验证，请到官网核实后重新启动'
PAGE_ERRORS = {
    'page': '后台教务页面加载或操作失败，请重新查班',
    'page_closed': '后台查班页已关闭',
    'page_timeout': '等待教务查班页面或班级响应超时',
    'scope': '教务页面的学期、轮次或板块已变化，请刷新状态',
    'block': '教务页面未找到当前课程板块，请同步列表',
    'not_open': '教务页面未开放提交，请核对选课时间',
    'class_action': '官网选课按钮不可用或班级标识不一致，请到官网核对已选课程',
    'missing_page': '提交前查班页已失效，未点击选课，请重新查班',
    'playwright': '请先安装 requirements.txt 中的 Playwright 和 Microsoft Edge',
}


# ---- 选课请求闸门：限流 + 重试 + 错误分类 ----
# 仅选课链路使用（CourseManager._xk_req），auth._req 及其他模块行为不受影响。

_xk_sem = threading.BoundedSemaphore(XK_MAX_CONCURRENT)
_xk_last = [0.0]
_xk_lock = threading.Lock()


@contextlib.contextmanager
def xk_gate(urgent=False):
    """限流闸门：并发上限 + 相邻两次实际读放行的最小间隔。

    urgent=True 用于"发现余量 → 立即提交"，跳过排队但仍受并发上限约束，
    保证抢课响应不被轮询拖慢。
    """
    if urgent:
        with _xk_sem:
            yield
        return
    # 等待读间隔不占并发位。拿到并发位后再计时，避免慢请求释放后连发。
    with _xk_lock:
        wait = _xk_last[0] + XK_MIN_INTERVAL - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        _xk_sem.acquire()
        _xk_last[0] = time.perf_counter()
    try:
        yield
    finally:
        _xk_sem.release()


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


def _retry_after(value):
    """Retry-After 可以是秒数或带时区的 HTTP 日期。"""
    value = str(value or '').strip()
    if not value:
        return 0
    try:
        if re.fullmatch(r'[0-9]+', value):
            return float(value)
        target = parsedate_to_datetime(value)
        return max(0, target.timestamp() - time.time()) if target.tzinfo else 0
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def _write_error(err, detail=None):
    if err in PAGE_ERRORS:
        return {'err': err, 'msg': PAGE_ERRORS[err]}
    if err == 'cooldown':
        return {'err': err, 'msg': '教务平台限流冷却中，未发送请求'}
    if err == 'cancelled':
        return {'err': err, 'msg': '操作已取消，未发送请求'}
    reason = detail or {
        'network': '网络异常',
        'throttle': '教务系统限流',
        'session': '会话已过期，请重新登录',
        'verification': '教务拒绝访问或要求验证，请到官网核实',
    }.get(err, '未收到有效回执')
    return {'err': err, 'outcome_unknown': True,
            'msg': f'{reason}，操作结果未知，请先复核已选列表'}


_hidden_inputs = selection.hidden_inputs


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


class MonitorRun(threading.Event):
    """每次启动独立授权。轮次编号本身不能证明选课阶段。"""
    def __init__(self, user, phase, confirmation):
        super().__init__()
        self.user = user
        self.phase = phase
        self.confirmation = confirmation
        self.active_round = None
        self.read_started = None
        self.detected_at = None


@dataclass
class GrabTask:
    task_id: str
    course: CourseInfo
    target_jxb_id: str = ""
    interval: float = MONITOR_MIN_INTERVAL
    status: TaskStatus = TaskStatus.IDLE
    attempt_count: int = 0
    last_message: str = ""
    last_result: str = ""
    last_checked_at: float = field(default_factory=time.time)
    added_at: float = field(default_factory=time.time)
    # 未绑定明确目标学期的任务不能运行。
    xnm: str = ''
    xqm: str = ''
    log: list = field(default_factory=list)
    choices: tuple = ()
    kklxdm: str = ""
    group_id: str = ""
    group_limit: int = 0
    prepared: bool = False

    def add_log(self, msg):
        ts = time.strftime("%H:%M:%S")
        self.log.append(f"[{ts}] {msg}")
        if len(self.log) > 200:
            self.log = self.log[-200:]

    def to_dict(self):
        return {
            "task_id": self.task_id,
            "prepared": self.prepared,
            "course_id": self.course.course_id,
            "course_name": self.course.name,
            "target_jxb_id": self.target_jxb_id,
            "choices": list(self.choices),
            "group_id": self.group_id,
            "group_limit": self.group_limit,
            "kklxdm": self.kklxdm,
            "interval": self.interval,
            "status": self.status.value,
            "attempts": self.attempt_count,
            "xnm": self.xnm,
            "xqm": self.xqm,
            "last_msg": self.last_message,
            "last_result": self.last_result,
            "last_checked_at": self.last_checked_at,
            "log": self.log,
        }


class CourseManager(CourseDirectory):
    _parse_classes = staticmethod(catalog.parse_classes)
    _class_item = staticmethod(catalog.class_item)

    def __init__(self, session):
        super().__init__()
        self.session = session
        self.browser = None
        # 启停和轮询结果写回共用一把锁，查询、提交及等待都在锁外。
        self._task_lock = threading.RLock()
        self._entry_ready = threading.Condition(self._task_lock)
        self._writes = {}
        self._drops = {}
        self._write_sequence = 0
        self._start_generation = 0
        self._watch_id = None
        self._watch_mode = 'interactive'
        self._watch_started = self._watch_ended = None
        self._watch_reason = None
        self.tasks: dict[str, GrabTask] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._stop_events: dict[str, threading.Event] = {}
        self.status = "idle"
        self.last_global_result = None
        self.max_tasks = 10
        self._initialized = False
        self._categories = []
        self._filters = {}
        # 学期只来自本次入口/补头或显式确认，不按日期猜测。
        self.xnm = ''
        self.xqm = ''
        self._selection_generation = 0
        self._selection_context = None
        self._pending_context = None
        self._last_selection_refresh = 0.0
        self._cooldown_until = 0.0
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
        self._phase_prompt = None
        self._class_cache = {}
        self._read_pins = Counter()
        self._cache_excess = {}

    @contextlib.contextmanager
    def _pin_read(self, key):
        with self._block_cache_lock:
            self._read_pins[key] += 1
        try:
            yield
        finally:
            with self._block_cache_lock:
                self._read_pins[key] -= 1
                if not self._read_pins[key]:
                    del self._read_pins[key]

    def find_course_category(self, course_id, max_pages=1, context=None):
        context = context or self._read_context()
        key = (*context['term'], context['generation'], str(course_id).strip())
        cached = self._course_category.get(key)
        if cached is not None:
            return cached
        with self._pin_read(key):
            return super().find_course_category(course_id, max_pages, context)

    def _trim_read_caches(self, context):
        # 仅在发布成功后处理旧作用域。目录读取可能持锁等待网络，不阻塞入口刷新。
        with self._task_lock:
            if not self._context_current(context) or context['phase_error']:
                return
            terms = {context['term']} | {(t.xnm, t.xqm) for t in self.tasks.values()
                                       if t.status == TaskStatus.RUNNING}
        if not self._block_cache_lock.acquire(blocking=False):
            return
        try:
            if not self._context_current(context):
                return
            now = self._now()
            pinned = set(self._read_pins)
            terms.update(key[:2] if len(key) == 4 else key[1:3] for key in pinned)

            def trim(name, entries, limit, valid, timestamp, *related):
                if len(entries) <= limit:
                    self._cache_excess[name] = 0
                    return
                meta = {k: dict(valid=valid(k), last_used=timestamp(k)) for k in entries.copy()}
                keep = pinned | {k for k, v in meta.items() if v['valid']}
                remove, self._cache_excess[name] = select_evictions(meta, keep, limit)
                for key in remove:
                    for cache in related:
                        cache.pop(key, None)

            trim('classes', self._class_cache, 128, lambda k: k[4] == context['browse_id'],
                 lambda k: self._class_cache[k]['ts'], self._class_cache)
            trim('categories', self._course_category, 64, lambda k: k[2] == context['generation'],
                 lambda k: k[2], self._course_category)
            blocks = dict.fromkeys((*self._block_cache, *self._block_ts, *self._block_source))

            def stamp(k):
                return self._block_cache.get(k, {}).get('ts', self._block_ts.get(k)) or 0

            trim('blocks', blocks, 32, lambda k: k[:2] in terms or now - stamp(k) < BLOCK_CACHE_TTL,
                 stamp, self._block_cache, self._block_source, self._block_ts)
        finally:
            self._block_cache_lock.release()

    def _now(self):
        return time.time()

    # -- 选课请求层：闸门 + 重试 + 错误分类 --

    @staticmethod
    def _looks_logged_out(text):
        if not isinstance(text, str):
            return False
        text = text.strip()
        # 上层已提取 msg/message，不在原始课程列表里搜索登录提示。
        if text.startswith(('{', '[')):
            return False
        if '<' in text:
            # 正常入口和补头也包含处理会话失效的脚本。
            text = re.sub(r'<!--.*?-->|<(script|style)\b[^>]*>.*?</\1\s*>', '',
                          text, flags=re.I | re.S)
            if re.search(r'<form\b[^>]*\saction\s*=\s*["\']?[^\s"\'<>]*login_slogin\b'
                         r'|<title\b[^>]*>[^<]*用户登录\s*</title>', text, re.I):
                return True
            for form in re.findall(r'<form\b[^>]*>(.*?)</form\s*>', text, re.I | re.S):
                if (re.search(r'<input\b[^>]*\sname\s*=\s*["\']?yhm\b', form, re.I)
                        and re.search(r'<input\b[^>]*\stype\s*=\s*["\']?password\b', form, re.I)):
                    return True
            text = re.sub(r'<(td|option|textarea)\b[^>]*>.*?</\1\s*>', ' ', text, flags=re.I | re.S)
            text = re.sub(r'<[^>]+>', ' ', text).strip()
        return text in ('用户登录', '重新登录') or bool(re.search(
            r'(?:会话|登录状态|登录)(?:已)?(?:过期|失效|超时)|请\s*重新登录', text))

    @staticmethod
    def _looks_throttled(text):
        return isinstance(text, str) and any(
            k in text for k in ('访问过于频繁', '操作过于频繁', '请求过于频繁', '提交过于频繁',
                                '请求频率过高', '系统繁忙', '请稍后再试', 'Too Many Requests')
        )

    def _platform_response(self, path, method, data, expect_json):
        """读写共用的响应分类，返回正文、错误类别和平台指定的等待秒数。"""
        try:
            text = self.session._req(path, method=method, data=data)
        except Exception as exc:
            response = getattr(exc, 'response', None)
            status = getattr(response, 'status_code', None)
            if status in (429, 503):
                headers = getattr(response, 'headers', {}) or {}
                return None, 'throttle', _retry_after(headers.get('Retry-After'))
            return None, {401: 'session', 403: 'verification'}.get(status, 'network'), 0

        return self._classify_response(path, text, expect_json)

    def _classify_response(self, path, text, expect_json):
        payload = text
        invalid_json = False
        if isinstance(text, str) and (expect_json or text.lstrip().startswith(('{', '"'))):
            try:
                payload = json.loads(text)
            except ValueError:
                # 非 JSON 的登录页、验证页和限流提示仍需先分类。
                invalid_json = True
        # 官网查班回调将 0 判为 JS-1 非法访问。其他接口不沿用此约定。
        if path.partition('?')[0] == XK_CLASSES and (
                payload == '0' or (type(payload) in (int, float) and payload == 0)):
            return None, 'verification', 0
        message = payload if isinstance(payload, str) else text
        if isinstance(payload, dict):
            message = payload.get('msg') or payload.get('message') or text
        if self._looks_logged_out(message):
            return None, 'session', 0
        if isinstance(message, str) and any(k in message for k in (
            '请完成人机验证', '请完成安全验证', '请输入验证码', '访问被拒绝'
        )):
            return None, 'verification', 0
        if self._looks_throttled(message):
            return None, 'throttle', 0
        if expect_json and invalid_json:
            return text, 'invalid_response', 0
        return payload if expect_json else text, '', 0

    def _stop_for_access_check(self, reason):
        with self._task_lock:
            message = ('教务会话已失效，请重新登录' if reason == 'session'
                       else VERIFICATION_MESSAGE)
            self._selection_generation += 1
            self._initialized = self.selection_open = False
            self.selection_state = reason
            self.selection_message = message
            self._phase_prompt = None
            for cid, task in self.tasks.items():
                if task.status == TaskStatus.RUNNING:
                    self.stop_task(cid, reason=reason)
                    task.last_message = message + '，如已发起选课请人工复核'
                    task.add_log(task.last_message)

    def _xk_req(self, path, method="POST", data=None, expect_json=False, urgent=False,
                *, operation: Literal['read', 'write'] = 'read', stop_event=None, before_send=None,
                retry=True, browse_only=False, browse_id=None):
        """选课会话共享平台冷却。写入至多发送一次，cooldown 表示尚未发送。"""
        route = path.partition('?')[0]
        via_page = self.browser is not None and route in (XK_CLASSES, *XK_SELECT_CANDIDATES)
        retries = XK_MAX_RETRY if operation == 'read' and retry and not via_page else 0
        paused = 'cooldown' if operation == 'write' else 'throttle'

        def permit(commit):
            with self._task_lock:
                if time.perf_counter() < self._cooldown_until or (stop_event and stop_event.is_set()):
                    return False
                if browse_only and browse_id is not None and (
                        not self._context_current(self._selection_context)
                        or self._selection_context['browse_id'] != browse_id):
                    return False
                return not commit or before_send is None or before_send()

        permit.browse_only = browse_only
        permit.browse_id = browse_id
        for attempt in range(retries + 1):
            if time.perf_counter() < self._cooldown_until:
                return False, None, paused
            with xk_gate(urgent=urgent):
                # 排队期间另一门课可能收到限流。复查和发送承诺共用短锁。
                with self._task_lock:
                    if time.perf_counter() < self._cooldown_until:
                        return False, None, paused
                    if not permit(not via_page):
                        return False, None, 'cancelled'
                if via_page:
                    # 排队与页面定位都有等待，发送承诺必须在浏览器线程点击前完成。
                    task = self.tasks.get(data['kch_id'])
                    name = task.course.name if task else ''
                    if not name:
                        block = self._block_cache.get((data['xkxnm'], data['xkxqm'], data['kklxdm']), {})
                        name = next((r['name'] for r in block.get('rows', [])
                                     if r.get('course_id') == data['kch_id'] and r.get('name')), '')
                    if operation == 'write' and isinstance(stop_event, MonitorRun):
                        permit.detected_at = stop_event.detected_at
                    text, err, retry_after = self.browser.request(data, name, permit)
                    if not err:
                        text, err, retry_after = self._classify_response(path, text, expect_json)
                    if err in PAGE_ERRORS or err == 'cancelled':
                        return False, None, err
                else:
                    text, err, retry_after = self._platform_response(path, method, data, expect_json)
                if not err:
                    return True, text, ''
                if err == 'invalid_response':
                    return False, text, 'network'
                if err in ('session', 'verification'):
                    self._stop_for_access_check(err)
                    return False, None, err
                delay, jitter = (1.0, 0.3) if err == 'throttle' else (0.5, 0.2)
                wait = delay * (2 ** attempt) + random.uniform(0, jitter)
                if err == 'throttle':
                    with self._task_lock:
                        until = time.perf_counter() + max(wait, retry_after)
                        self._cooldown_until = max(self._cooldown_until, until)
            if retry_after or attempt == retries:
                return False, None, err
            time.sleep(wait)

    # -- Init / page context --

    def _init_selection(self, force=False):
        with self._task_lock:
            if not force and self.selection_state == 'refreshing':
                if not self._entry_ready.wait_for(lambda: self.selection_state != 'refreshing', XK_TIMEOUT):
                    raise ValueError('正在刷新选课入口，请稍后再试')
                return self._context_current(self._selection_context), self._categories if self._initialized else []
            if self._initialized and not force:
                return bool(self._selection_context and self._selection_context['term']), self._categories
            self._selection_generation += 1
            generation = self._selection_generation
            self._initialized = False
            self._pending_context = None
            started = self._last_selection_refresh = self._now()
            self.selection_open = False
            self.selection_state = 'refreshing'
        try:
            return self._load_selection(generation, started)
        finally:
            with self._entry_ready:
                if generation == self._selection_generation and self.selection_state == 'refreshing':
                    self.selection_state = 'network'
                self._entry_ready.notify_all()

    def _load_selection(self, generation, started):
        ok, response, err = self._xk_req(_xk_url(XK_INDEX) + '&layout=default', method='GET')
        if not ok:
            with self._task_lock:
                if generation == self._selection_generation:
                    self.selection_state = err or 'network'
                    self._invalidate_runs(None)
                    self.selection_message = '入口刷新失败，历史数据仅供浏览，禁止提交'
            return False, []
        index, categories = selection.parse_entry(response)
        head, head_ok = {}, False
        xkkz = (categories[0]['xkkz_id'] if categories else '') or index.get('xkkz_id', '')
        if xkkz:
            head_ok, text, _ = self._xk_req(_xk_url(XK_HEAD) + '&layout=default',
                data={'xkkz_id': xkkz, 'xszxzt': '1', 'kspage': '0'})
            if head_ok:
                head = _hidden_inputs(text)
        context = selection.parse_context(
            response, index, head, categories, self.session.student_info, head_ok)
        context.update(generation=generation, started=started)
        with self._task_lock:
            if generation != self._selection_generation:
                return False, []
            self._pending_context = context
            self._publish_selection(context)
            self._head_error = '' if head_ok else '补头失败或缺失，本轮禁止提交'
        if head_ok:
            self._trim_read_caches(context)
        return bool(context['term']), categories

    _evidence_term = staticmethod(selection.evidence_term)

    def _publish_selection(self, context):
        # Caller holds _task_lock. Publishing never acquires the cache lock or performs IO.
        term = context['term']
        previous = self._selection_context
        # 查班标记仅来自本轮实时列表，不进入课程行、磁盘或导入数据。
        context['class_flags'] = {}
        # 浏览只认本次登录内连续的同一轮次，写入仍严格绑定 generation。
        context['browse_id'] = uuid4().hex
        if (previous and previous['term'] == term and not context['phase_error']
                and context['generation'] == previous['generation'] + 1
                and self._block_scope(previous) == self._block_scope(context)):
            context['class_flags'] = previous['class_flags']
            context['block_fields'] = previous['block_fields'].copy()
            if not previous['phase_error'] and context['fields'].get('xklc'):
                context['browse_id'] = previous['browse_id']
        if term and term != (self.xnm, self.xqm):
            if term != self._prepared_term():
                self.stop_monitoring(reason='term_changed')
            self.xnm, self.xqm = term
        self._selection_context = context
        if self.browser and previous and previous['browse_id'] != context['browse_id']:
            self.browser.retire_browse(previous['browse_id'])
        self._invalidate_runs(context)
        self._categories = context['categories']
        self._initialized = True
        self.selection_open = bool(term and context['open'])
        if context['closed'] or context['browse_only']:
            self.selection_state = 'not_open'
            self.selection_message = ('课程列表可浏览，选课未开放，禁止提交' if context['browse_only'] and term
                                      else '当前不在选课时段，选课未开放')
            self.selection_message += self._round_description(context['fields'])
            return
        if not term and context['entry_fields'].get('iskxk') != '1' and not context['categories']:
            self.selection_state = 'not_ready'
            self.selection_message = '教务未返回可识别的选课信息，请到官网核对开放时间'
            return
        self.selection_state = ('confirmation_required' if not term else
                                'open' if context['ready'] else 'not_ready')
        self.selection_message = ('请确认目标学年学期' if not term else
                                  '选课上下文已刷新' if context['ready'] else '轮次或开放证据不足，禁止提交')

    @staticmethod
    def _round_description(fields):
        name = fields.get('xklcmc')
        start, end = fields.get('xkkssj'), fields.get('xkjssj')
        description = f'（{name}）' if name else ''
        if start and end:
            description += f'，时段 {start} ~ {end}'
        return description

    def confirm_term(self, xnm, xqm, expected_generation=None):
        term = self._evidence_term({'xkxnm': xnm, 'xkxqm': xqm})
        if term is None:
            return False, '请输入四位学年和第1或第2学期'
        with self._task_lock:
            pending = self._pending_context
            if (type(expected_generation) is not int or pending is None
                    or expected_generation != pending['generation']
                    or expected_generation != self._selection_generation):
                return False, '请先刷新入口再确认学期'
            if pending['term'] is not None and term != pending['term']:
                return False, '本次入口已明确其他学期，请刷新核对，不可借确认覆盖'
            self._selection_generation += 1
            context = dict(pending, term=term, source='manual', generation=self._selection_generation)
            self._pending_context = context
            self._publish_selection(context)
        self._trim_read_caches(context)
        return True, '目标学期已确认；此操作不启动监控，也不确认目标阶段'

    def _context_current(self, context, write=False):
        return (context is not None and context is self._selection_context
                and context['generation'] == self._selection_generation and context['term'] is not None
                and (not write or (context['ready'] and
                                   0 <= self._now() - context['started'] < SELECTION_REFRESH_INTERVAL)))

    def _read_context(self):
        if self._selection_context is None or self.selection_state == 'refreshing':
            self._init_selection()
        context = self._selection_context
        if context is None or context['term'] is None:
            raise ValueError(self.selection_message or '请先刷新并确认选课目标学期')
        return context

    def _same_browse_scope(self, context):
        current = self._selection_context
        return self._context_current(current) and context['browse_id'] == current['browse_id']

    def _term_info(self):
        context = self._selection_context
        current = self._context_current(context)
        suggested = None
        if current and not context['phase_error'] and not context['closed']:
            phase = context['phase']
            fields = context['fields']
            if phase in ('2', '3'):
                suggested = phase
            elif not phase and fields.get('xklcmc', '').strip() in {
                    '2': ('第2轮', '第二轮'), '3': ('第3轮', '第三轮')
            }.get(fields.get('xklc'), ()):
                # 轮次只作表单建议，不改变提交所需的本轮确认。
                suggested = fields['xklc']
        return {'xnm': self.xnm, 'xqm': self.xqm,
                'suggested_phase': suggested,
                'browse_id': context['browse_id'] if current else None,
                'generation': self._selection_generation,
                'source': context['source'] if context and context['generation'] == self._selection_generation else 'stale',
                'ready': self._context_current(context, write=True)}

    def _refresh_selection_if_due(self, *, waiting=False):
        with self._task_lock:
            if time.perf_counter() < self._cooldown_until:
                return
            interval = OPENING_REFRESH_INTERVAL if waiting else SELECTION_REFRESH_INTERVAL
            if self.selection_state == 'refreshing' or 0 <= self._now() - self._last_selection_refresh < interval:
                return
            self._last_selection_refresh = self._now()
        self._init_selection(force=True)

    def get_categories(self):
        ok, cats = self._init_selection()
        return cats if ok else []

    def get_selected_courses(self, xnm=None, xqm=None):
        context = self._read_context()
        term = context['term']
        if (not self._context_current(context) or
                self._selection_key(xnm or term[0], xqm or term[1], '')[:2] != term):
            return {'courses': [], 'error': '目标学期已变化，请刷新后重查'}
        ok, data, err = self._xk_req('/xsxk/zzxkyzb_cxZzxkYzbChoosedDisplay.html?gnmkdm=N253512',
            data={'xkxnm': term[0], 'xkxqm': term[1]}, expect_json=True, retry=False)
        if not ok:
            return {'courses': [], 'error': err}
        if not self._same_browse_scope(context):
            return {'courses': [], 'error': '查询期间目标上下文已变化'}
        if not isinstance(data, list):
            return {'courses': [], 'error': 'unexpected response'}
        return dict(catalog.parse_selected(data), term={'xnm': term[0], 'xqm': term[1]},
                    generation=context['generation'], browse_id=context['browse_id'])


    def get_course_detail(self, course_id, kklxdm=None, context=None):
        """浏览详情可复用同轮缓存。监控直接查班，不使用浏览缓存。"""
        return self._fetch_class_list(
            course_id, kklxdm=kklxdm or self._category_code(course_id, context), use_cache=True, context=context
        )

    def _context_fields(self, xnm=None, xqm=None, kklxdm=None, context=None):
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
        context = context or self._read_context()
        term = context['term']
        if self._selection_key(xnm or term[0], xqm or term[1], '')[:2] != term:
            raise ValueError('任务学期与当前目标学期不一致，请明确切期后重建计划')
        info = context['block_fields'].get(kklxdm, context['fields'])
        cat = next((c for c in context['categories'] if c['kklxdm'] == kklxdm), None) if kklxdm else None
        cat = cat or (context['categories'][0] if context['categories'] else {})
        return {'xkkz_id': cat.get('xkkz_id') or info.get('xkkz_id', ''),
                **{key: info.get(key, '') for key in ('njdm_id', 'zyh_id', 'bh_id', 'rwlx', 'xklc')},
                'kklxdm': kklxdm or info.get('kklxdm') or cat.get('kklxdm', ''),
                'xkxnm': term[0], 'xkxqm': term[1]}

    # -- Task management --

    def add_course(self, course_id, course_name="", target_jxb_id="", interval=MONITOR_MIN_INTERVAL,
                   xnm=None, xqm=None, kklxdm=None, choices=None, group_id='', group_limit=0, *, _plan=None):
        if (not isinstance(group_id, str) or len(group_id.strip()) > 32
                or type(group_limit) is not int or not 0 <= group_limit <= self.max_tasks
                or bool(group_id.strip()) != bool(group_limit)):
            return False, '请核对分组名称和成功上限'
        group_id = group_id.strip()
        if choices is not None and (target_jxb_id or not self.valid_choices(choices)):
            return False, '请按顺序选择不重复的教学班'
        # xqm 兼容两种写法：'1'/'2'（第几学期）与 '3'/'12'（教务学期码）。
        if not xnm or not xqm:
            try:
                term = self._read_context()['term']
            except ValueError as exc:
                return False, str(exc)
        else:
            term = (xnm, xqm)
        task_xnm, task_xqm, course_id = self._selection_key(*term, course_id)
        if self._evidence_term({'xkxnm': task_xnm, 'xkxqm': task_xqm}) is None:
            return False, '请确认任务学期'
        with self._task_lock:
            plan = self.tasks if _plan is None else _plan
            if len(plan) >= self.max_tasks:
                return False, f"最多添加 {self.max_tasks} 个监控任务"
            if not course_id:
                return False, "课程编号为空"
            if course_id in plan:
                return False, "该课程已在监控中"
            term = task_xnm, task_xqm
            if _plan is None and self._prepared_term() not in (None, term):
                return False, '请先核对预备计划的学期'
            previous = self._writes.get((*term, course_id))
            if previous and (previous.get('group_id', ''), previous.get('group_limit', 0)) != (group_id, group_limit):
                return False, '已有选课记录，不能修改分组或上限'
            if group_id:
                if any(r['group_limit'] != group_limit for r in self._group_records(term, group_id)):
                    return False, '已有选课记录，不能修改分组或上限'
                if any((t.xnm, t.xqm, t.group_id) == (*term, group_id) and t.group_limit != group_limit
                       for t in plan.values()):
                    return False, '同组成功上限必须一致'
            course = CourseInfo(course_id=course_id, name=course_name or course_id)
            task = GrabTask(
                task_id=self._new_task_id(course_id),
                course=course,
                target_jxb_id=target_jxb_id,
                choices=tuple(choices or ()),
                group_id=group_id,
                group_limit=group_limit,
                kklxdm=kklxdm or '',
                interval=interval,
                xnm=task_xnm,
                xqm=task_xqm,
            )
            plan[course_id] = task
            task.add_log("已加入监控队列")

        return True, "已加入"

    @staticmethod
    def valid_choices(choices):
        return (isinstance(choices, list) and bool(choices)
                and all(isinstance(i, str) and i and i.strip() == i for i in choices)
                and len(set(choices)) == len(choices))

    def _prepared_term(self):
        if any(t.prepared for t in self.tasks.values()):
            terms = {(t.xnm, t.xqm) for t in self.tasks.values()}
            if len(terms) == 1:
                return next(iter(terms))
        return None

    def prepare_plan(self, term, items, displayed):
        """Append explicit class choices locally without changing live selection authority."""
        with self._task_lock:
            if self.status == 'running' or displayed != [t.task_id for t in self.tasks.values()]:
                return False, '计划已变化或正在监控，请刷新后核对'
            if not term or not items or any((t.xnm, t.xqm) != term for t in self.tasks.values()):
                return False, '请确认目录学期与现有计划一致，并至少选择一个班'
            context = self._selection_context
            if context and context['term'] and context['term'] != term:
                return False, '目录学期与教务目标学期不一致，请切换目录'
            plan = self.tasks.copy()
            for item in items:
                if not item['kklxdm'] or not (item.get('choices') or item['target_jxb_id']):
                    return False, '预备计划需要明确板块和教学班'
                if item['course_id'] in plan:
                    return False, '课程已在计划中，请先核对已有任务'
                ok, message = self.add_course(**item, xnm=term[0], xqm=term[1], _plan=plan)
                if not ok:
                    return False, message
                task = plan[item['course_id']]
                task.prepared = True
                task.last_message = '预备计划已保存，尚未启动'
            self.tasks = plan
            self._start_generation += 1
            self._phase_prompt = None
            return True, f'已加入 {len(items)} 门预备计划，尚未启动'

    def restore_plan(self, context, items):
        # 只重建待启动任务。计划不触碰风险授权、选退记录和网络。
        with self._task_lock:
            if (not self._context_current(context) or self.status == 'running'
                    or not 0 < len(items) <= self.max_tasks
                    or len({item['course_id'] for item in items}) != len(items)):
                return False, '请停止监控并核对学期、课程数和重复课程'
            plan = {}
            for item in items:
                ok, message = self.add_course(**item, xnm=context['term'][0], xqm=context['term'][1], _plan=plan)
                if not ok:
                    return False, message
            self.tasks = plan
            self._start_generation += 1
            self._phase_prompt = None
            self._stop_events.clear()
            self._threads.clear()
            self.status = 'idle'
            return True, '计划已恢复，请核对班序并手动启动'

    def _group_records(self, term, group_id):
        # 选课记录独立于计划，删除、恢复和换轮都不能释放未决名额。
        return [r for key, r in self._writes.items()
                if key[:2] == term and r.get('group_id') == group_id]

    def _group_hold(self, task):
        """返回等待原因与是否停组。未决占位不再查班，明确失败后自动继续。"""
        if not task.group_id:
            return '', False
        records = self._group_records((task.xnm, task.xqm), task.group_id)
        if len(records) < task.group_limit:
            return '', False
        if any(r['state'] in ('pending', 'sent') for r in records):
            return '等待同组提交回执', False
        if any(r['state'] == 'unknown' for r in records):
            return '同组选课结果未知，名额保留，请人工复核', True
        return '同组已达到成功上限', True

    def _group_turn(self, task, term, occupied):
        # 只比较已发现余量且尚未占位的本轮候选，不等排在前面的慢查或满班。
        for cid, other in self.tasks.items():
            if other is task:
                break
            run = self._stop_events.get(cid)
            if ((other.xnm, other.xqm, other.group_id) == (*term, task.group_id)
                    and isinstance(run, MonitorRun) and not run.is_set() and run.detected_at is not None
                    and (*term, cid) not in self._writes and (*term, cid) not in self._drops):
                occupied += 1
        return occupied < task.group_limit

    def _stop_full_group(self, source):
        message, stop = self._group_hold(source)
        if not stop:
            return
        term = source.xnm, source.xqm
        for cid, task in self.tasks.items():
            if ((task.xnm, task.xqm, task.group_id) == (*term, source.group_id)
                    and task.status == TaskStatus.RUNNING and (*term, cid) not in self._writes):
                self.stop_task(cid)
                task.last_message = message
                task.add_log(message)

    def remove_course(self, course_id):
        with self._task_lock:
            self.stop_task(course_id)
            task = self.tasks.pop(course_id, None)
            if task:
                task.add_log("已移出监控队列")
            self._stop_events.pop(course_id, None)
            self._threads.pop(course_id, None)

    @staticmethod
    def _round(context):
        fields = context['fields']
        return tuple(fields.get(k) for k in ('rwlx', 'xklc', 'xklcmc', 'xkkssj', 'xkjssj'))

    def _eligible(self, cid, run, context):
        task = self.tasks.get(cid)
        if (not task or not self._is_current_run(cid, run) or not self.risk_accepted
                or not context or not context['open']
                or not run.user or run.user != getattr(self.session, 'username', None)
                or not self._context_current(context, write=True) or context['phase_error']
                or context['term'] != self._selection_key(task.xnm, task.xqm, '')[:2]):
            return False
        if run.confirmation is not None:
            return (context['phase'] is None and run.confirmation == self._block_scope(context))
        return (context['phase'] == run.phase and
                run.active_round in (None, self._round(context)))

    def _waiting_closed(self, context):
        # A closed entry can omit both the term and the round. It never authorizes a write.
        if not context or not context['closed'] or context['generation'] != self._selection_generation:
            return False
        target = self._prepared_term()
        return target is not None and (context['term'] == target or (
            context['term'] is None and not {'xkxnm', 'xkxqm'}.intersection(context['fields'])))

    def _invalidate_runs(self, context):
        self._phase_prompt = None
        for cid, run in self._stop_events.items():
            if (not isinstance(run, MonitorRun) or run.is_set()
                    or self.tasks[cid].status != TaskStatus.RUNNING):
                continue
            if (self._waiting_closed(context) and run.active_round is None and self.risk_accepted
                    and run.user == getattr(self.session, 'username', None)):
                continue
            if (not context or not context['term'] or context['phase_error']
                    or context['term'] != (self.tasks[cid].xnm, self.tasks[cid].xqm)
                    or not self.risk_accepted or run.user != getattr(self.session, 'username', None)
                    or (run.active_round and not self._eligible(cid, run, context))
                    or (context['open'] and not context['phase'] and run.confirmation is None)):
                self.stop_task(cid, reason='context_changed')
                reason = ('本轮已开放，阶段不明，请点击启动并确认本轮'
                          if context and context['open'] and not context['phase'] and not run.active_round
                          else '入口变化或刷新失败，请重新确认阶段并启动')
                self.tasks[cid].last_message = reason
                self.tasks[cid].add_log(reason)
            elif self._eligible(cid, run, context):
                run.active_round = self._round(context)

    def append_monitor(self, task_id, phase, displayed):
        """只启动用户刚核对的任务，不重建或重启原有监控。"""
        with self._task_lock:
            target = self._prepared_term() or (self.xnm, self.xqm)
            if displayed != (*target, [t.task_id for t in self.tasks.values()]):
                return False, '计划已变化，请重新核对追加课程'
            active = [self._stop_events.get(cid) for cid, t in self.tasks.items()
                      if t.status == TaskStatus.RUNNING]
            user = getattr(self.session, 'username', None)
            if not user or not self.risk_accepted or not active or phase not in ('2', '3') or any(
                    not isinstance(run, MonitorRun) or run.is_set() or run.phase != phase or run.user != user
                    for run in active):
                return False, '原监控已停止或阶段变化，请刷新任务'
            context = self._selection_context
            if not self._context_current(context) or context['term'] != target or context['phase_error']:
                return False, '正在核对学期和轮次，请稍后重试'
            for cid, task in self.tasks.items():
                if task.task_id != task_id or task.status not in (TaskStatus.IDLE, TaskStatus.STOPPED):
                    continue
                if (*target, cid) in self._writes or (*target, cid) in self._drops:
                    return False, '已有选退记录，请先核对教务结果'
                if self._start_run(cid, MonitorRun(user, phase, active[0].confirmation)):
                    return True, '已追加监控'
            return False, '该任务无法追加，请核对任务状态'

    def review_monitor(self, phase, displayed):
        """核对开放轮次，签发一次性确认，不接受风险或启动任务。"""
        context = self._selection_context
        if (context and context['open'] and not context['phase']
                and self._now() - context['started'] >= SELECTION_REFRESH_INTERVAL / 2):
            self._init_selection(force=True)
        with self._task_lock:
            context = self._selection_context
            user = getattr(self.session, 'username', None)
            target = self._prepared_term() or (self.xnm, self.xqm)
            if (not user or phase not in ('2', '3') or not self.tasks
                    or displayed != (*target, [t.task_id for t in self.tasks.values()])):
                return dict(ok=False, message='计划已变化，请刷新后核对阶段和课程')
            if not context or not context['open'] or context['phase']:
                return dict(ok=True)
            if (not self._context_current(context, write=True) or context['phase_error']
                    or context['term'] != target):
                return dict(ok=False, message='请刷新入口并核对学期和轮次')
            self._start_generation += 1
            self._phase_prompt = (user, phase, context['generation'], self._start_generation,
                                  tuple(self.tasks.items()))
            return dict(ok=True, confirmation=self._start_generation,
                        round_hint='教务仅标明轮次，请核实目标阶段' + self._round_description(context['fields']))

    def start_monitoring(self, phase='2', confirmation=None, *, displayed=None, mode='interactive'):
        if mode not in ('interactive', 'long'):
            return False, '请核对监控模式'
        with self._task_lock:
            if not self.tasks:
                return False, "没有可监控的任务"
            target = self._prepared_term() or (self.xnm, self.xqm)
            if displayed is not None and displayed != (
                *target, [task.task_id for task in self.tasks.values()]
            ):
                return False, '学期或计划已变化，请刷新后重新核对'
            self._start_generation += 1
            generation = self._start_generation
            user = getattr(self.session, 'username', None)
            if not user or not self.risk_accepted or phase not in ('2', '3'):
                return False, '请确认用户、风险和目标阶段'
            tasks = tuple(self.tasks.items())
            context = self._selection_context
            if confirmation is not None:
                prompt, self._phase_prompt = self._phase_prompt, None
                if (type(confirmation) is not int or not self._context_current(context, write=True)
                        or prompt != (user, phase, context['generation'], confirmation, tasks)
                        or confirmation != generation - 1):
                    return False, '本次确认已失效，请重新启动'
                confirmation = context['generation']
        # 手动确认学期只适用于刚确认的快照，再次强刷会丢掉本次确认。
        if confirmation is None and not (
            context and context['source'] == 'manual' and self._context_current(context, write=True)
        ):
            self._init_selection(force=True)
        with self._task_lock:
            context = self._selection_context
            if (generation != self._start_generation or user != getattr(self.session, 'username', None)
                    or not self.risk_accepted or tuple(self.tasks.items()) != tasks
                    or (not self._waiting_closed(context) and (
                        not self._context_current(context) or context['phase_error'] or context['term'] != target))
                    or not 0 <= self._now() - context['started'] < SELECTION_REFRESH_INTERVAL):
                return False, '启动已取消或入口证据不足，请刷新并核对学期'
            if context['open'] and not context['phase']:
                if not self._context_current(context, write=True):
                    return False, '缺少开放或轮次信息，请刷新入口'
                if confirmation is None:
                    self._phase_prompt = (user, phase, context['generation'], generation, tasks)
                    return False, '无法识别阶段，请核对教务实际开放情况' + self._round_description(context['fields'])
                if confirmation != context['generation']:
                    return False, '入口已变化，请重新启动'
                # 弹窗令牌只消费一次。启动后按轮次、开放时段和板块身份核对每次刷新。
                confirmation = self._block_scope(context)
            count = sum(bool(self._start_run(cid, MonitorRun(user, phase, confirmation), mode)) for cid, task in tasks
                        if self.tasks.get(cid) is task and task.status != TaskStatus.SUCCESS)
            return (True, f'已启动 {count} 个任务') if count else (False, '本学期没有可启动的任务')

    def close(self):
        self.stop_monitoring()
        if self.browser:
            self.browser.close()

    def stop_monitoring(self, *, reason='stopped'):
        with self._task_lock:
            self._start_generation += 1
            for cid in self.tasks:
                self.stop_task(cid, reason=reason)
            self.status = "idle"
        return True, "已停止"

    def start_task(self, course_id):
        return self._start_run(course_id, MonitorRun(getattr(self.session, 'username', None), '2', None))

    def _start_run(self, course_id, ev, mode='interactive'):
        with self._task_lock:
            task = self.tasks.get(course_id)
            thread = self._threads.get(course_id)
            if not task or (task.status == TaskStatus.RUNNING and thread and thread.is_alive()):
                return
            if (not self._waiting_closed(self._selection_context)
                    and self._selection_key(task.xnm, task.xqm, '')[:2] != (self.xnm, self.xqm)):
                task.last_message = '任务保留原学期，不能在当前目标学期启动'
                return
            # 同一任务重启时复用 GrabTask，每轮独立的停止事件也标识该轮线程。
            if not ev.user or not self.risk_accepted:
                return False
            hold, stop = self._group_hold(task)
            if stop:
                task.last_message = hold
                return False
            self._stop_events[course_id] = ev
            if self._eligible(course_id, ev, self._selection_context):
                ev.active_round = self._round(self._selection_context)
            task.last_message = '开始监控' if ev.active_round else f'等待第{ev.phase}阶段开放'
            new_watch = self.status != 'running'
            task.status = TaskStatus.RUNNING
            self.status = "running"
            task.add_log("开始监控")
            t = threading.Thread(target=self._watch_loop, args=(course_id, ev), daemon=True)
            self._threads[course_id] = t
            t.start()
            if new_watch:
                self._watch_id = uuid4().hex
                self._watch_mode = mode
                self._watch_started = time.monotonic()
                self._watch_ended = self._watch_reason = None
            return True

    def _finish_watch(self, reason):
        if self._watch_id and self._watch_ended is None:
            self._watch_ended = time.monotonic()
            self._watch_reason = reason

    def _watch_snapshot(self):
        if not self._watch_id:
            return watch_snapshot()
        active = self._watch_ended is None
        end = time.monotonic() if active else self._watch_ended
        reason = self._watch_reason
        if active and time.perf_counter() < self._cooldown_until:
            reason = 'throttle'
        return watch_snapshot(run_id=self._watch_id, mode=self._watch_mode, active=active,
                              elapsed_seconds=max(0., end - self._watch_started), reason=reason)

    def stop_task(self, course_id, *, reason='stopped'):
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
                    self._finish_watch(reason)

    def set_task_interval(self, course_id, task_id, interval):
        with self._task_lock:
            task = self.tasks.get(course_id)
            if not task or not task_id or task.task_id != task_id:
                raise ValueError('任务已变化，请刷新后重试')
            task.interval = interval

    def _new_task_id(self, course_id):
        return f"task_{course_id}_{uuid4().hex}"

    # -- Core monitor / sniping logic --

    def _is_current_run(self, course_id, stop_event):
        return self._stop_events.get(course_id) is stop_event and not stop_event.is_set()

    def _next_poll_delay(self, task, run):
        if run.read_started is not None:
            active = sum(t.status == TaskStatus.RUNNING for t in self.tasks.values())
            period = max(task.interval, active * XK_MIN_INTERVAL)
            elapsed = time.perf_counter() - run.read_started
            # 每课只有一个轮询线程。慢响应已耗尽本周期时直接查最新余量，不补历史轮次。
            return max(0.0, period - elapsed)
        if run.active_round is None:
            # 其他任务正在刷新共享入口，只复查本地快照，不再等一个入口周期。
            if self.selection_state == 'refreshing':
                return MONITOR_MIN_INTERVAL
            age = self._now() - self._last_selection_refresh
            if 0 <= age < OPENING_REFRESH_INTERVAL:
                return OPENING_REFRESH_INTERVAL - age
            return MONITOR_MIN_INTERVAL
        return task.interval

    def _watch_loop(self, course_id, stop_event):
        with self._task_lock:
            if not self._is_current_run(course_id, stop_event):
                return
            task = self.tasks[course_id]
        if self.browser and not stop_event.is_set():
            self.browser.warm_up()
        # 首查由读闸门错峰，后续按实际发起时间计周期，不累加响应耗时。
        delay = 0
        page_failures = 0
        while not stop_event.wait(delay):
            stop_event.read_started = None
            # 读重试耗尽或发生异常时，保留原来的至少两秒冷却。
            delay = max(2.0, task.interval)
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
                if not result.get('read_error'):
                    delay = self._next_poll_delay(task, stop_event)
                if result.get('context_changed'):
                    continue
                page_failures = page_failures + 1 if result.get('page_retry') else 0
                if page_failures:
                    if page_failures <= 2:
                        delay = max(delay, 2 ** page_failures)
                        result['summary'] += f'，稍后重建查班页（{page_failures}/2）'
                    else:
                        result.update(stop_monitor=True, summary=result['summary']+'，恢复失败，请到官网核实')
                task.attempt_count += 1
                task.last_checked_at = self._now()
                task.last_result = result.get("summary", "")
                delay = max(delay, min(self._cooldown_until - time.perf_counter(), threading.TIMEOUT_MAX))
                if result.get('stop_monitor') or result.get('outcome_unknown'):
                    reason = 'outcome_unknown' if result.get('outcome_unknown') else result.get('reason', 'stopped')
                    self.stop_task(course_id, reason=reason)
                    task.last_message = task.last_result
                    task.add_log(task.last_message)
                    return
                if result.get("grabbed"):
                    task.status = TaskStatus.SUCCESS
                    task.last_message = "抢课成功"
                    task.add_log("抢课成功")
                    self.last_global_result = result
                    if not any(t.status == TaskStatus.RUNNING for t in self.tasks.values()):
                        self.status = "grabbed"
                        self._finish_watch('success')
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
        monitor = isinstance(stop_event, MonitorRun)
        if time.perf_counter() < self._cooldown_until:
            return {'grabbed': False, 'summary': '教务平台限流，已暂停查询和提交', 'read_error': True}
        self._refresh_selection_if_due(waiting=monitor and stop_event.active_round is None)
        context = self._selection_context
        if monitor and self.selection_state == 'refreshing':
            return {**cancelled, 'context_changed': True}
        if monitor and context and context['closed']:
            return {'grabbed': False, 'summary': f'等待第{stop_event.phase}阶段开放'}
        if (not self._context_current(context, write=True) or
                (task is not None and self._selection_key(task.xnm, task.xqm, '')[:2] != context['term'])):
            return {'grabbed': False, 'summary': '当前学期或轮次尚未确认，等待刷新'}
        if isinstance(stop_event, MonitorRun):
            with self._task_lock:
                if not self._eligible(course_id, stop_event, context):
                    return {'grabbed': False, 'summary': f'等待第{stop_event.phase}阶段开放'}
                stop_event.active_round = self._round(context)
                hold, stop = self._group_hold(task)
                if hold:
                    return {'grabbed': False, 'summary': hold, 'stop_monitor': stop}
        kk = (task and task.kklxdm) or self._category_code(course_id, context)
        if isinstance(stop_event, MonitorRun) and not any(
            cat.get('kklxdm') == kk and cat.get('xkkz_id') for cat in context['categories']
        ):
            return {'grabbed': False, 'summary': '板块已变化，请重新核对课程'}
        if not self._context_current(context, write=True) or (stop_event and stop_event.is_set()):
            return cancelled
        class_payload = self._fetch_class_list(
            course_id,
            xnm=task.xnm if task else None,
            xqm=task.xqm if task else None,
            kklxdm=kk, context=context, run=stop_event if monitor else None,
        )
        if not self._context_current(context, write=True):
            return {**cancelled, 'context_changed': True}
        if stop_event is not None and stop_event.is_set():
            return cancelled
        classes = class_payload.get("classes", [])
        if not classes:
            err = class_payload.get('error', '') or ''
            if err in ('page_timeout', 'page_closed'):
                return {'grabbed': False, 'read_error': True, 'page_retry': True, 'reason': err, 'summary': PAGE_ERRORS[err]}
            if err in PAGE_ERRORS:
                return {'grabbed': False, 'stop_monitor': True, 'reason': err, 'summary': PAGE_ERRORS[err]}
            if err:
                summary = {'session': '会话已过期，请重新登录',
                           'throttle': '请求过于频繁，已自动降速',
                           'network': '网络异常，正在重试'}.get(err, err)
                return {"grabbed": False, "summary": summary, "log": summary, "read_error": True}
            return {"grabbed": False, "summary": "未获取到班级信息", "log": "班级列表为空"}

        if task and task.choices:
            available = {c.get('jxb_id'): c for c in classes if c.get('remaining', 0) > 0}
            selected_class = next((available[i] for i in task.choices if i in available), None)
            if not selected_class:
                return {'grabbed': False, 'summary': '备选班暂无余量'}
        else:
            selected_class = self._select_target_class(classes, task.target_jxb_id if task else "")
        if not selected_class or not selected_class.get('jxb_id'):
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

        if stop_event is not None and stop_event.is_set():
            return cancelled
        submit_kwargs = {"stop_event": stop_event} if stop_event is not None else {}
        if monitor:
            with self._task_lock:
                stop_event.detected_at = time.monotonic()
        try:
            select_payload = self._submit_select(
                course_id, selected_class,
                task.xnm if task else self.xnm, task.xqm if task else self.xqm,
                kklxdm=kk, context=context, **submit_kwargs,
            )
        finally:
            if monitor:
                with self._task_lock:
                    stop_event.detected_at = None
        if not self._context_current(context):
            return {**cancelled, 'context_changed': True}
        if select_payload.get("outcome_unknown"):
            return {
                "grabbed": False,
                "outcome_unknown": True,
                "summary": "选课结果未知，请人工复核已选课程；当前会话禁止重复提交",
            }
        flag = select_payload.get("flag")
        msg = select_payload.get("msg", str(select_payload))
        if select_payload.get('err') in PAGE_ERRORS:
            return {'grabbed': False, 'stop_monitor': True, 'summary': msg}
        if flag == "1" or flag == 1:
            self._invalidate_class_cache(course_id)
            return {
                "grabbed": True,
                "summary": "已抢到课程",
                "log": f"选课成功：{msg}",
                "raw": str(select_payload),
            }
        if "冲突" in str(msg) or "conflict" in str(msg).lower():
            return {
                "grabbed": False,
                "stop_monitor": True,
                "summary": "时间冲突",
                "log": f"选课失败：{msg}",
                "raw": str(select_payload),
            }
        if "过期" in str(msg) or "login" in str(msg).lower() or "slogin" in str(msg).lower():
            return {
                "grabbed": False,
                "stop_monitor": True,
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
        if any(reason in str(msg) for reason in ('无操作权限', '不属于选课', '不在选课时间', '已选过该课')):
            return {
                "grabbed": False,
                "stop_monitor": True,
                "summary": "教务拒绝，请核对开放时间、资格和已选课程",
                "log": f"教务拒绝了提交：{msg}",
                "raw": str(select_payload),
            }
        return {
            "grabbed": False,
            "summary": msg or "未成功",
            "log": f"选课未成功：{msg}",
            "raw": str(select_payload),
        }

    def _category_code(self, course_id, context=None):
        cat = self.find_course_category(course_id, context=context)
        return (cat or {}).get('kklxdm') or None

    def _fetch_class_list(self, course_id, xnm=None, xqm=None, kklxdm=None, use_cache=False, context=None, run=None):
        """拉取班级列表。传入 xnm/xqm 时用任务级学期，否则用 manager 级学期。

        页面按课程所属板块和当前轮次定位，拒绝时不切换通道重试。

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
        context = context or self._read_context()
        xnm, xqm = context['term'] if xnm is None and xqm is None else (xnm, xqm)
        cache_key = (str(course_id), xnm, xqm, kklxdm, context['browse_id'])
        if not use_cache or run is not None:
            return self._query_classes(course_id, xnm, xqm, kklxdm, False, context, run)
        with self._pin_read(cache_key):
            with self._block_cache_lock:
                if not self._same_browse_scope(context):
                    return {"classes": [], "error": "上下文已变化，请重新查询"}
                ent = self._class_cache.setdefault(cache_key, {'ts': 0})
                if 'data' in ent and self._now() - ent['ts'] < CLASS_CACHE_TTL:
                    return dict(ent['data'], source='cache', checked_at=ent['ts'])
                pending = ent.get('pending')
                if pending is None:
                    future = ent['pending'] = Future()
            # 只有同一浏览作用域可合并。在锁外等待，监控与手动提交均不走这里。
            if pending is not None:
                return dict(pending.result())
            try:
                result = self._query_classes(course_id, xnm, xqm, kklxdm, True, context, None)
                with self._block_cache_lock:
                    if self._class_cache.get(cache_key) is not ent or not self._same_browse_scope(context):
                        if not result.get('error'):
                            result = {"classes": [], "error": "上下文已变化，请重新查询"}
                    elif not result.get('error'):
                        ent.update(data=result, ts=self._now())
                        result = dict(result, source='live', checked_at=ent['ts'])
                    elif result['error'] in ('throttle', 'network') and 'data' in ent:
                        result = dict(ent['data'], stale=True, source='cache', checked_at=ent['ts'])
                    future.set_result(result)
                return result
            except BaseException as exc:
                future.set_exception(exc)
                raise
            finally:
                with self._block_cache_lock:
                    ent.pop('pending')
                    if 'data' not in ent and self._class_cache.get(cache_key) is ent:
                        del self._class_cache[cache_key]

    def _query_classes(self, course_id, xnm, xqm, kklxdm, use_cache, context, run):
        ctx = self._context_fields(xnm=xnm, xqm=xqm, kklxdm=kklxdm, context=context)
        info = context['fields']
        data = {k: (ctx.get(k) or info.get(k, '') or ('0' if k == 'bklx_id' else ''))
                for k in XK_CLASS_FIELDS}
        data["kch_id"] = course_id
        pair = context['class_flags'].get(kklxdm, {}).get(str(course_id))
        if pair is not None:
            data['cxbj'], data['fxbj'] = pair

        def begin_read():
            with self._task_lock:
                if run is None:
                    return self._same_browse_scope(context) if use_cache else self._context_current(context)
                if not self._eligible(course_id, run, context):
                    return False
                run.read_started = time.perf_counter()
                return True

        ok, payload, err = self._xk_req(
            # 注意：kch_id 只能放在 POST body。实测 URL 里带 &kch_id= 会让班级列表
            # 退化为空数组（同一门课带参数 0 个班、不带 14 个班）。
            _xk_url(XK_CLASSES),
            method="POST",
            expect_json=True,
            data=data,
            before_send=begin_read, stop_event=run, browse_only=use_cache,
            browse_id=context['browse_id'] if use_cache else None,
        )
        if not ok:
            if err in PAGE_ERRORS:
                return {"classes": [], "error": err, "message": PAGE_ERRORS[err]}
            if err == 'verification':
                return {"classes": [], "error": err, "message": VERIFICATION_MESSAGE}
            return {"classes": [], "error": err}
        if not (self._same_browse_scope(context) if use_cache else self._context_current(context)):
            return {"classes": [], "error": "上下文已变化，请重新查询"}
        parsed = self._parse_classes(payload)
        if parsed.get("error"):
            return parsed
        result = {"classes": parsed["classes"]}
        if use_cache and run is None and (xnm, xqm) == context['term'] and result['classes']:
            self._record_browse_sample(context, ctx['kklxdm'], 'classes', (course_id, payload))
        return result

    def _invalidate_class_cache(self, course_id):
        """选课/退课成功后清掉该课程的班级缓存 —— 余量已变，旧值会误导。"""
        cid = str(course_id)
        with self._block_cache_lock:
            for key in [k for k in self._class_cache if k[0] == cid]:
                self._class_cache.pop(key, None)


    @staticmethod
    def _select_target_class(classes, target_jxb_id):
        if target_jxb_id:
            return next((c for c in classes if c.get("jxb_id") == target_jxb_id), None)
        for cls in classes:
            if not cls.get("is_full", True):
                return cls
        return classes[0] if classes else None

    def enrich_courses(self, course_ids, max_courses=None, kklxdm_map=None, context=None):
        """批量补齐课程的班级信息（教师 / 时间 / 地点 / 余量）。

        课程列表接口不含这些字段（见 _parse_list 注释），必须逐门课查班级列表。
          - 走 _xk_req 的闸门（并发上限 + 最小间隔）
          - 走 30s 班级缓存（2026-09-11：翻页回来 / 重复补齐不再重复打教务）
          - 限流/会话失效/访问被拒**立即早停**：剩余课程直接标 error 不再发请求，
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
        context = context or self._read_context()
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
                                           use_cache=True, context=context)
            except Exception as e:
                out[cid] = {"error": f"{type(e).__name__}: {e}", "classes": []}
                continue
            if r.get("error"):
                err = r["error"]
                out[cid] = {"error": err, "classes": []}
                if err in ("throttle", "session", "verification"):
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

    def _submit_select(self, course_id, cls, xnm=None, xqm=None, kklxdm=None, *, stop_event=None, context=None):
        # The key is also the actual wire identity; teaching-class changes cannot bypass it.
        cls = {'jxb_id': cls.get('jxb_id', '')}
        if not isinstance(stop_event, MonitorRun) and (stop_event is None or not stop_event.is_set()):
            self._refresh_selection_if_due()
        context = context or self._selection_context
        if stop_event is not None and stop_event.is_set():
            return {'flag': '-1', **_write_error('cancelled')}
        if not self._context_current(context, write=True):
            return {'flag': '-1', 'err': 'context', 'msg': '请刷新并确认目标学期；本轮轮次或开放证据不足'}
        key = xnm, xqm, course_id = self._selection_key(xnm or context['term'][0], xqm or context['term'][1], course_id)
        with self._task_lock:
            if not self._context_current(context, write=True) or key[:2] != context['term']:
                return {'flag': '-1', **_write_error('cancelled')}
            if stop_event is not None and stop_event.is_set():
                return {'flag': '-1', **_write_error('cancelled')}
            if isinstance(stop_event, MonitorRun) and not self._eligible(course_id, stop_event, context):
                return {'flag': '-1', **_write_error('cancelled')}
            blocked = self._drops.get(key) or self._writes.get(key)
            if blocked is not None:
                return {'flag': '-1', 'outcome_unknown': True,
                        'write_id': blocked['write_id'],
                        'msg': '该课程已有选退写入记录，禁止重复提交，请人工复核'}
            task = self.tasks.get(course_id)
            grouped = task and task.group_id and (task.xnm, task.xqm) == key[:2]
            if grouped:
                occupied = len(self._group_records(key[:2], task.group_id))
                if not self._group_turn(task, key[:2], occupied):
                    hold, _ = self._group_hold(task)
                    return {'flag': '-1', 'err': 'group', 'msg': hold or '优先处理同组靠前的可选课程'}
            self._write_sequence += 1
            write_id = self._write_sequence
            record = {'write_id': write_id, 'xnm': xnm, 'xqm': xqm,
                      'course_id': course_id, 'state': 'pending', '_jxb_id': cls.get('jxb_id', '')}
            if grouped:
                record.update(group_id=task.group_id, group_limit=task.group_limit)
            self._writes[key] = record

        def commit_send():
            # Stop and the send commitment have one ordering, without locking network IO.
            with self._task_lock:
                if (self._writes.get(key) is not record or record['write_id'] != write_id
                        or not self._context_current(context, write=True)
                        or (isinstance(stop_event, MonitorRun) and not self._eligible(course_id, stop_event, context))):
                    return False
                if stop_event is not None and stop_event.is_set():
                    return False
                if grouped and (self.tasks.get(course_id) is not task
                                or task.group_id != record['group_id'] or task.group_limit != record['group_limit']
                                or len(self._group_records(key[:2], task.group_id)) > task.group_limit):
                    return False
                record['state'] = 'sent'
                return True

        result = {'flag': '-1', **_write_error('network')}
        try:
            result = self._send_select(course_id, cls, xnm, xqm, kklxdm,
                                       stop_event=stop_event, before_send=commit_send, context=context)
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
                        if grouped:
                            self._stop_full_group(task)

    def _send_select(self, course_id, cls, xnm, xqm, kklxdm=None, *, stop_event=None, before_send=None, context=None):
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
        info = context['fields']
        categories = context['categories']
        # kklxdm / xkkz_id 必须成对：调用方未指定板块时，用已解析的 tab[0]
        cat = None
        if kklxdm:
            cat = next((c for c in categories if c.get('kklxdm') == kklxdm), None)
        if cat is None:
            cat = categories[0] if categories else {}
        kk = kklxdm or info.get('kklxdm') or cat.get('kklxdm', '') or '10'
        xkkz = cat.get('xkkz_id', '') or info.get('xkkz_id', '')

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
        block = context['block_fields'].get(kk, info)
        data['rwlx'] = block['rwlx']
        data['xklc'] = block['xklc']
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

    def drop_course(self, jxb_ids, kch_id, kklxdm=None, *, context=None):
        """退课。

        Args:
            jxb_ids: 教学班 ID（do_jxb_id / jxb_id 同值）。
            kch_id: 课程号。
            kklxdm: 课程所属板块码。**强烈建议传**——教务按板块校验权限，
                缺失时其默认值（板块 10）会让非通识课的退课失败。
                None 时回落 student_info，最后才用 '10'。
        """
        self._refresh_selection_if_due()
        context = context or self._selection_context
        if not self._context_current(context, write=True):
            return {'ok': False, 'err': 'context', 'msg': '请刷新并确认目标学期；本轮上下文不允许写入'}
        info = context['fields']
        data = {
            "kch_id": kch_id,
            "jxb_ids": jxb_ids,
            "xkxnm": context['term'][0],
            "xkxqm": context['term'][1],
            **DROP_DEFAULTS,
            "njdm_id": info.get('njdm_id', ''),
            "zyh_id": info.get('zyh_id', ''),
            "kklxdm": kklxdm or info.get('kklxdm') or '10',
        }
        key = self._selection_key(data['xkxnm'], data['xkxqm'], data['kch_id'])
        data['xkxnm'], data['xkxqm'], data['kch_id'] = key
        binding = None
        with self._task_lock:
            if not self._context_current(context, write=True):
                return {'ok': False, **_write_error('cancelled')}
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
                if (self._drops.get(key) is not drop or drop['write_id'] != write_id
                        or not self._context_current(context, write=True)):
                    return False
                drop['state'] = 'sent'
                return True

        result = {'ok': False, **_write_error('network')}
        try:
            result = self._send_drop(data, before_send=commit_send)
            if result.get('ok') is True and not result.get('outcome_unknown'):
                self._invalidate_class_cache(key[2])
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
                                task = self.tasks.get(key[2])
                                if task and (task.xnm, task.xqm) == key[:2] and task.status == TaskStatus.STOPPED:
                                    task.status = TaskStatus.IDLE
                                    task.last_result = ''
                                    task.last_message = '已退选，重新选课需手动确认启动'
                                    task.add_log(task.last_message)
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
            tasks = []
            for cid, task in self.tasks.items():
                row = task.to_dict()
                run = self._stop_events.get(cid)
                if task.status == TaskStatus.RUNNING and isinstance(run, MonitorRun) and not run.is_set():
                    row['monitor_phase'] = run.phase
                    if run.active_round is None:
                        row['waiting_phase'] = run.phase
                tasks.append(row)
            return {
                "writes": writes,
                "watch": self._watch_snapshot(),
                "cache_excess": self._cache_excess.copy(),
                "term": self._term_info(),
                "status": self.status,
                "tasks": tasks,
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
        except Exception:
            out["error_kind"] = "invalid_response"
            out["message"] = "未能读取选课入口信息，请刷新状态或到官网核对"
            return out

        info = (self._selection_context or {}).get('fields', {})
        out["categories"] = cats or []
        out["term"] = self._term_info()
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
            kind = self.selection_state or "not_ready"
            out["error_kind"] = kind
            if kind == "session":
                out["message"] = "登录状态已失效，请重新登录"
            elif kind == "throttle":
                out["message"] = "教务系统请求过于频繁，请稍候重试"
            elif kind == "verification":
                out["message"] = self.selection_message
            elif kind == "not_open":
                out["message"] = self.selection_message or NODATA_MESSAGE
            elif kind == "network":
                out["message"] = "未能连接教务系统，请稍后刷新状态"
            elif kind == "confirmation_required":
                out["message"] = "教务未能确定目标学期，请按学校选课通知选择"
            else:
                out["message"] = self.selection_message or "暂时无法确认选课状态，请稍后刷新"
            return out

        out["ok"] = True
        if not self._context_current(self._selection_context, write=True):
            out['message'] = self.selection_message
            return out
        out["message"] = "选课已开放" + self._round_description(info)
        if self._rwlx_xklc_fallback:
            out["message"] += "；警告：轮次码取自默认值，提交可能失败"
        return out
