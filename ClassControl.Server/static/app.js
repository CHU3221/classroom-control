"use strict";
const $=id=>document.getElementById(id);
const clone=x=>structuredClone(x);
const DAYS=["월","화","수","목","금","토","일"];
let snapshot=null,saved=null,draft=null,baseRev="",csrf="",tab="overview",busy=false,polling=false,epoch=0,conflict=false,online=false;
let allowSelection=[],filter="all",toastTimer=null,revealTimer=null,allowSignature="",uploadBusy=false;
const dirty=()=>!!saved&&JSON.stringify(saved)!==JSON.stringify(draft);
const settingsCore=m=>JSON.stringify({...m,allow_override:null,automatic_enabled:false,control_epoch:0});
const id=()=>crypto.randomUUID?crypto.randomUUID():Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
const hhmm=n=>String(Math.floor(n/60)).padStart(2,"0")+":"+String(n%60).padStart(2,"0");
function parseClock(v,end=false){
  let t=v.trim(),m=t.match(/^(\d{1,2}):([0-5]\d)$/);
  if(!m&&/^\d{3,4}$/.test(t))m=[t,t.slice(0,-2),t.slice(-2)];
  if(!m)return null;
  const h=Number(m[1]),n=Number(m[2]);
  return h>=0&&h<=24&&n>=0&&n<60&&(h<24||(end&&n===0))?h*60+n:null;
}
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;}
function btn(text,cls,action,disabled=false){const b=el("button",cls,text);b.type="button";b.disabled=disabled;b.onclick=action;return b;}
function chip(text,selected,action){const b=btn(text,"chip",action);b.setAttribute("aria-pressed",String(selected));return b;}
function empty(text){return el("div","empty",text);}
function input(type,value="",attrs={}){const e=el("input");e.type=type;e.value=value;for(const [k,v]of Object.entries(attrs))e[k]=v;return e;}
function field(label,control){const e=el("label",null,label);e.append(control);return e;}
function row(cls,...children){const node=el("div",cls);node.append(...children);return node;}
function showMessage(text,error=false){
  clearTimeout(toastTimer);$("message").textContent=text;$("message").hidden=!text;$("message").classList.toggle("error",error);
  if($("modal").open){$("modal-message").textContent=error?text:"";$("modal-message").hidden=!error||!text;}
  if(text&&!error)toastTimer=setTimeout(()=>{$("message").hidden=true;},4500);
}
const errors={login_required:"다시 로그인하세요.",invalid_credentials:"관리자 계정 또는 비밀번호가 올바르지 않습니다.",login_rate_limited:"잠시 후 다시 시도하세요.",settings_conflict:"다른 곳에서 일정이 변경되었습니다. 변경을 취소하고 다시 불러오세요.",server_conflict:"서버 설정이 변경되었습니다. 다시 열어주세요.",account_conflict:"관리자 계정이 변경되었습니다. 다시 로그인하세요.",allow_already_active:"이미 일시 허용이 실행 중입니다.",group_required:"설치할 그룹을 선택하세요.",group_not_found:"그룹이 존재하지 않습니다.",deployment_busy:"다른 파일 전송이 진행 중입니다.",csrf:"세션이 변경되었습니다. 다시 로그인하세요."};
function loggedOut(){
  epoch++;snapshot=saved=draft=null;csrf=baseRev="";conflict=false;online=false;allowSelection=[];filter="all";allowSignature="";
  $("manager").hidden=$("header-stats").hidden=$("tabs").hidden=$("logout").hidden=true;$("login").hidden=false;$("savebar").hidden=true;closeModal();
}
async function api(path,data,raw=false){
  const response=await fetch(path,{method:data===undefined?"GET":"POST",headers:{"Content-Type":raw?"application/octet-stream":"application/json","X-CSRF-Token":csrf},
    body:data===undefined?undefined:raw?data:JSON.stringify(data),cache:"no-store",signal:AbortSignal.timeout(raw?120000:20000)});
  let result;try{result=await response.json();}catch{throw new Error("서버 응답을 확인할 수 없습니다.");}
  if(!response.ok){
    if(response.status===401&&path.startsWith("/api/admin/"))loggedOut();
    const e=new Error(result.detail||errors[result.error]||result.error||"요청 실패");e.status=response.status;e.code=result.error;throw e;
  }
  return result;
}
function adopted(j,kind="normal"){
  const wasDirty=dirty(),had=saved,oldRev=baseRev,oldServer=snapshot?.server.revision,oldReady=snapshot?.deployment_ready;
  snapshot=j;csrf=j.csrf;online=true;
  if(kind==="force"||!had||!wasDirty){
    saved=clone(j.settings);draft=clone(j.settings);baseRev=j.settings_revision;conflict=false;
  }else if((kind==="control"||kind==="stop")&&!conflict&&settingsCore(had)===settingsCore(j.settings)){
    if(kind==="stop"||had.automatic_enabled!==j.settings.automatic_enabled)draft.automatic_enabled=j.settings.automatic_enabled;
    draft.allow_override=clone(j.settings.allow_override);draft.control_epoch=j.settings.control_epoch;saved=clone(j.settings);baseRev=j.settings_revision;
  }else if(oldRev!==j.settings_revision){conflict=true;}
  const gids=new Set(j.server.groups.map(g=>g.id));allowSelection=allowSelection.filter(g=>gids.has(g));
  if(filter!=="all"&&filter!=="unassigned"&&!gids.has(filter))filter="all";
  $("login").hidden=true;$("manager").hidden=$("header-stats").hidden=$("tabs").hidden=$("logout").hidden=false;
  if(!had||kind==="force"||kind==="control"||kind==="stop"||(!wasDirty&&oldRev!==baseRev)||oldServer!==j.server.revision||oldReady!==j.deployment_ready)renderPage();
  renderLive();updateFooter();
}
async function operation(work,kind="normal",message=""){
  if(busy)return false;busy=true;const started=++epoch;updateFooter();
  try{const j=await work();if(started!==epoch){return false;}if(j.settings)adopted(j,kind);if(message)showMessage(message);return j;}
  catch(e){if(e.code==="settings_conflict")conflict=true;showMessage(e.message,true);return false;}
  finally{busy=false;updateFooter();renderAllow();}
}
function updateFooter(){
  const changed=dirty();$("savebar").hidden=!(changed||conflict);$("save").disabled=busy||!changed||conflict;$("discard").disabled=busy;
  $("dirty-label").textContent=conflict?"서버 설정이 변경되었습니다":"저장하지 않은 변경사항";
  $("conflict-message").textContent=conflict?"변경 취소 후 다시 편집해 주세요.":"";
  if(draft)$("automatic").checked=draft.automatic_enabled;
}
function changed(){updateFooter();}
function groupName(gid){return snapshot?.server.groups.find(g=>g.id===gid)?.name||"미배정";}
function categoryName(cid){return draft?.categories.find(c=>c.id===cid)?.name||"삭제된 카테고리";}
function kstTime(iso){if(!iso)return "";return new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",weekday:"short",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(new Date(iso));}
function activeAllow(){
  const o=snapshot?.settings.allow_override,now=Date.parse(snapshot?.server_time);
  return o&&Date.parse(o.starts_at)<=now&&now<Date.parse(o.expires_at)?o:null;
}
function renderLive(){
  if(!snapshot)return;
  const states=snapshot.group_states,restricted=states.filter(g=>g.effective_enabled),clients=snapshot.clients;
  const next=restricted.length?restricted.map(g=>g.expires_at).filter(Boolean).sort()[0]:states.map(g=>g.next_restriction_at).filter(Boolean).sort()[0];
  const status=$("status");status.className=!online?"status-stale":restricted.length?"status-restricted":"status-open";
  status.textContent=!online?"연결 상태 확인 필요":restricted.length?"이용 제한 "+restricted.length+"그룹":"이용 허용 중";
  $("next-status").textContent=!online?"마지막 응답 기준":next?(restricted.length?"다음 일정 전환 ":"다음 제한 예정 ")+kstTime(next):"";
  $("pc-count").textContent=clients.length+"대";$("sync-count").textContent=clients.filter(c=>c.synced).length+"/"+clients.length;
  if(tab==="overview"){renderAllow();renderGroupStatus();}
  if(tab==="server")updateServerLive();
}
function selectTab(next){tab=next;for(const b of document.querySelectorAll("[data-tab]")){if(b.dataset.tab===tab)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");}for(const p of ["overview","categories","server"])$("page-"+p).hidden=p!==tab;renderPage();renderLive();}
function renderPage(){if(!snapshot)return;if(tab==="overview"){renderWeek();renderAllow(true);renderGroupStatus();}else if(tab==="categories")renderCategories();else renderServer();updateFooter();}
function toggleSelection(list,value){return list.includes(value)?list.filter(x=>x!==value):[...list,value];}
function populateChips(container,items,selected,callback){container.replaceChildren(...items.map(item=>chip(item.name,selected.includes(item.id),()=>callback(item.id))));}
function renderAllow(force=false){
  if(!snapshot)return;
  const o=activeAllow(),active=!!o,signature=JSON.stringify([snapshot.server.groups,snapshot.settings.allow_presets,allowSelection,o,busy,conflict]);
  if(!force&&signature===allowSignature)return;allowSignature=signature;
  const groups=$("allow-groups");
  populateChips(groups,snapshot.server.groups,allowSelection,g=>{allowSelection=toggleSelection(allowSelection,g);renderAllow(true);});
  if(snapshot.server.groups.length>1)groups.prepend(chip("전체 그룹",allowSelection.length===snapshot.server.groups.length,()=>{allowSelection=allowSelection.length===snapshot.server.groups.length?[]:snapshot.server.groups.map(g=>g.id);renderAllow(true);}));
  if(!snapshot.server.groups.length)groups.append(el("span","subtle","그룹 없음"));
  const actions=$("allow-buttons");actions.replaceChildren();
  for(const p of snapshot.settings.allow_presets)actions.append(btn(p.name,"",()=>startAllow(p.id),busy||active||conflict||!allowSelection.length));
  if(!snapshot.settings.allow_presets.length)actions.append(el("span","subtle","허용 버튼을 추가하세요."));
  const activeBox=$("active-allow");activeBox.hidden=!active;activeBox.replaceChildren();
  if(o){const desc=el("div");desc.append(el("strong",null,o.name+" · "+kstTime(o.expires_at)+"까지"),el("p",null,o.group_ids.map(groupName).join(", ")+" · "+(o.all_categories?"전체 이용 허용":o.category_ids.map(categoryName).join(", "))));
    activeBox.append(desc,btn("허용 종료","secondary",async()=>{if(confirm("일시 허용을 종료하면 현재 일정의 이용 제한이 다시 적용될 수 있습니다. 종료할까요?"))await operation(()=>api("/api/admin/control",{action:"allow_end",confirm:true,base_revision:baseRev}),"control","일시 허용을 종료했습니다.");},busy||conflict));}
}
async function startAllow(presetId){if(!allowSelection.length||activeAllow())return;await operation(()=>api("/api/admin/control",{action:"allow_start",preset_id:presetId,group_ids:allowSelection,base_revision:baseRev}),"control","일시 허용을 시작했습니다.");}
function renderWeek(){
  const groups=snapshot.server.groups,filterBox=$("schedule-filter");filterBox.replaceChildren(chip("전체",filter==="all",()=>{filter="all";renderWeek();}));
  for(const g of groups)filterBox.append(chip(g.name,filter===g.id,()=>{filter=g.id;renderWeek();}));
  if(draft.weekly_schedule.some(s=>!s.group_ids.length))filterBox.append(chip("미배정",filter==="unassigned",()=>{filter="unassigned";renderWeek();}));
  const list=draft.weekly_schedule.filter(s=>filter==="all"||(filter==="unassigned"?!s.group_ids.length:s.group_ids.includes(filter)));
  $("event-count").textContent=list.length+"개 일정";
  const week=$("week");week.replaceChildren();const today=new Intl.DateTimeFormat("en-US",{timeZone:"Asia/Seoul",weekday:"short"}).format(new Date(snapshot.server_time));
  for(let d=0;d<7;d++){
    const box=el("div","day"+(today===["Mon","Tue","Wed","Thu","Fri","Sat","Sun"][d]?" today":"")),head=row("day-head",el("span",null,DAYS[d]+"요일"),btn("+","day-add",()=>editEvent(null,d)));
    head.lastChild.setAttribute("aria-label",DAYS[d]+"요일 일정 추가");box.append(head);const events=el("div","day-events");
    for(const s of list.filter(s=>s.day===d).sort((a,b)=>a.start_minute-b.start_minute||a.end_minute-b.end_minute)){
      const e=btn("","event"+(!s.group_ids.length||!s.category_ids.length?" unassigned":""),()=>editEvent(s));
      e.append(el("span","event-time",hhmm(s.start_minute)+"–"+hhmm(s.end_minute)),el("span","event-name",s.name),el("span","event-info",s.group_ids.map(groupName).join(", ")||"미배정"),el("span","event-info",s.category_ids.map(categoryName).join(", ")||"카테고리 없음"));events.append(e);
    }box.append(events);week.append(box);
  }
  $("add-event").disabled=false;
}
function renderGroupStatus(){
  const container=$("group-status");container.replaceChildren();const clients=snapshot.clients;
  for(const g of snapshot.group_states){
    const mine=clients.filter(c=>c.group_id===g.group_id),synced=mine.filter(c=>c.synced).length;
    const box=el("article","group-card");box.append(row("group-card-header",el("strong",null,g.name),el("span",null,mine.length+"대 · "+synced+"/"+mine.length+" 동기화")));
    box.append(el("p","status-line "+(g.effective_enabled?"status-restricted":"status-open"),g.effective_enabled?"이용 제한 중":g.overlay?"일시 허용 중":"이용 허용 중"));
    if(g.effective_enabled)box.append(el("p","subtle",g.category_ids.map(categoryName).join(", ")));
    if(g.overlay)box.append(el("p","subtle",g.overlay.name+" · "+kstTime(g.overlay.expires_at)+"까지"));
    else if(g.next_restriction_at)box.append(el("p","subtle","다음 제한 "+kstTime(g.next_restriction_at)));
    container.append(box);
  }
  const legacy=clients.filter(c=>c.group_id===null);
  if(snapshot.server.legacy_enabled||legacy.length){
    const box=el("article","group-card");box.append(row("group-card-header",el("strong",null,"미배정"),el("span",null,legacy.length+"대")),el("p","status-line status-open","이용 허용 중"));container.append(box);
  }
  if(!container.children.length)container.append(empty("서버 설정에서 그룹을 생성하세요."));
  $("group-summary").textContent=snapshot.server.groups.length+"개 그룹";
  const table=el("table"),head=el("tr");for(const x of ["그룹","PC 이름","Client ID","동기화","TTL"])head.append(el("th",null,x));
  const thead=el("thead"),body=el("tbody");thead.append(head);table.append(thead,body);
  for(const c of [...clients].sort((a,b)=>groupName(a.group_id).localeCompare(groupName(b.group_id))||a.alias.localeCompare(b.alias))){
    const tr=el("tr");for(const x of [groupName(c.group_id),c.alias,c.client_id,c.synced?"일치":"대기",c.ttl_remaining_sec+"초"])tr.append(el("td",null,x));body.append(tr);
  }$("device-table").replaceChildren(clients.length?table:empty("연결된 PC 없음"));
}
function modal(title,body){clearTimeout(revealTimer);$("modal-message").hidden=true;$("modal-message").textContent="";$("modal-title").textContent=title;$("modal-body").replaceChildren(body);if(!$("modal").open)$("modal").showModal();}
function closeModal(){clearTimeout(revealTimer);if($("modal").open)$("modal").close();$("modal-body").replaceChildren();}
function formBody(){return el("form","modal-form");}
function submit(text){const b=el("button","primary",text);b.type="submit";return b;}
function selectionField(title,items,selection,onChange){const wrap=el("div");wrap.append(el("span","field-label",title));const chips=el("div","chips");wrap.append(chips);
  const draw=()=>{populateChips(chips,items,selection(),key=>{onChange(key);draw();});if(!items.length)chips.append(el("span","subtle","선택할 항목 없음"));};draw();return wrap;}
function editEvent(existing=null,day=0){
  if(!snapshot.server.groups.length){showMessage("서버 설정에서 그룹을 먼저 추가하세요.",true);return;}
  if(!draft.categories.length){showMessage("카테고리를 먼저 추가하세요.",true);return;}
  const editRevision=baseRev;
  const ev=existing?clone(existing):{id:id(),name:"수업",day,start_minute:840,end_minute:960,category_ids:[],group_ids:filter!=="all"&&filter!=="unassigned"?[filter]:[]};
  const f=formBody(),title=input("text",ev.name,{required:true,maxLength:80}),start=input("text",hhmm(ev.start_minute),{required:true,placeholder:"14:00",inputMode:"numeric",maxLength:5}),end=input("text",hhmm(ev.end_minute),{required:true,placeholder:"16:00",inputMode:"numeric",maxLength:5});
  f.append(field("일정 이름",title),selectionField("요일",DAYS.map((n,i)=>({id:i,name:n})),()=>[ev.day],v=>{ev.day=v;}),row("time-grid",field("시작",start),field("종료",end)),
    selectionField("제한 카테고리",draft.categories,()=>ev.category_ids,v=>{ev.category_ids=toggleSelection(ev.category_ids,v);}),
    selectionField("적용 그룹",snapshot.server.groups,()=>ev.group_ids,v=>{ev.group_ids=toggleSelection(ev.group_ids,v);}));
  const actions=el("div","action-row");if(existing)actions.append(btn("삭제","danger-text",()=>{if(editRevision!==baseRev||conflict){showMessage("일정이 변경되었습니다. 편집창을 다시 열어주세요.",true);return;}draft.weekly_schedule=draft.weekly_schedule.filter(x=>x.id!==ev.id);closeModal();renderWeek();changed();}));
  actions.append(btn("취소","secondary",closeModal),submit("완료"));f.append(actions);
  f.onsubmit=e=>{e.preventDefault();if(editRevision!==baseRev||conflict){showMessage("일정이 변경되었습니다. 편집창을 다시 열어주세요.",true);return;}const a=parseClock(start.value),b=parseClock(end.value,true);if(a===null||b===null||a>=b||!title.value.trim()||!ev.group_ids.length||!ev.category_ids.length){showMessage("요일, 시작·종료 시간, 카테고리 및 그룹을 확인하세요.",true);return;}ev.name=title.value.trim();ev.start_minute=a;ev.end_minute=b;draft.weekly_schedule=existing?draft.weekly_schedule.map(x=>x.id===ev.id?ev:x):[...draft.weekly_schedule,ev];closeModal();renderWeek();changed();};
  modal(existing?"일정 편집":"일정 추가",f);
}
function renderCategories(){
  const list=$("category-list");list.replaceChildren();
  for(const c of draft.categories){
    const card=el("article","panel"),title=input("text",c.name,{maxLength:80,required:true});title.setAttribute("aria-label","카테고리 이름");title.oninput=()=>{c.name=title.value;changed();};
    const toggle=el("label","toggle-label"),check=input("checkbox");check.checked=c.enabled;check.onchange=()=>{c.enabled=check.checked;changed();};toggle.append(check,el("span","toggle-track"),el("span",null,"사용"));
    const remove=btn("삭제","quiet danger-text",()=>{const o=activeAllow();if(o&&!o.all_categories&&o.category_ids.includes(c.id)){showMessage("현재 일시 허용이 끝난 후 이 카테고리를 삭제하세요.",true);return;}
      if(!confirm("카테고리를 삭제하면 일정과 허용 버튼에서도 제거됩니다. 삭제할까요?"))return;
      draft.categories=draft.categories.filter(x=>x.id!==c.id);draft.weekly_schedule=draft.weekly_schedule.map(s=>({...s,category_ids:s.category_ids.filter(x=>x!==c.id)}));
      draft.allow_presets=draft.allow_presets.map(p=>({...p,category_ids:p.category_ids.filter(x=>x!==c.id)})).filter(p=>p.all_categories||p.category_ids.length);renderCategories();changed();});
    card.append(row("category-head",title,toggle,remove));const grid=el("div","rule-grid");
    for(const [key,label]of [["process_blocklist","프로그램 (한 줄에 하나)"],["web_blocklist","웹 도메인 (한 줄에 하나)"]]){
      const area=el("textarea");area.value=c[key].join("\n");area.spellcheck=false;area.oninput=()=>{c[key]=area.value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);changed();};grid.append(field(label,area));}
    card.append(grid);list.append(card);
  }
  if(!list.children.length)list.append(empty("카테고리를 추가하세요."));
}
function presetList(){
  const body=el("div");for(const p of draft.allow_presets){const desc=el("div");desc.append(el("strong",null,p.name),el("p","subtle",p.duration_min+"분 · "+(p.all_categories?"전체 허용":p.category_ids.map(categoryName).join(", "))));body.append(row("preset-row",desc,row("action-row",btn("편집","secondary",()=>editPreset(p)),btn("삭제","quiet danger-text",()=>{draft.allow_presets=draft.allow_presets.filter(x=>x.id!==p.id);changed();presetList();}))));}
  if(!draft.allow_presets.length)body.append(empty("허용 버튼 없음"));
  body.append(row("action-row",btn("＋ 허용 버튼 추가","primary",()=>editPreset(null)),btn("닫기","secondary",closeModal)));modal("일시 허용 버튼 설정",body);
}
function editPreset(existing){
  const editRevision=baseRev;
  const p=existing?clone(existing):{id:id(),name:"",duration_min:15,all_categories:true,category_ids:[]};
  const f=formBody(),title=input("text",p.name,{required:true,maxLength:80}),duration=input("number",String(p.duration_min),{min:1,max:1440,step:1,required:true});
  const mode=el("div","chips"),scope=el("div");function drawScope(){mode.replaceChildren(chip("전체 허용",p.all_categories,()=>{p.all_categories=true;drawScope();}),chip("카테고리 선택",!p.all_categories,()=>{p.all_categories=false;drawScope();}));scope.replaceChildren();if(!p.all_categories)scope.append(selectionField("허용할 카테고리",draft.categories,()=>p.category_ids,v=>{p.category_ids=toggleSelection(p.category_ids,v);}));}drawScope();
  f.append(field("버튼 이름",title),field("허용 시간 (분)",duration),mode,scope,row("action-row",btn("뒤로","secondary",presetList),submit("완료")));
  f.onsubmit=e=>{e.preventDefault();if(editRevision!==baseRev||conflict){showMessage("설정이 변경되었습니다. 편집창을 다시 열어주세요.",true);return;}if(!title.value.trim()||!p.all_categories&&!p.category_ids.length){showMessage("이름과 허용 범위를 확인하세요.",true);return;}p.name=title.value.trim();p.duration_min=Number(duration.value);if(p.all_categories)p.category_ids=[];draft.allow_presets=existing?draft.allow_presets.map(x=>x.id===p.id?p:x):[...draft.allow_presets,p];changed();presetList();};
  modal(existing?"허용 버튼 편집":"허용 버튼 추가",f);
}
function renderServer(){
  if(!snapshot)return;const box=$("server-groups");box.replaceChildren();
  for(const g of snapshot.server.groups){
    const card=el("article","group-card"),head=row("group-card-header",el("strong",null,g.name),el("span","group-device-count",""));head.lastChild.dataset.groupId=g.id;card.append(head);
    const dl=el("a","link secondary","설치 ZIP");dl.href="/api/admin/deployment/download?group_id="+encodeURIComponent(g.id);
    dl.setAttribute("aria-disabled",String(!snapshot.deployment_ready));if(!snapshot.deployment_ready){dl.tabIndex=-1;dl.onclick=e=>e.preventDefault();}
    card.append(row("action-row",dl,btn("토큰 확인","secondary",()=>groupSecret(g,"reveal")),btn("토큰 교체","secondary",()=>groupSecret(g,"group_rotate")),btn("이름 변경","quiet",()=>groupNameModal(g)),btn("삭제","quiet danger-text",()=>groupSecret(g,"group_delete"))));box.append(card);
  }
  if(!box.children.length)box.append(empty("그룹을 생성하면 전용 설치 ZIP을 받을 수 있습니다."));
  $("legacy-row").hidden=!snapshot.server.legacy_enabled;$("public-url").textContent=snapshot.server.public_url;$("username").textContent=snapshot.server.username;
  $("credential-warning").hidden=!snapshot.credential_warning;$("credential-warning").textContent=snapshot.credential_warning||"";
  $("deployment-state").textContent=snapshot.deployment_ready?"등록됨":"미등록";updateServerLive();
}
function updateServerLive(){if(!snapshot)return;for(const n of document.querySelectorAll(".group-device-count"))n.textContent=snapshot.clients.filter(c=>c.group_id===n.dataset.groupId).length+"대 연결";$("legacy-count").textContent=snapshot.clients.filter(c=>c.group_id===null).length+"대 · 이용 허용 중";}
function groupNameModal(group=null){
  const rev=snapshot.server.revision,f=formBody(),name=input("text",group?.name||"",{required:true,maxLength:80});
  f.append(field("그룹 이름",name),row("action-row",btn("취소","secondary",closeModal),submit(group?"변경":"추가")));
  f.onsubmit=async e=>{e.preventDefault();const r=await operation(()=>api("/api/admin/server",{action:group?"group_rename":"group_add",name:name.value.trim(),group_id:group?.id,base_revision:rev}),"normal",group?"그룹 이름을 변경했습니다.":"그룹을 추가했습니다.");if(r)closeModal();};modal(group?"그룹 이름 변경":"그룹 추가",f);
}
function groupSecret(group,action){
  const rev=snapshot.server.revision,groupId=group?.id,labels={reveal:"토큰 확인",group_rotate:"토큰 교체",group_delete:"그룹 삭제",legacy_revoke:"기존 토큰 폐기"};
  if(action==="group_delete"&&dirty()){showMessage("그룹 삭제 전에 변경사항을 저장하거나 취소하세요.",true);return;}
  const f=formBody(),password=input("password","",{required:true,maxLength:256,autocomplete:"current-password"});
  f.append(field("관리자 비밀번호",password));let agree=null;
  if(action!=="reveal"){
    f.append(el("p","warning",action==="group_delete"?"그룹을 삭제하면 해당 PC는 더 이상 인증할 수 없습니다.":action==="legacy_revoke"?"미배정 PC의 기존 토큰 인증을 중단합니다.":"교체 후 기존 PC에 새 설치 설정이 필요합니다."));
    agree=input("checkbox");agree.required=true;const label=el("label","toggle-label");label.append(agree,el("span","toggle-track"),el("span",null,"기존 PC 연결이 끊기는 것을 확인했습니다."));f.append(label);}
  f.append(row("action-row",btn("취소","secondary",closeModal),submit(labels[action])));
  f.onsubmit=async e=>{e.preventDefault();const data={password:password.value,group_id:groupId,action,confirm:!!agree?.checked,base_revision:rev};password.value="";
    if(action==="reveal"){
      const r=await operation(()=>api("/api/admin/token/reveal",data));if(!r)return;
      const body=el("div","modal-form"),secret=el("div","token-value",r.client_token),hide=()=>{secret.textContent="토큰이 숨겨졌습니다.";copy.disabled=true;},copy=btn("복사","primary",async()=>{try{await navigator.clipboard.writeText(secret.textContent);showMessage("복사했습니다.");}catch{showMessage("토큰을 선택하여 복사하세요.",true);}});
      body.append(secret,row("action-row",btn("숨기기","secondary",hide),copy,btn("닫기","secondary",closeModal)));modal(group.name+" · 토큰",body);revealTimer=setTimeout(hide,30000);
    }else{const r=await operation(()=>api("/api/admin/server",data),"normal","설정을 변경했습니다.");if(r)closeModal();}
  };modal((group?group.name+" · ":"")+labels[action],f);
}
function editUrl(){
  const rev=snapshot.server.revision,f=formBody(),url=input("url",snapshot.server.public_url,{required:true,maxLength:512});
  f.append(field("서버 주소",url));if(location.protocol==="https:")f.append(btn("현재 접속 주소 사용","secondary",()=>{url.value=location.origin;}));
  f.append(row("action-row",btn("취소","secondary",closeModal),submit("저장")));
  f.onsubmit=async e=>{e.preventDefault();const r=await operation(()=>api("/api/admin/server",{action:"url",public_url:url.value,base_revision:rev}),"normal","주소를 저장했습니다.");if(r)closeModal();};modal("서버 주소 변경",f);
}
function editAccount(){
  const rev=snapshot.server.credential_revision,f=formBody(),user=input("text",snapshot.server.username,{required:true,maxLength:80,autocomplete:"username"}),old=input("password","",{required:true,maxLength:256,autocomplete:"current-password"}),pw=input("password","",{required:true,maxLength:256,autocomplete:"new-password"}),again=input("password","",{required:true,maxLength:256,autocomplete:"new-password"});
  f.append(field("관리자 계정",user),field("현재 비밀번호",old),field("변경할 비밀번호",pw),field("비밀번호 확인",again),row("action-row",btn("취소","secondary",closeModal),submit("변경")));
  f.onsubmit=async e=>{e.preventDefault();if(pw.value!==again.value){showMessage("비밀번호 확인이 일치하지 않습니다.",true);return;}if(dirty()){showMessage("먼저 변경사항을 저장하거나 취소하세요.",true);return;}if(!confirm("계정 변경 후 다시 로그인합니다. 계속할까요?"))return;
    const data={username:user.value,password:old.value,new_password:pw.value,base_revision:rev};old.value=pw.value=again.value="";
    const r=await operation(()=>api("/api/admin/account",data));if(r){loggedOut();$("login-user").value=user.value;showMessage("계정을 변경했습니다. 다시 로그인하세요.");}};modal("관리자 계정 변경",f);
}
$("login").onsubmit=async e=>{e.preventDefault();if(busy)return;busy=true;try{const j=await api("/api/login",{username:$("login-user").value,password:$("login-password").value});csrf=j.csrf;$("login-password").value="";adopted(await api("/api/admin/settings"),"force");selectTab("overview");showMessage("");}catch(err){showMessage(err.message,true);}finally{busy=false;}};
$("logout").onclick=async()=>{if(dirty()&&!confirm("저장하지 않은 변경을 버리고 로그아웃할까요?"))return;try{await api("/api/admin/logout",{});}catch{}loggedOut();};
for(const b of document.querySelectorAll("[data-tab]"))b.onclick=()=>selectTab(b.dataset.tab);
$("automatic").onchange=e=>{draft.automatic_enabled=e.target.checked;changed();};
$("stop").onclick=async()=>{
  // The stop endpoint accepts no stale revision and increments the server control epoch.
  // While another mutation is in flight, refresh afterward rather than treating its snapshot as final.
  if(!busy){await operation(()=>api("/api/admin/control",{action:"stop"}),"stop","모든 그룹의 이용 제한을 해제했습니다.");return;}
  try{const j=await api("/api/admin/control",{action:"stop"});epoch++;adopted(j,"stop");showMessage("모든 그룹의 이용 제한을 해제했습니다.");}catch(e){showMessage(e.message,true);}
};
$("add-event").onclick=()=>editEvent();$("preset-settings").onclick=presetList;
$("add-category").onclick=()=>{if(draft.categories.length>=40){showMessage("카테고리는 최대 40개입니다.",true);return;}draft.categories.push({id:id(),name:"새 카테고리",enabled:true,process_blocklist:[],web_blocklist:[]});renderCategories();changed();};
$("save").onclick=async()=>{if(!dirty()||conflict)return;const enable=draft.automatic_enabled&&!saved.automatic_enabled;if(enable&&!confirm("저장한 일정에 따라 해당 그룹의 이용 제한이 시작됩니다. 활성화할까요?"))return;
  await operation(()=>api("/api/admin/settings",{settings:draft,base_revision:baseRev,confirm_enable:enable}),"force","저장했습니다.");};
$("discard").onclick=()=>{if(dirty()&&!confirm("저장하지 않은 변경을 취소할까요?"))return;operation(()=>api("/api/admin/settings"),"force","변경을 취소했습니다.");};
$("group-add").onclick=()=>groupNameModal();$("legacy-revoke").onclick=()=>groupSecret(null,"legacy_revoke");$("url-edit").onclick=editUrl;$("account-edit").onclick=editAccount;
$("deployment-form").onsubmit=async e=>{e.preventDefault();const agent=$("agent-file").files[0],managerFile=$("manager-file").files[0];
  if(uploadBusy)return;
  if(!agent||!managerFile||agent.name!=="ClassControl.Agent.exe"||managerFile.name!=="ClassControl.Manager.exe"||[agent,managerFile].some(f=>!f.size||f.size>32*1024*1024)){showMessage("Agent와 Manager EXE 파일을 확인하세요. 각 최대 32 MiB.",true);return;}
  if(!confirm("설치 파일 2개를 함께 등록할까요?"))return;
  const len=new Uint8Array(4);new DataView(len.buffer).setUint32(0,agent.size,true);
  // A slow file upload must not disable the immediate global OPEN command.
  uploadBusy=true;const uploadButton=$("deployment-form").querySelector("button[type=submit]");uploadButton.disabled=true;
  try{await api("/api/admin/deployment/upload",new Blob([len,agent,managerFile],{type:"application/octet-stream"}),true);$("deployment-form").reset();showMessage("설치 파일을 등록했습니다.");}
  catch(err){showMessage(err.message,true);}finally{uploadBusy=false;uploadButton.disabled=false;poll();}
};
$("modal-close").onclick=closeModal;$("modal").addEventListener("close",()=>{if(!$("modal").open){clearTimeout(revealTimer);$("modal-body").replaceChildren();}});
document.addEventListener("visibilitychange",()=>{if(document.hidden&&$("modal").querySelector(".token-value"))closeModal();});
window.addEventListener("beforeunload",e=>{if(dirty()){e.preventDefault();e.returnValue="";}});
async function poll(){
  if(!snapshot||polling||busy)return;polling=true;const started=epoch;
  try{const j=await api("/api/admin/settings");if(started===epoch&&!busy&&snapshot)adopted(j);}catch(e){if(snapshot){online=false;renderLive();}}finally{polling=false;}
}
api("/api/admin/settings").then(j=>adopted(j,"force")).catch(e=>{if(e.status!==401)showMessage(e.message,true);});setInterval(poll,4000);
