"""Course data transformations independent of HTTP and task state."""

import re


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

    仅忽略授课语言后缀，保留「中国古代文学（二）」等分册标记。
    """
    if not name:
        return ''
    g = _load_course_groups()
    hit = g.get(name)
    if hit:
        return hit.get('group', '')
    base = re.sub(r'[（(](?:双语|全英|全英文)[)）]$', '', str(name)).strip()
    if base and base != name:
        hit = g.get(base)
        if hit:
            return hit.get('group', '')
    return ''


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


def parse_selected(data):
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



def supplement_selected(selected, personal):
    """Return unambiguously missing personal events for read-only display.

    Match exact names (apart from whitespace), never infer main/child classes.
    Partially overlapping or incomplete evidence is left to the caller to review;
    no event is split, and no selection/drop identity is attached to a supplement.
    """
    if __package__:
        from .schedule_recommendation import _meetings, _week_set
    else:
        from schedule_recommendation import _meetings, _week_set

    def name(item):
        value = item.get('name')
        return re.sub(r'\s+', ' ', value).strip() if isinstance(value, str) else ''

    def occupied(item):
        values = dict(item)
        if type(values.get('day')) is int:
            values['day'] = str(values['day'])
        try:
            slots, uncertain = _meetings(values)
        except (ValueError, TypeError):
            return None
        if uncertain or not slots:
            return None
        return {(day, period, week) for day, periods, weeks in slots
                for period in periods for week in weeks}

    by_name = {}
    for item in selected:
        if isinstance(item, dict) and name(item):
            by_name.setdefault(name(item), []).append(item)
    coverage = {}
    for key, items in by_name.items():
        identities = {item.get('course_id') for item in items}
        if len(items) > 1 and (len(identities) != 1 or not all(identities)):
            continue
        known = [occupied(item) for item in items]
        if all(slots is not None for slots in known):
            coverage[key] = set().union(*known)

    identity_fields = {'id', 'course_id', 'class_id', 'do_id', 'kch', 'kch_id',
                       'jxb_id', 'do_jxb_id', 'jxb_ids', 'kklxdm'}
    supplements = []
    for item in personal:
        if not isinstance(item, dict) or name(item) not in coverage:
            continue
        slots = occupied(item)
        if slots is None:
            continue
        # Both representations are displayed/used by existing clients.
        weeks, text_weeks = _week_set(item.get('weeks')), _week_set(item.get('weeks_str'))
        if weeks is not None and text_weeks is not None and weeks != text_weeks:
            continue
        covered = coverage[name(item)]
        if slots & covered:
            continue
        supplements.append({key: value for key, value in item.items()
                            if key not in identity_fields})
        covered.update(slots)
    return supplements


def filter_courses_by_keyword(rows, keyword):
    """本地关键词过滤 —— 教务侧过滤不可用，这里是唯一真正生效的一层。

    2026-09-11 实测：XK_DISPLAY 接口对 kcm/kch/kcmc/keyword/searchKey
    一律不响应（传与不传结果完全一致），所以只能拉全量后本地区筛。

    匹配范围：课程代码 / 课程号 / 课程名 / 教学班名 / 教师（若已 enrich）。
    大小写不敏感，并去掉首尾空白，兼容用户输入全角空格。

    ⚠️ 用「子串包含」而非精确匹配 —— 用户习惯输入「线性」找「线性代数」。
    """
    # 全角空格在教务数据与用户输入里都可能出现，统一成半角再比
    kw_norm = (keyword or '').replace('\u3000', ' ').strip().lower()
    if not kw_norm:
        return rows

    out = []
    for r in rows:
        hay = ' '.join(str(r.get(f) or '') for f in (
            'course_code', 'course_id', 'id', 'name', 'class_name', 'class_id', 'teacher',
        )).replace('\u3000', ' ').lower()
        if kw_norm in hay:
            out.append(r)
    return out


def course_code(row):
    """旧课程缓存可能只在教学班名中保留了公开课号。"""
    code = str(row.get('course_code') or '').strip()
    if code:
        return code
    match = re.match(r'^\(\d{4}-\d{4}-\d+\)-([A-Za-z0-9]+)-', str(row.get('class_name') or ''))
    return match[1] if match else ''


def group_by_course(rows):
    """把教学班列表按课程号聚合成课程列表。

    保留首次出现的顺序和每个教学班的明细。余量由教学班详情补齐。
    """
    buckets = {}
    for r in rows:
        cid = r.get("course_id") or ""
        if cid not in buckets:
            buckets[cid] = {
                "course_id": cid,
                "id": cid,
                "course_code": {},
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
        b = buckets[cid]
        code = course_code(r)
        if code:
            b["course_code"][code] = None
        b["classes"].append({
            "jxb_id": r.get("class_id") or "",
            "class_name": r.get("class_name") or "",
            "selected": r.get("selected") or "",
        })
        b["class_count"] = len(b["classes"])
        if not b["credit"] and r.get("credit"):
            b["credit"] = r["credit"]
    for course in buckets.values():
        course['course_code'] = ','.join(course['course_code'])
    return list(buckets.values())


def planning_catalog(rows, term, categories):
    """按板块聚合列表。离线目录只保留课程和教学班标识，不导出人数或个人状态。"""
    blocks = {cat['kklxdm']: [] for cat in categories}
    names = {cat['kklxdm']: cat['name'] for cat in categories}
    for row in rows:
        blocks[row['kklxdm']].append(row)
    courses = []
    for block, values in blocks.items():
        for course in group_by_course(values):
            classes = [dict(jxb_id=str(c['jxb_id']), class_name=c['class_name'])
                       for c in course['classes']]
            courses.append(dict(course_id=str(course['course_id']), name=course['name'],
                                course_codes=course['course_code'], group=course['group'],
                                block=block, block_name=names[block],
                                class_count=len(classes), classes=classes))
    return dict(version=2, term='-'.join(term), total=len(courses), rows=courses)


def parse_list(payload):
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
            course_id = item.get('kch_id') or item.get('kch') or ""
            # 与 get_selected_courses 统一键名：course_id / class_id，
            # 避免前端同时维护 id 与 course_id 两套映射。
            courses.append({
                "course_id": course_id,
                "id": course_id,  # 兼容旧前端
                "course_code": str(item.get('kch') or '').strip(),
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

    for cells in _table_rows(payload):
        if len(cells) >= 10:
            courses.append({
                "course_id": cells[0],
                "id": cells[0],
                "name": cells[2],
                "credit": cells[3],
                "category": cells[4],
                "teacher": cells[5],
                "weeks": cells[6],
                "time": cells[7],
                "location": cells[8],
                "capacity": cells[11] if len(cells) > 11 else "",
                "selected": cells[12] if len(cells) > 12 else "",
                "detail_loaded": True,
            })
        elif len(cells) >= 6:
            courses.append({
                "course_id": cells[0],
                "id": cells[0],
                "name": cells[1],
                "credit": cells[2],
                "category": cells[3],
                "teacher": cells[4],
                "capacity": cells[5],
                "selected": cells[6] if len(cells) > 6 else "",
                "detail_loaded": True,
            })
    return {"courses": courses, "total": len(courses)}


def _table_rows(payload):
    if not isinstance(payload, str):
        return
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", payload, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        yield [re.sub(r"<[^>]+>", "", cell).strip() for cell in cells]


def _class_count(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and re.fullmatch(r'[0-9]+', value.strip()):
        value = int(value)
    if type(value) is not int or value < 0:
        raise ValueError('班级人数无效')
    return value


def class_item(item):
    """班级列表单条原始记录 -> 结构化 dict（键名已用 2026/1 真实数据核对）。"""
    if not isinstance(item, dict):
        raise ValueError('班级记录无效')
    class_id = item.get("do_jxb_id") or item.get("jxb_id")
    if not isinstance(class_id, str) or not class_id.strip():
        raise ValueError('缺少教学班号')
    cap = _class_count(item.get("jxbrl"))
    sel = _class_count(item.get("yxzrs"))
    remaining = max(0, cap - sel)
    sksj = item.get("sksj") or ""
    return {
        # 本校区 jxb_id 与 do_jxb_id 同值，提交以 do_jxb_id 为准
        "jxb_id": class_id,
        "teacher": item.get("jsxx") or "",
        "time": sksj,
        "location": item.get("jxdd") or "",
        # ponytail: 真实数据中 kcxqz/zcm 不存在，周次只在 sksj 的 {..} 内
        "weeks": parse_weeks(sksj) or item.get("jxbzls") or "",
        "capacity": str(cap),
        "selected": str(sel),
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


def parse_classes(payload):
    error = {"classes": [], "error": "班级数据异常，无法判断余量，请核对教学班号和人数"}
    try:
        if isinstance(payload, list):
            classes = [class_item(item) for item in payload]
            return {"classes": classes, "total": len(classes)}

        classes = []
        for cells in _table_rows(payload):
            if not cells:
                continue
            if len(cells) < 9 or not cells[0]:
                return error
            classes.append({
                "jxb_id": cells[0],
                "teacher": cells[3],
                "time": cells[4],
                "location": cells[5],
                "weeks": cells[6],
                "capacity": str(_class_count(cells[7])),
                "selected": str(_class_count(cells[8])),
            })
        if not classes:
            return error
    except ValueError:
        # 不跳过异常项，以免按备选顺序误投后续班级。
        return error
    return {"classes": classes, "total": len(classes)}
