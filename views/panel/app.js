// AstrBot ≥4.24 的插件页桥接对象是 window.AstrBotPluginPage（别名 AstrBotPluginView）；
// 框架把 bridge-sdk.js 注入在 </body> 前，也就是在 app.js 之后，所以必须在点击时
// 再取一次（顶层 const 会永远是 null，直连写就全退化成复制指令）。
function getBridge(){
  try{
    return window.AstrBotPluginPage || window.AstrBotPluginView || window.bridge || null;
  }catch(e){ return null; }
}
function bridgePost(endpoint, body){
  const b = getBridge();
  if(!b || typeof b.apiPost !== "function"){
    return Promise.reject(new Error("bridge unavailable"));
  }
  return Promise.resolve(b.apiPost(endpoint, body));
}


const KEYS={diary:"diary_enable",evo:"evo_enable",persona:"persona_enable",chatin:"chatin_enable",memory:"memory_recall_enable",mood:"mood_enable",remind:"remind_enable",backup:"backup_enable",tools:"tools_enable",review:"memory_review_enable"};
const NAMES={diary:"日记",evo:"自我进化",persona:"人格",chatin:"群聊接话",memory:"记忆召回",mood:"意图判读",remind:"提醒",backup:"备份",tools:"Agent 工具",review:"记忆整理"};
function toast(msg){const t=document.getElementById("toast");t.textContent=msg;t.classList.add("show");clearTimeout(t._h);t._h=setTimeout(()=>t.classList.remove("show"),2200)}
function showCopyBox(text){
  let box=document.getElementById("copybox");
  if(!box){
    box=document.createElement("div");
    box.id="copybox";
    box.style.cssText="position:fixed;left:8px;right:8px;bottom:8px;z-index:99;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:8px;box-shadow:0 6px 24px rgba(0,0,0,.45)";
    document.body.appendChild(box);
  }
  box.style.display="block";
  box.dataset.ts=String(Date.now());
  box.innerHTML=`<div class="meta" style="margin-bottom:4px">自动复制失败，请长按下面文字选中复制（点空白处关闭）：</div>`+
    `<textarea readonly style="width:100%;height:84px;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:6px;font-size:14px">${esc(text)}</textarea>`;
  var ta=box.querySelector("textarea");
  try{ta.focus();ta.select();}catch(e){}
}
document.addEventListener("click",function(e){
  var box=document.getElementById("copybox");
  if(!box) return;
  if(Date.now()-Number(box.dataset.ts||0)<400) return;  // 忽略触发复制的那次点击
  if(!box.contains(e.target)) box.style.display="none";
});

