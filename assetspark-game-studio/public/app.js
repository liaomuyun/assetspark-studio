const $ = id => document.getElementById(id);
const workspace=new URLSearchParams(location.search).get('workspace')||'game_prop_repair';
let compare=false;
const types = {foliage_rgba:'植被透贴',pbr_texture:'PBR贴图',mesh_3d:'3D网格',layered_psd:'分层PSD',render_proof:'渲染对照'};
const favorites = ['crate/crate-hero-01.png','foliage/hero_v1_spring.png','pbr_qa/sample_foliage_unpadded_rgba.png','models/island_tree_02.glb','pbr_qa/sample_normal_corrupt.png','models/treasure_chest_pbr.glb','auto_psd/game_2d_character_split.psd'];
const state={rows:[],active:null,tab:'image',type:'',gate:'',query:'',graph:null,viewer:null,viewToken:0,
  reports:new Map(),sheets:new Map(),packets:new Map(),node:null,busy:new Set(),tools:[],config:null};
function el(tag,cls,content) {
  const n=document.createElement(tag);
  if(cls)n.className=cls;
  if(content!=null)n.textContent=content;
  return n;
}
const empty = message=>el('p','empty',message);
const say = message=>{$('activity').textContent=message;$('activity').title=message;};
const fail = error=>say('操作未完成 · '+error.message);
function task(fn){return (...args)=>Promise.resolve().then(()=>fn(...args)).catch(fail);}
async function api(path,body){
  const options=body===undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
  const res=await fetch('/api/'+path+(path.includes('?')?'&':'?')+'workspace='+encodeURIComponent(workspace),{...options,cache:'no-store'});
  const data=await res.json();
  if(!res.ok)throw new Error(data.error?.message||data.error||('HTTP '+res.status));
  return data;
}
const kind = r=>r?.tags?.asset_type?.[0];
const find = id=>state.rows.find(r=>r.asset_id===id);
const filename = r=>r.asset_id.split('/').pop();
function fileUrl(r){
  if(r.metadata?.model_url)return r.metadata.model_url;
  const prefix=workspace.startsWith('custom:')?'/data/workspaces/'+workspace.slice(7)+'/':'/assets/';
  return prefix+r.asset_id.split('/').map(encodeURIComponent).join('/');
}
function preview(r){return r.preview_url||fileUrl(r);}
function summary(r){
  const t=r.metadata?.exported_preview_triangles??r.metadata?.total_triangles??r.metadata?.mesh?.total_triangles;
  return r.width && r.height ? r.width+' × '+r.height : Number.isFinite(t)?t.toLocaleString()+' tris':r.format||'—';
}
function badge(status){
  const b=el('span','gate',status||'UNVERIFIED');b.dataset.status=b.textContent;return b;
}
function thumb(r,cls){
  const img=el('img',cls);img.alt='';img.loading='lazy';img.src=preview(r);return img;
}
function current(){return find(state.active);}
const ticketState = {rows:[], id:undefined, closed:new Set(), channel:'', image:null};
const ticket = ()=>ticketState.rows.find(t=>t.ticket_id===ticketState.id);
function scopeRows(){
  return ticket() ? [...new Set(Object.values(ticket().groups).flat())].map(find).filter(Boolean) : state.rows;
}
function renderVault(){
  const active=ticket(), tabs=$('ticket-tabs');
  tabs.replaceChildren();
  for(const id of [...ticketState.rows.map(t=>t.ticket_id),'']){
    const btn=el('button','',id||'全部');
    btn.setAttribute('aria-pressed',String(id===(ticketState.id||'')));
    btn.onclick=task(()=>activateTicket(id));tabs.append(btn);
  }
  $('ticket-title').textContent=active?active.ticket_id+' · '+active.title:'全部素材';
  $('ticket-version').textContent=active?.version||'';$('ticket-version').hidden=!active;
  $('ticket-status').replaceChildren();
  if(active){
    const pill=badge(active.status==='BLOCKED'?'BLOCKED':active.status==='APPROVED' && active.gate_status==='PASS'?'PASS':'WARN');
    pill.textContent=active.status==='BLOCKED'?'待返修阻断':active.status==='APPROVED'?(active.gate_status==='PASS'?'规格通过':'人工已复核'):'人工复核';
    pill.title=active.gate_status||active.status;const review=el('details','ticket-review'), summary=el('summary');
    summary.append(pill);review.append(summary);
    const body=el('div','review-body'), latest=active.revisions.at(-1);
    if(active.note)body.append(el('p','',active.note));
    if(latest){
      body.append(el('strong','',latest.version+' · '+latest.gate_status));
      for(const item of latest.assets){
        const line=el('p','review-asset');line.title=item.sha256;
        line.append(el('code','',item.asset_id.split('/').pop()),badge(item.gate_status));body.append(line);
      }
    }
    const approve=el('button','','批准工单');
    approve.disabled=active.status==='APPROVED'||!scopeRows().length||state.busy.has(active.ticket_id);
    approve.onclick=task(()=>reviewTicket('approve'));body.append(approve);review.append(body);
    $('ticket-status').append(review);
  }
  $('submit-ticket').disabled=!active || !scopeRows().length || state.busy.has(active.ticket_id);
  paintSelection();
}
async function activateTicket(id){
  ticketState.id=id;
  Object.assign(filters,{ticket_id:id||'',folder:'',scope:'all',q:''});$('search').value='';
  await reloadLibrary();
  const rows=scopeRows(), first=rows.find(r=>r.asset_id===state.active)||find(ticket()?.groups['对照']?.[0]||ticket()?.groups['季相变体']?.[0])||rows[0];
  if(first){await select(first.asset_id);return;}
  state.active=null;state.viewToken++;state.viewer?.clear();ticketState.channel='';compare=false;
  $('context').textContent='—';renderInspector();renderImage();setTab('image');renderVault();
}
function collectPair(r){
  if(versionPair?.id===r.asset_id)return versionPair.urls;
  const report=state.reports.get(r.asset_id);
  if(report?.after_url && report.before_url)return [report.before_url,report.after_url];
  const pair=find(r.compare_pair_id);
  if(!pair){
    const refs=(ticket()?.groups['对照']||[]).map(find).filter(Boolean);
    if(!refs.includes(r))return null;
    return refs.length>=2?[preview(refs[0]),preview(refs[1]),filename(refs[0]),filename(refs[1])]:null;
  }
  const reverse=Number(String(r.version).replace(/\D/g,''))>Number(String(pair.version).replace(/\D/g,''));
  return reverse?[preview(pair),preview(r)]:[preview(r),preview(pair)];
}
function renderImage(){
  const r=current(), host=$('image-host'), frame=$('image-frame');
  host.replaceChildren();host.className='';frame.dataset.bg=$('bg').value;
  const usable=!!r;
  $('freeze').disabled=!r || !!(ticketState.channel && !ticketState.image);
  $('stage-title').textContent=usable?filename(r):'资产预览';
  $('stage-meta').textContent=usable?summary(r):'';
  const pair=usable?collectPair(r):null;
  const peers=scopeRows();
  const mesh=kind(r)==='mesh_3d'?r:peers.find(o=>kind(o)==='mesh_3d');
  $('rerender').disabled=!mesh || state.busy.has(mesh.asset_id);
  $('channels').disabled=!channelOptions().length;
  $('channels').setAttribute('aria-pressed',String(!!ticketState.channel));
  $('channel-bar').hidden=!ticketState.channel;
  $('pair').disabled=!pair && !scopeRows().some(collectPair);
  document.querySelector('[data-tab=model]').disabled=!mesh;
  $('pair').setAttribute('aria-pressed',String(!!(pair&&compare)));
  $('zoom-control').hidden=!usable||compare;
  if(!usable){host.append(empty(state.rows.length?'选择一张贴图或渲染对照。':'拖入素材开始工程'));return;}
  if(ticketState.channel && !ticketState.image){host.append(empty('正在读取通道…'));return;}
  if(compare && pair){
    window.SparkCompareSlider.mount(host,{beforeUrl:pair[0],afterUrl:pair[1],beforeLabel:pair[2]||'V1 · 原图',afterLabel:pair[3]||'V2 · 对照',position:50});
  }else{
    host.className='single';const image=thumb(r,'');image.alt=r.asset_id;image.loading='eager';if(ticketState.channel && ticketState.image)image.src=ticketState.image;host.append(image);
    image.style.width=(Number($('zoom').value)*100)+'%';image.style.height=image.style.width;
  }
}
function checklist(checks){
  const list=el('ul','evidence');
  for(const row of Array.isArray(checks)?checks:[]){
    const li=el('li');li.append(badge(row.status||row.gate_status),document.createTextNode(row.name||row.check||row.label||row.metric||'检查项'));
    if(row.message)li.append(el('p','',row.message));
    list.append(li);
  }
  return list;
}

