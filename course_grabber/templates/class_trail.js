const classTrail=(()=>{
  const records=new Map(), pins=new Set();
  const open=document.getElementById('trailOpen'), dialog=document.getElementById('trailDialog');
  const list=document.getElementById('trailList'), cards=document.getElementById('trailCards');
  let selected=null;

  function clear(){
    records.clear();pins.clear();selected=null;
    dialog.close();list.replaceChildren();cards.replaceChildren();open.hidden=true;
    document.querySelectorAll('.cls-panel').forEach(box=>{
      if(box.trail){
        delete box.trail;box.replaceChildren();box.style.display='none';
        box.parentElement.querySelector('[data-view-index]').setAttribute('aria-expanded','false');
      }
    });
  }
  function source(row){
    const d=row.detail;
    if(!d)return '';
    const origin=d.stale?'回退缓存':d.source==='cache'?'缓存':d.source==='live'?'教务查询':'查班回执（可能缓存）';
    const time=Number.isFinite(d.checked_at)&&d.checked_at>0?d.checked_at*1000:null;
    const stamp=time||row.received;
    return origin+' · '+(time?'查询于':'收到于')+campusDate.format(stamp)+' '+campusClock.format(stamp);
  }
  function snapshot(row){
    if(!row.detail)return '';
    const classes=row.detail.classes;
    return '<small>历史记录 · '+esc(source(row))+' · 余量可能已变化</small>'+
      (classes.length?classes.map(cl=>'<div class="class-facts">'+classFacts(cl)+
        '<span class="class-seats">'+(cl.remaining==null?'余量未知':'当时余 '+esc(cl.remaining))+'</span></div>').join(''):
        '<p>该次查询暂无班级数据</p>');
  }
  function controls(node,row){
    const pin=node.querySelector('[data-pin]');
    pin.disabled=!pins.has(row)&&pins.size>=3;
    pin.setAttribute('aria-pressed',String(pins.has(row)));
    pin.textContent=pins.has(row)?'取消固定':pin.disabled?'已固定 3 门':'固定比较';
    pin.onclick=()=>{
      if(pins.has(row))pins.delete(row);else pins.add(row);
      selected=null;
      render();
    };
    const retry=node.querySelector('[data-recheck]');
    retry.disabled=!!row.pending;
    retry.onclick=()=>queryClasses(row);
  }
  function toolbar(row){
    return '<div class="trail-tools"><button data-pin></button><button data-recheck>'+
      (row.pending?'查询中…':'重新查询')+'</button></div>'+
      (row.error?'<p class="trail-error" role="alert">'+esc(row.error)+'</p>':'');
  }
  function render(){
    open.hidden=!records.size;
    open.textContent='查班记录 '+records.size+(pins.size?' · 比较 '+pins.size+' 门':' · 固定课程可比较');
    for(const box of document.querySelectorAll('.cls-panel')){
      if(box.trail&&box.querySelector('[data-pin]'))controls(box,box.trail.row);
    }
    if(!dialog.open)return;
    const recent=[...records.values()].reverse();
    const shown=selected?[selected]:pins.size?[...pins]:recent.slice(0,1);
    list.replaceChildren();
    function tab(text,active,select){
      const button=document.createElement('button');
      button.textContent=text;button.setAttribute('aria-pressed',String(active));
      button.onclick=()=>{selected=select;render()};
      list.append(button);
    }
    if(pins.size)tab('并排比较 '+pins.size+' 门',!selected,null);
    for(const row of recent)tab(row.name,shown.includes(row),row);
    cards.replaceChildren();
    for(const row of shown){
      const card=document.createElement('section');
      card.innerHTML='<h3>'+esc(row.name)+'</h3>'+toolbar(row)+snapshot(row);
      controls(card,row);cards.append(card);
    }
  }
  open.onclick=()=>{selected=null;dialog.showModal();render()};
  dialog.onclose=()=>{list.replaceChildren();cards.replaceChildren()};

  function update(row,fresh=false){
    for(const box of document.querySelectorAll('.cls-panel')){
      if(box.trail?.row!==row||!box.trail.current())continue;
      if(fresh&&row.detail.classes.length){
        box.trail.choices(row.detail.classes,row.detail);
        box.insertAdjacentHTML('afterbegin',toolbar(row)+'<small>'+esc(source(row))+'</small>');
      }else{
        box.innerHTML=toolbar(row)+snapshot(row);
        if(!row.pending&&row.detail)box.querySelector('[data-recheck]').textContent='重新查询并选班';
      }
    }
    render();
  }
  async function queryClasses(row){
    if(row.pending||records.get(row.key)!==row)return;
    row.error='';row.pending=true;update(row);
    try{
      const response=await fetch(row.url);
      const d=await response.json();
      if(records.get(row.key)!==row)return;
      if(!response.ok||!d.ok||d.error){
        if(d.error==='verification'){
          const reason=d.message||'教务要求验证';
          throw Error(reason.includes('官网')?reason:reason+'。请到教务官网核实。');
        }
        throw Error(d.message||d.error||'查班失败');
      }
      if(row.browse?d.browse_id!==row.browse:d.generation!==row.generation)throw Error('选课轮次变化，请同步列表');
      if(!Array.isArray(d.classes))throw Error('班级数据格式异常');
      if(d.stale){
        row.error='未取得新结果，仅供参考。';
        if(row.detail)return;
      }
      row.detail=d;row.received=Date.now();
    }catch(e){
      row.error='查询异常：'+e.message;
    }finally{
      row.pending=false;
      if(records.get(row.key)===row)update(row,!row.error);
    }
  }
  function show(co,search,url,box,current,choices){
    const key=JSON.stringify([displayedPlan?.owner,search.term.xnm,search.term.xqm,
      search.browse_id||search.generation,co.kklxdm,co.course_id||co.id]);
    let row=records.get(key);
    if(!row){
      if(records.size>=12){
        const oldest=[...records.values()].find(r=>!pins.has(r)&&!r.pending);
        if(!oldest){box.textContent='请等正在查询的课程返回后再试。';return}
        records.delete(oldest.key);
        if(selected===oldest)selected=null;
      }
      row={key,url,name:co.name||co.course_id||co.id,browse:search.browse_id,generation:search.generation};
      records.set(key,row);
    }else{
      records.delete(key);records.set(key,row);
    }
    box.trail={row,current,choices};
    if(row.pending||row.detail||row.error)update(row);
    else queryClasses(row);
  }
  return {show,clear};
})();