function copyText(text){
  // 1) 标准剪贴板（http 页面/WebView 常被拒）
  if(navigator.clipboard&&navigator.clipboard.writeText){
    return navigator.clipboard.writeText(text).then(function(){return true;}).catch(function(){
      return copyFallback(text);
    });
  }
  return copyFallback(text);
}
function copyFallback(text){
  try{
    const ta=document.createElement("textarea");
    ta.value=text; ta.setAttribute("readonly","");
    ta.style.cssText="position:fixed;top:-1000px;left:-1000px;opacity:0";
    document.body.appendChild(ta);
    ta.focus(); ta.select();
    const ok=document.execCommand("copy");
    ta.remove();
    if(ok) return Promise.resolve(true);
  }catch(e){}
  showCopyBox(text);
  return Promise.reject(new Error("copy failed"));
}
function copyCmd(k,on){
  const cmd=`/cf_set ${KEYS[k]} ${on?"off":"on"}`;
  copyText(cmd).then(()=>toast(`已复制：${cmd}　发到聊天即可`)).catch(()=>toast(cmd));
}
function copyCmd2(k,on){
  const cmd=`/cf_set ${k} ${on?"off":"on"}`;
  copyText(cmd).then(()=>toast(`已复制：${cmd}　发到聊天即可`)).catch(()=>toast(cmd));
}
function toggleCommon(k,on){
  const want=!on;
  if(WRITE && getBridge()){
    bridgePost("facts/set_cfg",{key:k,value:want}).then(r=>{
      if(r&&r.ok){toast(want?"已开启":"已关闭");load();}
      else{toast("失败："+((r&&r.error)||"无权限"));}
    }).catch(()=>{toast("直连失败，已复制指令");copyCmd2(k,on);});
  }else{
    copyCmd2(k,on);
  }
}
function copyMem(id,action){
  const cmd=`/memory_${action} ${id}`;
  copyText(cmd).then(()=>toast(`已复制：${cmd}　发到聊天即可`)).catch(()=>toast(cmd));
}
let WRITE=false;
let GLAST=null;
async function actMem(id,action){
  if(WRITE && getBridge()){
    try{
      const r=await bridgePost("facts/"+action,{id:Number(id)});
      if(r&&r.ok){toast(action==="delete"?"已删除":(action==="archive"?"已归档":"已降权"));load();}
      else{toast("操作失败："+((r&&r.error)||"无权限或未开启"));}
    }catch(e){toast("直连失败，已复制指令");copyMem(id,action==="delete"?"del":action);}
  }else{
    copyMem(id,action==="delete"?"del":action);
  }
}
function startEdit(id){
  const sp=document.getElementById("ft"+id);
  if(!sp) return;
  const old=sp.textContent||"";
  sp.innerHTML=`<input id="fe${id}" value="${esc(old)}" style="width:150px;background:var(--card);border:1px solid var(--line);color:var(--fg);border-radius:6px;padding:2px 6px"> <button class="btn small" onclick="saveEdit('${id}')">保存</button> <button class="btn small" onclick="load()">取消</button>`;
}
async function saveEdit(id){
  const inp=document.getElementById("fe"+id);
  if(!inp) return;
  const t=inp.value.trim();
  if(!t||t.length<4||t.length>80){toast("长度需 4-80 字");return;}
  if(WRITE && getBridge()){
    try{
      const r=await bridgePost("facts/edit",{id:Number(id),text:t});
      if(r&&r.ok){toast("已编辑");load();}
      else{toast("失败："+((r&&r.error)||"无权限"));}
    }catch(e){toast("直连失败，已复制指令");copyText(`/memory_edit ${id} ${t}`).then(()=>toast("已复制编辑指令")).catch(()=>toast(`/memory_edit ${id} ${t}`));}
  }else{
    copyText(`/memory_edit ${id} ${t}`).then(()=>toast("已复制编辑指令")).catch(()=>toast(`/memory_edit ${id} ${t}`));
  }
}
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]))}
function card(k,v,unit){return `<div class="card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}${unit?`<small>${esc(unit)}</small>`:""}</div></div>`}
async function load(){
  const err=document.getElementById("err");
  try{
    const r=await fetch("./status.json?ts="+Date.now(),{cache:"no-store"});
    if(!r.ok) throw new Error("HTTP "+r.status);
    const d=await r.json();
    WRITE=!!d.webui_write;
    err.style.display="none";
    document.getElementById("meta").textContent=`v${d.version||"?"} · 召回引擎 ${d.engine||"?"} · 更新于 ${d.updated||"?"}`;
    const ms=d.mem_stats||{};
    document.getElementById("cards").innerHTML=
      card("事实",d.facts??0,"条")+
      card("活跃",ms.active??0,"条")+
      card("归档",ms.archived??0,"条")+
      card("低置信",ms.low_conf??0,"条")+
      card("日记节点",d.episodes??0,"篇")+
      card("待审建议",ms.pending??d.reviews??0,"条")+
      card("数据库",d.db_kb??0,"KB");
    const mods=Object.entries(d.modules||{}).map(([k,v])=>
      `<tr><td>${esc(NAMES[k]||k)}</td><td class="${v?"on":"off"}">${v?"开":"关"}</td>`+
      `<td style="text-align:right"><button class="btn small" onclick="copyCmd('${esc(k)}',${v?"true":"false"})">复制切换指令</button></td></tr>`).join("");
    document.querySelector("#mods tbody").innerHTML=mods||`<tr><td colspan="2" class="muted">无数据</td></tr>`;
    const CN={chatin_enable:"群聊接话",chatin_relevance_enable:"相关度闸门",
      memory_recall_always:"每轮查记忆",memory_embedding_enable:"语义召回",
      notify_enable:"低打扰通知",webui_write_enable:"面板直连写",
      reply_delay_enable:"随机延迟",antitemplate_enable:"反模板",
      memory_time_range_enable:"时间范围召回",diary_handoff_enable:"交接日记",
      memory_auto_archive_enable:"自动归档",entity_llm_enable:"实体抽取"};
    const cc=(d.common_cfg||{});
    document.getElementById("common").innerHTML=Object.entries(CN).map(([k,n])=>{
      const on=cc[k];
      return `<button class="btn small" style="${on?"border-color:var(--good);color:var(--good)":"color:var(--muted)"}" onclick="toggleCommon('${k}',${!!on})">${esc(n)}：${on?"开":"关"}</button>`;
    }).join(" ");
    const hs=d.health||[], sum=d.health_summary||{};
    document.getElementById("healthTitle").textContent =
      `配置体检 · 正常 ${sum.ok||0} / 警告 ${sum.warn||0} / 错误 ${sum.bad||0}`;
    const bad=hs.filter(x=>x.level==="bad"), warn=hs.filter(x=>x.level==="warn"), good=hs.filter(x=>x.level==="ok");
    const hrows=[];
    for(const x of [...bad,...warn]){
      const fix=x.fix?`<div class="meta" style="margin-top:3px">→ ${esc(x.fix)}</div>`:"";
      hrows.push(`<tr><td class="${x.level}">${x.level==="bad"?"✗":"!"}</td><td>${esc(x.text)}${fix}</td></tr>`);
    }
    if(!hrows.length) hrows.push(`<tr><td class="on">✓</td><td>全部正常</td></tr>`);
    else hrows.push(`<tr><td class="off">·</td><td>其余 ${good.length} 项正常</td></tr>`);
    document.querySelector("#health tbody").innerHTML=hrows.join("");
    const er=(d.errors||[]);
    if(er.length){
      const ei={critical:"🔴",warn:"🟡",info:"⚪"};
      hrows.push(`<tr><td colspan="2" class="muted">运行期错误（最近）</td></tr>`);
      er.slice(0,5).forEach(e=>{
        const cls=e.level==="critical"?"bad":(e.level==="warn"?"warn":"off");
        const t=e.last?new Date(e.last*1000).toLocaleTimeString():"";
        hrows.push(`<tr><td class="${cls}">${ei[e.level]||"·"}</td><td>${esc(e.key)}×${e.n}${e.msg?`：${esc(e.msg)}`:""}<div class="meta">${esc(t)}</div></td></tr>`);
      });
      document.querySelector("#health tbody").innerHTML=hrows.join("");
    }
    const inj=Object.entries(d.inject||{}).sort((a,b)=>b[1]-a[1]);
    const llm=Object.entries(d.llm||{}).sort((a,b)=>(b[1].in||0)-(a[1].in||0));
    const rows=[];
    if(inj.length) rows.push(`<tr><td>注入字数</td><td>${inj.map(([k,v])=>`${esc(k)} ${esc(v)}`).join(" · ")}</td></tr>`);
    if(llm.length) rows.push(`<tr><td>模型调用</td><td>${llm.map(([k,v])=>`${esc(k)} ${esc(v.calls||0)}次`).join(" · ")}</td></tr>`);
    const rs=d.recall||{};
    if((rs.shown||0)>0){
      const rate=(rs.adopted/rs.shown*100).toFixed(0);
      rows.push(`<tr><td>召回采纳</td><td>${rate}%（${rs.adopted||0}/${rs.shown} 次注入被回复引用）</td></tr>`);
    }
    const cs=d.cache||{};
    const cd=d.cache_diag||{};
    if(cd.chat_rate!=null){
      rows.push(`<tr><td>主对话缓存</td><td>${(cd.chat_rate*100).toFixed(1)}%（${cd.chat_cached}/${cd.chat_input} tokens，${cd.chat_calls||0} 次，供应商上报）</td></tr>`);
    }else if(cd.pfx_rate!=null){
      rows.push(`<tr><td>主对话缓存</td><td>未取到 usage；前缀稳定率 ${(cd.pfx_rate*100).toFixed(0)}%（${cd.pfx_total||0} 轮）</td></tr>`);
    }
    if(cd.pfx_rate!=null&&cd.chat_rate!=null){
      rows.push(`<tr><td>前缀稳定率</td><td>${(cd.pfx_rate*100).toFixed(0)}%（${cd.pfx_total||0} 轮）</td></tr>`);
    }
    if(cd.side_rate!=null){
      rows.push(`<tr><td>插件自身调用</td><td>${(cd.side_rate*100).toFixed(1)}%（${cd.side_input||0} tokens，一次性请求为主，不代表主对话）</td></tr>`);
    }
    const al=d.alloc||{};
    const alUsed=Object.values(al.used||{}).reduce((a,b)=>a+b,0);
    const alSkip=Object.values(al.skip||{}).reduce((a,b)=>a+b,0);
    const alFail=Object.values(al.fail||{}).reduce((a,b)=>a+b,0);
    if(alUsed||alSkip||alFail){
      rows.push(`<tr><td>注入统计</td><td>${alUsed} 字｜跳过 ${alSkip} 次${alFail?`｜失败 ${alFail} 次`:""}</td></tr>`);
    }
    if(cd.prev_rate!=null){
      rows.push(`<tr><td>较前几日</td><td class="${cd.alert?"warn":""}">${cd.drop_pp>=0?"+":""}${Number(cd.drop_pp).toFixed(1)}pp${cd.alert?" ⚠ 命中率下降":""}</td></tr>`);
    }
    if((cd.reasons||[]).length){
      rows.push(`<tr><td>缓存诊断</td><td>${cd.reasons.map(esc).join("；")}</td></tr>`);
    }
    document.querySelector("#usage tbody").innerHTML=rows.join("")||`<tr><td>今日暂无记录</td><td></td></tr>`;
    const bs=(d.backups||[]).slice().reverse();
    document.querySelector("#backups tbody").innerHTML=bs.length?
      bs.map(b=>`<tr><td>${esc(b.name)}</td><td>${esc(b.kb)} KB</td></tr>`).join(""):
      `<tr><td>还没有备份</td><td></td></tr>`;
    const fv=(d.facts_view||[]).map(f=>{
      const tag=f.scope==="group"?"群":(f.scope==="private"?"私":"全局");
      const who=f.uid?` · ${esc(f.uid)}`:"";
      const lock=f.sensitive?" 🔒":"";
      const q=f.low_conf?" ?":"";
      return `<tr><td>#${f.id} <span id="ft${f.id}">${esc(f.text)}</span>${lock}${q}</td><td class="muted">${tag}${who}</td><td>${f.w}</td>`+
             `<td style="text-align:right">`+
             `<button class="btn small" onclick="startEdit('${f.id}')">编辑</button> `+
             `<button class="btn small" onclick="actMem('${f.id}','downrank')">降权</button> `+
             `<button class="btn small" onclick="actMem('${f.id}','archive')">归档</button> `+
             `<button class="btn small" onclick="actMem('${f.id}','delete')">删除</button></td></tr>`;
    }).join("");
    document.querySelector("#facts tbody").innerHTML=fv||`<tr><td colspan="4" class="muted">没有事实</td></tr>`;
    renderReviews(d);
    const es=(d.events||[]).map(e=>`<tr><td class="muted">${esc(e.hhmm||"")}</td><td>${esc(e.text||"")}</td></tr>`).join("");
    document.querySelector("#evts tbody").innerHTML=es||`<tr><td colspan="2" class="muted">暂无事件</td></tr>`;
    drawGraph(d.graph||{});
    drawTrends(d.trends||{});
    const MOOD_COLORS={"开心":"#3ecf8e","生气":"#ef6b6b","低落":"#5b8cff","焦虑":"#f5c451","中性":"#8b93a7"};
    const moodsT=document.querySelector("#moods tbody");
    moodsT.innerHTML=(d.moods||[]).length?(d.moods||[]).map((m,i)=>
      `<tr><td class="muted">${esc(m.uid||"")}</td><td><canvas id="moodcv${i}" width="220" height="28" style="vertical-align:middle"></canvas></td></tr>`
    ).join(""):`<tr><td colspan="2" class="muted">暂无判读记录（开启 mood_enable 后生成）</td></tr>`;
    (d.moods||[]).forEach((m,i)=>{
      const cv=document.getElementById("moodcv"+i);
      if(!cv) return;
      const ctx=cv.getContext("2d");
      const seq=(m.recent||[]);
      const pad=6, n=seq.length, step=n>1?(cv.width-2*pad)/(n-1):0;
      seq.forEach((e,j)=>{
        const x=n>1?pad+j*step:cv.width/2, y=cv.height/2;
        if(j>0){
          const px=pad+(j-1)*step;
          ctx.strokeStyle="#3a4050";ctx.lineWidth=1;
          ctx.beginPath();ctx.moveTo(px,y);ctx.lineTo(x,y);ctx.stroke();
        }
        ctx.fillStyle=MOOD_COLORS[e]||"#8b93a7";
        ctx.beginPath();ctx.arc(x,y,5,0,Math.PI*2);ctx.fill();
        ctx.fillStyle="#8b93a7";ctx.font="10px sans-serif";ctx.textAlign="center";
        ctx.fillText(e,x,y-9);
      });
    });
    const tc=(d.tag_cloud||[]).map(t=>{
      const sz=Math.min(16,11+Number(t.n)*0.5);
      return `<button class="btn small" style="font-size:${sz}px" onclick="copyText('/memory_rel ${t.tag.replace(/'/g,'')}').then(()=>toast('已复制：/memory_rel ${t.tag}'))">${esc(t.tag)}<small>·${t.n}</small></button>`;
    }).join(" ");
    document.getElementById("tagcloud").innerHTML=tc||`<span class="muted">暂无标签（多聊几天或配 entity_words 后生成）</span>`;
  }catch(e){
    err.style.display="block";
    err.textContent="读取 status.json 失败：" + e.message + "（确认插件已启用、且面板地址带访问令牌）";
  }
}
async function actReview(id,action){
  if(WRITE && getBridge()){
    try{
      const r=await bridgePost("reviews/"+action,{id:Number(id)});
      if(r&&r.ok){toast(action==="approve"?"已通过":"已忽略");load();}
      else{toast("失败："+((r&&r.error)||"无权限"));}
    }catch(e){
      copyText(`/memory_review ${action==="approve"?"ok":"no"} ${id}`)
        .then(()=>toast("直连失败，已复制确认指令"))
        .catch(()=>toast("已显示指令，请长按复制"));
    }
  }else{
    copyText(`/memory_review ${action==="approve"?"ok":"no"} ${id}`)
      .then(()=>toast("已复制确认指令，发到聊天即可"))
      .catch(()=>toast("已显示指令，请长按复制"));
  }
}

