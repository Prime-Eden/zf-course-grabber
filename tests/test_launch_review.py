import shutil
import subprocess
import unittest
from pathlib import Path


class LaunchReviewTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed for launch review')
    def test_choices_and_term_scoped_conflicts(self):
        templates = Path(__file__).resolve().parents[1] / 'course_grabber/templates'
        index = (templates / 'index.html').read_text(encoding='utf-8')
        parser = index[index.index('function xkParseTime('):index.index('let weekSequence=')]
        week = (templates / 'week.html').read_text(encoding='utf-8').split('<script>')[1].split('</script>')[0]
        review = (templates / 'launch_review.js').read_text(encoding='utf-8')
        checks = """
const assert=require('node:assert/strict');
const selectionTermKey='2026|12|2',term='2026-12',catalog=new Map(),idOf=r=>r.course_id;
const entryBlock=false,xkLoaded=true,slot='星期一第1-2节';
const xkEvents=[{name:'数学',times:xkParseTime(slot),weeks:'1-16周(单)'}];
const planningClasses=new Map([['2026|12|2|10|C',[
  {jxb_id:'A',time:slot+'{1-16周(单)}'},{jxb_id:'B',time:slot+'{1-16周(双)}'}
]]]);
const plan={xnm:'2026',xqm:'12'},task={kklxdm:'10',course_id:'C',choices:['B','A']};
const choices=launchRows(plan,[task]).rows[0].choices;
assert.deepEqual(choices.map(c=>c.info.jxb_id),['B','A']);
assert.deepEqual(choices[0].warnings,[]);
assert.deepEqual(choices[1].warnings,['与已选的「数学」时间重叠']);
const other=launchRows({...plan,xqm:'3'},[task]);
assert.equal(other.timetableReady,false);
assert.deepEqual(other.rows[0].choices[0].warnings,['上课时间待核对']);
"""
        subprocess.run(['node', '-'], input=('let renderLaunchCourses;\n' + parser + week +
                                             review + checks).encode(), check=True)
