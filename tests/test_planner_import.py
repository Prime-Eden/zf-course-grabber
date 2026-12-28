import shutil
import subprocess
import unittest
from pathlib import Path


class PlannerImportTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise offline imports')
    def test_merge_keeps_existing_class_order_and_can_be_undone(self):
        source = (Path(__file__).resolve().parents[1] / 'course_grabber' / 'templates'
                  / 'planner_rows.html').read_text(encoding='utf-8')
        setup = """
const assert = require('node:assert/strict');
const location = {search:''};
const elements = {};
const document = {getElementById(id) {
    return elements[id] ??= {options:[], classList:{toggle(){}, contains(){return true}}};
}};
const stored = new Map();
const localStorage = {getItem:k=>stored.get(k), setItem:(k,v)=>stored.set(k,v)};
"""
        checks = """
render = () => {};
term = '2026-12';
const row = {course_id:'A', name:'Alpha', block:'01', block_name:'Core',
    classes:['1','2'].map(jxb_id=>({jxb_id, class_name:jxb_id})), choices:['2','1']};
catalog = parseRows({total:1,rows:[row]});
picks = new Map(catalog);
save();
const original = stored.get(key());
const backup = {kind:'picks', term, total:2,
    rows:[{...row,choices:['1']}, {...row,course_id:'B',name:'Beta'}]};
(async()=>{
    await load({text:async()=>JSON.stringify(backup)});
    const merged = JSON.parse(stored.get(key()));
    assert.equal(merged.total,2);
    assert.deepEqual(merged.rows[0].choices,['2','1']);
    undo.onclick();
    assert.equal(stored.get(key()),original);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run(['node', '-'], input=(setup + source + checks).encode(), check=True)
