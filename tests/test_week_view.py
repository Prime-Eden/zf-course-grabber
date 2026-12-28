import shutil
import subprocess
import unittest
from pathlib import Path


class WeekViewTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed for the timetable view')
    def test_regular_week_and_specific_week_keep_the_original_schedule(self):
        template = Path(__file__).resolve().parents[1] / 'course_grabber/templates/week.html'
        script = template.read_text(encoding='utf-8').split('<script>')[1].split('</script>')[0]
        checks = """
const assert = require('node:assert/strict');
const slot = (day,weeks_str) => ({day,weeks_str,period_start:3,period_end:4});
const normal=slot(1,'1-3周'), rest=slot(1,'5-12周'), extra=slot(6,'第4周');
const lab=slot(7,'1,3,5,7周'), odd=slot(3,'1-15周(单)'), unknown=slot(4,'待定');
const lecture=slot(5,'17-18周'), repeat=slot(5,'17-18周');
const events=[
  {name:'数学',times:[normal,extra]}, {name:'【调】数学',times:[rest]},
  {name:'实验',times:[lab]}, {name:'体育',times:[odd]},
  {name:'外语',times:[unknown]}, {name:'讲座',times:[lecture,repeat]}
];
const original=JSON.stringify(events);
const regular=weekView(events,'regular');
assert.deepEqual(regular.visible,new Set([normal,rest,lab,odd,unknown]));
assert.deepEqual(regular.occasional,new Set([lecture,repeat,extra]));
assert.equal(regular.lastWeek,18);
assert.deepEqual(weekView(events,'4').visible,new Set([extra,unknown]));
assert.equal(weekView(events,'all').visible.size,8);
assert.equal(JSON.stringify(events),original);
"""
        subprocess.run(['node', '-'], input=(script+checks).encode(), check=True)
