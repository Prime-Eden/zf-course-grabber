from flask import Flask, render_template, request, jsonify, session as fs
from auth import JW_Session, ScheduleError, QueryError
from academic_queries import query_academic
from schedule_recommendation import recommend_schedule, RecommendationError
from time import perf_counter
from courses import CourseManager, MONITOR_MIN_INTERVAL
from browser_selection import BrowserSelection
from course_catalog import supplement_selected
import os, secrets, threading
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

def parse_ics(path):
    with open(path, encoding='utf-8') as f:
        text = f.read()
    events = re.findall(r'BEGIN:VEVENT(.*?)END:VEVENT', text, re.S)
    out = []
    weekdays = ['一', '二', '三', '四', '五', '六', '日']
    for e in events:
        sm = re.search(r'SUMMARY:([^\r\n]+)', e)
        dt = re.search(r'DTSTART;TZID=Asia/Shanghai:(\d{8})T(\d{6})', e)
        un = re.search(r'UNTIL=(\d{8})T\d{6}Z', e)
        if not sm or not dt:
            continue
        start = datetime.strptime(dt.group(1) + dt.group(2), '%Y%m%d%H%M%S')
        end = datetime.strptime(un.group(1), '%Y%m%d') if un else start
        weeks = round((end - start).days / 7) + 1 if un else 1
        loc = re.search(r'LOCATION:([^\r\n]+)', e)
        locs = loc.group(1).strip().split() if loc else []
        place = locs[0] if locs else ''
        teacher = ' '.join(locs[1:]) if len(locs) > 1 else ''
        desc = re.search(r'DESCRIPTION:([^\r\n]+)', e)
        period = ''
        if desc:
            m = re.search(r'第\s*(\d+)\s*[-–]\s*(\d+)\s*节', desc.group(1))
            if m:
                period = m.group(1) + '-' + m.group(2) + '节'
        out.append({
            'name': sm.group(1).strip(),
            'day': weekdays[start.weekday()],
            'period': period,
            'weeks': str(weeks) + '周',
            'start': start.strftime('%m-%d'),
            'end': end.strftime('%m-%d'),
            'location': place,
            'teacher': teacher,
        })
    return out

app = Flask(__name__)
LOCAL_CATALOG = Path(app.root_path).parent / 'local' / 'exports' / 'preselect_catalog.json'


