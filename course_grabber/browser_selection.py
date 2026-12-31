"""选课页操作。一个登录会话共用一个后台浏览器，Playwright 只在所属线程运行。"""
import asyncio
import re
import time
from threading import Lock, Thread
from contextlib import suppress
from urllib.parse import parse_qs, urlsplit

if __package__:
    from .auth import BASE_URL, _DIRECT_DOMAINS
    from .diagnostics import record_browser_timing
    from . import courses as xk
else:
    from auth import BASE_URL, _DIRECT_DOMAINS
    from diagnostics import record_browser_timing
    import courses as xk


class PageStop(Exception):
    """页面无法继续，保留给用户处理。"""


class BrowserSelection:
    def __init__(self, session, limit):
        self.session = session
        self.limit = limit
        self._lock = Lock()
        self._loop = None
        self._closed = False
        self._driver = self._browser = self._context = None
        self._pages = {}
        self._busy = set()
        self._jobs = set()
        self._warming = None
        self._closed_context = None
        self._blank = None

    def _start(self, coro):
        # 仅在短锁内投递。Playwright 和异步锁都由同一线程使用。
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            Thread(target=self._run, name='selection', daemon=True).start()
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def _run(self):
        asyncio.set_event_loop(self._loop)
        self._available = asyncio.Condition()
        self._opening = asyncio.Lock()
        try:
            self._loop.run_forever()
        finally:
            self._loop.close()

    async def _shutdown(self):
        # 关闭排在已投递的任务之后，已承诺的点击仍须等回执。
        if self._jobs:
            await asyncio.gather(*self._jobs, return_exceptions=True)
        await self._dispose()

    def warm_up(self):
        with self._lock:
            if not self._closed and self._warming is None:
                self._warming = self._start(self._dispatch(None, '', None, 0))

    def request(self, data, name, permit):
        queued = time.monotonic()
        with self._lock:
            if self._closed:
                return None, 'cancelled', 0
            future = self._start(self._dispatch(data, name, permit, queued))
        return future.result()

    def retire_browse(self, browse_id):
        """仅回收已结束的浏览作用域，不启动浏览器或等待在途操作。"""
        with self._lock:
            if self._loop and not self._closed:
                self._start(self._retire_browse(browse_id))

    async def _retire_browse(self, browse_id):
        job = asyncio.current_task()
        self._jobs.add(job)
        try:
            prefix = ('browse', browse_id)
            async with self._available:
                await self._available.wait_for(lambda: not any(k[:2] == prefix for k in self._busy))
                pages = [self._pages.pop(k) for k in list(self._pages) if k[:2] == prefix]
            for page in pages:
                with suppress(Exception):
                    await page.close()
        finally:
            self._jobs.discard(job)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._loop:
                shutdown = self._start(self._shutdown())
                shutdown.add_done_callback(lambda _: self._loop.call_soon_threadsafe(self._loop.stop))

    async def _dispatch(self, data, name, permit, queued):
        job = asyncio.current_task()
        self._jobs.add(job)
        try:
            if data is None:
                await self._ensure_open(prewarm=True)
                return
            key = tuple(data.get(k) for k in ('xkxnm', 'xkxqm', 'xklc', 'kklxdm', 'xkkz_id', 'kch_id'))
            if 'jxb_ids' not in data and getattr(permit, 'browse_only', False) is True:
                # 浏览页按板块串行复用。监控查班和点击始终绑定独立的课程页。
                key = ('browse', getattr(permit, 'browse_id', None), *key[:-1])
            async with self._available:
                await self._available.wait_for(lambda: key not in self._busy and len(self._busy) < self.limit)
                self._busy.add(key)
            try:
                record_browser_timing('queue', queued)
                return await self._act(data, name, permit, key)
            finally:
                async with self._available:
                    self._busy.remove(key)
                    self._available.notify_all()
        finally:
            self._jobs.discard(job)

    def _disconnected(self):
        return ((self._browser is not None and not self._browser.is_connected())
                or (self._context is not None and self._context is self._closed_context))

    def _context_closed(self, context):
        if self._context is context:
            self._closed_context = context

    async def _ensure_open(self, prewarm=False, writing=False):
        async with self._opening:
            if self._closed or not self.session.logged_in:
                raise PageStop('session')
            if writing:
                if self._context is None or self._disconnected():
                    raise PageStop('missing_page')
                return
            if self._disconnected():
                await self._dispose()
                if self._closed or not self.session.logged_in:
                    raise PageStop('session')
            if self._context is None:
                check = getattr(self.session, 'browser_startup_check', None)
                if check:
                    state = check()
                    if not state['session_ready']:
                        raise PageStop('session')
                    if not state['playwright']:
                        raise PageStop('playwright')
                    if not state['edge']:
                        raise PageStop('page')
                await self._open()
                # 仅在预热先到时建一张空页，不导航，也不占用任何课程的写入页面。
                if prewarm and not self._closed and self.session.logged_in:
                    self._blank = await self._context.new_page()

    async def _dispose(self):
        self._blank = None
        self._pages.clear()
        browser, driver = self._browser, self._driver
        self._driver = self._browser = self._context = self._closed_context = None
        if browser:
            with suppress(Exception):
                await browser.close()
        if driver:
            with suppress(Exception):
                await driver.stop()

    async def _open(self):
        from playwright.async_api import async_playwright
        self._driver = await async_playwright().start()
        try:
            self._browser = await self._driver.chromium.launch(channel='msedge', headless=True)
            self._context = await self._browser.new_context(accept_downloads=False)
            self._context.on('close', self._context_closed)
            self._context.set_default_timeout(6000)
            # 只复用本次直连登录，在独立临时上下文中限定到校方 HTTPS 主机。
            await self._context.add_cookies([
                dict(name=c.name, value=c.value, url=BASE_URL + (c.path or '/'), secure=True)
                for c in self.session.sess.cookies if c.domain in _DIRECT_DOMAINS and not c.is_expired()
            ])
        except Exception:
            await self._dispose()
            raise

    async def _act(self, data, name, permit, key):
        writing = 'jxb_ids' in data
        committed = False
        clicked = None
        result = None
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
            await self._ensure_open(writing=writing)
            check()
            page = self._pages.pop(key, None)
            if page and page.is_closed():
                page = None
            fresh = page is None
            if fresh:
                if writing:
                    raise PageStop('missing_page')
                if len(self._pages.keys() | self._busy) > self.limit:
                    idle = min((k for k in self._pages if k not in self._busy), key=lambda k: k[0] != 'browse')
                    old = self._pages.pop(idle)
                    await old.close()
                check()
                page, self._blank = self._blank, None
                if page is None or page.is_closed():
                    context = self._context
                    page = await context.new_page()
                    if context is not self._context:
                        raise PageStop('page_closed')
            self._pages[key] = page
            if writing:
                check()
                await self._check_scope(page, data, writing=True)
                target = data['jxb_ids']
                if not re.fullmatch(r'[\w-]+', target):
                    raise PageStop('class_action')
                # 固定已校验的节点，避免页面重绘后 Locator 点击同名的另一个按钮。
                locator = page.locator(f'button[id="btn-xk-{target}"]:visible')
                try:
                    button = await locator.element_handle(timeout=1500)
                    if not button or not await button.is_visible():
                        raise PageStop('class_action')
                except Exception:
                    raise PageStop('missing_page' if page.is_closed() else 'class_action') from None
                # 同位置也可能是退选或加入购物车，必须核对实际动作及班课身份。
                action = await button.get_attribute('onclick') or ''
                ids = re.findall(r"""['"]([^'"]*)['"]""", action)
                if (not action.startswith('chooseCourseZzxk(') or
                        ids[:3] != [target, target, data['kch_id']] or not await button.is_enabled()):
                    raise PageStop('class_action')
                async with page.expect_response(lambda r: _matches(r, xk.XK_SELECT_CANDIDATES, data)) as receipt:
                    check()
                    if not permit(True):
                        raise PageStop('cancelled')
                    committed = True
                    if getattr(permit, 'detected_at', None) is not None:
                        record_browser_timing('detect_click', permit.detected_at)
                    clicked = time.monotonic()
                    await button.click(timeout=1500)
                result = await _response(await receipt.value)
                return result
            if self._closed or not self.session.logged_in:
                raise PageStop('session')
            if not fresh:
                check()
            if not permit(True):
                if fresh:
                    self._pages.pop(key)
                    await page.close()
                raise PageStop('cancelled')
            started = time.monotonic()
            try:
                result = await self._read(page, data, name, fresh, check)
                return result
            finally:
                record_browser_timing('classes', started, 'ok' if result and not result[1] else 'error')
        except PageStop as e:
            return None, str(e), 0
        except ImportError:
            return None, 'playwright', 0
        except Exception as exc:
            # 不把含网址、页面内容或会话信息的驱动异常传到状态和日志。
            if committed:
                return None, 'network', 0
            if self._disconnected() or (page is not None and page.is_closed()):
                return None, 'missing_page' if writing else 'page_closed', 0
            if page is not None and page.url != 'about:blank' and (
                    not page.url.startswith(BASE_URL + '/') or urlsplit(page.url).path != xk.XK_INDEX):
                return None, 'session', 0
            if type(exc).__name__ == 'TimeoutError' or isinstance(exc, asyncio.TimeoutError):
                return None, 'page_timeout', 0
            return None, 'page', 0

        finally:
            # 失效页以及已点击过的页面不能再用于下一轮，尤其是退选后重选。
            if page is not None and self._pages.get(key) is page and (writing or not result or result[1]):
                self._pages.pop(key)
                with suppress(Exception):
                    await page.close()
            if clicked is not None:
                record_browser_timing('receipt', clicked, 'ok' if result and not result[1] else 'error')

    @staticmethod
    async def _check_scope(page, data, writing=False):
        for field in ('xkxnm', 'xkxqm', 'xklc', 'kklxdm', 'xkkz_id'):
            if not data[field] or await page.locator('#' + field).input_value() != data[field]:
                raise PageStop('scope')
        if writing and await page.locator('#isinxksj').input_value() != '1':
            raise PageStop('not_open')

    async def _read(self, page, data, name, fresh, check):
        cid = data['kch_id']
        if not re.fullmatch(r'[\w-]+', cid):
            raise PageStop('page')
        header = page.locator(f'.kc_head:visible:has(input[name=kch_id][value="{cid}"])')
        # 官网会自动展开第一行。只取本轮页面动作的回执，不能再点一次把它收起。
        replies = []
        received = asyncio.Event()
        processed = 0
        started = set()
        listening = False

        def on_request(request):
            if urlsplit(request.url).path == xk.XK_CLASSES:
                started.add(request)

        def wake_on_close(*_):
            received.set()

        def observe(response):
            if response.url.startswith(BASE_URL + '/'):
                path = urlsplit(response.url).path
                if path in (xk.XK_INDEX, xk.XK_HEAD, xk.XK_DISPLAY, xk.XK_CLASSES):
                    replies.append(response)
                    received.set()

        async def current():
            nonlocal processed
            while processed < len(replies):
                response = replies[processed]
                processed += 1
                if response.status >= 300:
                    return await _response(response)
                path = urlsplit(response.url).path
                text = await response.text()
                if path in (xk.XK_CLASSES, xk.XK_DISPLAY) and text.strip() in ('0', '"0"'):
                    raise PageStop('verification')
                if xk.CourseManager._looks_logged_out(text):
                    raise PageStop('session')
                if (path == xk.XK_CLASSES and (fresh or response.request in started)
                        and _matches(response, (xk.XK_CLASSES,), data)):
                    return text, '', 0
            return None

        page.on('response', observe)
        page.on('close', wake_on_close)
        try:
            if fresh:
                await page.goto(BASE_URL + xk._xk_url(xk.XK_INDEX) + '&layout=default', wait_until='domcontentloaded')
                check()
                tabs = page.locator('a[role="tab"]:visible')
                await tabs.first.wait_for()
                tab = None
                for t in await tabs.all():
                    action = await t.get_attribute('onclick') or ''
                    if re.findall(r"""['"]([^'"]*)['"]""", action)[:2] == [data['kklxdm'], data['xkkz_id']]:
                        tab = t
                        break
                if tab is None:
                    raise PageStop('block')
                await page.locator('#kklxdm').wait_for(state='attached')
                if await page.locator('#kklxdm').input_value() != data['kklxdm']:
                    # 等官网初始页签就绪并遵守切换间隔。
                    await page.wait_for_timeout(1500)
                    check()
                    if result := await current():
                        return result
                    async with page.expect_response(lambda r: _matches(r, (xk.XK_DISPLAY,), data)):
                        await tab.click()
                    if result := await current():
                        return result
            await self._check_scope(page, data)
            check()
            if result := await current():
                return result
            if not fresh or not await header.count():
                # 已展开的教学班会被官网缓存，必须用页面的查询控件取新结果。
                search = page.locator('input[name="searchInput"]:visible')
                await search.fill(name or cid)
                check()
                query = page.locator('button:visible,a:visible').filter(has_text=re.compile(r'^\s*查询\s*$'))
                if not fresh:
                    # 同板块切课时，不把前一次查询迟到的同课响应当成本次新结果。
                    page.on('request', on_request)
                    listening = True
                async with page.expect_response(lambda r: _matches(r, (xk.XK_DISPLAY,), data)):
                    if await query.count() == 1:
                        await query.click()
                    else:
                        await search.press('Enter')
                if result := await current():
                    return result
            await header.wait_for()
            check()
            if result := await current():
                return result
            if await header.locator('[name="czzt"]').input_value() == '0':
                if result := await current():
                    return result
                check()
                await header.locator('.expand_close').click()
            # 复用动作前已注册的监听器，避免检查缓存与开始等待之间丢回执。
            async def wait_for_classes():
                while True:
                    received.clear()
                    if result := await current():
                        return result
                    if page.is_closed():
                        raise PageStop('page_closed')
                    await received.wait()
            return await asyncio.wait_for(wait_for_classes(), timeout=6)
        except Exception:
            # 页面没有生成预期控件时，优先保留已收到的验证、限流或登录错误。
            if result := await current():
                if result[1]:
                    return result
            raise
        finally:
            page.remove_listener('response', observe)
            page.remove_listener('close', wake_on_close)
            if listening:
                page.remove_listener('request', on_request)


def _matches(response, paths, data):
    if not response.url.startswith(BASE_URL + '/') or urlsplit(response.url).path not in paths:
        return False
    form = parse_qs(response.request.post_data or '')
    keys = ('kklxdm',) if xk.XK_DISPLAY in paths else ('kch_id',)
    if 'jxb_ids' in data:
        keys += ('jxb_ids',)
    return all(form.get(k) == [data[k]] for k in keys) and all(
        k not in form or form[k] == [data[k]] for k in ('xkxnm', 'xkxqm', 'kklxdm', 'xkkz_id', 'xklc'))


async def _response(response):
    if response.status in (429, 503):
        return None, 'throttle', xk._retry_after(response.headers.get('retry-after'))
    if response.status in (401, 403) or 300 <= response.status < 400:
        return None, 'verification' if response.status == 403 else 'session', 0
    if response.status != 200:
        return None, 'network', 0
    return await response.text(), '', 0