async function actAll(action){
  const n=(window.__reviews||[]).length;
  if(!n){toast("没有待审建议");return;}
  if(!confirm(`确定要${action==="approve"?"全部通过":"全部忽略"}这 ${n} 条建议吗？`)) return;
  if(WRITE && getBridge()){
    try{
      const ids=(window.__reviews||[]).map(x=>x.id);
      const r=await bridgePost("reviews/batch",{action:action,ids:ids});
      if(r&&r.ok){toast(`已处理 ${r.applied||0} 条`+(r.failed?`，失败 ${r.failed}`:""));load();}
      else{toast("失败："+((r&&r.error)||"无权限"));}
    }catch(e){
      copyText(action==="approve"?"/memory_review ok all":"/memory_review no all")
        .then(()=>toast("直连失败，已复制批量指令"))
        .catch(()=>toast("已显示指令，请长按复制"));
    }
  }else{
    copyText(action==="approve"?"/memory_review ok all":"/memory_review no all")
      .then(()=>toast("已复制批量指令，发到聊天即可"))
      .catch(()=>toast("已显示指令，请长按复制"));
  }
}

function renderReviews(d){
  window.__reviews=d.reviews_list||[];
  const rows=(d.reviews_list||[]).map(r=>{
    const kind={merge:"合并",drop:"删除",downrank:"降权",insight:"洞察"}[r.kind]||r.kind;
    return `<tr><td>#${r.id}</td><td>${esc(kind)}</td><td>${esc(r.text||"")}`+
      (r.reason?`<div class="meta">${esc(r.reason)}</div>`:"")+`</td>`+
      `<td style="text-align:right"><button class="btn small" onclick="actReview('${r.id}','approve')">通过</button> `+
      `<button class="btn small" onclick="actReview('${r.id}','reject')">忽略</button>`+
      (WRITE?"":`<div class="meta" style="margin-top:4px">/memory_review ok ${r.id} ｜ no ${r.id}</div>`)+
      `</td></tr>`;
  }).join("");
  document.querySelector("#reviews tbody").innerHTML=rows||`<tr><td colspan="4" class="muted">没有待审建议</td></tr>`;
}

