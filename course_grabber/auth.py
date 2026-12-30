# Auth module - requests 直连 + PKCS#1 v1.5 RSA 登录 + heartbeat
#
# 2026-09-11 收敛：学校已取消滑块验证码，直连登录即可，故移除
#   - login_with_playwright()（滑块兜底登录）
#   - slider_solver 依赖
#   - check_valid / load_session（旧 session 复用链路，接口已下线）
# 原实现完整备份于 work/backup/20260911_direct_login_only/auth.py
import os, json, base64, re, time, requests, threading
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from html.parser import HTMLParser

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
BASE_URL = 'https://ijw.hzcu.edu.cn'
_DIRECT_DOMAINS = {'ijw.hzcu.edu.cn', '.ijw.hzcu.edu.cn', 'hzcu.edu.cn', '.hzcu.edu.cn'}
_SELECTION_PATH = '/xsxk/zzxkyzb_cxZzxkYzbIndex.html'
SESSION_FILE = os.path.join(os.path.dirname(__file__), 'session.json')

_RECORD_DIR = Path(__file__).resolve().parents[1] / 'local' / 'diagnostics' / 'record'
_TIMING_ROUTES = {
    '/xsxk/zzxkyzb_cxZzxkYzbIndex.html': 'index',
    '/xsxk/zzxkyzb_cxZzxkYzbDisplay.html': 'head',
    '/xsxk/zzxkyzb_cxZzxkYzbPartDisplay.html': 'list',
    '/xsxk/zzxkyzbjk_cxJxbWithKchZzxkYzb.html': 'classes',
    '/xsxk/zzxkyzb_cxZzxkYzbChoosedDisplay.html': 'selected',
    '/xsxk/zzxkyzb_xkBcZyZzxkYzb.html': 'select',
    '/xsxk/zzxkyzbjk_xkBcZyZzxkYzb.html': 'select',
    '/xsxk/zzxkyzb_tuikBcZzxkYzb.html': 'drop',
}
_TIMING_LIMIT = 1024 * 1024
_timing_lock = threading.Lock()


def _message_signal(value, *, classes=False, parsed=False):
    # 只看短提示或顶层错误消息，避免扫描课程名称、备注和列表内容。
    if isinstance(value, str):
        prefix = value[:8192].lstrip()
        if prefix.startswith('<') and re.search(
                r'<title[^>]*>[^<]*用户登录|<form\b[^>]*\baction\s*=\s*["\'][^"\']*login_slogin',
                prefix, re.I):
            return 'session'
        if len(value) > 8192:
            return None
        value = prefix.rstrip()
        if value.startswith(('{', '[', '"')):
            if parsed:
                classes = False  # 已解码的字符串不代表顶层数组。
            try:
                value = json.loads(value)
            except ValueError:
                return None
        elif value.startswith('<'):
            classes = False
            if re.search(r'<(?:table|tr|td|option|script)\b', value, re.I):
                return None
            value = re.sub(r'<[^>]+>', ' ', value).strip()
    if classes:
        if value == '0' or (type(value) is int and value == 0):
            return 'denied'
        if isinstance(value, list):
            return 'classes_nonempty' if value else 'classes_empty'
    if isinstance(value, dict):
        value = value.get('msg') or value.get('message')
    if not isinstance(value, str) or len(value) > 160:
        return None
    if re.search(r'会话已过期|登录已失效|请重新登录|^用户登录$', value):
        return 'session'
    if re.match(r'(?:您(?:的)?)?(?:访问|操作|请求)(?:过于频繁|过频|太频繁|频繁)', value.strip()):
        return 'frequent'
    if '系统繁忙' in value or '稍后再试' in value:
        return 'busy'
    return None


def _record_timing(route, start_ms, elapsed_ms, result, retry_after):
    # 只写固定代号和数值，不传入请求、响应或异常对象。
    row = dict(route=route, start_ms=start_ms, elapsed_ms=elapsed_ms, result=result)
    if retry_after is not None:
        row['retry_after_s'] = retry_after
    line = (json.dumps(row) + '\n').encode('ascii')
    path = _RECORD_DIR / 'timing.jsonl'
    with _timing_lock:
        if path.exists() and path.stat().st_size + len(line) > _TIMING_LIMIT:
            path.replace(_RECORD_DIR / 'timing.1.jsonl')
        with path.open('ab') as stream:
            stream.write(line)


