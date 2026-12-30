import shutil
import subprocess
import unittest
from pathlib import Path


class TaskStatusTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise task labels')
    def test_labels_and_recovery(self):
        source = Path(__file__).resolve().parents[1] / 'course_grabber/templates/task_status.js'
        checks = """
const assert = require('node:assert/strict');
for (const [status, label] of Object.entries({
  idle:'待启动', running:'监控中', success:'已选上', failed:'未成功', stopped:'已停止',
  cooldown:'冷却中', verification:'需验证', unknown:'结果未知', unexpected:'状态未识别'
})) assert.equal(taskState({status}), label);
assert.equal(taskState({status:'idle', prepared:true}), '预备计划');
assert.equal(taskState({status:'running', prepared:true, waiting_phase:'2'}), '等待第2阶段开放');
assert.equal(taskState({status:'unknown', waiting_phase:'2'}), '结果未知');
assert.match(taskHint({status:'unknown'}), /勿重复提交/);
assert.match(taskHint({status:'verification'}), /教务官网/);
assert.match(taskHint({status:'stopped', attempts:1}), /核对已选课程/);
assert.equal(taskHint({status:'stopped', attempts:0}), '');
assert.equal(taskHint({status:'success'}), '');
"""
        subprocess.run(['node', '-'], input=(source.read_text(encoding='utf-8') + checks).encode(),
                       check=True)
