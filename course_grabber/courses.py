# Course module - domain model for course monitoring and sniping
import contextlib
import json, re, time, threading, random
from dataclasses import dataclass, field
from enum import Enum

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


_COURSE_GROUPS = None       # 课程组清单缓存


def _load_course_groups():
    """加载教务处「通识类目录」课程组清单（课程名 -> {group, credit, code}）。

    数据来源：官网公告 PDF → `work/extract_pdf_text.py`（零依赖解析 CID 中文）
    → `work/parse_course_groups.py` → `course_grabber/course_groups.json`。
    实测含 4 类：创新创业类 / 美育类 / 经典精读模块 / 英才精练模块。
    缺失文件时返回空表（功能降级，不影响其它逻辑）。
    """
    global _COURSE_GROUPS
    if _COURSE_GROUPS is None:
        import json as _json
        import os as _os
        path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                             'course_groups.json')
        try:
            with open(path, encoding='utf-8') as f:
                _COURSE_GROUPS = _json.load(f)
        except Exception:
            _COURSE_GROUPS = {}
    return _COURSE_GROUPS


def course_group_of(name):
    """按课程名查所属课程组；查不到返回 ''。

    教务课程名偶尔带括号后缀（如「影视鉴赏（双语）」），做去括号后二次匹配。
    """
    if not name:
        return ''
    g = _load_course_groups()
    hit = g.get(name)
    if hit:
        return hit.get('group', '')
    base = re.sub(r'[（(].*?[)）]', '', str(name)).strip()
    if base and base != name:
        hit = g.get(base)
        if hit:
            return hit.get('group', '')
    return ''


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
XK_MAX_RETRY = 2         # 网络类异常重试次数（业务返回不重试）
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


def _hidden_inputs(html):
    """收集页面全部 hidden input（与 work/capture_xk_fixture.py 同逻辑）。"""
    out = {}
    for tag in re.findall(r'<input[^>]*type=["\']?hidden["\']?[^>]*>', html or '', re.I):
        name = re.search(r'name=["\']([^"\']+)["\']', tag)
        value = re.search(r'value=["\']([^"\']*)["\']', tag)
        if name:
            out[name.group(1)] = value.group(1) if value else ''
    return out


def parse_weeks(sksj):
    """从 sksj 提取周次。sksj 常含 <br/> 分隔的多时间段，各段自带 {周次}。

    实测样例（2026-08-28 官网已选课程接口）：
      '星期三第8-9节{17周}<br/>星期四第8-9节{17周}<br/>星期五第8-9节{1-8周,10-12周,14周'
      -> '17周、1-8周,10-12周,14周'
    末段可能缺右括号（教务数据本身如此），故右括号按可选处理。

    ponytail: 真实选课期数据中 zcm/kcxqz/kssjd 均不存在（0 次出现），
    周次只出现在 sksj 的 {..} 里，故统一由此解析。
    """
    text = re.sub(r'<br\s*/?>', '\n', str(sksj or ''), flags=re.I)
    out = []
    for line in text.split('\n'):
        m = re.search(r'\{([^}]*)\}?', line)
        if not m:
            continue
        part = m.group(1).strip()
        if part and part not in out:
            out.append(part)
    return '、'.join(out)


def _first_teacher(jsxx):
    """jsxx 形如 '工号/姓名/职称;工号/姓名/职称'，取首位教师姓名。"""
    m = re.search(r'/([^/;]+)/', str(jsxx or ''))
    return m.group(1).strip() if m else str(jsxx or '').strip()


class TaskStatus(Enum):
    IDLE = "idle"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    STOPPED = "stopped"