function renderInspector(updateDetails=true){
  if(updateDetails)paintDetails();
  const r=current(),id=r?.asset_id,report=state.reports.get(id)||r?.qa_summary||{},packet=state.packets.get(id),sheet=state.sheets.get(id)||r?.metadata;
  $('inspect-id').textContent=id||'尚未选择资产';$('gate-badge').replaceChildren(...(r?[badge(r.gate_status)]:[]));
  $('tags').replaceChildren(...(r?[r.version,workspace,types[kind(r)]].map(t=>el('span','',t)):[]));
  $('short-sha').textContent=r?.sha256?.slice(0,12)||'—';$('full-sha').textContent=r?.sha256||'';
  for(const action of ['validate','repair','multiview','live-blender'])$(action).disabled=!r||state.busy.has(id);
  $('repair').disabled ||= !['foliage_rgba','pbr_texture'].includes(kind(r));
  $('live-blender').hidden=kind(r)!=='mesh_3d';
  const checks=report.checks||[];
  $('checks').replaceChildren(checks.length?checklist(checks):empty(r?'运行闸口后查看逐项实测结果。':'等待资产。'));
  const m=report.metrics;
  if(m?.alpha_sha256){
    const d=el('details');d.append(el('summary','','Alpha SHA-256'),el('code','fingerprint',m.alpha_sha256));$('checks').append(d);
  }
  const paired=r && find(r.compare_pair_id);
  const repaired=[r,paired].find(a=>a?.version==='V2' && (a.provenance.script==='backend/ta_compute.py'||/repaired|healed|defringed/.test(a.asset_id)));
  $('repaired').hidden=!repaired;
  if(repaired)$('repaired').href=fileUrl(repaired);
  const original=repaired && (find(repaired.provenance.source)||find(repaired.compare_pair_id));
  $('original').hidden=!original;
  if(original){$('original').href=fileUrl(original);$('original').title='SHA-256 '+original.sha256;}
  $('check-count').textContent=checks.length?checks.length+' 项':'';
  $('sheet').replaceChildren();
  if(sheet?.sheet_url){
    const a=el('a');a.href=sheet.sheet_url;a.target='_blank';a.rel='noopener';
    const img=el('img');img.src=sheet.sheet_url;img.alt='多视图质检报告';a.append(img);$('sheet').append(a);
    const audit=sheet.aggregate_audit_report,entries=sheet.checks||audit?.entries||[];
    if(audit)$('sheet').append(badge(audit.gate_status),document.createTextNode(' · '+audit.total_count+' 项检查'));
    if(entries.length)$('sheet').append(checklist(entries));
  }else $('sheet').append(empty('生成报告后可放大查看诊断图。'));
  $('directive').replaceChildren();
  if(packet){
    const img=el('img');img.src=packet.annotated_url||packet.annotated_data_url;img.alt='冻结帧批注';
    const repair=el('button','','按批注触发修复闸口');repair.disabled=state.busy.has(id);repair.onclick=task(()=>perform('repair',{annotation:packet.repair_payload}));
    $('directive').append(img,el('p','',packet.note||packet.annotations?.map(a=>a.label).filter(Boolean).join(' · ')),el('code','',packet.mask_bbox_norm?.join(' · ')),repair);
  }else $('directive').append(empty('在预览中圈选区域以创建修复指令。'));
}
function setTab(tab){
  state.tab=tab;
  for(const name of ['image','model'])$(name+'-pane').hidden=name!==tab;
  for(const b of document.querySelectorAll('[data-tab]'))b.setAttribute('aria-pressed',String(b.dataset.tab===tab));
  if(tab==='image' && (compare||ticketState.channel)){document.querySelector('[data-tab=image]').setAttribute('aria-pressed','false');}
}
async function loadModel(r){
  const seq=++state.viewToken;$('freeze').disabled=true;$('pose').textContent='—';
  if(!r){state.viewer?.clear();$('view-status').textContent='资产库中尚无已暂存的 3D 模型。';return;}
  $('view-status').textContent='正在载入 '+filename(r)+'…';
  try{
    if(!state.viewer){
      const module=await import('./viewer3d.js?v=4');
      if(seq!==state.viewToken)return;
      state.viewer=module.createViewer($('viewport'),pose=>{
        const fmt=v=>v.map(x=>x.toFixed(2)).join(', ');
        $('pose').textContent='pos ['+fmt(pose.position)+']  ·  target ['+fmt(pose.target)+']  ·  '+pose.triangles.toLocaleString()+' tris';
      });
    }
    if(await state.viewer.load(fileUrl(r)) && seq===state.viewToken){$('view-status').textContent='';$('freeze').disabled=false;}
  }catch(err){if(seq===state.viewToken){$('view-status').textContent='3D 视口载入失败 · '+err.message;fail(err);}}
}
async function select(id,fromNode=false){
  const r=find(id);if(!r)throw new Error('资产未暂存 · '+id);
  if(ticket() && !scopeRows().some(o=>o.asset_id===id)){
    const source=r.provenance?.source;
    if(!scopeRows().some(o=>o.asset_id===source)){
      ticketState.id=ticketState.rows.find(t=>Object.values(t.groups).flat().includes(id))?.ticket_id||'';
      filters.ticket_id=ticketState.id;await reloadLibrary();
    }
  }
  ticketState.channel='';ticketState.image=null;
  versionPair=null;state.active=id;if(!fromNode)state.node=null;
  $('context').textContent=id+' · SHA '+r.sha256.slice(0,7);$('context').title=id;$('zoom').value='1';compare=false;
  renderVault();renderInspector();renderImage();
  if(!state.packets.has(id)){
    api('annotation/latest?asset_id='+encodeURIComponent(id)).then(({packet})=>{
      if(!state.packets.has(id))state.packets.set(id,packet);
      if(state.active===id)renderInspector(false);
    }).catch(fail);
  }
  if(kind(r)==='mesh_3d'){setTab('model');await loadModel(r);}
  else {state.viewToken++;setTab('image');}
}
async function chooseTab(tab){
  ticketState.channel='';compare=false;renderImage();
  const r=current();
  if(tab==='model' && kind(r)!=='mesh_3d'){
    const next=scopeRows().find(o=>kind(o)==='mesh_3d');
    if(next){await select(next.asset_id);return;}
  }
  if(tab==='image' && kind(r)==='mesh_3d'){
    const next=scopeRows().find(o=>kind(o)!=='mesh_3d');
    if(next){await select(next.asset_id);return;}
  }
  setTab(tab);
  if(tab==='model')await loadModel(kind(r)==='mesh_3d'?r:null);
}
async function refresh(){
  const data=await api('library/query');
  ticketState.rows=data.tickets;
  if(ticketState.id===undefined)ticketState.id='';
  state.rows=[...data.items].sort((a,b)=>{
    const rank=r=>{const i=favorites.indexOf(r.asset_id);return i<0?favorites.length:i;};
    return rank(a)-rank(b)||a.asset_id.localeCompare(b.asset_id);
  });
  if(Object.keys(defaults).every(key=>filters[key]===defaults[key])){
    requestNumber++;applyLibrary(data);
  }else await reloadLibrary();
  renderVault();renderBatch();
}
async function perform(action,params={}){
  const r=current();if(!r)throw new Error('请先选择资产');
  const id=r.asset_id;if(state.busy.has(id))return;
  state.busy.add(id);renderInspector();say('执行中 · '+id);
  try{
    if(action==='multiview'){
      const d=await api('multiview-report',{asset_id:id});state.sheets.set(id,d);
    }else if(action==='render'){
      state.sheets.set(id,await api('blender/inspect',{asset_id:id,render_multiview:true}));
    }else if(action==='blender'){
      const report=await api('validate-asset',{asset_id:id,params:{...policy(),live_blender:true,render_multiview:true}});
      state.reports.set(id,report);
      if(report.metrics?.sheet_url)state.sheets.set(id,{sheet_url:report.metrics.sheet_url,checks:report.checks});
      await refresh();
    }else{
      const report=await api('validate-asset',{asset_id:id,auto_fix:action==='repair',params:{...policy(),...params}});
      if(!report.repaired_asset)state.reports.set(id,report);
      else state.reports.delete(id);
      if(report.repaired_asset)state.reports.set(report.repaired_asset,report);
      await refresh();
      if(report.repaired_asset && state.active===id && find(report.repaired_asset))await select(report.repaired_asset);
      else if(state.active===id){if(report.after_url)compare=true;renderImage();}
    }
    say('已完成 · '+id);
  }finally{state.busy.delete(id);renderInspector();$('rerender').disabled=!scopeRows().some(o=>kind(o)==='mesh_3d');}
}
async function selectNode(node,ctx){
  state.node=node.id; $('graph-context').textContent=node.label||node.text||node.id;
  const id=ctx.spark?.asset_id;
  if(id && find(id)){
    setMode('split');openView('work');
    await select(id,true);
    $('asset-list').querySelector('[aria-current=true]')?.scrollIntoView({block:'nearest'});
  }else if(id){renderInspector();throw new Error('节点绑定资产尚未暂存 · '+id);}
  else{
    renderInspector();
    const action={validate_asset:'validate',repair_asset:'repair',multiview:'multiview'}[ctx.spark?.action];
    if(action)await perform(action);
  }
}
async function imageFrame(){
  const host=$('image-host');
  const bounds=host.getBoundingClientRect();
  const frame=document.createElement('canvas');
  frame.width=Math.max(1,Math.round(bounds.width));frame.height=Math.max(1,Math.round(bounds.height));
  const ctx=frame.getContext('2d');
  function backdrop(){
    const bg=$('bg').value;
    ctx.fillStyle=bg==='dark'?'#09090b':bg==='light'?'#f4f4f5':'#27272a';
    ctx.fillRect(0,0,frame.width,frame.height);
    if(bg==='grid'){
      ctx.fillStyle='#3a3a40';
      for(let y=0;y<frame.height;y+=10){
        for(let x=(y%20?10:0);x<frame.width;x+=20)ctx.fillRect(x,y,10,10);
      }
    }
  }
  async function draw(img){
    await img.decode();
    const rect=img.getBoundingClientRect(),scale=Math.min(rect.width/img.naturalWidth,rect.height/img.naturalHeight);
    const w=img.naturalWidth*scale,h=img.naturalHeight*scale;
    ctx.drawImage(img,rect.left-bounds.left+(rect.width-w)/2,rect.top-bounds.top+(rect.height-h)/2,w,h);
  }
  backdrop();
  const after=host.querySelector('.sk-after');
  if(after){
    await draw(after);
    const split=frame.width*Number(host.querySelector('.sk-range').value)/100;
    ctx.save();ctx.beginPath();ctx.rect(0,0,split,frame.height);ctx.clip();
    backdrop();await draw(host.querySelector('.sk-before'));ctx.restore();
    ctx.fillStyle='#f4f4f5';ctx.fillRect(split,0,2,frame.height);
  }else await draw(host.querySelector('img'));
  return frame;
}
async function freeze(is3d){
  const r=current();if(!r)return;
  const viewer=state.viewer;
  if(is3d && !viewer?.ready)throw new Error('请先载入模型');
  const source=is3d?viewer.canvas:await imageFrame();
  await window.SparkFreezeAnnotator.open({sourceElOrDataUrl:source,assetId:r.asset_id,assetVersion:r.version,
    mediaKind:is3d?'3d':'2d',cameraPose:is3d?viewer.pose():null,renderFrame:is3d?viewer.render:undefined,
    apiEndpoint:'/api/annotate?workspace='+encodeURIComponent(workspace),presets:kind(r)==='foliage_rgba'?['叶片边缘渗白','半透明噪点待清理']:['材质槽复核','通道方向复核','局部细节返修'],
    onSubmitted:packet=>{reloadLibrary().catch(fail);state.packets.set(r.asset_id,packet);renderInspector();say('已保存批注 · '+r.asset_id);}});
}
function rpcExample(){
  const method=$('rpc-method').value,id=state.active;
  const rows=state.rows,first=type=>rows.find(r=>kind(r)===type)?.asset_id;
  const args={
    assetspark_manifest_search:{q:'',limit:5},assetspark_validate_asset:{asset_id:id},
    assetspark_repair_foliage_voronoi:{asset_id:first('foliage_rgba')},assetspark_audit_pbr_texture:{asset_id:first('pbr_texture')},
    assetspark_blender_inspect_mesh:{asset_id:first('mesh_3d')},assetspark_check_asset_multiview:{asset_id:id},
    assetspark_freeze_frame_annotate:{asset_id:id,annotations:[{type:'rect',bbox_norm:[.2,.2,.5,.5],severity:'note',label:'复核区域'}]},
    assetspark_canvas_io:{action:'load'}};
  $('rpc-args').value=JSON.stringify(args[method]||{},null,2);
}
async function mcp(){

  const [list,config]=await Promise.all([api('mcp/tools'),api('mcp/config')]);
  state.tools=list.tools;state.config=config;
  $('rpc-method').replaceChildren(...state.tools.map(t=>new Option(t.name,t.name)));
  $('rpc-method').value='assetspark_manifest_search';
  $('config').textContent=JSON.stringify(config,null,2);rpcExample();
}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=task(()=>chooseTab(b.dataset.tab)));
$('bg').onchange=()=>{for(const id of ['image-frame','viewport'])$(id).dataset.bg=$('bg').value;state.viewer?.render();};
$('zoom').oninput=()=>{const img=$('image-host').querySelector('img');if(img){img.style.height=img.style.width=Number($('zoom').value)*100+'%';}};
$('shaders').onclick=e=>{const b=e.target.closest('[data-shader]');if(!b||!state.viewer)return;state.viewer.shade(b.dataset.shader);
  for(const opt of $('shaders').children)opt.setAttribute('aria-pressed',String(b===opt));};
