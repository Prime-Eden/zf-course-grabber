function taskState(t) {
  switch (t.status) {
    case 'idle': return t.prepared ? '预备计划' : '待启动';
    case 'running': return t.waiting_phase ? '等待第' + t.waiting_phase + '阶段开放' : '监控中';
    case 'success': return '已选上';
    case 'failed': return '未成功';
    case 'stopped': return '已停止';
    case 'cooldown': return '冷却中';
    case 'verification': return '需验证';
    case 'unknown': return '结果未知';
    default: return '状态未识别';
  }
}

function taskHint(t) {
  switch (t.status) {
    case 'verification': return '请到教务官网核实访问状态，按页面提示完成验证，再核对已选课程。';
    case 'unknown': return '请先到教务官网核对已选课程，确认前请勿重复提交。';
    case 'stopped':
    case 'failed':
      return t.attempts > 0 ? '如遇验证或提交结果不明，请先到教务官网核对已选课程，再决定是否重启。' : '';
    default: return '';
  }
}
