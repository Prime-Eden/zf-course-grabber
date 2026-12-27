"""只使用调用方提供的课程数据计算推荐，不读取、保存或执行计划。"""

import heapq
import itertools
import re


class RecommendationError(ValueError):
    pass


_WEEKS = set(range(1, 54))
_TIME = re.compile(r'(?:星期|周)([一二三四五六日天1-7])\s*(?:第)?'
                   r'([0-9]{1,2})(?:\s*[-－–~～]\s*([0-9]{1,2}))?\s*节')
_DAYS = dict(zip('一二三四五六日天1234567', (1, 2, 3, 4, 5, 6, 7, 7, 1, 2, 3, 4, 5, 6, 7)))


def _text(value, limit=256):
    if not isinstance(value, str) or len(value) > limit:
        raise RecommendationError('课程标识或时间字段格式无效')
    return value.strip()


def _list(value, maximum, label):
    if not isinstance(value, list) or len(value) > maximum:
        raise RecommendationError(label + '数量超出限制或格式无效')
    return value


def _week_set(text):
    if isinstance(text, list):
        return (set(text) if text and len(text) <= 53
                and all(type(w) is int and 1 <= w <= 53 for w in text) else None)
    if not isinstance(text, str) or not text.strip():
        return None
    value = re.sub(r'\s+', '', text).replace('（', '(').replace('）', ')')
    odd, even = '单' in value, '双' in value
    if odd and even:
        return None
    value = re.sub(r'\(?[单双]周?\)?', '', value).replace('第', '').replace('周', '')
    weeks = set()
    for part in re.split(r'[,，、]', value):
        match = re.fullmatch(r'([0-9]{1,2})(?:[-－–~～]([0-9]{1,2}))?', part)
        if not match:
            return None
        first, last = int(match[1]), int(match[2] or match[1])
        if not 1 <= first <= last <= 53:
            return None
        weeks.update(range(first, last + 1))
    if odd or even:
        weeks = {week for week in weeks if week % 2 == (1 if odd else 0)}
    return weeks or None


def _meetings(item):
    if not item.get('time') and 'day' in item:
        day = re.sub(r'^(?:星期|周)', '', _text(item.get('day') or '', 16))
        first, last = item.get('period_start'), item.get('period_end')
        if (day not in _DAYS or type(first) is not int or type(last) is not int
                or not 1 <= first <= last <= 16):
            return [], True
        scope = _week_set(item.get('weeks')) or _week_set(item.get('weeks_str', ''))
        return [(_DAYS[day], set(range(first, last + 1)), scope)], scope is None
    time = _text(item.get('time') or '', 2048)
    weeks = item.get('weeks')
    if isinstance(weeks, str):
        weeks = _text(weeks, 512)
    text = re.sub(r'<br\s*/?>', ';', time, flags=re.I)
    matches = list(_TIME.finditer(text))
    if not matches:
        return [], True
    uncertain = bool(text[:matches[0].start()].strip(' ;；\n'))
    slots = []
    for index, match in enumerate(matches):
        first, last = int(match[2]), int(match[3] or match[2])
        if not 1 <= first <= last <= 16:
            uncertain = True
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        tail = text[match.end():end].strip(' ;；\n,，')
        if tail:
            bracket = re.fullmatch(r'\{([^{}]+)\}', tail)
            scope = _week_set(bracket[1]) if bracket else None
        else:
            scope = _week_set(weeks)
        uncertain = uncertain or scope is None
        slots.append((_DAYS[match[1]], set(range(first, last + 1)), scope))
    return slots, uncertain


def _overlap(left, right):
    for day, periods, weeks in left:
        for other_day, other_periods, other_weeks in right:
            if day == other_day and periods & other_periods:
                if weeks is not None and other_weeks is not None and weeks & other_weeks:
                    return True
    return False


def _blocked(values):
    slots = []
    for item in _list(values, 100, '禁排时段'):
        if not isinstance(item, dict) or type(item.get('day')) is not int or not 1 <= item['day'] <= 7:
            raise RecommendationError('禁排星期必须为1至7')
        periods = _list(item.get('periods'), 16, '禁排节次')
        weeks = _list(item['weeks'], 53, '禁排周次') if 'weeks' in item else list(_WEEKS)
        if (not periods or not weeks or any(type(p) is not int or not 1 <= p <= 16 for p in periods)
                or any(type(w) is not int or not 1 <= w <= 53 for w in weeks)):
            raise RecommendationError('禁排周次或节次无效')
        slots.append((item['day'], set(periods), set(weeks)))
    return slots


