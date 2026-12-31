// 仅使用已加载的班级和课表。核对界面不补查教务，也不改变提交顺序。
function launchRows(plan,items){
  const target=plan.xnm+'-'+plan.xqm;
  const current=selectionTermKey.startsWith(plan.xnm+'|'+plan.xqm+'|');
  const timetableReady=xkLoaded&&(entryBlock?personalTerm.value===target:current);
  const rows=items.map(task=>{
    const key=task.kklxdm+'|'+task.course_id;
    const live=current&&planningClasses.get(selectionTermKey+'|'+key);
    const saved=term===target&&catalog.get(idOf({block:task.kklxdm,course_id:task.course_id}));
    const ids=task.choices.length?task.choices:task.target_jxb_id?[task.target_jxb_id]:[];
    const choices=ids.map(id=>{
      const online=live&&live.find(c=>c.jxb_id===id);
      const local=saved&&saved.classes.find(c=>c.jxb_id===id);
      const detail=online||local;
      const time=detail?.time||'';
      const info={jxb_id:id,class_name:detail?.extra?.jxb_mc||detail?.class_name||id,
        teacher:detail?.teacher,location:detail?.location,time};
      return {info,offline:!online&&!!local,times:xkParseTime(time),warnings:[]};
    });
    return {task,choices};
  });
  for(const row of rows)for(const choice of row.choices){
    const {info,times,warnings}=choice;
    if(!times.length)warnings.push('上课时间待核对');
    if(current&&!entryBlock&&reservedConflict(info.time))warnings.push('与预留时段重叠');
    function compare(name,periods,weeks){
      let uncertain=false;
      for(const a of times)for(const b of periods){
        if(a.day!==b.day||a.period_end<b.period_start||b.period_end<a.period_start)continue;
        const aw=explicitWeeks(a.weeks_str),bw=explicitWeeks(b.weeks_str||weeks);
        if(!aw.length||!bw.length){uncertain=true;continue}
        if(aw.some(w=>bw.includes(w))){warnings.push('与'+name+'时间重叠');return}
      }
      if(uncertain)warnings.push('与'+name+'节次相同，需核对周次');
    }
    if(timetableReady)for(const course of xkEvents)compare('已选的「'+course.name+'」',course.times,course.weeks);
    for(const other of rows){
      if(other===row)continue;
      if(row.task.group_id&&row.task.group_id===other.task.group_id&&row.task.group_limit===1)continue;
      other.choices.forEach((c,i)=>compare('「'+other.task.course_name+'」'+rankName(i),c.times));
    }
  }
  return {rows,timetableReady};
}
function rankName(i){return i?'备选 '+i:'首选'}
renderLaunchCourses=plan=>{
  const {rows,timetableReady}=launchRows(plan,tasks);
  const list=document.getElementById('launchCourses');
  list.innerHTML=rows.filter(({task})=>!plan.append_id||task.task_id===plan.append_id).map(({task,choices})=>{
    const group=task.group_id?' · '+task.group_id+' 组限选 '+task.group_limit+' 门':'';
    const details=choices.map(({info,offline,warnings},i)=>
      '<div class="launch-choice"><b>'+rankName(i)+'</b><div>'+formatClassInfo(info)+
      (offline?'<small>离线目录 · 以教务为准</small>':'')+
      warnings.map(w=>'<small class="launch-warning">'+esc(w)+'</small>').join('')+'</div></div>').join('');
    return '<li><strong>'+esc(task.course_name||'未命名课程')+'</strong> · '+classScope(task)+esc(group)+
      (details||'<div class="launch-warning">将选择第一个有余量的班，无法预先核对时间。</div>')+'</li>';
  }).join('');
  list.scrollTop=0;
  document.getElementById('launchCheck').textContent=timetableReady?
    '仅比对可识别的时段，请核对教务课表及调课安排。':'未加载同学期课表，无法核对与已选课程的冲突。';
};