def _load_secret():
    """密钥落盘复用：否则每次重启 Flask session 失效，用户被迫重新登录。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.flask_secret')
    try:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                key = f.read().strip()
            if key:
                return key
        key = secrets.token_hex(32)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(key)
        return key
    except Exception:
        # ponytail: 无法落盘时退化为内存密钥，功能可用但重启会掉线
        return secrets.token_hex(32)


app.secret_key = _load_secret()

sessions = {}
_login_lock = threading.Lock()
_login_in_progress = False

def _uid():
    sid = fs.get('uid')
    if not sid:
        sid = secrets.token_hex(16)
        fs['uid'] = sid
    return sid

def _cm():
    sid = _uid()
    if sid in sessions:
        return sessions[sid]
    return None, None

def _install_manager(jw):
    manager = CourseManager(jw)
    manager.browser = BrowserSelection(jw, manager.max_tasks)
    with _login_lock:
        old_jw, previous = _cm()
        if previous:
            previous.close()
            if old_jw is not jw:
                old_jw.stop_heartbeat()
        sessions[_uid()] = (jw, manager)


def _heartbeat_status(jw):
    if getattr(jw, 'logged_in', True) is False:
        return dict(ok=False, logged_in=False, heartbeat=False,
                    error_kind='session', message='会话已过期，请重新登录')
    return dict(logged_in=True, heartbeat=getattr(jw, '_heartbeat_running', False))


def _selection_context(cm, data):
    context = cm._read_context()
    if 'browse_id' in data and data['browse_id'] != context['browse_id']:
        raise ValueError('登录、学期或选课轮次已变化，请同步课程列表')
    if data.get('generation') is not None and str(data['generation']) != str(context['generation']):
        raise ValueError('选课上下文已刷新，请重新查询后操作')
    if data.get('xnm') or data.get('xqm'):
        term = cm._selection_key(data.get('xnm'), data.get('xqm'), '')[:2]
        if term != context['term']:
            raise ValueError('目标学期已变化，请重新查询后操作')
    return context

@app.route('/')
def index():
    # 公开版才显示自愿赞赏弹窗；本地放 .no_sponsor 即关闭，删掉 sponsor.js 可完全移除
    sponsor_enabled = (
        os.path.isfile(os.path.join(app.static_folder, 'sponsor_qr.png'))
        and not os.path.isfile(os.path.join(app.root_path, '.no_sponsor'))
    )
    return render_template('index.html', sponsor_enabled=sponsor_enabled)


def _public_catalog(data):
    """旧文件只有班数。新文件允许班号、班名，禁止把内部缓存字段带进分享文件。"""
    rows = data.get('rows') if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows or data.get('total') != len(rows):
        raise ValueError('本地预选目录不完整')
    result = dict(total=len(rows), rows=[])
    if 'term' in data:
        if not re.fullmatch(r'\d{4}-(3|12)', str(data['term'])):
            raise ValueError('目录学期无效')
        result.update(version=2, term=data['term'])
    fields = ('course_id', 'name', 'block', 'block_name', 'course_codes', 'group')
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or not all(isinstance(row.get(k, ''), str) for k in fields)
                or not all(row.get(k, '').strip() for k in ('course_id', 'name', 'block'))
                or type(row.get('class_count')) is not int or row['class_count'] < 0
                or (row['block'], row['course_id']) in seen):
            raise ValueError('本地预选目录格式错误')
        seen.add((row['block'], row['course_id']))
        item = {k: row.get(k, '') for k in (*fields, 'class_count')}
        if 'classes' in row:
            classes = row['classes']
            if (not isinstance(classes, list) or len(classes) != item['class_count']
                    or any(not isinstance(c, dict) or not isinstance(c.get('jxb_id'), str)
                           or not c['jxb_id'].strip() or not isinstance(c.get('class_name'), str)
                           for c in classes)
                    or len({c['jxb_id'] for c in classes}) != len(classes)):
                raise ValueError('目录教学班信息不完整')
            item['classes'] = [
                {k: c[k] for k in ('jxb_id', 'class_name', 'teacher', 'time')
                 if isinstance(c.get(k), str)} for c in classes
            ]
        result['rows'].append(item)
    return result


@app.route('/api/local-catalog', methods=['GET', 'POST'])
def local_catalog():
    if request.remote_addr not in ('127.0.0.1', '::1'):
        return jsonify(error='仅允许本机访问'), 403
    folder = LOCAL_CATALOG.parent
    try:
        if request.method == 'POST':
            jw, cm = _cm()
            if not jw or not cm or not jw.logged_in:
                return jsonify(error='请先登录'), 401
            if not request.is_json:
                return jsonify(error='请从课程库保存目录'), 400
            data = _public_catalog(cm.snapshot_catalog())
            if _cm()[1] is not cm:
                return jsonify(error='账号已切换，请重新同步'), 409
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / ('courses-' + data['term'] + '.json')
            # The course list lacks meeting details. Retain only exact same-term class matches.
            if path.is_file():
                prior = _public_catalog(json.loads(path.read_text(encoding='utf-8-sig')))
                if prior.get('term') == data['term']:
                    details = {(row['block'], row['course_id'], c['jxb_id']): c
                               for row in prior['rows'] for c in row.get('classes', [])}
                    for row in data['rows']:
                        for c in row.get('classes', []):
                            old = details.get((row['block'], row['course_id'], c['jxb_id']), {})
                            c.update({k: old[k] for k in ('teacher', 'time') if old.get(k) and not c.get(k)})
            tmp = path.with_suffix('.' + secrets.token_hex(6) + '.tmp')
            try:
                tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
        else:
            # 无需登录。只枚举应用保存的学期文件，不接受用户传入的路径。
            saved = {p.stem[8:]: p for p in folder.glob('courses-*.json')
                     if re.fullmatch(r'courses-\d{4}-(3|12)', p.stem)}
            if LOCAL_CATALOG.is_file():
                saved['legacy'] = LOCAL_CATALOG
            if not saved:
                raise FileNotFoundError
            terms = sorted(saved, key=lambda k: saved[k].stat().st_mtime_ns, reverse=True)
            key = request.args.get('term', terms[0])
            if key not in saved:
                raise FileNotFoundError
            data = _public_catalog(json.loads(saved[key].read_text(encoding='utf-8-sig')))
            if key != 'legacy' and data.get('term') != key:
                raise ValueError('目录学期与文件名不符')
            data.update(available=terms, current=key)
    except FileNotFoundError:
        return jsonify(error='没有本地预选目录，请选择目录文件'), 404
    except (OSError, json.JSONDecodeError):
        return jsonify(error='本地目录读写失败，请检查文件'), 422
    except ValueError as exc:
        return jsonify(error=str(exc)), 422
    response = jsonify(data)
    response.cache_control.no_store = True
    return response


@app.route('/api/login', methods=['POST'], defaults={'portal': False})
@app.route('/api/login/cas', methods=['POST'], defaults={'portal': True})
def api_login(portal=False):
    global _login_in_progress
    d = request.json or {}
    if not d.get('username') or not d.get('password'):
        return jsonify(ok=False, error='请输入学号和数字门户密码' if portal else '请输入学号和教务密码')
    with _login_lock:
        if _login_in_progress:
            return jsonify(ok=False, error='登录请求正在处理，请稍候')
        _login_in_progress = True
    try:
        jw = JW_Session()
        login = jw.login_by_cas if portal else jw.login_by_requests
        if not login(d['username'], d['password']):
            return jsonify(ok=False, error=jw._login_error or '未能登录教务系统，请稍后再试')
        _install_manager(jw)
        return jsonify({'ok': True})
    except Exception:
        return jsonify(ok=False, error='本地登录服务异常，请检查服务状态')
    finally:
        with _login_lock:
            _login_in_progress = False

@app.route('/api/login/restore', methods=['POST'])
def api_login_restore():
    """从 session.json 复用 cookie 免密恢复会话。

    2026-09-11 选课高峰实测：Flask 重启后内存会话清空（前端掉登录页），
    而 session.json 的磁盘 cookie 仍然有效；且登录页有「输错5次出验证码」
    控制（yzcskz=5），此时反复重登既可能失败又会累计错误次数。
    前端 boot() 掉登录页前先调这里，成功则直接进主界面。
    """
    jw = JW_Session()
    if not jw.restore_from_session_file():
        return jsonify(ok=False, error=jw._login_error)
    _install_manager(jw)
    return jsonify({'ok': True, 'username': jw.username})

@app.route('/api/health', methods=['GET'])
def api_health():
    """会话 + 选课状态体检。

    前端在启动、每次切页、以及任何请求失败时调用，用来**准确区分**
    「登录失效」/「选课未开放」/「教务限流」/「网络不通」，
    而不是一律弹「session 已过期」误导用户反复重登。
    force=1 时强制重新拉取（含刷新 rwlx/xklc 轮次码）。
    """
    jw, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'logged_in': False,
                        'error_kind': 'session',
                        'message': '尚未登录'})
    status = _heartbeat_status(jw)
    if not status['logged_in']:
        return jsonify(status)
    force = request.args.get('force', '1') != '0'
    try:
        return jsonify(cm.health(force=force))
    except Exception as e:
        return jsonify({'ok': False, 'logged_in': False,
                        'error_kind': 'network', 'message': str(e)})


@app.route('/api/logout', methods=['POST'])
def api_logout():
    jw, cm = _cm()
    if jw:
        cm.close()
        jw.logout()
        sessions.pop(_uid(), None)
    return jsonify({'ok': True})

@app.route('/api/categories', methods=['GET'])
def api_categories():
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    cats = cm.get_categories()
    # 非选课期时 categories 为空，附状态让前端区分"没开放"与"接口异常"
    return jsonify({
        'ok': True,
        'categories': cats,
        'selection': {
            'open': cm.selection_open,
            'state': cm.selection_state,
            'message': cm.selection_message,
        },
    })

@app.route('/api/selected', methods=['POST'])
def api_selected():
    jw, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    d = request.json or {}
    try:
        # 学期以 manager 为准，消除各处硬编码默认值不一致
        result = cm.get_selected_courses(d.get('xnm'), d.get('xqm'))
        if d.get('include_personal') is True and result.get('courses') and not result.get('error'):
            term = result['term']
            try:
                personal = jw.get_schedule(term['xnm'], term['xqm'])
                if personal['term'] != term:
                    return jsonify(ok=False, error='个人课表学期变化，请重新同步')
                result['supplements'] = supplement_selected(result['courses'], personal['courses'])
            except ScheduleError:
                result['supplement_error'] = '个人课表核对失败，实验时段可能不完整'
            if _cm()[1] is not cm or not jw.logged_in or cm._term_info()['browse_id'] != result['browse_id']:
                return jsonify(ok=False, error='登录或选课轮次已变化，请刷新状态')
        return jsonify({'ok': True, **result})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})

@app.route('/api/selection/term', methods=['POST'])
def api_selection_term():
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    d = request.get_json(silent=True) or {}
    ok, message = cm.confirm_term(d.get('xnm'), d.get('xqm'), d.get('generation'))
    return jsonify({'ok': ok, 'message': message, 'term': cm.get_status()['term']})

@app.route('/api/search', methods=['POST'])
def api_search():
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    d = request.json or {}
    # distinct 默认 True：接口返回的是教学班列表（59 条 = 10 门课），
    # 不去重前端会出现大量重复行（大学物理实验 28 个班）。
    # enrich 默认 True：教师/时间/地点/余量只在班级列表接口，需逐门补；
    # 前端可传 enrich=False 换取更快返回（仅课程名/学分）。
    # 分页为自研（教务不回真实总数，见 courses.search_courses）：
    # page/page_size 本地切片，refresh=1 跳过块缓存强制刷新。
    try:
        result = cm.search_courses(
            keyword=d.get('keyword', ''),
            category_kklxdm=d.get('kklxdm', ''),
            page=d.get('page', 1),
            # ⚠️ 不能用 `or None`：page_size=0（一次取全交给前端本地翻页）会被 0 吞成
            # None 从而退化为默认分页 —— 2026-09-14 实测踩过这个坑
            page_size=(d['page_size'] if d.get('page_size') is not None else None),
            refresh=bool(d.get('refresh', False)),
            distinct=bool(d.get('distinct', True)),
            enrich=bool(d.get('enrich', True)),
        )
        # 只启动本地空浏览器，用户展开课程前不访问选课页。
        if result.get('courses') and not (result.get('from_disk') or result.get('error')) and cm.browser:
            cm.browser.warm_up()
        return jsonify({'ok': True, **result})
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)})

@app.route('/api/course/<cid>', methods=['GET'])
def api_course_detail(cid):
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    try:
        context = _selection_context(cm, request.args)
        generation = context['generation']
        kk = request.args.get('kklxdm')
        if not cm._context_current(context):
            return jsonify(ok=False, generation=generation, error='选课上下文已失效，请刷新入口')
        if kk and not any(cat['kklxdm'] == kk for cat in context['categories']):
            return jsonify(ok=False, generation=generation, error='当前选课入口没有该板块')
        detail = cm.get_course_detail(cid, kklxdm=kk, context=context)
        # 拒绝访问会使服务端代次递增，仍按请求代次把原提示返回给对应页面。
        return jsonify(ok=not detail.get('error'), generation=generation, browse_id=context['browse_id'], **detail)
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)})

@app.route('/api/courses/enrich', methods=['POST'])
def api_courses_enrich():
    """按课程号批量补齐班级信息（教师/时间/地点/余量）。

    供前端按需懒加载：搜索结果先出课程名，用户展开或点「查看班级」时再补。
    """
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    d = request.json or {}
    ids = d.get('course_ids') or []
    if not isinstance(ids, list):
        return jsonify({'ok': False, 'error': 'course_ids must be a list'})
    try:
        context = _selection_context(cm, d)
        return jsonify({'ok': True,
                        'generation': context['generation'],
                        'detail': cm.enrich_courses(
                            ids,
                            max_courses=d.get('max_courses'),
                            # 前端传 {course_id: kklxdm}：非默认板块（如通识课 10）
                            # 必须带自己的板块码，否则查不到班级 → 「余量待查」
                            kklxdm_map=d.get('kklxdm_map') or None, context=context)})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})

@app.route('/api/cache/export', methods=['GET'])
def api_cache_export():
    """导出选课列表缓存（前端下载为本地 JSON 留档，可换机/换浏览器导入）。"""
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    import time as _t
    import course_cache
    try:
        xnm, xqm = cm._read_context()['term']
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)})
    blocks = course_cache.raw_dump(xnm, xqm)
    return jsonify({
        'ok': True,
        'version': 1,
        'term': '%s-%s' % (xnm, xqm),
        'exported_at': _t.strftime('%Y-%m-%d %H:%M:%S'),
        'count': sum(len(v.get('rows') or []) for v in blocks.values()),
        'blocks': blocks,
    })

@app.route('/api/cache/import', methods=['POST'])
def api_cache_import():
    """导入缓存并合并（同一板块取 ts 较新者，旧数据不覆盖新数据）。"""
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    import course_cache
    d = request.get_json(silent=True) or {}
    blocks = d.get('blocks') if isinstance(d, dict) else None
    if not isinstance(blocks, dict) or not blocks:
        return jsonify({'ok': False, 'error': '文件格式不正确（缺少 blocks）'})
    n = course_cache.merge_dump(blocks)
    cm.clear_block_cache()      # 让内存块缓存失效，下次搜索立刻用上导入的数据
    return jsonify({'ok': True, 'merged': n, 'term': d.get('term'),
                    'count': d.get('count')})

@app.route('/api/tasks', methods=['GET'])
def api_tasks():
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'tasks': []})
    snapshot = cm.get_status()
    watch = snapshot.get('watch')
    if watch is not None:
        from watch_policy import DEFAULT_FOCUS_AFTER_SECONDS
        watch = dict(watch, focus_after_seconds=DEFAULT_FOCUS_AFTER_SECONDS)
    return jsonify(ok=True, tasks=snapshot['tasks'], monitoring=snapshot['status'] == 'running',
                   term=snapshot['term'], owner=_plan_owner(cm), watch=watch)


def _plan_owner(cm):
    name = getattr(cm.session, 'username', None)
    return hashlib.sha256(name.encode()).hexdigest() if name else None


def _task_interval(data):
    try:
        interval = float(data.get('interval', MONITOR_MIN_INTERVAL))
    except (TypeError, ValueError, OverflowError):
        raise ValueError('监控间隔无效') from None
    if isinstance(data.get('interval'), bool) or not MONITOR_MIN_INTERVAL <= interval <= threading.TIMEOUT_MAX:
        raise ValueError(f'监控间隔至少 {MONITOR_MIN_INTERVAL:g} 秒')
    return interval


def _plan_item(data):
    if not isinstance(data, dict):
        raise ValueError('课程格式错误')
    item = {k: data.get(k, '') for k in ('course_id', 'course_name', 'kklxdm', 'target_jxb_id')}
    if not all(isinstance(v, str) and v == v.strip() for v in item.values()) or not item['course_id']:
        raise ValueError('请核对课程和班级编号')
    item['interval'] = _task_interval(data)
    item['group_id'] = data.get('group_id', '')
    item['group_limit'] = data.get('group_limit', 0)
    mode = data.get('mode', 'single' if item['target_jxb_id'] else None)
    if mode == 'ordered' and not item['target_jxb_id']:
        choices = data.get('choices')
        if CourseManager.valid_choices(choices):
            return dict(item, choices=choices)
    if 'choices' not in data and ((mode == 'single' and item['target_jxb_id'])
                                  or (mode == 'any' and not item['target_jxb_id'])):
        return item
    raise ValueError('请指定单班、按顺序勾选备选班，或明确选择不限班')


@app.route('/api/tasks/prepare', methods=['POST'])
def api_prepare_plan():
    jw, cm = _cm()
    d = request.get_json(silent=True)
    if not cm or not jw.logged_in or not isinstance(d, dict) or not d.get('owner') or d['owner'] != _plan_owner(cm):
        return jsonify(ok=False, message='请登录并核对当前账号')
    term = cm._evidence_term({'xkxnm': d.get('xnm'), 'xkxqm': d.get('xqm')})
    if not term or not isinstance(d.get('items'), list):
        return jsonify(ok=False, message='请选择带学期的课程目录')
    try:
        items = [_plan_item(item) for item in d['items']]
        ok, message = cm.prepare_plan(term, items, d.get('task_ids'))
    except ValueError as exc:
        return jsonify(ok=False, message=str(exc))
    return jsonify(ok=ok, message=message)


@app.route('/api/tasks/restore', methods=['POST'])
def api_restore_plan():
    _, cm = _cm()
    if not cm:
        return jsonify(ok=False, message='请先登录')
    d = request.get_json(silent=True)
    if (not isinstance(d, dict) or not d.get('owner') or d['owner'] != _plan_owner(cm)
            or not d.get('xnm') or not d.get('xqm') or not isinstance(d.get('items'), list)):
        return jsonify(ok=False, message='计划用户或学期不匹配')
    try:
        items = [_plan_item(item) for item in d['items']]
        context = _selection_context(cm, d)
        ok, msg = cm.restore_plan(context, items)
    except ValueError as exc:
        return jsonify(ok=False, message=str(exc))
    return jsonify(ok=ok, message=msg)


@app.route('/api/tasks/add', methods=['POST'])
def api_task_add():
    _, cm = _cm()
    if not cm:
        return jsonify(ok=False, error='Not logged in')
    d = request.json
    try:
        item = _plan_item(d)
        context = _selection_context(cm, d)
        ok, msg = cm.add_course(**item, xnm=context['term'][0], xqm=context['term'][1])
    except (ValueError, TypeError, OverflowError) as exc:
        return jsonify(ok=False, message=str(exc))
    return jsonify(ok=ok, message=msg)

@app.route('/api/tasks/interval', methods=['POST'])
def api_task_interval():
    _, cm = _cm()
    if not cm:
        return jsonify(ok=False, error='请重新登录')
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get('course_id'), str) or 'interval' not in data:
        return jsonify(ok=False, error='请指定课程及监控间隔')
    try:
        cm.set_task_interval(data['course_id'], data.get('task_id'), _task_interval(data))
        return jsonify(ok=True)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc))


@app.route('/api/tasks/remove', methods=['POST'])
def api_task_remove():
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    cm.remove_course(request.json['course_id'])
    return jsonify({'ok': True})

@app.route('/api/course/select', methods=['POST'])
def api_course_select():
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    d = request.json or {}
    course_id = d.get('course_id')
    jxb_id = d.get('jxb_id')
    if not course_id or not jxb_id:
        return jsonify({'ok': False, 'error': 'Missing course_id or jxb_id'})
    cm._init_selection()
    try:
        context = _selection_context(cm, d)
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)})
    # kklxdm 影响两件事：班级列表按板块鉴权、提交时 xkkz_id 必须与它配对。
    # 不传会让非 01 板块的课程查不到班级 / 提交被拒（B4，2026-09-11 实测）。
    kk = d.get('kklxdm') or cm._category_code(course_id, context)
    # 选课前必须在该课程独立页面查班，不复用只读板块页或浏览缓存。
    detail = cm._fetch_class_list(course_id, kklxdm=kk, context=context)
    if detail.get('error') or detail.get('stale'):
        return jsonify(ok=False, error=detail.get('error') or 'stale',
                       message=detail.get('message') or '班级未刷新，请重新查询')
    classes = detail.get('classes', [])
    target = next((c for c in classes if c.get('jxb_id') == jxb_id), None)
    if not target:
        return jsonify({'ok': False, 'error': 'Class not found'})
    # 此前未传学期，恒用默认 2025/12，与监控路径（task 级学期）不一致
    result = cm._submit_select(course_id, target,
                               d.get('xnm') or context['term'][0], d.get('xqm') or context['term'][1],
                               kklxdm=kk, context=context)
    flag = result.get('flag') if isinstance(result, dict) else result
    if flag == '1' or flag == 1:
        # 选课成功 = 余量已变，清掉该课班级缓存，否则 30s 内详情还显示旧余量
        cm._invalidate_class_cache(course_id)
        return jsonify({'ok': True, 'result': result})
    return jsonify({'ok': False, 'result': result, 'message': result.get('msg') if isinstance(result, dict) else str(result)})

@app.route('/api/course/drop', methods=['POST'])
def api_course_drop():
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    d = request.json or {}
    course_id = d.get('course_id')
    # 退课同样按板块鉴权：不传 kklxdm 会回落到默认板块，非通识课退课会失败。
    # 前端未指定时用已选列表里的板块码反查（_category_code 走负缓存，开销可忽略）。
    try:
        context = _selection_context(cm, d)
    except ValueError as exc:
        return jsonify({'ok': False, 'message': str(exc)})
    kk = d.get('kklxdm') or cm._category_code(course_id, context)
    result = cm.drop_course(d.get('jxb_ids'), course_id, kklxdm=kk, context=context)
    return jsonify({'ok': result.get('ok'), 'message': result.get('msg'), 'result': result.get('raw')})

@app.route('/api/grab/accept-risk', methods=['POST'])
def api_grab_accept_risk():
    """抢课风险确认门（借鉴 cookie9 auto-grab 的 accept-risk 机制）。

    自动抢课 = 程序按间隔自动提交选课请求，属于"账号在用户不在场时的
    写操作"。启动前必须显式确认一次；确认结果挂在会话级 CourseManager 上，
    重新登录后需再次确认。
    """
    _, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    cm.risk_accepted = True
    return jsonify({'ok': True, 'message': '已确认抢课风险'})

@app.route('/api/monitor/review', methods=['POST'], defaults={'review': True})
@app.route('/api/monitor/start', methods=['POST'], defaults={'review': False})
def api_monitor_start(review=False):
    jw, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    # 风险门：未确认前不允许启动自动抢课（心跳也不启动，避免半开状态）
    if not review and not cm.risk_accepted:
        return jsonify({'ok': False, 'error': 'risk_not_accepted',
                        'message': '请先确认抢课风险提示（自动提交选课请求）后再启动'})
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(ok=False, message='请确认目标阶段')
    if cm.tasks and data.get('owner') != _plan_owner(cm):
        return jsonify(ok=False, message='账号已变化，请刷新后核对计划')
    displayed = (data.get('xnm'), data.get('xqm'), data.get('task_ids'))
    if review:
        return jsonify(cm.review_monitor(data.get('phase'), displayed))
    if 'append_id' in data:
        ok, msg = cm.append_monitor(data['append_id'], data.get('phase'), displayed)
        return jsonify(ok=ok, message=msg)
    mode = data.get('mode', 'interactive')
    if mode not in ('interactive', 'long'):
        return jsonify(ok=False, message='请重新选择值守模式')
    if mode == 'long' and cm.get_status().get('watch') is None:
        return jsonify(ok=False, message='当前版本暂不支持长时值守，请使用交互试选')
    options = {'mode': mode} if mode == 'long' else {}
    ok, msg = cm.start_monitoring(data.get('phase'), data.get('confirmation'),
                                  displayed=displayed, **options)
    if ok:
        # 监控初始化期间可能已换登录，不能重新启动旧会话的心跳。
        with _login_lock:
            if _cm()[0] is jw:
                jw.start_heartbeat(120)
    with cm._task_lock:
        prompt = cm._phase_prompt
        return jsonify(ok=ok, message=msg, confirmation=prompt[3] if prompt and not ok else None)

@app.route('/api/monitor/stop', methods=['POST'])
def api_monitor_stop():
    jw, cm = _cm()
    if not cm:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    cm.stop_monitoring()
    jw.stop_heartbeat()
    return jsonify({'ok': True})

@app.route('/api/status', methods=['GET'])
def api_status():
    jw, cm = _cm()
    if not jw:
        return jsonify({'logged_in': False})
    snapshot = cm.get_status()
    return jsonify({
        **_heartbeat_status(jw),
        'username': jw.username,
        'monitoring': snapshot['status'] == 'running',
        'status': snapshot['status'],
        'tasks': snapshot['tasks'],
        'writes': snapshot['writes'],
        'watch': snapshot.get('watch'),
        'term': snapshot['term'],
        'categories': snapshot['categories'],
        'risk_accepted': cm.risk_accepted,
        'selection': {
            'open': cm.selection_open,
            'state': cm.selection_state,
            'message': cm.selection_message,
        },
    })

@app.route('/api/schedule/recommend', methods=['POST'])
def api_schedule_recommend():
    started = perf_counter()
    try:
        if request.content_length is not None and request.content_length > 262144:
            raise RecommendationError('课程数据过大，请缩小推荐范围')
        result = dict(ok=True, **recommend_schedule(request.get_json(silent=True)))
    except RecommendationError as error:
        result = dict(ok=False, error=str(error), error_kind='invalid_request')
    result['elapsed_ms'] = round((perf_counter() - started) * 1000, 3)
    return jsonify(result)


@app.route('/api/schedule', methods=['POST'])
def api_schedule():
    started = perf_counter()
    try:
        jw, _ = _cm()
        if jw is None or not jw.logged_in:
            raise ScheduleError('请先登录本人账号', code='session')
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) - {'xnm', 'xqm'}:
            raise ScheduleError('仅接受本人课表的学年和学期', code='invalid_term')
        result = jw.get_schedule(data.get('xnm'), data.get('xqm'))
        if _cm()[0] is not jw or not jw.logged_in:
            raise ScheduleError('登录状态已变化，请重新查询', code='session')
        out = dict(ok=True, courses=result['courses'], term=result['term'])
    except ScheduleError as e:
        out = dict(ok=False, error=str(e), code=e.code, error_kind=e.code)
    except Exception:
        out = dict(ok=False, error='课表查询失败，请稍后重试',
                   code='query_failed', error_kind='query_failed')
    out['elapsed_ms'] = round((perf_counter() - started) * 1000, 3)
    return jsonify(out)

@app.route('/api/exams', methods=['POST'])
def api_exams():
    return _academic_query('exams')


def _academic_query(kind):
    started = perf_counter()
    try:
        jw, _ = _cm()
        if jw is None:
            raise QueryError('请先登录本人账号', code='session')
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise QueryError('请选择学年和学期', code='invalid_term')
        response = dict(ok=True, **query_academic(jw, kind, data.get('xnm'), data.get('xqm')))
        if _cm()[0] is not jw or not jw.logged_in:
            raise QueryError('登录状态已变化，请重新查询', code='session')
    except QueryError as error:
        response = dict(ok=False, error=str(error), code=error.code, error_kind=error.code)
    except Exception:
        response = dict(ok=False, error='查询失败，请稍后重试',
                        code='query_failed', error_kind='query_failed')
    response['elapsed_ms'] = round((perf_counter() - started) * 1000, 3)
    return jsonify(response)

@app.route('/api/schedule-ics', methods=['GET'])
def api_schedule_ics():
    jw, cm = _cm()
    if not jw:
        return jsonify({'ok': False, 'error': 'Not logged in'})
    try:
        from ics_gen import schedule_to_events
        r = jw.get_schedule(request.args.get('xnm', '2026'), request.args.get('xqm', '3'))
        events = schedule_to_events(r.get('schedule', []))
        return jsonify({'ok': True, 'courses': events})
    except ScheduleError as e:
        return jsonify({'ok': False, 'error': str(e), 'code': e.code, **e.extra})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e), 'code': 'query_failed'})

@app.route('/api/scores', methods=['POST'])
def api_scores():
    return _academic_query('scores')

if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000, debug=False)