function drawGraph(g){
  const cv=document.getElementById("gcanvas");
  const hint=document.getElementById("ghint");
  if(!cv) return;
  const ctx=cv.getContext("2d");
  ctx.clearRect(0,0,cv.width,cv.height);
  const nodes=(g&&g.nodes)||[], edges=(g&&g.edges)||[];
  if(!nodes.length){ hint.style.display="block"; return; }
  hint.style.display="none";
  const W=cv.width,H=cv.height;
  const pos=new Map();
  for(const n of nodes){
    const ang=Math.random()*Math.PI*2, r=Math.min(W,H)*0.30+Math.random()*20;
    pos.set(n.id,{x:W/2+Math.cos(ang)*r, y:H/2+Math.sin(ang)*r*0.9});
  }
  const edgeSet=new Set((edges||[]).map(e=>`${Math.min(e.a,e.b)}:${Math.max(e.a,e.b)}`));
  for(let it=0;it<60;it++){
    const disp=new Map();
    for(const n of nodes) disp.set(n.id,{x:0,y:0});
    for(let i=0;i<nodes.length;i++) for(let j=i+1;j<nodes.length;j++){
      const a=pos.get(nodes[i].id), b=pos.get(nodes[j].id);
      const dx=b.x-a.x, dy=b.y-a.y;
      const d2=dx*dx+dy*dy||1; const d=Math.sqrt(d2);
      const key=`${Math.min(nodes[i].id,nodes[j].id)}:${Math.max(nodes[i].id,nodes[j].id)}`;
      const spring=edgeSet.has(key)?0.02*d:0;
      const f=(1200/d2-spring)/d;
      disp.get(nodes[i].id).x-=dx*f; disp.get(nodes[i].id).y-=dy*f;
      disp.get(nodes[j].id).x+=dx*f; disp.get(nodes[j].id).y+=dy*f;
    }
    for(const n of nodes){
      const p=pos.get(n.id), dd=disp.get(n.id);
      p.x=Math.max(24,Math.min(W-24,p.x+dd.x*0.15));
      p.y=Math.max(18,Math.min(H-18,p.y+dd.y*0.15));
      p.x+=(W/2-p.x)*0.03; p.y+=(H/2-p.y)*0.03;
    }
  }
  for(const e of edges){
    const a=pos.get(e.a), b=pos.get(e.b);
    if(!a||!b) continue;
    ctx.strokeStyle=`rgba(255,122,69,${Math.min(0.85,0.15+Number(e.w)*0.05)})`;
    ctx.lineWidth=Math.min(4,0.5+Number(e.w)*0.35);
    ctx.beginPath(); ctx.moveTo(a.x,a.y); ctx.lineTo(b.x,b.y); ctx.stroke();
  }
  for(const n of nodes){
    const p=pos.get(n.id);
    const r=3+Math.min(10,Number(n.w)*1.5);
    ctx.beginPath(); ctx.arc(p.x,p.y,r,0,Math.PI*2);
    ctx.fillStyle=n.low_conf?"#f5c451":"#3ecf8e"; ctx.fill();
    ctx.fillStyle="#e6e8ee"; ctx.font="11px sans-serif";
    ctx.textAlign="center";
    ctx.fillText((n.label||"").slice(0,12), p.x, p.y+r+10);
  }
  GLAST={nodes:nodes,edges:edges,pos:pos,byId:new Map(nodes.map(n=>[n.id,n]))};
  cv.onclick=function(ev){
    if(!GLAST) return;
    const rect=cv.getBoundingClientRect();
    const x=(ev.clientX-rect.left)*(cv.width/rect.width);
    const y=(ev.clientY-rect.top)*(cv.height/rect.height);
    let best=null, bd=20*20;
    for(const n of GLAST.nodes){
      const p=GLAST.pos.get(n.id);
      const dx=p.x-x, dy=p.y-y, d2=dx*dx+dy*dy;
      if(d2<bd){bd=d2;best=n;}
    }
    const info=document.getElementById("gnodeinfo");
    if(!best){info.textContent="";return;}
    const neigh=[];
    for(const e of GLAST.edges){
      if(e.a===best.id) neigh.push(GLAST.byId.get(e.b));
      else if(e.b===best.id) neigh.push(GLAST.byId.get(e.a));
    }
    const names=neigh.filter(Boolean).slice(0,6).map(n=>n.label||"").filter(Boolean).join("、");
    info.innerHTML=`「${esc(best.label||"")}」相关：${names||"（暂无共现）"} `;
    const btn=document.createElement("button");
    btn.className="btn small";
    btn.textContent="复制查询指令";
    btn.onclick=()=>copyText(`/memory_links ${best.label}`).then(()=>toast(`已复制：/memory_links ${best.label}`));
    info.appendChild(btn);
  };
}
async function recallTest(){
  const t=document.getElementById("rtext").value.trim();
  const out=document.getElementById("rresult");
  if(!t){out.style.display="none";return;}
  if(WRITE && getBridge()){
    try{
      const r=await bridgePost("facts/recall_test",{text:t});
      out.style.display="block";
      out.textContent=(r&&r.block)?r.block:("（本轮不召回）"+(r&&r.gate?("｜"+r.gate):""));
    }catch(e){
      out.style.display="block";
      out.textContent="直连失败，已复制指令：/cf_recall_test "+t;
      copyText("/cf_recall_test "+t).then(()=>toast("已复制召回调试指令")).catch(()=>toast("/cf_recall_test "+t));
    }
  }else{
    out.style.display="block";
    out.textContent="已复制指令：/cf_recall_test "+t;
    copyText("/cf_recall_test "+t).then(()=>toast("已复制召回调试指令")).catch(()=>toast("/cf_recall_test "+t));
  }
}
function drawTrends(tr){
  const cv=document.getElementById("tcanvas");
  if(!cv) return;
  const ctx=cv.getContext("2d");
  ctx.clearRect(0,0,cv.width,cv.height);
  const days=(tr&&tr.days)||[];
  if(!days.length){ctx.fillStyle="#8b93a7";ctx.font="12px sans-serif";ctx.fillText("暂无按天数据（运行满一天后出现）",20,30);return;}
  const W=cv.width,H=cv.height,pad=30;
  const maxC=Math.max(1,...(tr.chars||[]).map(Number));
  const x=i=>pad+(W-2*pad)*(days.length===1?0.5:i/(days.length-1));
  const y=(v,m)=>H-pad-(v/m)*(H-2*pad);
  ctx.strokeStyle="#3ecf8e";ctx.lineWidth=2;ctx.beginPath();
  (tr.chars||[]).forEach((v,i)=>{const px=x(i),py=y(Number(v),maxC);i?ctx.lineTo(px,py):ctx.moveTo(px,py);});
  ctx.stroke();
  ctx.strokeStyle="#ff7a45";ctx.lineWidth=2;ctx.beginPath();
  (tr.adopt||[]).forEach((v,i)=>{const px=x(i),py=y(Math.min(100,Number(v)),100);i?ctx.lineTo(px,py):ctx.moveTo(px,py);});
  ctx.stroke();
  ctx.fillStyle="#8b93a7";ctx.font="11px sans-serif";ctx.textAlign="center";
  days.forEach((d,i)=>ctx.fillText(d,x(i),H-8));
  ctx.textAlign="left";
  ctx.fillStyle="#3ecf8e";ctx.fillText("— 每日注入字数（字）",pad,16);
  ctx.fillStyle="#ff7a45";ctx.fillText("— 召回采纳率（%）",pad+150,16);
}
load(); setInterval(load, 30000);
