import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from jinja2 import Environment, FileSystemLoader


class PlanToolsTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise the browser plan serializer')
    def test_plan_items_preserve_groups_ordered_choices_and_old_modes(self):
        templates = Path(__file__).resolve().parents[1] / 'course_grabber' / 'templates'
        html = Environment(loader=FileSystemLoader(templates)).get_template('plan_tools.html').render()
        script = re.search(r'<script>([\s\S]*?)</script>', html).group(1)
        checks = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const context = vm.createContext({document: {getElementById: () => ({addEventListener() {}})}});
vm.runInContext(SOURCE, context);
const ordered = {course_id:'A',course_name:'Alpha',kklxdm:'10',interval:3,
                 group_id:'Alternatives',group_limit:1,choices:['A2','A1']};
const before = JSON.stringify(ordered);
const item = context.planningItem(ordered);
assert.equal(item.group_id, 'Alternatives');
assert.equal(item.group_limit, 1);
assert.equal(item.interval, 3);
assert.equal(item.mode, 'ordered');
assert.equal(JSON.stringify(item.choices), JSON.stringify(['A2','A1']));
item.choices.reverse();
assert.equal(JSON.stringify(ordered), before);
const single = context.planningItem({course_id:'B',target_jxb_id:'B1'});
assert.equal(single.mode, 'single');
assert.equal(single.target_jxb_id, 'B1');
assert.equal(single.group_id, '');
assert.equal(single.group_limit, 0);
assert.equal(Object.hasOwn(single, 'interval'), false);
const any = context.planningItem({course_id:'C'});
assert.equal(any.mode, 'any');
assert.equal(any.course_name, 'C');
assert.equal(Object.hasOwn(any, 'choices'), false);
"""
        subprocess.run(['node', '-e', 'const SOURCE=' + json.dumps(script) + ';' + checks],
                       check=True, capture_output=True, text=True, encoding='utf-8')
