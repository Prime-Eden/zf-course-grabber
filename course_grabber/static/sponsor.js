/* 公开版专属：选课成功后的一次性自愿赞赏提示。独立文件，删除即回滚。 */
(function () {
  'use strict';
  const KEY_OFF = 'kexu_sponsor_off';
  const KEY_SEEN = 'kexu_sponsor_seen';
  if (localStorage.getItem(KEY_OFF) === '1') return;

  const css = document.createElement('style');
  css.textContent = `
    #kexuSponsor{padding:0;width:min(320px,94vw);border:1px solid var(--border-strong,#c9d2dd);
      border-radius:12px;background:var(--surface,#fff);color:var(--text,#192226);
      box-shadow:0 12px 36px #1026551a;text-align:center}
    #kexuSponsor::backdrop{background:#080b1033}
    #kexuSponsor .sp-wrap{padding:18px 18px 16px;position:relative}
    #kexuSponsor .sp-x{position:absolute;top:8px;right:9px;background:none;border:none;
      color:var(--text-3,#617180);font-size:16px;line-height:1;padding:4px 7px;border-radius:5px;cursor:pointer}
    #kexuSponsor .sp-x:hover{background:var(--raised,#f5f7fa);color:var(--text,#192226)}
    #kexuSponsor .sp-ok{display:inline-flex;align-items:center;gap:5px;font-size:11px;
      color:var(--ok,#08785c);background:var(--ok-soft,#e8f5f0);padding:2px 9px;border-radius:99px;margin-bottom:10px}
    #kexuSponsor img.sp-qr{display:block;width:158px;height:158px;margin:0 auto 12px;
      object-fit:contain;background:#fff;border:1px solid var(--border,#e0e6ee);border-radius:8px}
    #kexuSponsor h3{margin:0 0 6px;font-size:15px;font-weight:600}
    #kexuSponsor .sp-text{font-size:12px;line-height:1.65;color:var(--text-2,#52606b);text-align:left;margin-bottom:10px}
    #kexuSponsor .sp-fine{font-size:11px;color:var(--text-3,#617180);border-top:1px solid var(--border,#e0e6ee);
      padding-top:9px;text-align:left}
    #kexuSponsor .sp-close{margin-top:10px;width:100%;font-size:12px;min-height:28px}`;
  document.head.appendChild(css);

  const dlg = document.createElement('dialog');
  dlg.id = 'kexuSponsor';
  dlg.innerHTML =
    '<div class="sp-wrap">' +
    '<button type="button" class="sp-x" aria-label="关闭">×</button>' +
    '<div class="sp-ok">✓ 已选上</div>' +
    '<img class="sp-qr" src="/static/sponsor_qr.png" alt="开发者赞赏码">' +
    '<h3>一杯奶茶，支持开源</h3>' +
    '<div class="sp-text">我们抵制买卖课程，倡导课程平权。如果这个工具的确帮到了你，欢迎自愿投喂开发者一杯奶茶~ ☕</div>' +
    '<div class="sp-fine">完全自愿，不赞赏也完全不影响使用；关闭后不再出现。</div>' +
    '<button type="button" class="sp-close">关闭</button>' +
    '</div>';
  document.body.appendChild(dlg);

  function dismiss() {
    localStorage.setItem(KEY_OFF, '1');
    if (dlg.open) dlg.close();
  }
  dlg.querySelector('.sp-x').addEventListener('click', dismiss);
  dlg.querySelector('.sp-close').addEventListener('click', dismiss);
  dlg.addEventListener('cancel', dismiss);

  function show() {
    if (!dlg.open && !document.querySelector('dialog[open]')) {
      try { dlg.showModal(); } catch (e) { /* 已打开则跳过 */ }
    }
  }

  let seen = new Set();
  try { seen = new Set(JSON.parse(localStorage.getItem(KEY_SEEN) || '[]')); } catch (e) {}
  function saveSeen() {
    try { localStorage.setItem(KEY_SEEN, JSON.stringify([...seen].slice(-200))); } catch (e) {}
  }

  let baseline = true;
  setInterval(async () => {
    if (localStorage.getItem(KEY_OFF) === '1') return;
    try {
      const resp = await fetch('/api/tasks');
      if (!resp.ok) return;
      const data = await resp.json();
      if (!data.ok || !Array.isArray(data.tasks)) return;
      const done = data.tasks.filter(t => t.status === 'success').map(t => t.task_id);
      if (baseline) {
        done.forEach(id => seen.add(id));
        baseline = false;
        saveSeen();
        return;
      }
      const fresh = done.filter(id => !seen.has(id));
      done.forEach(id => seen.add(id));
      if (fresh.length) {
        saveSeen();
        show();
      }
    } catch (e) { /* 静默：不影响主功能 */ }
  }, 1500);
})();