class ScheduleError(Exception):
    """Structured schedule query failure."""

    def __init__(self, message, code='query_failed', **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra


def _schedule_grid(body):
    """Expand merged cells once, retaining the actual period range of each course."""
    # Full-width practice notes may mention weeks without assigning any period.
    body = [row for row in body if not (
        len(row) == 1 and row[0][2] >= 9 and not re.search(r'\d+\s*[-—–]\s*\d+\s*节', row[0][0])
    )]
    grid = [[None] * 9 for _ in body]
    invalid = ScheduleError('课表合并单元格或节次不完整', code='data_missing')
    for i, row in enumerate(body):
        col = 0
        for text, height, width in row:
            while col < 9 and grid[i][col] is not None:
                col += 1
            if col + width > 9 or i + height > len(body) or not height or not width:
                raise invalid
            if col >= 2 and width > 1 and text.strip() not in ('', '无'):
                raise invalid
            for y in range(i, i + height):
                for x in range(col, col + width):
                    if grid[y][x] is not None:
                        raise invalid
                    grid[y][x] = (text, height) if (y, x) == (i, col) else ('', 1)
        if None in grid[i]:
            raise invalid
    periods = []
    for row in grid:
        numbers = re.findall(r'\d+', row[1][0])
        if len(numbers) not in (1, 2):
            raise invalid
        periods.append((int(numbers[0]), int(numbers[-1])))
    result = [['时间段', '节次'] + ['星期' + day for day in '一二三四五六日']]
    for i, row in enumerate(grid):
        start, end = periods[i]
        cells = []
        for text, height in row[2:]:
            if text.strip() not in ('', '无') and not re.search(r'\d+\s*[-—–]\s*\d+\s*节', text):
                text = f'({start}-{periods[i + height - 1][1]}节) ' + text
            cells.append(text)
        result.append([f'{start}-{end}节', *cells])
    return result


class QueryError(Exception):
    """结构化查询失败（成绩 / 考试等）。

    2026-09-11 加：此前 get_scores / get_exams 内部 except Exception: return []，
    会话失效时（教务弹回 HTML 登录页）前端显示「考试 0 条 / 成绩 0 条」，
    与真空结果无法区分，误导用户。现在非 JSON 响应显式抛错，
    code='session' 让前端能引导重登。
    """

    def __init__(self, message, code='query_failed'):
        super().__init__(message)
        self.code = code


class _LoginForm(HTMLParser):
    """模拟普通表单提交，排除脚本、其他表单和未选中的控件。"""

    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = {}
        self.password_mode = None

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == 'input' and attr.get('id') == 'mmsfjm':
            self.password_mode = attr.get('value')
        if tag == 'form':
            self.current = {}
            self.forms.append(self.current)
        elif tag == 'input' and attr.get('name') and 'disabled' not in attr:
            kind = (attr.get('type') or '').lower()
            if kind in ('button', 'submit', 'reset', 'file', 'image'):
                return
            if kind in ('checkbox', 'radio') and 'checked' not in attr:
                return
            self.current.setdefault(attr['name'], attr.get('value') or '')

    def handle_endtag(self, tag):
        if tag == 'form':
            self.current = {}

    def parse(self, html):
        self.feed(html or '')
        if not self.forms:
            return self.current
        for fields in self.forms:
            if 'yhm' in fields and 'mm' in fields:
                return fields
        return next((f for f in self.forms if 'csrftoken' in f), {})


class _SelectionEntry(HTMLParser):
    """恢复时只认选课专属控件，登录表单优先于页面残留的选课字段。"""

    def __init__(self):
        super().__init__()
        self.selection = False
        self.login = False

    def handle_starttag(self, tag, attrs):
        if tag not in ('form', 'input'):
            return
        attr = dict(attrs)
        if tag == 'form':
            self.login |= 'login_slogin' in (attr.get('action') or '').lower()
            return
        keys = {attr.get('name'), attr.get('id')}
        value = (attr.get('value') or '').strip()
        if (attr.get('type') or '').lower() == 'password' or 'mm' in keys:
            self.login = True
        if ('iskxk' in keys and value in ('0', '1')) or ('firstXkkzId' in keys and value):
            self.selection = True


class JW_Session:
    def __init__(self, base_url=BASE_URL, session_file=None):
        self.base_url = BASE_URL if base_url == BASE_URL.replace('https:', 'http:') else base_url
        self.session_file = session_file or SESSION_FILE
        self.sess = requests.Session()
        self.sess.headers.update({'User-Agent': UA})
        self.sess.hooks['response'].append(self._check_redirect)
        # 教务是校内网（10.61.x.x），必须绕过环境代理。
        # 2026-09-11 实测：环境里存在 HTTP_PROXY=http://127.0.0.1:2229 时，
        # requests 默认 trust_env=True 会把校内请求也发给代理，
        # 得到 404 / 0 字节，表现为「登录莫名失败、教务像挂了」。
        # 这里显式清空代理并关闭 trust_env，保证直连。
        self.sess.proxies = {'http': None, 'https': None}
        self.sess.trust_env = False
        self.logged_in = False
        self.username = None
        # 登录失败的具体原因（login_by_requests 内部填）。此前 except:pass
        # 把超时/限流/页面异常全部吞成「密码错误」，高峰期极难排查。
        self._login_error = ''
        self.csrf_token = None
        self.modulus = None
        self.exponent = None
        self.student_info = {}
        self._heartbeat_thread = None
        self._heartbeat_running = False
        self._heartbeat_lock = threading.Lock()
        self._heartbeat_stop = None

    def browser_startup_check(self):
        if __package__:
            from .diagnostics import browser_startup_check
        else:
            from diagnostics import browser_startup_check
        return browser_startup_check(self)

    def _check_redirect(self, response, **kwargs):
        if response.is_redirect:
            target = urljoin(response.url, response.headers['Location'])
            if not target.startswith(self.base_url + '/'):
                raise ValueError('教务请求被重定向到其他站点，请检查校园网连接')

    def _req(self, path, method='GET', data=None, expect_json=False):
        url = urljoin(self.base_url, path)
        route = _TIMING_ROUTES.get(path.partition('?')[0])
        if route:
            try:
                if _RECORD_DIR.is_dir():
                    start_ms = time.time_ns() // 1_000_000
                    started = time.perf_counter_ns()
                else:
                    route = None
            except OSError:
                route = None
        result = 'error'
        resp = value = None
        try:
            if method == 'GET':
                resp = self.sess.get(url, params=data, timeout=15)
            else:
                resp = self.sess.post(url, data=data, timeout=15)
            resp.raise_for_status()
            value = resp.json() if expect_json else resp.text
            result = 'ok'
            return value
        except requests.Timeout:
            result = 'timeout'
            raise
        except requests.HTTPError as exc:
            resp = exc.response if exc.response is not None else resp
            result = 'http_error'
            raise
        finally:
            if route:
                try:
                    elapsed = (time.perf_counter_ns() - started) / 1_000_000
                    code = getattr(resp, 'status_code', None)
                    if code in (401, 403, 429):
                        result = str(code)
                    elif code and 500 <= code < 600:
                        result = '5xx'
                    elif code == 200:
                        result = _message_signal(
                            resp.text if value is None else value,
                            classes=route == 'classes', parsed=expect_json,
                        ) or result
                    retry = getattr(resp, 'headers', {}).get('Retry-After', '').strip()
                    seconds = int(retry) if re.fullmatch(r'[0-9]{1,10}', retry) else None
                    _record_timing(route, start_ms, round(elapsed, 3), result, seconds)
                except Exception:
                    pass  # 诊断失败不能改变原返回值或覆盖请求异常。

    # -- RSA encryption (PKCS#1 v1.5) --

    def _get_public_key(self):
        data = self._req('/xtgl/login_getPublicKey.html', expect_json=True)
        self.modulus = data['modulus']
        self.exponent = data['exponent']

    def _encrypt_password(self, password):
        # ⚠️ 2026-09-14 实测：教务公钥**每次请求都会变**（同一 session 连续两次取
        # 都不同），说明密钥对按下发次数轮换、只有**最后一次**下发的才有效。
        # 此前这里会**再取一次**公钥（login_by_requests 已取过一次），多出的请求
        # 会刷新教务侧密钥，让提交时用的密文与教务当前私钥不匹配 → 被判
        # 「用户名或密码不正确」。改为复用已有公钥，全程只取一次。
        if not self.modulus:
            self._get_public_key()
        modulus_bytes = base64.b64decode(self.modulus)
        exponent_bytes = base64.b64decode(self.exponent)
        if len(modulus_bytes) == 129 and modulus_bytes[0] == 0:
            modulus_bytes = modulus_bytes[1:]
        key_len = len(modulus_bytes)
        n = int.from_bytes(modulus_bytes, 'big')
        e = int.from_bytes(exponent_bytes, 'big')
        message = password.encode('utf-8')
        if len(message) > key_len - 11:
            raise ValueError('Password too long')
        pad_len = key_len - len(message) - 3
        padding = b''
        while len(padding) < pad_len:
            b = os.urandom(1)
            if b != b'\x00':
                padding += b
        block = b'\x00\x02' + padding + b'\x00' + message
        m = int.from_bytes(block, 'big')
        c = pow(m, e, n)
        # 2026-09-12 核查：原实现用 `(c.bit_length() + 7) // 8` 由密文自身位长推导
        # 字节数，密文高位为 0 时会少 1 字节（实测 200 次里出现 1 次 127 vs 128）。
        # ⚠️ 该长度差异**不会**导致解密失败：教务按 BigInteger 解析，前导零无意义；
        # 官网 jsbn 的 hex2b64 同样可能输出短密文。故它**不是**登录失败的原因。
        # 改为定长输出只是为了与 JSEncrypt 行为对齐、便于密文比对排查。
        enc_bytes = c.to_bytes(key_len, 'big')
        return base64.b64encode(enc_bytes).decode()

    # -- Session persistence --

    def _load_cookies(self, cookies):
        for c in cookies:
            self.sess.cookies.set(c['name'], c['value'],
                                  domain=c['domain'], path=c.get('path') or '/')

    def _save_session(self, cookies, username=''):
        kept = [c for c in cookies if c.get('domain') in _DIRECT_DOMAINS]
        data = {
            'base_url': self.base_url,
            'username': username,
            'cookies': kept,
            'saved_at': time.time(),
        }
        with open(self.session_file, 'w') as f:
            json.dump(data, f, indent=2)

    # -- Heartbeat / keep-alive --

    def start_heartbeat(self, interval=120):
        with self._heartbeat_lock:
            if self._heartbeat_running or not self.logged_in:
                return
            # 每轮独立，重启不能重新放行尚未退出的旧线程。
            self._heartbeat_stop = threading.Event()
            self._heartbeat_thread = threading.Thread(
                target=self._heartbeat_loop, args=(interval, self._heartbeat_stop), daemon=True
            )
            self._heartbeat_thread.start()
            self._heartbeat_running = True

    def stop_heartbeat(self):
        with self._heartbeat_lock:
            self._heartbeat_running = False
            if self._heartbeat_stop is not None:
                self._heartbeat_stop.set()

    def _heartbeat_loop(self, interval, stop):
        while not stop.wait(interval):
            if stop.is_set():
                return
            try:
                page = self._req('/xtgl/index_initMenu.html')
            except requests.HTTPError as exc:
                if getattr(exc.response, 'status_code', None) != 401:
                    continue
            except Exception:
                continue
            else:
                if not any(marker in page for marker in ('用户登录', 'login_slogin', '会话已过期')):
                    continue
            with self._heartbeat_lock:
                if not stop.is_set():
                    self.logged_in = False
                    self._heartbeat_running = False
                    stop.set()
            return

    def _fetch_login_page(self, retries=2):
        """取登录页（带容错）。

        2026-09-11 21:04 晚高峰实测：教务会**间歇性**对登录页回 HTTP 404
        （同一秒 Flask 进程 404、独立进程 200；一分钟后两进程均恢复 200）。
        原实现零容错，一次抖动就把原始 HTTPError 抛给用户，表现为
        「登录未成功：HTTPError: 404 ...」，用户无从判断该等还是该改密码。

        Returns:
            (page_html, '') 成功； (None, err_msg) 失败（err_msg 已可读）。
        """
        last = ''
        for attempt in range(retries + 1):
            try:
                self._login_path = '/xtgl/login_slogin.html?time=%d' % int(time.time() * 1000)
                return self._req(self._login_path), ''
            except requests.exceptions.SSLError:
                return None, '无法验证教务网站证书，请检查系统时间和校园网证书信任设置'
            except ValueError as e:
                return None, str(e)
            except requests.HTTPError as e:
                code = getattr(getattr(e, 'response', None), 'status_code', 0)
                # 404/5xx 视为瞬时故障可重试；4xx（除 404）是请求本身有问题，不重试
                if code in (404, 500, 502, 503, 504):
                    last = f'教务返回 HTTP {code}（瞬时异常或高峰限流），已重试 {attempt + 1} 次'
                else:
                    last = f'教务返回 HTTP {code}'
                    break
            except Exception as e:
                last = f'{type(e).__name__}: {e}'
            if attempt < retries:
                time.sleep(1.0 + attempt * 0.5)
        return None, f'{last}；请等 30 秒左右再试（勿连续点击，避免加重限流）'

    @staticmethod
    def _extract_login_hint(html):
        """从登录失败页抓取教务的**原始提示文案**。

        2026-09-12 实测：教务对错误凭据会返回 200 + 登录页，并在页面里给出
        `<p id="tips" class="bg_danger sl_danger"><span class="glyphicon .../>
        用户名或密码不正确，请重新输入！</p>`（注意是 `<p>` 且内部嵌了 icon `<span>`，
        用 `(.*?)<` 这类非贪婪匹配只会抓到空白，必须匹配到闭合标签再剥内部标签）。
        原实现只判断「URL 被弹回」就收工，把这条最有价值的信息丢了 ——
        用户只看到「学号或密码错误」的推断，无法区分「密码错 / 账号锁定 /
        密码过期 / 需验证码」。这里把教务原话透传给上层。
        """
        if not isinstance(html, str) or not html:
            return ''
        patterns = (
            # 实测主形态：<p id="tips" class="bg_danger sl_danger">…</p>
            r'<p[^>]*id=["\']tips["\'][^>]*>(.*?)</p>',
            r'<p[^>]*class=["\'][^"\']*(?:bg_danger|sl_danger|alert-danger)[^"\']*["\'][^>]*>(.*?)</p>',
            r'<div[^>]*class=["\'][^"\']*(?:bg_danger|sl_danger|alert-danger)[^"\']*["\'][^>]*>(.*?)</div>',
            r'<span[^>]*class=["\'][^"\']*(?:bg_danger|sl_danger|alert-danger)[^"\']*["\'][^>]*>(.*?)</span>',
            r'<[^>]*id=["\'](?:tips|errorMsg|msg)["\'][^>]*>(.*?)</(?:p|div|span)>',
        )
        for pat in patterns:
            m = re.search(pat, html, re.S | re.I)
            if not m:
                continue
            txt = re.sub(r'<[^>]+>', '', m.group(1))
            txt = re.sub(r'\s+', ' ', txt).strip()
            if txt:
                return '教务提示：%s' % txt
        return ''

    @staticmethod
    def _extract_form_fields(html):
        return _LoginForm().parse(html)

    def login_by_requests(self, username='', password=''):
        """按本次教务登录页的密码开关提交一次，不猜测重试。"""
        self._login_error = ''
        try:
            page, page_err = self._fetch_login_page()
            if page is None:
                self._login_error = page_err
                return False
            parser = _LoginForm()
            form = parser.parse(page)
            if not form.get('csrftoken'):
                self._login_error = '登录页未取到 csrftoken（页面异常或被限流）'
                return False
            mode = parser.password_mode if parser.password_mode is not None else form.get('mmsfjm')
            if mode == '0':
                if self.base_url != BASE_URL or not self.sess.verify:
                    self._login_error = '请通过受信任的教务 HTTPS 地址登录'
                    return False
                form['mm'] = password
            else:
                # 公钥按请求轮换，加密后到提交之间不能插入其他请求。
                self._get_public_key()
                form['mm'] = self._encrypt_password(password)
            form['yhm'] = username
            form.setdefault('language', 'zh_CN')
            url = urljoin(self.base_url, self._login_path)
            resp = self.sess.post(
                url,
                data=form,
                # 2026-09-12：补齐浏览器表单 POST 会带的完整请求头。
                # 此前只带 Referer + Content-Type，缺 Origin/Accept 等；
                # 凭据正确却被判「用户名或密码不正确」时，请求头不完整是首要嫌疑
                # （教务侧风控/统一认证网关可能据此拒绝）。
                headers={
                    'Referer': url,
                    'Origin': self.base_url,
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Accept': ('text/html,application/xhtml+xml,application/xml;q=0.9,'
                               'image/avif,image/webp,*/*;q=0.8'),
                    'Accept-Language': 'zh-CN,zh;q=0.9',
                    'Cache-Control': 'max-age=0',
                    'Upgrade-Insecure-Requests': '1',
                },
                allow_redirects=True,
                timeout=15,
            )
            landing = urlsplit(resp.url).path
            if resp.status_code != 200:
                self._login_error = f'教务登录请求返回 HTTP {resp.status_code}，请稍后再试'
                return False
            if not resp.url.startswith(self.base_url + '/'):
                self._login_error = '未进入教务系统，请检查校园网连接'
                return False
            if 'login_slogin' in landing or _message_signal(resp.text) == 'session':
                hint = self._extract_login_hint(resp.text)
                self._login_error = (hint if hint and password not in hint else
                                     '教务返回了登录页，请在教务官网检查是否需要验证')
                return False
            if landing in ('/xtgl/index_initMenu.html', '/index', _SELECTION_PATH) and resp.text.strip():
                return self._finish_login(username)
            self._login_error = '未进入教务首页，请在教务官网确认登录状态'
        except requests.Timeout:
            self._login_error = '连接教务系统超时，请检查校园网连接'
        except requests.exceptions.SSLError:
            self._login_error = '无法验证教务网站证书，请检查系统时间和校园网证书信任设置'
        except Exception:
            self._login_error = '教务登录请求未完成，请检查网络或稍后再试'
        return False

    def _finish_login(self, username):
        cookies = [{'name': c.name, 'value': c.value, 'domain': c.domain, 'path': c.path or '/'}
                   for c in self.sess.cookies]
        self._save_session(cookies, username)
        self.logged_in = True
        self.username = username
        self.start_heartbeat()
        return True

    def login_by_cas(self, username, password):
        if __package__:
            from .cas_login import login_cas
        else:
            from cas_login import login_cas
        self._login_error = ''
        with requests.Session() as portal:
            portal.headers.update({'User-Agent': UA})
            ok, message, _ = login_cas(portal, username, password)
            if not ok:
                self._login_error = message
                return False
            for cookie in portal.cookies:
                if cookie.domain.lstrip('.') == 'ijw.hzcu.edu.cn':
                    self.sess.cookies.set_cookie(cookie)
        return self._finish_login(username)

    def restore_from_session_file(self):
        """仅恢复直连会话，旧 HTTP 会话也固定通过 HTTPS 校验。"""
        self._login_error = ''
        try:
            with open(self.session_file, encoding='utf-8') as f:
                data = json.load(f)
        except FileNotFoundError:
            return False
        except (ValueError, OSError):
            self._login_error = '无法读取本地会话，请重新登录'
            return False
        if not isinstance(data, dict) or data.get('base_url', BASE_URL) not in (
                BASE_URL, BASE_URL.replace('https:', 'http:')):
            self._login_error = '旧会话不适用于教务直连，请重新登录'
            return False
        self.base_url = BASE_URL
        cookies = data.get('cookies')
        kept = [c for c in cookies if isinstance(c, dict) and c.get('name') and c.get('value')
                and c.get('domain') in _DIRECT_DOMAINS] if isinstance(cookies, list) else []
        if not kept:
            self._login_error = '本地会话已失效（无有效 cookie），请重新登录'
            return False
        self._load_cookies(kept)
        try:
            r = self.sess.get(
                f"{self.base_url}{_SELECTION_PATH}?gnmkdm=N253512&layout=default",
                timeout=10, allow_redirects=False)
            entry = _SelectionEntry()
            if r.status_code == 200 and r.url.startswith(BASE_URL + '/') and urlsplit(r.url).path == _SELECTION_PATH:
                entry.feed(r.text or '')
                entry.close()
        except Exception as e:
            self._login_error = f'教务会话验证失败（{type(e).__name__}），请检查校园网连接'
            return False
        if not entry.selection or entry.login or _message_signal(r.text) == 'session':
            self._login_error = '本地会话已失效或未进入选课页，请重新登录'
            return False
        self.logged_in = True
        self.username = data.get('username')
        self.start_heartbeat()
        return True

    def get_schedule(self, xnm=None, xqm=None):
        year, term = str(xnm or '').strip(), str(xqm or '').strip()
        if not re.fullmatch(r'[0-9]{4}', year) or term not in ('3', '12'):
            raise ScheduleError('请选择学年和学期', code='invalid_term')
        if not self.logged_in:
            raise ScheduleError('请先登录本人账号', code='session')
        identity = self.username
        tables = self._schedule_tables(year, term)
        if not self.logged_in or self.username != identity:
            raise ScheduleError('登录状态已变化，请重新查询', code='session')
        from ics_gen import _parse_cell
        days = ['星期' + day for day in '一二三四五六日']
        for table in tables:
            for index, header in enumerate(table[:2]):
                if not all(day in header for day in days):
                    continue
                start = header.index(days[0])
                rows = table[index + 1:]
                if not rows:
                    raise ScheduleError('课表缺少节次数据', code='data_missing')
                events = []
                for row in rows:
                    offset = start if row and row[0] in ('上午', '下午', '晚上') else start - 1
                    if offset < 0 or len(row) < offset + 7:
                        raise ScheduleError('课表数据不完整', code='data_missing')
                    period = ' '.join(row[:offset])
                    for day, cell in zip(days, row[offset:offset + 7]):
                        parsed = _parse_cell(cell, day, period)
                        if cell.strip() not in ('', '无') and not parsed:
                            raise ScheduleError('课表课程无法解析', code='data_missing')
                        # Preserve odd/even week evidence instead of widening attendance.
                        week = re.search(r'(?:\d+(?:-\d+)?周?[,，、])*\d+(?:-\d+)?周(?:[（(][单双][）)])?', cell)
                        if week and len(parsed) == 1:
                            parsed[0]['weeks_str'] = week.group()
                            weeks = []
                            for first, last in re.findall(r'(\d+)(?:-(\d+))?', week.group()):
                                weeks.extend(range(int(first), int(last or first) + 1))
                            parsed[0]['weeks'] = sorted(set(weeks))
                            if '单' in week.group() or '双' in week.group():
                                parity = 1 if '单' in week.group() else 0
                                parsed[0]['weeks'] = [w for w in parsed[0]['weeks'] if w % 2 == parity]
                        events.extend(parsed)
                return dict(courses=events, term=dict(xnm=year, xqm=term),
                            schedule=[['课表'], header] + rows)
        raise ScheduleError('未找到有效课表，不能视为空课表', code='data_missing')

    def _schedule_tables(self, year, term):
        # Historical page flow from ed8f1f8, using only the current in-memory session.
        failure = '无法启动课表查询浏览器，请检查本机的 Edge 和 Playwright。'
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as driver:
                browser = driver.chromium.launch(channel='msedge', headless=True)
                try:
                    failure = '无法建立课表查询会话，请重新登录后再查。'
                    context = browser.new_context(accept_downloads=False)
                    context.add_cookies([
                        dict(name=c.name, value=c.value, url=BASE_URL + (c.path or '/'), secure=True)
                        for c in self.sess.cookies
                        if c.domain in _DIRECT_DOMAINS and not c.is_expired()
                    ])
                    # A redirect outside the official host must not receive session data.
                    context.route('**/*', lambda route: route.continue_()
                        if route.request.url.startswith(BASE_URL + '/') else route.abort())
                    page = context.new_page()
                    page.set_default_timeout(15000)
                    failure = '未能打开教务个人课表页面，请在教务官网确认能否访问个人课表。'
                    response = page.goto(BASE_URL + '/kbcx/xskbcx_cxXskbcxIndex.html?gnmkdm=N2151&layout=default',
                                         wait_until='domcontentloaded', timeout=30000)
                    if (response and response.status == 401) or 'login_slogin' in page.url:
                        raise ScheduleError('登录已失效，请重新登录', code='session')
                    if not response or response.status != 200:
                        raise ScheduleError(failure)
                    if _message_signal(page.content()) == 'session':
                        raise ScheduleError('登录已失效，请重新登录', code='session')
                    failure = '未找到个人课表的学期选择器，教务页面可能已变更，请先在官网查询。'
                    page.wait_for_selector('#xnm option', state='attached')
                    page.wait_for_selector('#xqm option', state='attached')
                    initial_term = (page.input_value('#xnm'), page.input_value('#xqm'))
                    failure = '未能选中该学年，请核对教务官网可查的学年。'
                    page.select_option('#xnm', year, force=True)
                    failure = '未能选中该学期，请切换学期或核对教务官网可查的学期。'
                    page.select_option('#xqm', term, force=True)
                    failure = '课表页未能更新学年和学期，请在教务官网查看课表。[KB01]'
                    page.evaluate('''() => {
                        window.jQuery("#xnm").trigger("chosen:updated");
                        window.jQuery("#xqm").trigger("chosen:updated");
                    }''')
                    failure = '等待课表页完成初始化失败，请在教务官网查看课表。[KB02]'
                    page.wait_for_function('() => window.jQuery && jQuery.active === 0')
                    # The page can reuse its table. Keep the render target and reject stale rows.
                    failure = '无法记录查询前的课表状态，请在官网核对。[KB04]'
                    before = page.evaluate_handle('''() => {
                        const cells = new WeakMap();
                        const titles = new WeakMap();
                        for (const table of document.getElementsByTagName("table"))
                            for (const row of table.rows) {
                                if (row.textContent.includes("学年")) titles.set(table, row.textContent);
                                for (const cell of row.cells) cells.set(cell, cell.textContent);
                            }
                        return {cells, titles};
                    }''')
                    failure = '未能调用教务页面的课表查询功能，页面可能已变更，请先在官网查询。'
                    page.evaluate('cxKbContent(paramMap(),xszd)')
                    failure = '教务页面未完成课表加载，请在官网核对所选学期。'
                    page.wait_for_function('() => jQuery.active === 0')
                    if 'login_slogin' in page.url or _message_signal(page.content()) == 'session':
                        raise ScheduleError('登录已失效，请重新登录', code='session')
                    failure = '未能核对新课表，请在官网查看所选学期。[KB05]'
                    tables = page.evaluate(r'''([before, year, term, sameTerm]) => {
                        if (document.getElementById("xnm")?.value !== year ||
                            document.getElementById("xqm")?.value !== term) return null;
                        const fresh = [];
                        const expected = year + "-" + (+year+1) + "学年第" + (term==="3"?"1":"2") + "学期";
                        const title = text => (text||"").replace(/\s/g,"").match(/\d{4}-\d{4}学年第[12]学期/)?.[0];
                        // 教务脚本把 some/every/filter 回调的元素和索引互换了。
                        const weekdays = "一二三四五六日";
                        for (const table of document.getElementsByTagName("table")) {
                            let header = -1, shown;
                            for (let i=0; i<table.rows.length; i++) {
                                const row = table.rows[i];
                                if (row.cells.length===9) {
                                    let day=0;
                                    for (; day<7; day++) {
                                        const text = row.cells[day+2].textContent.replace(/\s/g,"");
                                        if (!text.includes("星期"+weekdays[day])) break;
                                    }
                                    if (day===7) { header=i; break; }
                                }
                                shown = shown || title(row.textContent);
                            }
                            if (header < 0 || header+1===table.rows.length) continue;
                            if (shown && shown !== expected) continue;
                            const alreadyShown = sameTerm && shown && title(before.titles.get(table))===expected;
                            const body = [];
                            let changed=false, stale=false;
                            for (let i=header+1; i<table.rows.length; i++) {
                                const cells=table.rows[i].cells, row=[];
                                for (let j=0; j<cells.length; j++) {
                                    const c=cells[j];
                                    if (!alreadyShown && j>=cells.length-7) {
                                        const text=c.textContent.trim();
                                        if (before.cells.get(c)!==c.textContent) changed=true;
                                        else if (text && text!=="无") stale=true;
                                    }
                                    row.push([c.innerText.trim(),c.rowSpan,c.colSpan]);
                                }
                                body.push(row);
                            }
                            if (alreadyShown || (changed && !stale)) fresh.push(body);
                        }
                        return fresh;
                    }''', [before, year, term, initial_term == (year, term)])
                    if tables is None:
                        raise ScheduleError('教务页面的学期已变化，请重新选择学期。')
                    if not tables:
                        raise ScheduleError('未检测到所选学期的新课表，请在官网核对。[KB06]')
                    return [_schedule_grid(t) for t in tables]
                finally:
                    browser.close()
        except ScheduleError:
            raise
        except ImportError:
            raise ScheduleError('课表查询需要本地Playwright依赖', code='dependency_missing') from None
        except Exception as exc:
            raise ScheduleError(failure) from exc

    def get_exams(self, xnm='2025', xqm='16'):
        url = urljoin(self.base_url, '/kwgl/kscx_cxXsksxxIndex.html?doType=query')
        data = {
            'xnm': xnm,
            'xqm': xqm,
            'zd_fzdm': 'N358105-xs',
            'gnmkdm': 'N358105',
            'page': '1',
            'rows': '50',
        }
        resp = self.sess.post(url, data=data, timeout=15)
        resp.raise_for_status()
        try:
            return resp.json().get('items', [])
        except ValueError:
            # 非 JSON = 教务弹回 HTML（多半是会话失效），不能当「0 条」吞掉
            raise QueryError('考试查询返回了非 JSON 响应（会话可能已失效），请重新登录',
                             code='session')

    def get_scores(self, xnm='2025', xqm='12'):
        url = urljoin(self.base_url, '/cjcx/cjcx_cxDgXscj.html?doType=query')
        data = {
            'xnm': xnm,
            'xqm': xqm,
            'gnmkdm': 'N305005',
            'page': '1',
            'rows': '100',
        }
        resp = self.sess.post(url, data=data, timeout=15)
        resp.raise_for_status()
        try:
            return resp.json().get('items', [])
        except ValueError:
            raise QueryError('成绩查询返回了非 JSON 响应（会话可能已失效），请重新登录',
                             code='session')

    def logout(self):
        self.stop_heartbeat()
        try:
            self._req('/xtgl/login_logoutAccount.html', method='POST')
        except:
            pass
        self.logged_in = False
        if os.path.exists(self.session_file):
            os.remove(self.session_file)