class ClassInfo:
    def __init__(self, jxb_id, teacher="", time="", location="", weeks="", capacity="", selected="", extra=None):
        self.jxb_id = jxb_id
        self.teacher = teacher
        self.time = time
        self.location = location
        self.weeks = weeks
        self.capacity = capacity
        self.selected = selected
        self.extra = extra or {}

    @property
    def remaining(self):
        try:
            cap = int(re.sub(r"[^\d]", "", str(self.capacity or "0")) or "0")
            sel = int(re.sub(r"[^\d]", "", str(self.selected or "0")) or "0")
            return max(0, cap - sel)
        except ValueError:
            return 0

    @property
    def is_full(self):
        return self.remaining <= 0

    def to_dict(self):
        return {
            "jxb_id": self.jxb_id,
            "teacher": self.teacher,
            "time": self.time,
            "location": self.location,
            "weeks": self.weeks,
            "capacity": self.capacity,
            "selected": self.selected,
            "remaining": self.remaining,
            "is_full": self.is_full,
            "extra": self.extra,
        }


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
    def __init__(self, session):
        self.session = session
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

    def _xk_req(self, path, method="POST", data=None, expect_json=False, urgent=False):
        """选课链路统一请求入口：限流 + 退避重试 + 错误分类。

        返回 (ok, payload, err_kind)；err_kind ∈ '', 'session', 'throttle', 'network'。
        业务层返回（HTTP 200 且有内容）不算错误，由调用方自行解析 flag。
        """
        last = 'network'
        for attempt in range(XK_MAX_RETRY + 1):
            try:
                with xk_gate(urgent=urgent):
                    text = self.session._req(path, method=method, data=data)
            except Exception:
                if attempt < XK_MAX_RETRY:
                    time.sleep(0.5 * (2 ** attempt) + random.uniform(0, 0.2))
                    continue
                return False, None, 'network'

            if self._looks_logged_out(text):
                return False, text, 'session'
            if self._looks_throttled(text):
                last = 'throttle'
                if attempt < XK_MAX_RETRY:
                    time.sleep(1.0 * (2 ** attempt) + random.uniform(0, 0.3))
                    continue
                return False, text, 'throttle'

            if not expect_json:
                return True, text, ''
            try:
                return True, json.loads(text), ''
            except Exception:
                return False, text, 'network'
        return False, None, last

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
        courses = []
        for i in data:
            sksj = i.get('sksj') or ''
            courses.append({
                'course_id': i.get('kch') or i.get('kch_id') or '',
                'name': i.get('kcmc') or '',
                'class_id': i.get('jxb_id') or '',
                'do_id': i.get('do_jxb_id') or '',
                'class_name': i.get('jxbmc') or '',
                'teacher': i.get('jsxx') or '',
                'credit': i.get('xf') or '',
                'category': i.get('kklxmc') or '',
                # 板块码：退课/重选都要按板块鉴权（见 drop_course 的 kklxdm 参数）
                'kklxdm': i.get('kklxdm') or '',
                'capacity': i.get('jxbrs') or '',
                'selected': i.get('yxzrs') or '',
                'place': i.get('jxdd') or '',
                'time': sksj,
                'weeks': parse_weeks(sksj),
                'optional': i.get('zixf') or '',
                'waiting': i.get('sxbj') or '',
            })
        return {'courses': courses, 'total': len(courses)}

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

    @staticmethod
    def _filter_courses_by_keyword(rows, keyword):
        """本地关键词过滤 —— 教务侧过滤不可用，这里是唯一真正生效的一层。

        2026-09-11 实测：XK_DISPLAY 接口对 kcm/kch/kcmc/keyword/searchKey
        一律不响应（传与不传结果完全一致），所以只能拉全量后本地区筛。

        匹配范围：课程号 / 课程名 / 教学班名 / 教师（若已 enrich）。
        大小写不敏感，并去掉首尾空白，兼容用户输入全角空格。

        ⚠️ 用「子串包含」而非精确匹配 —— 用户习惯输入「线性」找「线性代数」。
        """
        kw = (keyword or '').strip()
        if not kw:
            return rows
        # 全角空格在教务数据与用户输入里都可能出现，统一成半角再比
        kw_norm = kw.replace('\u3000', ' ').strip().lower()
        if not kw_norm:
            return rows

        out = []
        for r in rows:
            hay = ' '.join(str(r.get(f) or '') for f in (
                'course_id', 'id', 'name', 'class_name', 'class_id', 'teacher',
            )).replace('\u3000', ' ').lower()
            if kw_norm in hay:
                out.append(r)
        return out

    @staticmethod
    def _group_by_course(rows):
        """把教学班列表按课程号聚合成课程列表。

        每门课保留：课程号 / 课程名 / 学分 / 板块 + 教学班明细 classes，
        并给出该课的余量汇总（各教学班余量之和，未知容量时不臆造）。
        """
        order = []
        buckets = {}
        for r in rows:
            cid = r.get("course_id") or ""
            if cid not in buckets:
                buckets[cid] = {
                    "course_id": cid,
                    "id": cid,
                    "name": r.get("name") or "",
                    "credit": r.get("credit") or "",
                    "kklxdm": r.get("kklxdm") or "",
                    # 课程组（教务处「通识类目录」）：创新创业类/美育类/经典精读模块/英才精练模块
                    "group": course_group_of(r.get("name") or ""),
                    "class_count": 0,
                    "classes": [],
                    # 课程列表不带教师/时间/地点/容量，交由 enrich 或详情接口补
                    "teacher": "",
                    "time": "",
                    "location": "",
                    "weeks": "",
                    "capacity": "",
                    "selected": "",
                    "remaining": "",
                    "detail_loaded": False,
                }
                order.append(cid)
            b = buckets[cid]
            b["classes"].append({
                "jxb_id": r.get("class_id") or "",
                "class_name": r.get("class_name") or "",
                "selected": r.get("selected") or "",
            })
            b["class_count"] = len(b["classes"])
            if not b["credit"] and r.get("credit"):
                b["credit"] = r["credit"]
        return [buckets[c] for c in order]

    def _parse_list(self, payload):
        """课程列表（tmpList）解析。

        2026-09-11 实测：本接口的字段集**只有 34 个**，且**不含**教师 / 时间 /
        地点 / 容量 / 课程类别 —— 那些字段只存在于**班级列表**接口
        （见 _fetch_class_list：jsxx/sksj/jxdd/jxbrl/kclbmc/kcxzmc...）。
        此前这里去取 jsxx/sksj/jxdd/jxbrl/kclbmc，在课程列表里天然不存在，
        于是返回一堆空串，前端渲染出「教师/时间/地点全空、余量显示已满」。

        本接口真实有用的字段：
            kch_id / kch   课程号
            kcmc           课程名
            jxb_id         教学班 ID（与班级列表的 do_jxb_id 同值）
            jxbmc          教学班名 '(2026-2027-1)-101177-P07067-3'
            xf / jxbxf     学分
            yxzrs          该教学班已选人数（注意：是班级维度，不是课程汇总）
            kklxdm         板块
        教师/时间/地点/容量请用课程详情（_fetch_class_list）获取。
        """
        courses = []
        if isinstance(payload, dict):
            raw = payload.get('tmpList', [])
            if not isinstance(raw, list):
                raw = []
            for item in raw:
                # 与 get_selected_courses 统一键名：course_id / class_id，
                # 避免前端同时维护 id 与 course_id 两套映射。
                courses.append({
                    "course_id": item.get('kch_id') or item.get('kch') or "",
                    "id": item.get('kch_id') or item.get('kch') or "",  # 兼容旧前端
                    "name": item.get('kcmc') or "",
                    "credit": item.get('xf') or item.get('jxbxf') or "",
                    "class_id": item.get('jxb_id') or "",
                    "class_name": item.get('jxbmc') or "",
                    "category": item.get('kklxmc') or "",
                    "kklxdm": item.get('kklxdm') or "",
                    # 这里是**班级维度**的已选人数，非课程汇总；容量需查班级列表
                    "selected": item.get('yxzrs') or "",
                    "capacity": "",
                    "remaining": "",
                    "teacher": "",
                    "time": "",
                    "location": "",
                    "weeks": "",
                    "nature": "",
                    "college": "",
                    "campus": "",
                    "mode": "",
                    # 标记详情未取，前端据此决定是否懒加载班级信息
                    "detail_loaded": False,
                })
            return {"courses": courses, "total": len(courses),
                    "flag": payload.get('flag')}

        html = payload if isinstance(payload, str) else ""
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
        for row in rows:
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
            if len(cells) >= 10:
                courses.append({
                    "course_id": self._s(cells[0]),
                    "id": self._s(cells[0]),
                    "name": self._s(cells[2]),
                    "credit": self._s(cells[3]) if len(cells) > 3 else "",
                    "category": self._s(cells[4]) if len(cells) > 4 else "",
                    "teacher": self._s(cells[5]) if len(cells) > 5 else "",
                    "weeks": self._s(cells[6]) if len(cells) > 6 else "",
                    "time": self._s(cells[7]) if len(cells) > 7 else "",
                    "location": self._s(cells[8]) if len(cells) > 8 else "",
                    "capacity": self._s(cells[11]) if len(cells) > 11 else "",
                    "selected": self._s(cells[12]) if len(cells) > 12 else "",
                    "detail_loaded": True,
                })
            elif len(cells) >= 6:
                courses.append({
                    "course_id": self._s(cells[0]),
                    "id": self._s(cells[0]),
                    "name": self._s(cells[1]),
                    "credit": self._s(cells[2]) if len(cells) > 2 else "",
                    "category": self._s(cells[3]) if len(cells) > 3 else "",
                    "teacher": self._s(cells[4]) if len(cells) > 4 else "",
                    "capacity": self._s(cells[5]) if len(cells) > 5 else "",
                    "selected": self._s(cells[6]) if len(cells) > 6 else "",
                    "detail_loaded": True,
                })
        return {"courses": courses, "total": len(courses)}

    def _s(self, html):
        return re.sub(r"<[^>]+>", "", html).strip()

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

    @staticmethod
    def _class_item(item):
        """班级列表单条原始记录 -> 结构化 dict（键名已用 2026/1 真实数据核对）。"""
        cap = str(item.get("jxbrl") or "0")
        sel = str(item.get("yxzrs") or "0")
        try:
            remaining = max(0, int(re.sub(r"[^\d]", "", cap) or "0")
                            - int(re.sub(r"[^\d]", "", sel) or "0"))
        except ValueError:
            remaining = 0
        sksj = item.get("sksj") or ""
        return {
            # 本校区 jxb_id 与 do_jxb_id 同值，提交以 do_jxb_id 为准
            "jxb_id": item.get("do_jxb_id") or item.get("jxb_id") or "",
            "teacher": item.get("jsxx") or "",
            "time": sksj,
            "location": item.get("jxdd") or "",
            # ponytail: 真实数据中 kcxqz/zcm 不存在，周次只在 sksj 的 {..} 内
            "weeks": parse_weeks(sksj) or item.get("jxbzls") or "",
            "capacity": cap,
            "selected": sel,
            "remaining": remaining,
            "is_full": remaining <= 0,
            "extra": {
                "jxb_mc": item.get("jxbmc") or item.get("kzmc") or "未分组",
                "kclbmc": item.get("kclbmc") or "",
                "xf": item.get("xf") or "",
                "xkbz": item.get("xkbz") or "",
                "sxbj": item.get("sxbj") or "",
                "jxbxf": item.get("jxbxf") or "",
                "jxbzls": item.get("jxbzls") or "",
                "kcxzmc": item.get("kcxzmc") or "",
                "kkxymc": item.get("kkxymc") or "",
                "xqumc": item.get("xqumc") or "",
                "jxms": item.get("jxms") or "",
            },
        }

    def _parse_classes(self, payload):
        if isinstance(payload, list):
            classes = [self._class_item(item) for item in payload]
            return {"classes": classes, "total": len(classes)}

        html = payload if isinstance(payload, str) else ""
        classes = []
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
        for row in rows:
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
            if len(cells) >= 8:
                classes.append({
                    "jxb_id": self._s(cells[0]),
                    "teacher": self._s(cells[3]) if len(cells) > 3 else "",
                    "time": self._s(cells[4]) if len(cells) > 4 else "",
                    "location": self._s(cells[5]) if len(cells) > 5 else "",
                    "weeks": self._s(cells[6]) if len(cells) > 6 else "",
                    "capacity": self._s(cells[7]) if len(cells) > 7 else "",
                    "selected": self._s(cells[8]) if len(cells) > 8 else "",
                })
        return {"classes": classes, "total": len(classes)}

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
        if len(self.tasks) >= self.max_tasks:
            return False, f"最多添加 {self.max_tasks} 个监控任务"
        if not course_id:
            return False, "课程编号为空"
        if course_id in self.tasks:
            return False, "该课程已在监控中"
        # 兜底跟随当前选课学期（self.xnm/self.xqm），不再写死 2025/12。
        # xqm 兼容两种写法：'1'/'2'（第几学期）与 '3'/'12'（教务学期码）。
        task_xnm = str(xnm) if xnm else self.xnm
        task_xqm = ('3' if str(xqm) == '1' else ('12' if str(xqm) == '2'
                    else (str(xqm) if xqm else self.xqm)))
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
        self.stop_task(course_id)
        task = self.tasks.pop(course_id, None)
        if task:
            task.add_log("已移出监控队列")
        self._stop_events.pop(course_id, None)

    def start_monitoring(self):
        if not self.tasks:
            return False, "没有可监控的任务"
        self._init_selection()
        for cid in self.tasks:
            self.start_task(cid)
        self.status = "running"
        return True, f"已启动 {len(self.tasks)} 个任务"

    def stop_monitoring(self):
        for cid in list(self.tasks.keys()):
            self.stop_task(cid)
        self.status = "idle"
        return True, "已停止"

    def start_task(self, course_id):
        task = self.tasks.get(course_id)
        if not task or (task.status == TaskStatus.RUNNING and self._threads.get(course_id) and self._threads[course_id].is_alive()):
            return
        ev = threading.Event()
        self._stop_events[course_id] = ev
        task.status = TaskStatus.RUNNING
        task.add_log("开始监控")
        t = threading.Thread(target=self._watch_loop, args=(course_id, ev), daemon=True)
        self._threads[course_id] = t
        t.start()

    def stop_task(self, course_id):
        ev = self._stop_events.get(course_id)
        if ev:
            ev.set()
        task = self.tasks.get(course_id)
        if task:
            task.status = TaskStatus.STOPPED
            task.add_log("停止监控")

    def _new_task_id(self, course_id):
        return f"task_{course_id}_{int(time.time()*1000)}"

    # -- Core monitor / sniping logic --

    def _watch_loop(self, course_id, stop_event):
        task = self.tasks[course_id]
        # 错峰：多个任务同时启动时打散首次请求，避免瞬间打出 N 个并发请求
        time.sleep(random.uniform(0, min(1.0, task.interval)))
        while not stop_event.is_set():
            try:
                result = self._check_course(course_id)
                task.attempt_count += 1
                task.last_checked_at = self._now()
                task.last_result = result.get("summary", "")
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
                else:
                    task.last_message = result.get("summary", "暂无结果")
                    if result.get("log"):
                        task.add_log(result.get("log"))
                    elif task.attempt_count % 5 == 0:
                        task.add_log(f"尝试 #{task.attempt_count}：{task.last_message}")
            except Exception as e:
                task.last_message = str(e)[:120]
                task.add_log(f"异常：{task.last_message}")
            stop_event.wait(timeout=task.interval)

    def _check_course(self, course_id):
        task = self.tasks.get(course_id)
        # 查询与提交必须用同一学期：此前查询走 manager 级默认、提交走 task 级，两者会不一致
        class_payload = self._fetch_class_list(
            course_id,
            xnm=task.xnm if task else None,
            xqm=task.xqm if task else None,
        )
        classes = class_payload.get("classes", [])
        if not classes:
            err = class_payload.get('error', '') or ''
            if err in ('session', 'throttle', 'network') or 'login' in err.lower():
                summary = {'session': '会话已过期，请重新登录',
                           'throttle': '请求过于频繁，已自动降速',
                           'network': '网络异常，正在重试'}.get(err, err)
                return {"grabbed": False, "summary": summary, "log": summary}
            return {"grabbed": False, "summary": "未获取到班级信息", "log": "班级列表为空"}

        selected_class = self._select_target_class(classes, course_id)
        if not selected_class:
            return {"grabbed": False, "summary": "未找到可用班级", "log": "无符合条件班级"}

        remaining = selected_class.get("remaining", 0)
        task = self.tasks.get(course_id)
        if remaining <= 0:
            if task and task.attempt_count in (1, 5, 15, 30):
                return {
                    "grabbed": False,
                    "summary": f"仍无余量，当前剩余 {remaining}",
                    "log": f"班级 {selected_class.get('jxb_id')} 剩余 {remaining}",
                }
            return {"grabbed": False, "summary": f"当前剩余 {remaining}", "log": ""}

        task = self.tasks.get(course_id)
        # 提交必须用「该课程所属板块」的 kklxdm + xkkz_id 配对（见 _submit_select）。
        # 用 tab[0] 会让非主修板块的课提交失败，且报错文案误导（实测回「无操作权限！」）。
        #
        # 板块来源优先级：① 调用方/任务已写入的缓存 → ② _category_code 反查。
        # 反查走 find_course_category 的**正负缓存**，命中缓存时零额外请求；
        # 首次未命中会扫板块，但 add_course 冷路径已预热，且结果会被负缓存住，
        # 不会每轮重试都打 6 个请求（教学班轮询间隔 ≥2s，教务限流阈值为连续 >5 次）。
        cat = self._course_category.get(str(course_id))
        kk = (cat or {}).get('kklxdm') or self._category_code(course_id)
        select_payload = self._submit_select(
            course_id, selected_class,
            task.xnm if task else self.xnm, task.xqm if task else self.xqm,
            kklxdm=kk,
        )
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
        if isinstance(payload, list):
            result = {"classes": [self._class_item(i) for i in payload]}
        else:
            # 少数学校返回 HTML 表格，退化解析
            result = {"classes": self._parse_classes(payload).get("classes", [])}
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

    def _select_target_class(self, classes, course_id):
        task = self.tasks.get(course_id)
        if task and task.target_jxb_id:
            for cls in classes:
                if cls.get("jxb_id") == task.target_jxb_id:
                    return cls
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

    def _submit_select(self, course_id, cls, xnm='2026', xqm='3', kklxdm=None):
        """提交选课。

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
        ok, payload, err = self._xk_req(self._select_url, method="POST", data=data, urgent=True)
        if not ok:
            return {"flag": "-1", "msg": err, "err": err}
        if isinstance(payload, dict):
            if not payload:
                # 空对象 {} 是教务的「本次请求被忽略」——低于校验层，非成功。
                # 2026-09-11 实测：同参数连续提交时，第 2 次起返回 {}（首次已成功或
                # 被去重）。调用方**不能**当成功，应重新拉已选列表确认落地结果。
                return {"flag": "-1", "msg": "教务返回空响应（请求被忽略，需复核已选列表）",
                        "raw_empty": True}
            return payload
        try:
            return json.loads(payload)
        except Exception:
            return {"flag": "-1", "msg": str(payload)[:500]}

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
        # 同 XK_SELECT：必须带 gnmkdm，否则教务回误导性的「无操作权限！」
        ok, payload, err = self._xk_req(_xk_url(XK_DROP), method="POST", data=data, urgent=True)
        if not ok:
            return {"ok": False, "msg": err, "err": err, "raw": payload}

        # 教务退课接口返回**纯文本数字**（"1"=成功），不是 JSON。
        # 注意双层处理：_xk_req 若已 json.loads，payload 会是 Python 字符串 '1'
        # 或 str '"1"'；若未解析则是原始文本 '"1"'。两种都要能判成功——
        # 2026-09-11 实测：退课已成功但这里返回 ok=False，前端会显示"退课失败"
        # 而课表实际已变，属典型的"成功被误报成失败"。
        text = str(payload or '').strip().strip('"').strip()
        if re.fullmatch(r'\d+', text):
            ok = text == '1'
            return {"ok": ok, "msg": "退课成功" if ok else "退课失败", "raw": payload}
        if isinstance(payload, dict):
            if payload.get("ok") is True:
                return {"ok": True, "msg": payload.get("msg", "退课成功"), "raw": payload}
            flag = payload.get("flag")
            if flag == "1" or flag == 1:
                return {"ok": True, "msg": payload.get("msg", "退课成功"), "raw": payload}
            return {"ok": False, "msg": payload.get("msg") or "退课失败", "raw": payload}
        ok = any(k in text for k in ('成功', 'success', 'true'))
        return {"ok": ok, "msg": text[:200], "raw": payload}

    def get_status(self):
        return {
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
