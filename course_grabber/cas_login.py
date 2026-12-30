"""直连统一身份认证 CAS 登录（本校 ca.hzcu.edu.cn）。

链路：ijw/sso/ddlogin -> ca.hzcu.edu.cn/cas/login (AES-128-ECB 密码)
      -> ticket 回调 -> 教务 JSESSIONID。零新第三方依赖。
"""
import re
from urllib.parse import urljoin, urlsplit
if __package__:
    from ._aes_ecb import aes_ecb_pkcs7_b64
else:
    from _aes_ecb import aes_ecb_pkcs7_b64

IJW_BASE = 'https://ijw.hzcu.edu.cn'
SSO_PATH = '/sso/ddlogin'
AES_KEY = b'c6dda3852e2d4be2'


def _cas_error(html):
    for pat in (r'<div[^>]*class="[^"]*errors?[^"]*"[^>]*>(.*?)</div>',
                r'<span[^>]*id="[^"]*error[^"]*"[^>]*>(.*?)</span>',
                r'<p[^>]*class="[^"]*error[^"]*"[^>]*>(.*?)</p>'):
        for m in re.finditer(pat, html, re.S | re.I):
            txt = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', m.group(1))).strip()
            if not txt:
                continue
            if 'cannot be determined to be authentic' in txt.lower():
                return '统一身份认证提示：学号或密码不正确'
            if '验证码' in txt or '锁定' in txt:
                return '请先在数字门户完成验证或检查账号状态'
            if '用户名或密码' in txt or '密码错误' in txt:
                return '统一身份认证提示：学号或密码不正确'
    return ''


def _portal_url(url):
    parsed = urlsplit(url)
    return (parsed.scheme == 'https' and parsed.netloc == 'ca.hzcu.edu.cn'
            and parsed.path.split(';')[0] == '/cas/login')


def login_cas(sess, username, password):
    """在给定 requests.Session 上完成 CAS 登录。返回 (ok, message, final_url)。"""
    sess.trust_env = False
    sess.proxies = {'http': None, 'https': None}
    try:
        r = sess.get(IJW_BASE + SSO_PATH, allow_redirects=False, timeout=15)
        location = r.headers.get('Location', '')
        if r.status_code not in (301, 302, 303, 307, 308) or 'cas/login' not in location:
            return False, '教务单点入口未跳转 CAS（HTTP %s）' % r.status_code, r.url
        cas_url = urljoin(IJW_BASE, location)
        if not _portal_url(cas_url):
            return False, '统一身份认证入口异常', ''
        page = sess.get(cas_url, timeout=15, allow_redirects=False)
        if page.status_code != 200 or '统一身份认证' not in page.text:
            return False, '无法打开统一身份认证登录页（HTTP %s）' % page.status_code, page.url
        fm = re.search(r'<form[^>]*id="fm1"[^>]*action="([^"]+)"', page.text, re.I)
        if not fm:
            return False, '统一身份认证登录表单已变更，无法解析', page.url
        action = urljoin(cas_url, fm.group(1).replace('&amp;', '&'))
        if not _portal_url(action):
            return False, '统一身份认证表单地址异常', ''
        lt = re.search(r'<input[^>]*name="lt"[^>]*value="([^"]*)"', page.text, re.I)
        exe = re.search(r'<input[^>]*name="execution"[^>]*value="([^"]*)"', page.text, re.I)
        enc = aes_ecb_pkcs7_b64(password, AES_KEY)
        data = {
            'username': username,
            'password': enc,
            'authType': '0',
            'lt': lt.group(1) if lt else '',
            'execution': exe.group(1) if exe else 'e1s1',
            '_eventId': 'submit',
            'validTime': '5',
        }
        resp = sess.post(action, data=data, allow_redirects=False,
                         headers={'Referer': cas_url}, timeout=20)
        if resp.status_code not in (301, 302, 303, 307, 308):
            return False, _cas_error(resp.text) or ('统一身份认证拒绝登录（HTTP %s）' % resp.status_code), resp.url
        dest = resp.headers.get('Location', '')
        if 'ticket=' not in dest:
            return False, '统一身份认证未返回 ticket（可能密码错误或需验证码）', resp.url
        url = urljoin(cas_url, dest)
        for _ in range(6):
            if not url.startswith(IJW_BASE + '/'):
                return False, '教务回调地址异常', ''
            final = sess.get(url, timeout=20, allow_redirects=False)
            if not final.is_redirect:
                break
            url = urljoin(url, final.headers['Location'])
        has_jw = any(c.domain.lstrip('.') == 'ijw.hzcu.edu.cn' and c.name == 'JSESSIONID'
                     for c in sess.cookies)
        if not has_jw or final.status_code != 200 or 'login_slogin' in final.url or 'login_slogin' in final.text:
            return False, '已通过统一身份认证但未建立教务会话，请在官网核实', final.url
        return True, '统一身份认证登录成功', final.url
    except Exception:
        return False, '统一身份认证未完成，请检查校园网连接后重试', ''