def recommend_schedule(data):
    if not isinstance(data, dict):
        raise RecommendationError('请求必须为对象')
    choices = _list(data.get('choices'), 3, '联合推荐项')
    if not choices:
        raise RecommendationError('请选择1至3门课程或备选组')
    preferences = data.get('preferences', {})
    if not isinstance(preferences, dict) or type(preferences.get('avoid_early', True)) is not bool:
        raise RecommendationError('早八偏好必须为布尔值')
    avoid_early = preferences.get('avoid_early', True)
    blocked = _blocked(data.get('blocked', []))
    fixed, warnings = [], []
    if type(data.get('selected_complete', True)) is not bool:
        raise RecommendationError('已选课同步状态必须为布尔值')
    if not data.get('selected_complete', True):
        warnings.append('已选课尚未同步，不能确认与全部已选课程无冲突')
    for source in ('selected', 'reserved'):
        for index, item in enumerate(_list(data.get(source, []), 100, '已选或预留课程')):
            if not isinstance(item, dict):
                raise RecommendationError('已选或预留课程格式无效')
            slots, uncertain = _meetings(item)
            cid = _text(item.get('course_id', ''), 128)
            fixed.append((source, cid or f'{source}-{index + 1}', slots))
            if uncertain:
                warnings.append('已选或预留课程存在时间或周次不明，所有组合需人工核对')
    groups, seen_groups, all_candidates = [], set(), []
    for choice in choices:
        if not isinstance(choice, dict):
            raise RecommendationError('推荐项格式无效')
        choice_id = _text(choice.get('id', ''), 128)
        if not choice_id or choice_id in seen_groups:
            raise RecommendationError('推荐项标识必须非空且唯一')
        seen_groups.add(choice_id)
        candidates, seen = [], set()
        for course in _list(choice.get('courses'), 10, '组内备选课程'):
            if not isinstance(course, dict):
                raise RecommendationError('课程格式无效')
            cid = _text(course.get('course_id', ''), 128)
            if not cid:
                raise RecommendationError('课程号不能为空')
            priority = [_text(jid, 128) for jid in _list(course.get('preferred_class_ids', []), 30, '优先班')]
            for cls in _list(course.get('classes'), 30, '教学班'):
                if not isinstance(cls, dict):
                    raise RecommendationError('教学班格式无效')
                jid = _text(cls.get('jxb_id', ''), 128)
                if not jid or (cid, jid) in seen:
                    raise RecommendationError('同一推荐项的课程和班级标识必须非空且唯一')
                seen.add((cid, jid))
                slots, uncertain = _meetings(cls)
                candidate = {
                    'choice_id': choice_id, 'course_id': cid, 'jxb_id': jid,
                    'name': _text(course.get('name', '')), 'kklxdm': _text(course.get('kklxdm', ''), 16),
                    'slots': slots, 'uncertain': uncertain,
                    'priority': priority.index(jid) if jid in priority else len(priority),
                    'early': sum(len(periods & {1, 2}) * len(weeks or _WEEKS)
                                 for _, periods, weeks in slots),
                }
                candidates.append(candidate)
        if len(candidates) > 30:
            raise RecommendationError('每项最多30个候选班，请缩小范围')
        if not candidates:
            warnings.append('推荐项 ' + choice_id + ' 尚无候选教学班资料')
        groups.append(candidates)
        all_candidates.extend(candidates)
    # 被重新排课的预留课程不再作为固定约束，已选同课仍禁止重复安排。
    changing = {c['course_id'] for c in all_candidates}
    fixed = [item for item in fixed if item[0] != 'reserved' or item[1] not in changing]
    conflicts, conflict_keys = [], set()

    def conflict(candidate, reason, with_id):
        key = (candidate['choice_id'], candidate['course_id'], candidate['jxb_id'], reason, with_id)
        if key not in conflict_keys and len(conflicts) < 120:
            conflict_keys.add(key)
            conflicts.append(dict(zip(('choice_id', 'course_id', 'jxb_id', 'reason', 'with_id'), key)))

    viable = []
    for group in groups:
        available = []
        for candidate in group:
            rejected = False
            if _overlap(candidate['slots'], blocked):
                conflict(candidate, '与禁排时段冲突', 'blocked')
                rejected = True
            for source, cid, slots in fixed:
                if source == 'selected' and cid == candidate['course_id']:
                    conflict(candidate, '同一课程已选，不能重复安排', cid)
                    rejected = True
                elif _overlap(candidate['slots'], slots):
                    conflict(candidate, '与已选课程冲突' if source == 'selected' else '与预留课程冲突', cid)
                    rejected = True
            if not rejected:
                available.append(candidate)
        viable.append(available)
    pair_conflicts = {}
    for left_group, right_group in itertools.combinations(viable, 2):
        for left, right in itertools.product(left_group, right_group):
            key = (left['choice_id'], left['course_id'], left['jxb_id'],
                   right['choice_id'], right['course_id'], right['jxb_id'])
            reason = ('多个推荐项选择了同一课程' if left['course_id'] == right['course_id']
                      else '与另一推荐项时间冲突' if _overlap(left['slots'], right['slots']) else '')
            pair_conflicts[key] = reason
            if reason:
                conflict(left, reason, right['course_id'])

    def plans():
        for combination in itertools.product(*viable):
            if any(pair_conflicts[(a['choice_id'], a['course_id'], a['jxb_id'],
                                   b['choice_id'], b['course_id'], b['jxb_id'])]
                   for a, b in itertools.combinations(combination, 2)):
                continue
            pending = bool(warnings) or any(c['uncertain'] for c in combination)
            score = {'priority_penalty': sum(c['priority'] for c in combination),
                     'early_eight': sum(c['early'] for c in combination)}
            selected = [{key: c[key] for key in ('choice_id', 'course_id', 'jxb_id', 'name', 'kklxdm')}
                        for c in combination]
            yield {
                'choices': selected, 'status': 'needs_review' if pending else 'feasible', 'score': score,
                'reasons': ['先排已核实无冲突组合，再按优先班次序' + ('、早八节次从少到多排序' if avoid_early else '排序'),
                            f"优先班序号罚分 {score['priority_penalty']}，早八累计 {score['early_eight']} 节次"],
                'warnings': list(dict.fromkeys(warnings + (
                    ['候选班存在时间或周次不明，不能确认无冲突'] if pending else []))),
            }

    results = heapq.nsmallest(10, plans(), key=lambda plan: (
        plan['status'] != 'feasible', plan['score']['priority_penalty'],
        plan['score']['early_eight'] if avoid_early else 0,
        tuple((c['course_id'], c['jxb_id']) for c in plan['choices'])))
    return {'status': results[0]['status'] if results else 'no_solution',
            'recommendations': results, 'conflicts': conflicts,
            'warnings': list(dict.fromkeys(warnings))}
