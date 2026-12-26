"""选课页操作。一个登录会话共用一个可见浏览器，Playwright 只在所属线程运行。"""
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from urllib.parse import parse_qs, urlsplit

if __package__:
    from .auth import BASE_URL, _DIRECT_DOMAINS
    from . import courses as xk
else:
    from auth import BASE_URL, _DIRECT_DOMAINS
    import courses as xk


class PageStop(Exception):
    """页面无法继续，保留给用户处理。"""


class BrowserSelection:
    def __init__(self, session, limit):
        self.session = session
        self.limit = limit
        self._lock = Lock()
        self._pool = None
        self._closed = False
        self._driver = self._browser = self._context = None
        self._pages = {}

    def request(self, data, name, permit):
        with self._lock:
            if self._closed:
                return None, 'cancelled', 0
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='selection')
            future = self._pool.submit(self._act, data, name, permit)
        return future.result()

    def close(self):
        with self._lock:
            self._closed = True
            if self._pool:
                self._pool.submit(self._dispose)
                self._pool.shutdown(wait=False)
                self._pool = None

    def _dispose(self):
        self._pages.clear()
        try:
            if self._browser:
                self._browser.close()
        finally:
            if self._driver:
                self._driver.stop()
            self._driver = self._browser = self._context = None

    def _open(self):
        from playwright.sync_api import sync_playwright
        self._driver = sync_playwright().start()
        try:
            self._browser = self._driver.chromium.launch(channel='msedge', headless=False)
            self._context = self._browser.new_context(accept_downloads=False)
            self._context.set_default_timeout(6000)
            # 只复用本次直连登录，在独立临时上下文中限定到校方 HTTPS 主机。
            self._context.add_cookies([
                dict(name=c.name, value=c.value, url=BASE_URL + (c.path or '/'), secure=True)
                for c in self.session.sess.cookies if c.domain in _DIRECT_DOMAINS and not c.is_expired()
            ])
        except Exception:
            self._dispose()
            raise

    def _act(self, data, name, permit):
        writing = 'jxb_ids' in data
        committed = False
        page = None

        def check():
            if self._closed or not self.session.logged_in:
                raise PageStop('session')
            if page and (not page.url.startswith(BASE_URL + '/') or
                         urlsplit(page.url).path != xk.XK_INDEX):
                raise PageStop('session')
            if not permit(False):
                raise PageStop('cancelled')

        try:
            check()
            if self._context is None:
                self._open()
            key = tuple(data[k] for k in ('xkxnm', 'xkxqm', 'xklc', 'kklxdm', 'xkkz_id', 'kch_id'))
            page = self._pages.pop(key, None)
            if page and page.is_closed():
                raise PageStop('page')
            fresh = page is None
            if fresh:
                if writing:
                    raise PageStop('page')
                if len(self._pages) >= self.limit:
                    self._pages.pop(next(iter(self._pages))).close()
                page = self._context.new_page()
            self._pages[key] = page
            if writing:
                check()
                self._check_scope(page, data, writing=True)
                target = data['jxb_ids']
                if not re.fullmatch(r'[\w-]+', target):
                    raise PageStop('page')
                button = page.locator(f'button[id="btn-xk-{target}"]:visible')
                # 同位置也可能是退选或加入购物车，必须核对实际动作及班课身份。
                action = button.get_attribute('onclick') or ''
                ids = re.findall(r"""['"]([^'"]*)['"]""", action)
                if (not action.startswith('chooseCourseZzxk(') or
                        ids[:3] != [target, target, data['kch_id']] or not button.is_enabled()):
                    raise PageStop('page')
                with page.expect_response(lambda r: _matches(r, xk.XK_SELECT_CANDIDATES, data)) as receipt:
                    check()
                    if not permit(True):
                        raise PageStop('cancelled')
                    committed = True
                    button.click(timeout=1500)
                return _response(receipt.value)
            if not fresh:
                check()
            if not permit(True):
                raise PageStop('cancelled')
            return self._read(page, data, name, fresh, check)
        except PageStop as e:
            return None, str(e), 0
        except ImportError:
            return None, 'playwright', 0
        except Exception:
            # 不把含网址、页面内容或会话信息的驱动异常传到状态和日志。
            return None, 'network' if committed else 'page', 0

    @staticmethod
    def _check_scope(page, data, writing=False):
        for field in ('xkxnm', 'xkxqm', 'xklc', 'kklxdm', 'xkkz_id'):
            if not data[field] or page.locator('#' + field).input_value() != data[field]:
                raise PageStop('page')
        if writing and page.locator('#isinxksj').input_value() != '1':
            raise PageStop('page')

    def _read(self, page, data, name, fresh, check):
        cid = data['kch_id']
        if not re.fullmatch(r'[\w-]+', cid):
            raise PageStop('page')
        header = page.locator(f'.kc_head:visible:has(input[name=kch_id][value="{cid}"])')
        # 官网会自动展开第一行。只取本轮页面动作的回执，不能再点一次把它收起。
        replies = []

        def observe(response):
            if response.url.startswith(BASE_URL + '/'):
                path = urlsplit(response.url).path
                if path in (xk.XK_INDEX, xk.XK_HEAD, xk.XK_DISPLAY, xk.XK_CLASSES):
                    replies.append(response)

        def current():
            for response in replies:
                if response.status >= 300:
                    return _response(response)
                path = urlsplit(response.url).path
                if path == xk.XK_CLASSES:
                    if _matches(response, (xk.XK_CLASSES,), data):
                        return _response(response)
                    if response.text().strip() in ('0', '"0"'):
                        raise PageStop('verification')
                if path == xk.XK_DISPLAY and response.text().strip() in ('0', '"0"'):
                    raise PageStop('verification')
            return None

        page.on('response', observe)
        try:
            if fresh:
                page.goto(BASE_URL + xk._xk_url(xk.XK_INDEX) + '&layout=default', wait_until='domcontentloaded')
                check()
                tabs = page.locator('a[role="tab"]:visible')
                tabs.first.wait_for()
                tab = next((t for t in tabs.all() if re.findall(
                    r"""['"]([^'"]*)['"]""", t.get_attribute('onclick') or '')[:2] ==
                    [data['kklxdm'], data['xkkz_id']]), None)
                if tab is None:
                    raise PageStop('page')
                page.locator('#kklxdm').wait_for(state='attached')
                if page.locator('#kklxdm').input_value() != data['kklxdm']:
                    # 等官网初始页签就绪并遵守切换间隔。
                    page.wait_for_timeout(1500)
                    check()
                    if result := current():
                        return result
                    with page.expect_response(lambda r: _matches(r, (xk.XK_DISPLAY,), data)):
                        tab.click()
                    if result := current():
                        return result
            self._check_scope(page, data)
            check()
            if result := current():
                return result
            if not fresh or not header.count():
                # 已展开的教学班会被官网缓存，必须用页面的查询控件取新结果。
                search = page.locator('input[name="searchInput"]:visible')
                search.fill(name or cid)
                check()
                query = page.locator('button:visible,a:visible').filter(has_text=re.compile(r'^\s*查询\s*$'))
                with page.expect_response(lambda r: _matches(r, (xk.XK_DISPLAY,), data)):
                    if query.count() == 1:
                        query.click()
                    else:
                        search.press('Enter')
                if result := current():
                    return result
            header.wait_for()
            check()
            if result := current():
                return result
            if header.locator('[name="czzt"]').input_value() == '0':
                check()
                header.locator('.expand_close').click()
            if result := current():
                return result
            return _response(page.wait_for_event('response', predicate=lambda r: _matches(r, (xk.XK_CLASSES,), data)))
        finally:
            page.remove_listener('response', observe)


def _matches(response, paths, data):
    if not response.url.startswith(BASE_URL + '/') or urlsplit(response.url).path not in paths:
        return False
    form = parse_qs(response.request.post_data or '')
    keys = ('kklxdm',) if xk.XK_DISPLAY in paths else ('kch_id',)
    if 'jxb_ids' in data:
        keys += ('jxb_ids',)
    return all(form.get(k) == [data[k]] for k in keys) and all(
        k not in form or form[k] == [data[k]] for k in ('xkxnm', 'xkxqm', 'kklxdm', 'xkkz_id', 'xklc'))


def _response(response):
    if response.status in (429, 503):
        return None, 'throttle', xk._retry_after(response.headers.get('retry-after'))
    if response.status in (401, 403) or 300 <= response.status < 400:
        return None, 'verification' if response.status == 403 else 'session', 0
    if response.status != 200:
        return None, 'network', 0
    return response.text(), '', 0
