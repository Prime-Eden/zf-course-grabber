"""本人考试与成绩只读查询，不缓存查询结果。"""

import json
import re

import requests

from auth import QueryError, _message_signal


_QUERIES = {
    'exams': (
        '/kwgl/kscx_cxXsksxxIndex.html?doType=query',
        {'zd_fzdm': 'N358105-xs', 'gnmkdm': 'N358105'},
        ('kcmc', 'ksmc', 'kssj', 'ksrq', 'cdmc', 'ksdd', 'cdxqmc', 'zwh',
         'khfs', 'kkxy', 'xf', 'cxbj', 'bz'),
    ),
    'scores': (
        '/cjcx/cjcx_cxDgXscj.html?doType=query',
        {'gnmkdm': 'N305005'},
        ('kcmc', 'cj', 'bfzcj', 'yscj', 'xf', 'jd', 'kcxzmc', 'kclbmc',
         'jsxm', 'jgmc', 'khfsmc', 'khfs', 'bz'),
    ),
}
_PAGE_SIZE = 100
_MAX_PAGES = 20


def query_academic(session, kind, xnm, xqm):
    year, semester = str(xnm or '').strip(), str(xqm or '').strip()
    semester = {'1': '3', '2': '12'}.get(semester, semester)
    if not re.fullmatch(r'[0-9]{4}', year) or semester not in ('3', '12'):
        raise QueryError('请选择学年和学期', code='invalid_term')
    if getattr(session, 'logged_in', False) is not True:
        raise QueryError('请先登录本人账号', code='session')
    path, extra, fields = _QUERIES[kind]
    result, previous = [], None
    for page in range(1, _MAX_PAGES + 1):
        try:
            payload = session._req(path, method='POST',
                data=dict(extra, xnm=year, xqm=semester, page=str(page), rows=str(_PAGE_SIZE)))
        except requests.HTTPError as error:
            status = getattr(error.response, 'status_code', None)
            if status == 401:
                raise QueryError('登录已失效，请重新登录', code='session') from None
            if status == 403:
                raise QueryError('当前账号无权访问此查询', code='denied') from None
            raise QueryError('教务查询暂时不可用，请稍后重试', code='network') from None
        except requests.RequestException:
            raise QueryError('教务查询超时或网络不可用，请稍后重试', code='network') from None
        signal = _message_signal(payload)
        if signal == 'session':
            raise QueryError('登录已失效，请重新登录', code='session')
        if signal in ('busy', 'frequent'):
            raise QueryError('教务查询繁忙，请稍后重试', code='busy')
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                raise QueryError('查询响应格式异常，请稍后重试', code='invalid_response') from None
        if not isinstance(payload, dict) or not isinstance(payload.get('items'), list):
            raise QueryError('查询响应缺少有效列表，请稍后重试', code='invalid_response')
        items = payload['items']
        if any(not isinstance(item, dict) for item in items):
            raise QueryError('查询条目格式异常，请稍后重试', code='invalid_response')
        cleaned = [{key: item[key] for key in fields
                    if key in item and type(item[key]) in (str, int, float, bool, type(None))}
                   for item in items]
        if any(not item for item in cleaned):
            raise QueryError('查询条目缺少有效字段，请稍后重试', code='invalid_response')
        if cleaned and cleaned == previous:
            raise QueryError('查询分页未前进，请稍后重试', code='incomplete')
        result.extend(cleaned)
        if len(items) < _PAGE_SIZE:
            return {'term': {'xnm': year, 'xqm': semester}, kind: result}
        previous = cleaned
    raise QueryError('查询达到分页上限，结果未完整，请稍后重试', code='incomplete')
