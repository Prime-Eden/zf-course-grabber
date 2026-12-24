# Auth module - requests 直连 + PKCS#1 v1.5 RSA 登录 + heartbeat
#
# 2026-09-11 收敛：学校已取消滑块验证码，直连登录即可，故移除
#   - login_with_playwright()（滑块兜底登录）
#   - slider_solver 依赖
#   - check_valid / load_session（旧 session 复用链路，接口已下线）
# 原实现完整备份于 work/backup/20260911_direct_login_only/auth.py
import os, json, base64, re, time, requests, threading
from pathlib import Path
from urllib.parse import urljoin

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
BASE_URL = 'http://ijw.hzcu.edu.cn'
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


class JW_Session:
    def __init__(self, base_url=BASE_URL, session_file=None):
        self.base_url = base_url
        self.session_file = session_file or SESSION_FILE
        self.sess = requests.Session()
        self.sess.headers.update({'User-Agent': UA})
        self.sess.verify = False
        # 说明：BASE_URL 是纯 http://，verify 实际不起作用（只影响 https）。
        # 保留为兜底 —— 学校若未来切 https（实测证书为内网自签，验证必失败），
        # 心跳/登录不至于被证书问题卡死。安全性由「纯 http + 校内网」现状决定。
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
    # 2026-09-11：check_valid() / load_session() 已随「旧会话复用」链路一并移除，
    # 每次启动都走 login_by_requests 直连登录。原实现见备份 auth.py。

    def _load_cookies(self, cookies):
        for c in cookies:
            self.sess.cookies.set(c['name'], c['value'],
                domain=c.get('domain', ''), path=c.get('path', '/'))

    def _save_session(self, cookies, username=''):
        # 只落盘教务域的 cookie。
        # 2026-09-11 实测：sess.cookies 里混着 16 个 Bing / MSN 的无关 cookie
        # （_EDGE_V / MUID / SRCHUID ...），它们跟教务登录毫无关系，
        # 落盘后既污染 session.json，又让排查时看不清真正的登录凭据。
        kept = []
        for c in cookies or []:
            dom = (c.get('domain') or '')
            if not dom:
                continue
            if 'hzcu.edu.cn' not in dom:
                continue
            kept.append(c)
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
        ts = int(time.time() * 1000)
        for attempt in range(retries + 1):
            try:
                return self._req('/xtgl/login_slogin.html?time=%d' % ts), ''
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
                ts = int(time.time() * 1000)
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
        """解析登录页表单内**所有** input 的 name/value。

        2026-09-12 依据官网 login.js 的 `document.forms[0].submit()`：浏览器原生
        表单提交会把表单内**全部** input 一起发出，包括值为空串的上下文字段
        （xxdm 学校代码 / scene_id / dlsbsdsj / yzcskz / userPolicyOn ...）。
        我们此前只发 5 个字段（csrftoken/language/ydType/yhm/mm），即使凭据正确
        也可能因缺少上下文被拒（表现为「用户名或密码不正确」）。

        dict 取**首个**出现的值：表单里有两个 name=mm 的 input（隐藏防填充 +
        可见），首个是隐藏框、值为空，由调用方用密文覆盖。
        """
        fields = {}
        if not isinstance(html, str):
            return fields
        for m in re.finditer(r'<input[^>]*>', html, re.I):
            tag = m.group(0)
            n = re.search(r'name=["\']([^"\']+)["\']', tag, re.I)
            if not n:
                continue
            v = re.search(r'value=["\']([^"\']*)["\']', tag, re.I)
            fields.setdefault(n.group(1), v.group(1) if v else '')
        return fields

    def login_by_requests(self, username='', password=''):
        """直连 RSA 登录（唯一登录入口）。

        2026-09-11：学校已取消滑块验证码，此路径可直接登录成功。
        旧版曾有 login_with_playwright() 作兜底，现已移除（见文件头说明）。

        ⚠️ 登录页 hidden `yzcskz=5`（2026-09-11 高峰期实读）：
        **用户名密码输错 5 次后弹出图片验证码**。连续失败时请先用
        restore_from_session_file() 或到教务官网浏览器登录一次，
        否则直连会被验证码拦死（我们不带验证码字段）。

        返回 True 表示已登录；False 表示用户名/密码错误或响应异常，
        具体原因看 self._login_error。
        """
        self._login_error = ''
        try:
            ts = int(time.time() * 1000)
            # 登录页带重试取回：晚高峰教务会间歇性回 404（2026-09-11 21:04 实测）
            page, page_err = self._fetch_login_page()
            if page is None:
                self._login_error = page_err
                return False
            m = re.search(r'name="csrftoken"\s+value="([^"]+)"', page)
            if not m:
                # 页面可能被限流/返回错误页（UA 不对时教务回 404 空页，
                # 2026-09-11 实测），如实记录而不是当"密码错误"
                self._login_error = '登录页未取到 csrftoken（页面异常或被限流）'
                return False
            self._get_public_key()
            enc = self._encrypt_password(password)
            # ⚠️ 这里**不能**再插入任何教务请求：公钥按请求轮换，
            # 加密后到提交之间多打一个请求会刷新教务侧密钥，密文随即失效。
            # 与官网原生表单提交等价：带上表单内全部 input，
            # 再用真实凭据覆盖 yhm / mm（csrf 用我们解析到的值）
            form = self._extract_form_fields(page)
            form['csrftoken'] = m.group(1)
            form['yhm'] = username
            form['mm'] = enc
            form.setdefault('language', 'zh_CN')
            url = '%s/xtgl/login_slogin.html?time=%d' % (self.base_url, int(time.time() * 1000))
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
            # 登录失败的判定只留「被弹回登录页」——原先还会匹配 captcha/slider/验证码
            # 关键词，但选课页本身就有 .captcha_modal 样式类，会误判成功登录为失败。
            if 'login_slogin' in resp.url:
                # 优先透传教务原话（「用户名或密码不正确」等），它比我们的推断精确得多
                hint = self._extract_login_hint(resp.text)
                self._login_error = hint or (
                    '被教务弹回登录页（学号或密码错误；若已连续多次失败，'
                    '可能触发输错5次出验证码控制，请到教务官网登录一次后再试）')
                return False
            if 'index' in resp.url or len(resp.text or '') > 1000:
                self.logged_in = True
                self.username = username
                cookies = [{'name': c.name, 'value': c.value, 'domain': c.domain, 'path': c.path or '/'} for c in self.sess.cookies]
                self._save_session(cookies, username)
                self.start_heartbeat()
                return True
            self._login_error = f'登录响应异常：url={resp.url[:80]} len={len(resp.text or "")}'
        except Exception as e:
            # 不再静默：超时/网络/代理问题都会到这里，必须给上层可读的原因
            self._login_error = f'{type(e).__name__}: {e}'
        return False

    def login_by_webvpn(self, username='', password=''):
        """webvpn + CAS 统一认证登录（**绕开教务直连登录接口**）。

        2026-09-14 实测：教务 `/xtgl/login_slogin.html` 直连登录对某些来源一律回
        「用户名或密码不正确」——即使凭据正确、且改用官网 jsbn 原版密文提交同样被拒
        （见 .workbuddy/memory 第二十五节）。而走学校 webvpn + CAS 统一认证可以正常
        登录，且登录后选课首页 200/34KB、选课族接口返回正常 JSON。

        登录成功后 base_url 切到 webvpn 代理域名；由于所有端点都是相对路径 +
        `urljoin(self.base_url, path)`，其余代码无需改动即自适应。
        """
        self._login_error = ''
        try:
            from webvpn_cas import (login_cas, login_ijw, verify_ijw,
                                    cookies_to_dicts, new_session, IJW_BASE)
            s = new_session()
            login_cas(s, username, password)
            login_ijw(s)
            if not verify_ijw(s):
                self._login_error = 'webvpn 单点登录后教务会话无效'
                return False
            self.sess = s
            self.base_url = IJW_BASE
            self.logged_in = True
            self.username = username
            self._save_session(cookies_to_dicts(s), username)
            self.start_heartbeat()
            return True
        except ImportError as e:
            self._login_error = f'webvpn 模块不可用: {e}'
        except Exception as e:
            self._login_error = f'{type(e).__name__}: {e}'
        return False

    def restore_from_session_file(self):
        """从 session.json 复用 cookie 免密恢复会话（2026-09-11 高峰期实测有效）。

        背景：Flask 重启后内存会话清空，前端掉登录页要求重新登录；而选课
        高峰登录有「输错5次出验证码」控制（登录页 yzcskz=5），反复重登有
        触发风险。磁盘 cookie 经实测仍然有效（选课首页 200/34KB 未弹回），
        复用它可免密恢复 —— session.json 本就是正式机制，此前缺的只是
        「使用它的路径」（旧 load_session 因 check_valid 接口下线被移除，
        但 cookie 复用本身与那个下线接口无关）。

        校验方式：带 cookie GET 选课首页（必须带 gnmkdm，否则 500），
        未被弹回登录页即认定会话有效。仅通过校验才置 logged_in。
        """
        self._login_error = ''
        try:
            with open(self.session_file, encoding='utf-8') as f:
                data = json.load(f)
        except Exception as e:
            self._login_error = f'读取 session.json 失败: {e}'
            return False
        # 2026-09-14：base_url 可能是 webvpn 代理域名（与默认直连不同），
        # 必须按文件记录恢复，否则后续请求会打到直连域名、会话立即失效。
        self.base_url = data.get('base_url') or self.base_url
        n = 0
        for c in data.get('cookies', []):
            if 'hzcu.edu.cn' in (c.get('domain') or ''):
                self.sess.cookies.set(c['name'], c['value'],
                                      domain=c['domain'], path=c.get('path') or '/')
                n += 1
        if not n:
            self._login_error = 'session.json 无效 cookie'
            return False
        try:
            r = self.sess.get(
                f"{self.base_url}/xsxk/zzxkyzb_cxZzxkYzbIndex.html?gnmkdm=N253512&layout=default",
                timeout=10)
        except Exception as e:
            self._login_error = f'{type(e).__name__}: {e}'
            return False
        body = r.text or ''
        # 弹回判定与 login_by_requests 同口径：只认 URL 被重定向到登录页
        if 'login_slogin' in r.url or '用户登录' in body:
            self._login_error = '本地会话已失效（被弹回登录页）'
            return False
        self.logged_in = True
        self.username = data.get('username')
        self.start_heartbeat()
        return True

    # -- Schedule（课表查询：2026-09-11 起停用）--
    #
    # 原 get_schedule() 依赖 Playwright 抓课表页，随「登录链路收敛为直连」一并移除；
    # 此后 /api/schedule 调用会抛 AttributeError，被兜底 except 捕获后前端显示
    # 「课表错误」，实际是方法根本不存在 —— 不是数据错。
    #
    # 另外官网课表接口本身就是「有时开有时不开」（用户实测确认），
    # 故这里不重新实现，改为显式抛结构化错误，让前端能给出准确文案。
    def get_schedule(self, xnm=None, xqm=None):
        raise ScheduleError(
            "课表查询功能已停用（登录链路收敛为直连后移除 Playwright 实现）；"
            "且官网课表接口并非持续开放，请改用教务网站查看课表。",
            code="not_implemented")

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