$('reset-camera').onclick=()=>state.viewer?.reset();
$('freeze').onclick=task(()=>freeze(state.tab==='model'));
for(const action of ['validate','repair','multiview','live-blender'])$(action).onclick=task(()=>perform(action==='live-blender'?'blender':action));
$('save-graph').onclick=task(async()=>{if(!state.graph)throw new Error('蓝图尚未载入');await api('canvas',state.graph.getCanvasData());say('已保存 assetspark_pipeline.canvas');});
$('rpc-method').onchange=rpcExample;
$('rpc-run').onclick=task(async()=>{
  $('rpc-result').textContent='执行中…';
  try{
    const d=await api('mcp/rpc',{jsonrpc:'2.0',id:Date.now(),method:'tools/call',params:{name:$('rpc-method').value,arguments:JSON.parse($('rpc-args').value)}});
    $('rpc-result').textContent=JSON.stringify(d,null,2);await refresh();renderInspector();
  }catch(err){$('rpc-result').textContent=err.message;throw err;}
});
$('copy-config').onclick=task(async()=>{await navigator.clipboard.writeText($('config').textContent);say('已复制 MCP 配置');});

const selectedIds=new Set(), batchResults=new Map();
let files=[], documents=[], activeDoc='';
function policy(){
  for(const id of ['erode','halo','budget'])if(!$(id).reportValidity())throw new Error('请检查闸口阈值');
  return {erode_px:+$('erode').value, halo_max:+$('halo').value, tri_budget:+$('budget').value, enforce_pot:$('pot').checked};
}
$('erode').oninput=()=>{$('radius').value=$('erode').value+' px';};
$('pair').onclick=task(async()=>{
  const r=collectPair(current())?current():scopeRows().find(collectPair);
  if(!r)return;
  if(r!==current())await select(r.asset_id);
  ticketState.channel='';compare=!compare;setTab('image');renderImage();
});
function channelOptions(){
  const rows=scopeRows(), active=current();
  const textures=rows.filter(r=>['pbr_texture','foliage_rgba'].includes(kind(r)) ||
    ticket()?.groups['贴图']?.includes(r.asset_id));
  const ordered=textures.includes(active)?[active,...textures.filter(r=>r!==active)]:textures;
  const options=[];
  const add=(label,row,component)=>{if(row)options.push({label,row,component});};
  const match=re=>ordered.find(r=>re.test(filename(r)));
  const orm=match(/orm(?:[_.]|$)/i);
  const rgba=ordered.find(r=>kind(r)==='foliage_rgba')||ordered[0];
  add('BaseColor',match(/basecolor|albedo/i)||ordered.find(r=>kind(r)==='foliage_rgba'));
  add('Normal',match(/normal/i));
  add('ORM',orm);
  const rough=match(/roughness/i);
  add('Roughness',rough||orm,rough?null:1);
  add('Alpha',rgba,3);
  add('Heatmap',ordered.find(r=>['pbr_texture','foliage_rgba'].includes(kind(r))));
  return options;
}
async function showChannel(option){
  const {label,row,component}=option;
  await select(row.asset_id);
  if(state.active!==row.asset_id)return;
  ticketState.channel=label;
  const token=state.viewToken;
  const valid=()=>state.viewToken===token && ticketState.channel===label;
  const bar=$('channel-bar');bar.replaceChildren();
  for(const opt of channelOptions()){
    const b=el('button','',opt.label);b.setAttribute('aria-pressed',String(opt.label===label));
    b.onclick=task(()=>showChannel(opt));bar.append(b);
  }
  setTab('image');renderImage();
  let src=preview(row);
  if(label==='Heatmap'){
    const metrics=state.reports.get(row.asset_id)?.metrics||row.qa_summary?.metrics;
    src=metrics?.heatmap_url||(await api('audit/pbr',{asset_id:row.asset_id})).heatmap_url;
  }else if(component!=null){
    const img=new Image();img.src=src;await img.decode();
    if(!valid())return;
    const canvas=document.createElement('canvas');canvas.width=img.naturalWidth;canvas.height=img.naturalHeight;
    const ctx=canvas.getContext('2d');ctx.drawImage(img,0,0);
    const pixels=ctx.getImageData(0,0,canvas.width,canvas.height);
    for(let i=0;i<pixels.data.length;i+=4){
      const v=pixels.data[i+component];pixels.data[i]=pixels.data[i+1]=pixels.data[i+2]=v;pixels.data[i+3]=255;
    }
    ctx.putImageData(pixels,0,0);src=canvas.toDataURL();
  }
  if(valid()){
    ticketState.image=src;renderImage();$('stage-title').textContent=label+' · '+filename(row);
  }
}
$('channels').onclick=task(()=>showChannel(channelOptions()[0]));
$('rerender').onclick=task(async()=>{
  const mesh=kind(current())==='mesh_3d'?current():scopeRows().find(r=>kind(r)==='mesh_3d');
  if(!mesh)return;
  // Rendering uses the selected mesh even if WebGL is unavailable.
  const load=select(mesh.asset_id);
  await perform('render');await load;
});
$('new-ticket').onclick=()=>{
  $('ticket-form').reset();
  $('ticket-assets').replaceChildren(...state.rows.map(r=>new Option(r.asset_id,r.asset_id,false,r.asset_id===state.active)));
  $('ticket-dialog').showModal();$('ticket-name').focus();
};
$('cancel-ticket').onclick=()=>$('ticket-dialog').close();
$('ticket-form').onsubmit=e=>{
  e.preventDefault();
  const submit=e.submitter;submit.disabled=true;
  task(async()=>{
    try{
      const result=await api('tickets',{workspace,title:$('ticket-name').value,note:$('ticket-note').value,
        asset_ids:[...$('ticket-assets').selectedOptions].map(o=>o.value)});
      await refresh();await activateTicket(result.ticket.ticket_id);$('ticket-dialog').close();
    }finally{submit.disabled=false;}
  })();
};
async function reviewTicket(action){
  const id=ticketState.id;if(!id||state.busy.has(id))return;
  state.busy.add(id);renderVault();say('正在复核工单素材…');
  try{
    const result=await api('tickets',{workspace,ticket_id:id,action});
    await refresh();renderInspector();say(id+' · '+result.ticket.version+' · '+result.ticket.gate_status);
  }finally{state.busy.delete(id);renderVault();}
}
$('submit-ticket').onclick=task(()=>reviewTicket('submit_revision'));
function openView(id){
  document.querySelectorAll('.view').forEach(view=>view.hidden=view.id!==id);
  document.querySelectorAll('[data-view]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.view===id)));
  if(id==='versions')task(showVersions)();
  if(id==='graph')requestAnimationFrame(()=>state.graph?.fitToView());
  if(id==='work')state.viewer?.resize();
}
document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>openView(b.dataset.view));
function changeWorkspace(id){location.search=new URLSearchParams({workspace:id});}
$('workspace').onchange=e=>{if(e.target.value==='new'){e.target.value=workspace;$('new-workspace').click();}else changeWorkspace(e.target.value);};
$('new-workspace').onclick=task(async()=>{
  const name=prompt('新工程名称');
  if(name?.trim())changeWorkspace((await api('workspaces',{name})).id);
});
function prepareImport(list){
  files=Array.from(list);
  if(!files.length)return;
  if(files.some(f=>f.size>48*1024*1024))throw new Error('单个文件上限为 48 MB');
  $('import-names').textContent=files.map(f=>f.name).join('、');
  $('import-dialog').showModal();
}
$('import').onclick=()=>$('upload').click();
$('upload').onchange=task(e=>{prepareImport(e.target.files);e.target.value='';});
document.addEventListener('dragover',e=>{if(e.dataTransfer.types.includes('Files')){e.preventDefault();document.body.classList.add('drag');}});
document.addEventListener('dragleave',e=>{if(!e.relatedTarget)document.body.classList.remove('drag');});
document.addEventListener('drop',e=>{document.body.classList.remove('drag');const dropped=Array.from(e.dataTransfer.files);if(dropped.length)task(()=>prepareImport(dropped))();});
document.addEventListener('drop',e=>e.preventDefault());
function base64(file){
  return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onerror=()=>reject(reader.error);
    reader.onload=()=>resolve(reader.result.split(',')[1]);reader.readAsDataURL(file);});
}
$('import-dialog').onclose=task(async()=>{
  if($('import-dialog').returnValue!=='import')return;
  let last, destination=ticketState.id;
  try{
    for(const file of files){
      say('正在导入 · '+file.name);
      const raster=/\.(png|jpe?g|webp)$/i.test(file.name);
      const result=await api('assets/upload',{workspace,ticket_id:destination||null,filename:file.name,data_b64:await base64(file),
        asset_type:raster?$('upload-kind').value||null:null,material_slot:$('upload-slot').value||null});
      last=result.asset.asset_id;destination=result.ticket_id;
    }
  }finally{
    if(last){Object.assign(filters,defaults,{ticket_id:destination});$('search').value='';ticketState.id=destination;}
    await refresh();if(last){openView('work');await select(last);}
  }
  say('已导入 '+files.length+' 个文件');
});
function renderBatch(){
  const table=$('batch-list');table.replaceChildren();
  for(const r of state.rows){
    const tr=el('tr'), cell=el('td'), input=el('input'), result=batchResults.get(r.asset_id);
    input.type='checkbox';input.checked=selectedIds.has(r.asset_id);input.ariaLabel=r.asset_id;
    input.onchange=()=>{if(input.checked)selectedIds.add(r.asset_id);else selectedIds.delete(r.asset_id);syncSelection();};
    cell.append(input);const status=el('td');status.append(badge(result?.status||r.gate_status));if(result?.report.error)status.append(el('small','',result.report.error));
    tr.append(cell,el('td','',r.asset_id),status,el('td','',result?result.elapsed_ms.toFixed(1)+' ms':'—'));table.append(tr);
  }
  syncSelection();
}
function syncSelection(){
  paintBulk();
  for(const c of $('asset-list').querySelectorAll('[data-asset] input[type=checkbox]'))c.checked=selectedIds.has(c.closest('[data-asset]').dataset.asset);
  $('select-all').checked=!!state.rows.length && selectedIds.size===state.rows.length;
  $('select-all').indeterminate=selectedIds.size>0&&!$('select-all').checked;
  $('batch-run').disabled=$('batch-export').disabled=!selectedIds.size;
}
$('select-all').onchange=e=>{selectedIds.clear();if(e.target.checked)state.rows.forEach(r=>selectedIds.add(r.asset_id));renderBatch();};
$('batch-run').onclick=task(async()=>{
  $('batch-run').disabled=true;say('正在运行批量检查…');
  try{
    const result=await api('batch/validate',{workspace,asset_ids:[...selectedIds],policy:policy()});
    result.results.forEach(r=>batchResults.set(r.asset_id,r));
    $('batch-summary').textContent=Object.entries(result.summary).map(([k,v])=>k+' '+v).join('　');
    await refresh();renderInspector();say('批量检查完成');
  }finally{syncSelection();}
});
async function downloadBundle(asset_ids){
  say('正在复检并打包交付文件…');
  const result=await api('export/bundle',{workspace,asset_ids,policy:policy()});
  const a=el('a');a.href=result.download_url;a.download=result.filename;a.click();
  say(result.filename+' · '+result.file_count+' 文件 · '+result.size_kb.toFixed(1)+' KiB');
  await refresh();renderInspector();
}
$('batch-export').onclick=task(()=>downloadBundle([...selectedIds]));
$('export').onclick=task(()=>downloadBundle(state.rows.map(r=>r.asset_id)));
function previewDoc(){
  const host=$('doc-preview');host.replaceChildren();let list=null,code=null;
  for(const line of $('editor').value.split('\n')){
    if(line.startsWith('```')){if(code)code=null;else{code=el('pre');host.append(code);}continue;}
    if(code){code.append(document.createTextNode(line+'\n'));continue;}
    if(/^[-*] /.test(line)){if(!list){list=el('ul');host.append(list);}list.append(el('li','',line.slice(2)));continue;}
    list=null;const heading=/^(#{1,6})\s+(.*)/.exec(line);
    if(line.trim())host.append(heading?el('h'+heading[1].length,'',heading[2]):el('p','',line));
  }
}
const dirty=()=>activeDoc && documents.find(d=>d.filename===activeDoc)?.content!==$('editor').value;
window.addEventListener('beforeunload',e=>{if(dirty()){e.preventDefault();e.returnValue='';}});
function showDoc(name){
  activeDoc=name;$('doc-title').textContent=name;$('editor').value=documents.find(d=>d.filename===name)?.content||'';
  const tree=$('doc-tree');tree.replaceChildren();
  for(const d of documents){
    const b=el('button','',d.filename);b.setAttribute('aria-current',String(d.filename===name));
    b.onclick=()=>{if(!dirty()||confirm('放弃当前文档的未保存修改？'))showDoc(d.filename);};tree.append(b);
  }
  previewDoc();
}
$('editor').oninput=previewDoc;
$('save-doc').onclick=task(async()=>{
  const result=await api('docs',{workspace,filename:activeDoc,content:$('editor').value});documents=result.docs;say('已保存 · '+activeDoc);
});
$('new-doc').onclick=task(async()=>{
  if(dirty()&&!confirm('放弃当前文档的未保存修改？'))return;
  let name=prompt('Markdown 文件名');if(!name?.trim())return;name=name.trim();if(!name.endsWith('.md'))name+='.md';
  if(documents.some(d=>d.filename===name))throw new Error('同名文档已存在');
  documents=(await api('docs',{workspace,filename:name,content:'# '+name.slice(0,-3)+'\n'})).docs;showDoc(name);
});
async function start(){
  const ws=await api('workspaces');$('workspace').replaceChildren(...ws.workspaces.filter(w=>w.id!=='all_assets'||workspace==='all_assets').map(w=>new Option(w.name,w.id)));$('workspace').add(new Option('+ 新建工程','new'));$('workspace').value=workspace;
  await refresh();if(state.rows.length)await select(state.rows[0].asset_id);else renderInspector();
  const [health,graph,specs]=await Promise.all([api('health'),api('canvas'),api('docs'),mcp()]);
  $('blender-status').dataset.status=health.blender_available?'PASS':'WARN';
  $('blender-status').title=health.blender_available?health.blender_path:'Blender 不可用';
  state.graph=window.SparkCanvasGraph.mount($('graph-host'),{data:graph,filename:'assetspark_pipeline.canvas',onSelectNode:task(selectNode)});
  paintDetails();documents=specs.docs;if(documents.length)showDoc(documents[0].filename);
  say('就绪 · '+state.rows.length+' 项资产');
}


const defaults={scope:'all',folder:'',ticket_id:'',q:'',search_mode:'keyword',asset_type:'',fmt:'',date_range:'all',
  annotated:'all',size_bucket:'all',color_hex:'',sort_by:'updated_at',sort_dir:'desc'};
const filters={...defaults}, closedFolders=new Set();
let library=null, requestNumber=0, mode='grid', detailTab='info', reference=null, refFormat='markdown', versionPair=null;
let quickId='', searchTimer, toastTimer, colorChoice='';
function button(label,fn,title){
  const b=el('button','',label);b.type='button';b.onclick=task(fn);if(title)b.title=b.ariaLabel=title;return b;
}
function segment(host,entries,value,fn){
  host.replaceChildren(...Object.entries(entries).map(([key,label])=>{
    const b=button(label,()=>fn(key));b.setAttribute('aria-pressed',key===value);return b;
  }));
}
function toast(msg,link=false){
  clearTimeout(toastTimer);$('toast').replaceChildren(document.createTextNode(msg));
  if(link)$('toast').append(button('查看托盘',openTray));
  $('toast').hidden=false;toastTimer=setTimeout(()=>$('toast').hidden=true,3500);
}
async function copyText(value){await navigator.clipboard.writeText(value);toast('已复制');}
async function reloadLibrary(){
  const seq=++requestNumber, result=await api('library/query?'+new URLSearchParams(filters));
  if(seq!==requestNumber)return;
  applyLibrary(result);
}
function applyLibrary(result){
  library=result;
  const updates=new Map(result.items.map(r=>[r.asset_id,r]));
  state.rows=state.rows.map(r=>updates.get(r.asset_id)||r);
  paintLibrary();paintSide();paintDetails();paintBulk();syncTrayCount();
}
async function mutate(route,body){
  await api('library/'+route,body);
  // Refresh the active asset even when an edit removes it from the current filter.
  await refresh();
}
async function selectScope(scope='all',folder=''){
  Object.assign(filters,{scope,folder,ticket_id:''});ticketState.id='';
  renderVault();await reloadLibrary();
  if(library.items.length&&!library.items.some(r=>r.asset_id===state.active))await select(library.items[0].asset_id);
}
function filter(key,value){filters[key]=value;return reloadLibrary();}
function setMode(value){
  mode=value;$('panes').dataset.mode=mode;
  $('split-axis').hidden=mode!=='split';$('back-library').hidden=mode!=='stage';
  $('card-size').hidden=!['grid','split'].includes(mode);
  segment($('modes'),{grid:'网格',list:'列表',split:'分屏',stage:'单图检视'},mode,setMode);
  if(library)paintLibrary();
  requestAnimationFrame(()=>state.viewer?.resize());
}
function setupFilters(){
  const controls=[
    ['asset_type','类型',{'':'全部类型',...types}],['fmt','格式',{'':'全部格式',PNG:'PNG',GLB:'GLB',PSD:'PSD',WEBP:'WEBP',JPG:'JPG'}],
    ['date_range','日期',{all:'全部日期',today:'今日','7d':'近 7 天','30d':'近 30 天'}],
    ['annotated','批注',{all:'全部批注',yes:'有批注',no:'无批注'}],['size_bucket','尺寸',{all:'全部尺寸','2k_plus':'2K+ (≥2048)','1k':'1K (1024+)','under_1k':'<1024',mesh_3d:'3D 网格'}],
    ['sort_by','排序',{updated_at:'更新时间',title:'标题 A-Z',size_bytes:'文件大小',pixels:'尺寸像素',annotations:'批注数',relevance:'语义相关'}]];
  const host=$('filters');host.replaceChildren();
  for(const [key,title,options] of controls){
    if(key==='sort_by'){const colors=el('div','swatches');colors.id='filter-colors';host.append(el('small','','主色'),colors);}
    const s=el('select');s.title=s.ariaLabel=title;s.dataset.filter=key;
    for(const [v,t] of Object.entries(options))s.add(new Option(t,v));s.onchange=task(()=>filter(key,s.value));host.append(s);
  }
  const direction=button('↓',()=>filter('sort_dir',filters.sort_dir==='asc'?'desc':'asc'),'排序方向');direction.id='direction';
  host.append(direction,button('重置',()=>{Object.assign(filters,defaults);ticketState.id='';$('search').value='';renderVault();return reloadLibrary();}));
}
function swatch(hex,fn,active=false){
  const b=button('',fn,hex);b.className='swatch';b.style.backgroundColor=hex;b.setAttribute('aria-pressed',active);return b;
}
function chooseColor(hex){return filter('color_hex',filters.color_hex===hex?'':hex);}
const scopes={all:'⊞ 全部资源',favorites:'⚑ 我的收藏',recent:'◷ 最近添加',annotated:'✎ 已批注资源'};
function paintSide(){
  const snap=library.library_state;
  segment($('smart'),Object.fromEntries(Object.entries(scopes).map(([k,v])=>[k,v+'　'+library.smart_counts[k]])),filters.folder||filters.ticket_id?'':filters.scope,selectScope);
  function tree(node){
    const wrap=el('div','tree-node'), line=el('div','folder-line');
    const expand=button(node.children.length?(closedFolders.has(node.path)?'▸':'▾'):'·',()=>{
      if(closedFolders.has(node.path))closedFolders.delete(node.path);else closedFolders.add(node.path);paintSide();
    },'展开或折叠目录');expand.disabled=!node.children.length;
    const jump=button(node.name+'　'+node.count,()=>selectScope('all',node.path),node.path);
    jump.setAttribute('aria-pressed',!!node.path&&filters.folder===node.path);line.append(expand,jump);
    line.oncontextmenu=e=>contextMenu(e,'folder',node.path);wrap.append(line);
    if(!closedFolders.has(node.path))for(const child of node.children)wrap.append(tree(child));
    return wrap;
  }
  $('folders').replaceChildren(tree(library.folder_tree));
  $('fav-title').textContent='☆ 收藏文件夹 ('+snap.favorite_folders.length+')';
  $('folder-pins').replaceChildren(...snap.favorite_folders.map(p=>button(p||'项目根目录',()=>selectScope('all',p))));
  if(!snap.favorite_folders.length)$('folder-pins').append(empty('右键文件夹即可收藏'));
  $('shortcuts').replaceChildren(...snap.shortcuts.map(s=>{
    const row=el('div','pin-row');row.append(button(s.label||s.target,()=>jumpTo(s.kind,s.target)),
      button('×',()=>mutate('shortcut',{action:'remove',target:s.id}),'移除快捷入口'));return row;
  }));
  if(!snap.shortcuts.length)$('shortcuts').append(empty('拖入资源，或点击 + 添加'));
}
async function jumpTo(k,target){
  if(k==='folder')return selectScope('all',target);
  Object.assign(filters,defaults);$('search').value='';await selectScope();setMode('split');await select(target);
}
function pin(kind,target){return mutate('shortcut',{action:'add',kind,target});}
function favorite(r){return mutate('favorite',{asset_id:r.asset_id,enabled:!r.is_favorite});}
function contextMenu(e,k,target){
  e.preventDefault();const menu=$('context-menu');menu.replaceChildren();
  const add=(label,fn)=>menu.append(button(label,()=>{menu.hidden=true;return fn();}));
  if(k==='folder'){
    const on=library.library_state.favorite_folders.includes(target);
    add(on?'取消收藏文件夹':'☆ 收藏文件夹',()=>mutate('folder-favorite',{folder:target,enabled:!on}));
  }else{
    const r=find(target);add('放大检视',()=>openAsset(r));add(r.is_favorite?'取消收藏':'☆ 收藏资源',()=>favorite(r));
  }
  add('加入快捷入口',()=>pin(k,target));add(k==='folder'?'引用目录给 Agent':'引用给 Agent',()=>addRefs([{kind:k,target}]));
  menu.hidden=false;menu.style.left=Math.min(e.clientX,innerWidth-menu.offsetWidth)+'px';menu.style.top=Math.min(e.clientY,innerHeight-menu.offsetHeight)+'px';
}
function checked(r){
  const c=el('input');c.type='checkbox';c.checked=selectedIds.has(r.asset_id);c.ariaLabel='选择 '+filename(r);
  c.onclick=e=>e.stopPropagation();c.ondblclick=e=>e.stopPropagation();
  c.onchange=()=>{if(c.checked)selectedIds.add(r.asset_id);else selectedIds.delete(r.asset_id);renderBatch();};return c;
}
function dot(r){const d=el('i','status-dot');d.dataset.status=r.gate_status;d.title=r.gate_status;return d;}
function bindAsset(n,r){
  n.dataset.asset=r.asset_id;n.draggable=true;n.tabIndex=0;n.title=r.asset_id;
  n.ondragstart=e=>e.dataTransfer.setData('application/x-assetspark',r.asset_id);
  n.oncontextmenu=e=>contextMenu(e,'asset',r.asset_id);
  n.onclick=task(e=>{if(!e.target.closest('button,input'))return select(r.asset_id);});
  n.ondblclick=task(e=>{if(!e.target.closest('button,input'))return openAsset(r);});
  n.onkeydown=task(e=>{if(e.key==='Enter'&&e.target===n)return openAsset(r);});
}
async function openAsset(r,layout='split'){setMode(layout);await select(r.asset_id);}
function card(r){
  const n=el('article','asset-card'), visual=el('div','card-preview'), actions=el('div','card-actions');
  const star=button(r.is_favorite?'★':'☆',()=>favorite(r),'收藏资源');star.classList.toggle('on',r.is_favorite);
  actions.append(checked(r),star);visual.append(thumb(r),el('small','format',r.format_badge),actions);
  const meta=el('div','card-meta'), line=el('div','card-line');line.append(dot(r),el('small','',types[kind(r)]+' · '+summary(r)));
  if(r.annotation_count)line.append(el('small','','✎ '+r.annotation_count));
  meta.append(el('strong','',filename(r)),line);
  if(filters.search_mode==='ai'&&r.match_reasons.length)meta.append(el('small','reason',r.match_reasons.join(' · ')));
  n.append(visual,meta);bindAsset(n,r);return n;
}
function listView(){
  const t=el('table','library-table'),h=t.createTHead().insertRow();
  for(const [name,key] of [['预览'],['标题','title'],['格式/类型'],['目录'],['尺寸','pixels'],['大小','size_bytes'],['批注','annotations'],['更新时间','updated_at'],['闸口'],['引用']]){
    const th=el('th');th.append(key?button(name,()=>{filters.sort_dir=filters.sort_by===key&&filters.sort_dir==='asc'?'desc':'asc';return filter('sort_by',key);}):name);h.append(th);
  }
  const body=t.createTBody();
  for(const r of library.items){
    const tr=body.insertRow();tr.insertCell().append(checked(r),thumb(r));
    for(const v of [filename(r),r.format_badge+' · '+types[kind(r)],r.folder,summary(r),r.size_human,r.annotation_count,localDate(r.mtime_iso)])tr.insertCell().textContent=v;
    tr.insertCell().append(dot(r),r.gate_status);tr.insertCell().append(button('↗',()=>addRefs([{kind:'asset',target:r.asset_id}]),'引用给 Agent'));bindAsset(tr,r);
  }return t;
}
function localDate(s){return new Date(s).toLocaleString('zh-CN',{hour12:false});}
function paintLibrary(){
  const label=filters.ticket_id||scopes[filters.scope].slice(2);
  $('breadcrumb').textContent=[label,filters.folder].filter(Boolean).join(' / ');
  $('library-heading').textContent=filters.folder.split('/').pop()||label;$('asset-count').textContent=library.total+' 项';
  segment($('search-modes'),{keyword:'关键词',ai:'AI 语义'},filters.search_mode,v=>{filters.sort_by=v==='ai'?'relevance':'updated_at';return filter('search_mode',v);});
  for(const s of document.querySelectorAll('[data-filter]'))s.value=filters[s.dataset.filter];
  $('direction').textContent=filters.sort_dir==='asc'?'↑':'↓';
  $('filter-colors').replaceChildren(...library.facets.palette_swatches.slice(0,8).map(c=>swatch(c,()=>chooseColor(c),c===filters.color_hex)));
  const list=$('asset-list');list.className=mode==='list'?'dense':'cards';
  list.replaceChildren(...(library.total?(mode==='list'?[listView()]:library.items.map(card)):[empty('没有匹配的资源')]));
  paintSelection();
}
function paintSelection(){
  $('asset-list').querySelectorAll('[data-asset]').forEach(n=>n.setAttribute('aria-current',n.dataset.asset===state.active));
}
function paintBulk(){
  const ids=[...selectedIds],host=$('bulk');host.hidden=!ids.length;if(!ids.length)return;
  host.replaceChildren(el('strong','','已选 '+ids.length+' 项'),button('批量收藏',async()=>{
    for(const id of ids)await api('library/favorite',{asset_id:id,enabled:true});await refresh();
  }),button('批量加标签',async()=>{
    const tag=prompt('添加标签')?.trim();if(!tag)return;
    for(const id of ids)await api('library/meta',{asset_id:id,custom_tags:[...new Set([...find(id).custom_tags,tag])]});await refresh();
  }),button('批量引用给 Agent',()=>addRefs(ids.map(target=>({kind:'asset',target})))),
  button('批量跑闸口',()=>$('batch-run').click()),button('打包 .ZIP',()=>downloadBundle(ids)),button('清空选择',()=>{
    selectedIds.clear();renderBatch();paintLibrary();
  }));
}

function group(title,...children){
  const section=el('section','detail-group');section.append(el('h3','',title),...children);return section;
}
async function annotateCurrent(){
  if(!current())return;
  if(!['split','stage'].includes(mode))setMode('split');
  await new Promise(requestAnimationFrame);
  if(state.tab==='model'&&!state.viewer?.ready)await loadModel(current());
  await freeze(state.tab==='model');
}
function paintDetails(){
  const r=current(),marks=library?.annotations_by_asset[r?.asset_id]||[];
  segment($('detail-tabs'),{info:'信息',notes:'批注 ('+(marks.length+(r?.notes?.length||0))+')',gate:'闸口'},detailTab,k=>{detailTab=k;paintDetails();});
  for(const id of ['info','notes','gate'])$(id).hidden=id!==detailTab;
  $('ref-current').disabled=!r;
  if(!r){$('info').replaceChildren(empty('选择资源以查看详情'));$('notes').replaceChildren();return;}
  if(detailTab==='gate')return;
  if(detailTab==='notes'){
    const input=el('textarea');input.placeholder='添加文字批注...';
    const save=button('保存批注',async()=>{if(input.value.trim())await mutate('note',{action:'add',asset_id:r.asset_id,text:input.value});});
    const notes=$('notes');notes.replaceChildren(button('+ 冻结帧画框批注',annotateCurrent),group('文字批注',input,save));
    for(const n of r.notes)notes.append(group(localDate(n.created_at),el('p','',n.text),button('删除',()=>mutate('note',{asset_id:r.asset_id,action:'delete',note_id:n.note_id}))));
    for(const m of marks){const img=el('img');img.src=m.annotated_url;img.alt=m.label;notes.append(group(m.label||'冻结批注',img,el('code','',m.severity+' · '+m.bbox_norm?.join(', '))));}
    return;
  }
  const box=el('div','detail-preview'),img=thumb(r),hover=el('div');img.onclick=task(()=>openAsset(r,'stage'));
  hover.append(button('放大检视',()=>openAsset(r,'stage')),button('冻结批注',annotateCurrent));box.append(img,hover);
  const colors=el('div','detail-colors');colors.append(el('small','','主色'));
  for(const hex of r.dominant_colors)colors.append(swatch(hex,async()=>{colorChoice=hex;await copyText(hex);paintDetails();}));
  if(colorChoice&&r.dominant_colors.includes(colorChoice))colors.append(button('按此主色筛选',()=>chooseColor(colorChoice)));
  const title=el('div','detail-title');title.append(el('strong','',filename(r)),button(r.is_favorite?'★':'⚑',()=>favorite(r),'收藏资源'));
  const tags=el('div','tag-chips');
  for(const tag of new Set(Object.values(r.tags).flat()))tags.append(el('span','',types[tag]||tag));
  for(const tag of r.custom_tags)tags.append(button(tag+' ×',()=>mutate('meta',{asset_id:r.asset_id,custom_tags:r.custom_tags.filter(t=>t!==tag)})));
  const tagInput=el('input');tagInput.placeholder='输入标签并回车';tagInput.hidden=true;
  tagInput.onkeydown=task(async e=>{if(e.key==='Escape')tagInput.hidden=true;
    if(e.key==='Enter'&&tagInput.value.trim())await mutate('meta',{asset_id:r.asset_id,custom_tags:[...r.custom_tags,tagInput.value.trim()]});});
  tags.append(button('+',()=>{tagInput.hidden=false;tagInput.focus();},'添加自定义标签'),tagInput);
  const description=el('textarea');description.placeholder='添加资源描述...';description.value=r.description;
  description.onblur=task(async()=>{if(description.value!==r.description){
    const saved=await api('library/meta',{asset_id:r.asset_id,description:description.value});r.description=saved.descriptions[r.asset_id];toast('已保存');
    await reloadLibrary();
  }});
  const files=el('dl','file-info');
  for(const [k,v] of [['源文件',filename(r)],['目录',r.folder||'根目录'],['类型',types[kind(r)]],['尺寸',summary(r)],['大小',r.size_human],['更新时间',localDate(r.mtime_iso)],['SHA-256',r.sha256]]){
    const value=el('dd');value.append(k==='SHA-256'?button(v.slice(0,16)+'…',()=>copyText(v),v):v);files.append(el('dt','',k),value);
  }
  const provenance=el('details','detail-group');provenance.append(el('summary','','来源与引用'));
  const nodes=state.graph?.getCanvasData()?.nodes?.filter(n=>n.spark?.asset_id===r.asset_id)||[];
  for(const v of [...ticketState.rows.filter(t=>Object.values(t.groups).flat().includes(r.asset_id)).map(t=>t.ticket_id),r.compare_pair_id,r.provenance?.source,r.provenance?.script,...nodes.map(n=>n.label||n.id)].filter(Boolean))provenance.append(el('p','',v));
  $('info').replaceChildren(box,colors,title,el('small','subtitle',r.format_badge+' · '+types[kind(r)]),group('标签',tags),group('描述',description),group('文件信息',files),provenance);
}
function syncTrayCount(){
  $('agent-toggle').textContent='Agent 引用 ('+(library?.library_state.agent_tray.length||0)+')';
}
async function agent(action,params={}){
  const result=await api('library/agent-ref',{action,...params});
  reference=result.reference;library.library_state.agent_tray=result.agent_tray;syncTrayCount();paintTray();return result;
}
async function addRefs(items){
  await agent('add',{items});
  try{await navigator.clipboard.writeText(reference.markdown);toast('已加入托盘，引用已复制',true);}
  catch{toast('已加入托盘，可在托盘中复制引用',true);}
}
function currentRef(){return current()&&addRefs([{kind:'asset',target:state.active}]);}
function paintTray(){
  if(!reference)return;
  $('chips').replaceChildren(...library.library_state.agent_tray.map(r=>button('@'+r.kind+':'+r.target+' ×',()=>agent('remove',{kind:r.kind,target:r.target}))));
  segment($('ref-formats'),{markdown:'Agent 提示词 (Markdown)',at_refs:'@引用清单',mcp_rpc_example:'MCP JSON-RPC 2.0'},refFormat,k=>{refFormat=k;paintTray();});
  $('ref-output').textContent=refFormat==='markdown'?reference.markdown:refFormat==='at_refs'?reference.at_refs.join('\n'):JSON.stringify(reference.mcp_rpc_example,null,2);
  $('ref-send').disabled=!reference.mcp_rpc_example;
}
async function openTray(){await agent('build');$('tray').hidden=false;}
$('agent-toggle').onclick=task(()=>{if($('tray').hidden)return openTray();$('tray').hidden=true;});
$('ref-current').onclick=task(currentRef);$('tray-close').onclick=()=>$('tray').hidden=true;
$('ref-clear').onclick=task(()=>agent('clear'));$('ref-copy').onclick=task(()=>copyText($('ref-output').textContent));
$('ref-send').onclick=task(async()=>{
  const rpc=reference.mcp_rpc_example;if(!rpc)return;
  $('tray').hidden=true;openView('batch');
  const methods=$('rpc-method');if(![...methods.options].some(o=>o.value===rpc.params.name))methods.add(new Option(rpc.params.name,rpc.params.name));
  methods.value=rpc.params.name;$('rpc-args').value=JSON.stringify(rpc.params.arguments,null,2);
  $('rpc-result').textContent='执行中…';$('rpc-result').textContent=JSON.stringify(await api('mcp/rpc',rpc),null,2);await refresh();
});
function quickLook(id=state.active){
  const r=find(id);if(!r)return;quickId=id;
  $('quick-title').textContent=filename(r);$('quick-img').src=preview(r);$('quick-meta').replaceChildren(el('code','',r.format_badge+' · '+summary(r)+' · '+r.size_human),...r.dominant_colors.map(c=>swatch(c,()=>copyText(c))));
  if(!$('quick').open)$('quick').showModal();
}
function stepQuick(dir){if(library.items.length){const i=library.items.findIndex(r=>r.asset_id===quickId);quickLook(library.items[(i+dir+library.items.length)%library.items.length].asset_id);}}
$('quick-prev').onclick=()=>stepQuick(-1);$('quick-next').onclick=()=>stepQuick(1);$('quick-close').onclick=()=>$('quick').close();
function historyCompare(id,before,after){
  return async()=>{openView('work');setMode('split');await select(id);versionPair={id,urls:[before,after]};compare=true;setTab('image');renderImage();};
}
function rollback(url){
  const a=el('a','rollback','下载回滚');a.href=url;a.download='';return a;
}
async function showVersions(){
  const host=$('history');host.replaceChildren(empty('读取版本记录…'));
  const {chains}=await api('library/versions');host.replaceChildren();
  for(const chain of chains){
    const box=group(chain.title);host.append(box);
    for(const rev of chain.revisions){
      const line=el('div','revision');line.append(el('b','version-pill',rev.version),el('small','',localDate(rev.updated_at*1000)),badge(rev.gate_status));box.append(line);
      for(const a of rev.assets||[rev]){
        const evidence=el('div','version-asset');evidence.append(el('span','',a.asset_id),el('code','',a.sha256),dot(a));
        if(a.download_url)evidence.append(rollback(a.download_url));
        if(a.before_url&&a.after_url){
          evidence.append(button('V1/V2 对照',historyCompare(a.asset_id,a.before_url,a.after_url)),rollback(a.rollback_url));
        }else if(chain.kind==='ticket'&&a.preview_url){
          const pair=chains.find(c=>c.kind==='pair'&&c.revisions.some(r=>r.sha256===a.sha256));
          if(pair)evidence.append(button('V1/V2 对照',historyCompare(pair.asset_id,pair.before_url,pair.after_url)));
        }box.append(evidence);
      }
    }
    if(chain.before_url&&chain.after_url)box.append(button('V1/V2 对照',historyCompare(chain.asset_id,chain.before_url,chain.after_url)),rollback(chain.rollback_url));
  }
  if(!chains.length)host.append(empty('当前工程暂无版本记录'));
}
for(const [id,fn] of [['shortcuts',r=>pin('asset',r)],['agent-toggle',r=>addRefs([{kind:'asset',target:r}])],['tray',r=>addRefs([{kind:'asset',target:r}])]]){
  $(id).ondragover=e=>{if(e.dataTransfer.types.includes('application/x-assetspark'))e.preventDefault();};
  $(id).ondrop=e=>{const id=e.dataTransfer.getData('application/x-assetspark');if(find(id)){e.preventDefault();e.stopPropagation();task(()=>fn(id))();}};
}
$('pin-add').onclick=task(()=>current()&&pin('asset',state.active));
document.addEventListener('pointerdown',e=>{if(!$('context-menu').contains(e.target))$('context-menu').hidden=true;});
document.addEventListener('keydown',e=>{
  if($('quick').open){if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();stepQuick(e.key==='ArrowRight'?1:-1);}return;}
  if(e.target.closest('input,textarea,select,[contenteditable=true]')||document.querySelector('dialog[open]'))return;
  if(e.key==='Escape'){$('context-menu').hidden=true;$('tray').hidden=true;return;}
  if(e.key==='/'||((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k')){e.preventDefault();openView('work');$('search').focus();return;}
  if(e.ctrlKey||e.metaKey||e.altKey||$('work').hidden||!current())return;
  const fn={' ':()=>quickLook(),f:()=>favorite(current()),a:annotateCurrent,c:currentRef}[e.key.toLowerCase()];
  if(fn){e.preventDefault();task(fn)();}
});
$('search').oninput=e=>{filters.q=e.target.value;clearTimeout(searchTimer);searchTimer=setTimeout(task(reloadLibrary),120);};
$('card-size').oninput=e=>$('panes').style.setProperty('--card-size',e.target.value+'px');
$('split-axis').onclick=()=>{const stacked=$('panes').classList.toggle('stacked');$('split-axis').textContent=stacked?'左右切分':'上下切分';requestAnimationFrame(()=>state.viewer?.resize());};
$('back-library').onclick=()=>setMode('grid');
for(const side of ['left','right']){
  function collapse(value){$('work').classList.toggle('hide-'+side,value);$('restore-'+side).hidden=!value;requestAnimationFrame(()=>state.viewer?.resize());}
  $('collapse-'+side).onclick=()=>collapse(true);$('restore-'+side).onclick=()=>collapse(false);
}
setupFilters();setMode('grid');task(start)();
