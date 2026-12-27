"""Pure entry, term and phase evidence parsing; no IO or task state."""
import re

NODATA_MESSAGE = '对不起，当前不属于选课阶段'


def hidden_inputs(html):
    """收集页面全部 hidden input（与 work/capture_xk_fixture.py 同逻辑）。"""
    out = {}
    for tag in re.findall(r'<input[^>]*type=["\']?hidden["\']?[^>]*>', html or '', re.I):
        name = re.search(r'name=["\']([^"\']+)["\']', tag)
        value = re.search(r'value=["\']([^"\']*)["\']', tag)
        if name:
            out[name.group(1)] = value.group(1) if value else ''
    return out


def evidence_term(fields):
    year, semester = str(fields.get('xkxnm') or '').strip(), str(fields.get('xkxqm') or '').strip()
    semester = {'1': '3', '2': '12'}.get(semester, semester)
    return (year, semester) if re.fullmatch(r'\d{4}', year) and semester in ('3', '12') else None


def parse_entry(response):
    """Read entry fields and block pairs without trusting tab term labels."""
    index = hidden_inputs(response)
    categories = []
    for a in re.finditer(r'<a[^>]*role=["\']tab["\'][^>]*>(.*?)</a>', response, re.I | re.S):
        oc = re.search(r'onclick="([^"]+)"', a.group(0)) or re.search(r"onclick='([^']+)'", a.group(0))
        if not oc:
            continue
        vals = re.findall(r"'([^']*)'", oc.group(1)) or re.findall(r'"([^"]*)"', oc.group(1))
        if len(vals) >= 2:
            categories.append({'kklxdm': vals[0].strip(), 'xkkz_id': vals[1].strip(),
                               'name': re.sub(r'<[^>]+>', '', a.group(1)).strip()})
    for key in ('firstXkkzId', 'firstNjdmId', 'firstZyhId', 'firstKklxdm'):
        match = re.search(rf'id="{key}"\s+value="([^"]*)"', response)
        if match:
            index[key.replace('first', '').replace('Id', '_id')] = match.group(1)
    return index, categories


def parse_context(response, index, head, categories, identity_fields, head_ok):
    """Combine fresh evidence, keeping identity separate from write authority."""
    evidence = [evidence_term(value) for value in (index, head)]
    provided = [any(key in value for key in ('xkxnm', 'xkxqm')) for value in (index, head)]
    terms = [term for term, present in zip(evidence, provided) if present]
    term = terms[0] if terms and all(value is not None and value == terms[0] for value in terms) else None
    # Authentication identity may be reused; selection authority must come from these responses.
    excluded = {'xkxnm', 'xkxqm', 'rwlx', 'xklc', 'xklcmc', 'isinxksj', 'iskxk',
                'xkkssj', 'xkjssj', 'xkkz_id', 'kklxdm'}
    fields = {key: value for key, value in identity_fields.items() if key not in excluded}
    fields.update(index)
    entry_fields = fields.copy()
    fields.update(head)
    closed = NODATA_MESSAGE in response or index.get('iskxk') == '0'
    entry_available = index.get('iskxk') == '1' and not closed
    opened = entry_available and head.get('isinxksj') == '1'
    # 只认明确阶段，不用轮次序号推测。相互矛盾的入口禁止授权。
    phases = set()
    for evidence in (index, head):
        match = re.fullmatch(r'第([一二三123])阶段', evidence.get('xklcmc', '').strip())
        if match:
            phases.add(match[1].translate(str.maketrans('一二三', '123')))
    conflict = len(phases) > 1 or any(
        index.get(k) and head.get(k) and index[k] != head[k] for k in ('xklc', 'rwlx'))
    context = {'term': term, 'fields': fields, 'categories': categories,
               'entry_fields': entry_fields, 'block_fields': {},
               'phase': next(iter(phases), None), 'phase_error': conflict or not head_ok,
               'closed': closed, 'browse_only': entry_available and head.get('isinxksj') == '0',
               'open': opened, 'ready': bool(head_ok and fields.get('rwlx') and fields.get('xklc') and opened),
               'source': 'entry' if term else 'confirmation_required'}
    if term and opened and head_ok:
        context['sample_entry'] = {
            name: {key: value for key, value in values.items()
                   if key in ('xkxnm', 'xkxqm', 'iskxk', 'isinxksj', 'rwlx', 'xklc')
                   and re.fullmatch(r'\d{1,4}', str(value))}
            for name, values in (('index', index), ('head', head))}
    return context
