'use strict';
const $ = id => document.getElementById(id);
const html = v => String(v ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const fmtMoney = x => '$' + Number(x || 0).toLocaleString('en-US');
const uiLocale = () => (window.BUKBI18n && window.BUKBI18n.language()==='en') ? 'en-US' : 'ko-KR';
const at = iso => iso ? new Date(iso).toLocaleTimeString(uiLocale(),{timeZone:'America/New_York',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}) : '—';
const practiceDateText = day => day ? new Date(day+'T12:00:00').toLocaleDateString(uiLocale(),{year:'numeric',month:'short',day:'numeric',weekday:'short'}) : '—';
const eventTimeText = time => {
  const [h,m] = String(time||'18:00').split(':').map(Number);
  return (h<12?(uiLocale()==='en'?'':'오전 '):(uiLocale()==='en'?'':'오후 '))+(h%12||12)+':'+String(m).padStart(2,'0')+(uiLocale()==='en'?(h<12?' AM':' PM'):'');
};
const eventKindText = kind => kind==='game'?'경기':'연습';
const md = iso => iso ? new Date(iso).toLocaleDateString(uiLocale(),{timeZone:'America/New_York',year:'numeric',month:'long',day:'numeric',weekday:'long'}) : '';
function message(id, text, kind=''){const el=$(id);if(!el)return;el.className='msg'+(kind?' '+kind:'');el.textContent=text;}
function hide(id){const el=$(id);if(el)el.classList.add('hidden');}
function reveal(id){const el=$(id);if(el)el.classList.remove('hidden');}
async function api(path, options={}){
  const init={credentials:'same-origin',cache:'no-store',...options};
  if (init.body && typeof init.body!=='string'){init.body=JSON.stringify(init.body);init.headers={...(init.headers||{}),'Content-Type':'application/json'};}
  let response;
  try{response=await fetch(path,init);}catch{throw Error('네트워크에 연결할 수 없습니다. 인터넷 연결을 확인해 주세요.');}
  let result;try{result=await response.json();}catch{result={};}
  if(!response.ok)throw Object.assign(Error(typeof result.detail==='string'?result.detail:`요청 오류 (${response.status})`),{status:response.status});
  return result;
}
async function who(required){try{const user=await api('/api/me');if(required && user.role!==required)location.replace(user.role==='admin'?'/admin':'/student');return user;}catch(e){if(e.status===401){location.replace('/?next='+encodeURIComponent(location.pathname+location.search));return null;}throw e;}}
async function logout(){try{await api('/api/logout',{method:'POST'});}finally{location.assign('/');}}
function linkLogout(){if($('logout'))$('logout').addEventListener('click',logout);}
function readPosition(opts){return new Promise((resolve,reject)=>
  navigator.geolocation.getCurrentPosition(
    p=>resolve({lat:p.coords.latitude,lon:p.coords.longitude,accuracy:p.coords.accuracy}),
    reject,opts));}
function locationError(e){
  if(e?.code===1)return Error('위치 접근이 차단됐어요. 휴대폰 설정에서 브라우저의 위치 접근과 정확한 위치를 허용해 주세요.');
  if(e?.code===3)return Error('위치 확인 시간이 초과됐어요. Wi-Fi와 위치 서비스를 켜고 다시 시도해 주세요.');
  return Error('현재 위치를 확인하지 못했어요. 위치 서비스를 켠 뒤 다시 시도해 주세요.');
}
async function getLocation(){
  if(!navigator.geolocation)throw Error('이 브라우저는 GPS를 지원하지 않습니다. Safari 또는 Chrome에서 열어 주세요.');
  if(!isSecureContext)throw Error('GPS를 이용하려면 HTTPS 사이트로 접속해야 합니다.');
  try{
    // A fast high-accuracy attempt usually works outdoors, but can stall indoors.
    return await readPosition({enableHighAccuracy:true,timeout:12000,maximumAge:10000});
  }catch(e){
    if(e.code===1)throw locationError(e);
    try{
      // Wi-Fi based location is often much more reliable in indoor sports facilities.
      return await readPosition({enableHighAccuracy:false,timeout:15000,maximumAge:90000});
    }catch(fallbackError){throw locationError(fallbackError);}
  }
}

async function initIndex(){
 try{
  const config=await api('/api/public/config');
  $('rule').textContent='연습·경기 시작 시간은 등록된 일정에 따르며, 지각비는 서버 시간 기준으로 자동 계산됩니다.';
  $('tz').textContent=`기준 시간대: ${config.time_zone}`;
 }catch{}
 try{const u=await api('/api/me');if(u.role){const to=new URLSearchParams(location.search).get('next');location.replace(to && to.startsWith('/scan?code=')?to:u.role==='admin'?'/admin':'/student');return;}}catch{}
 $('loginForm').addEventListener('submit',async e=>{
  e.preventDefault();hide('loginMessage');const b=$('loginBtn');b.disabled=true;b.textContent='로그인 중...';
  try{const result=await api('/api/login',{method:'POST',body:{username:$('username').value,password:$('password').value}});
   const next=new URLSearchParams(location.search).get('next');location.assign(next&&next.startsWith('/scan?code=')&&result.user.role==='student'?next:result.user.role==='admin'?'/admin':'/student');
  }catch(error){message('loginMessage',error.message,'error');}
  finally{b.disabled=false;b.textContent='로그인 →';}
 });
}

async function initStudent(){
 linkLogout();const u=await who('student');if(!u)return;
 $('headerName').textContent=u.name;$('greeting').textContent=u.name+' 선수님, 안녕하세요!';
 async function refresh(){
  try{
   const [status,hist]=await Promise.all([api('/api/student/status'),api('/api/student/history')]);
   $('dateLabel').textContent=md(status.now);
   if(!status.practice_today && !status.checkin){
    $('statusPill').className='pill gray';$('statusPill').textContent='연습 없음';
    $('todayBox').innerHTML='<div class="statusicon">🏀</div><h2>오늘은 연습이 없는 날이에요</h2><p class="sub">등록된 연습 일정이 없어서 출석 체크와 지각비가 발생하지 않습니다.</p><div class="balance"><span>오늘 지각비</span><strong>$0</strong></div>';
   }else if(status.checkin){
    const fee=status.checkin.fee_dollars||0;
    const hasNotice=Boolean(status.exemption);
    $('statusPill').className='pill '+(fee?'orange':'');$('statusPill').textContent=fee?'지각 출석':hasNotice?'면제 출석':'출석 완료';
    $('todayBox').innerHTML=`<div class="statusicon">${fee?'🕒':'✅'}</div><h2>${fee?'지각 출석이 기록됐어요':'출석 완료!'}</h2><p class="sub">출석 시간: <strong>${html(at(status.checkin.checked_at))}</strong></p><div class="balance ${fee?'orange':''}"><span>${hasNotice?'면제 적용 · 지각비':'지각비'}</span><strong>${fmtMoney(fee)}</strong></div>`;
   }else{
    $('statusPill').className='pill '+(status.exemption?'':'gray');$('statusPill').textContent=status.exemption?(status.exemption.kind==='absence'?'결석 면제':'지각 면제'):'미출석';
    $('todayBox').innerHTML=`<div class="statusicon">🏀</div><h2>${status.exemption?(status.exemption.kind==='absence'?'결석 면제 신청 완료':'지각 면제 신청 완료'):'아직 출석 전이에요'}</h2><p class="sub">${status.exemption?(status.exemption.source==='admin'?'관리자가 면제 연락을 대신 등록했어요.':'당일 정오 이전 신청이 접수됐어요.'):'관리자가 보여주는 QR 코드를 스캔하세요.'}</p><div class="balance"><span>현재 예상 지각비 · 서버 시간</span><strong>${fmtMoney(status.current_fee)}</strong></div>`;
   }
   $('history').innerHTML=hist.length?hist.map(r=>`<div class="mutedcard row between"><div><strong>${html(r.attendance_date)}</strong><div class="small muted">${html(at(r.checked_at))} · ${r.method==='manual'?'관리자 수동':'QR 출석'}</div></div><strong class="${r.fee_dollars?'money':'money zero'}">${fmtMoney(r.fee_dollars)}</strong></div>`).join(''):'<p class="muted small">아직 출석 기록이 없습니다.</p>';
  }catch(e){$('todayBox').textContent=e.message;}
 }

 const noticesByDate=new Map();
 const noticeDialog=$('noticeDialog');
 function openNotice(day){
  const practice=noticesByDate.get(day);if(!practice||!practice.can_request||practice.checked_at)return;
  $('noticeForm').dataset.day=day;
  $('noticeDate').textContent=practiceDateText(day)+' · '+eventKindText(practice.event_kind)+' '+eventTimeText(practice.start_time)+(practice.location?' · '+practice.location:'');
  $('noticeKind').value=practice.exemption_kind||'absence';
  $('noticeReason').value=practice.exemption_reason||'';
  hide('noticeMsg');noticeDialog.showModal();
 }
 function closeNotice(){noticeDialog.close();}
 $('closeNotice').addEventListener('click',closeNotice);
 $('cancelNotice').addEventListener('click',closeNotice);
 noticeDialog.addEventListener('click',e=>{if(e.target===noticeDialog)closeNotice();});
 async function refreshStudentNotices(){
  try{
   const [practices,history]=await Promise.all([api('/api/student/practices'),api('/api/student/exemptions')]);
   noticesByDate.clear();for(const p of practices)noticesByDate.set(p.practice_date,p);
   $('practiceList').innerHTML=practices.length?practices.map(p=>{
     const text=p.exemption_kind?(p.exemption_kind==='absence'?'결석':'지각')+(p.exemption_waived?' 면제':' · 기한 후 연락'):null;
     const kind=p.exemption_kind?`<span class="pill ${p.exemption_waived?'':'gray'}">${p.exemption_waived?'✓ ':''}${text} ${p.exemption_source==='admin'?'관리자 등록':'신청 완료'}</span>`:'';
     const disabled=p.checked_at?'출석 완료':p.can_request?'':p.request_too_early?'2주 전부터 신청 가능':'신청 마감';
     const action=p.checked_at||p.exemption_source==='admin'?'':p.can_request?`<button type="button" class="btn main sm" data-notice="${html(p.practice_date)}">${text?'수정':'면제 신청'}</button>`:`<span class="pill gray">${disabled}</span>`;
     return `<div class="practice-item"><div class="details"><strong>📅 ${html(practiceDateText(p.practice_date))}</strong><div class="meta">${eventKindText(p.event_kind)} · ${eventTimeText(p.start_time)} · ${html(p.location||'장소 미정')} · 당일 정오 마감</div></div><div class="practice-actions">${kind}${action}${text&&p.can_request&&!p.checked_at&&p.exemption_source!=='admin'?`<button type="button" class="btn ghost sm" data-cancel-notice="${html(p.practice_date)}">취소</button>`:''}</div></div>`;
   }).join(''):'<p class="muted small">등록된 예정 연습이 없어요. 운영진이 연습 날짜를 등록하면 여기 표시됩니다.</p>';
   $('exemptionHistory').innerHTML=history.length?history.map(h=>{
      const label=(h.kind==='absence'?'결석':'지각')+(h.waived?' 면제':' · 기한 후 연락');
      return `<div class="notice-card"><div class="row between"><strong>${html(practiceDateText(h.practice_date))}</strong><span class="pill ${h.waived?'':'gray'}">${h.waived?'✓ ':''}${label}</span></div><div class="meta">${eventKindText(h.event_kind)} · ${eventTimeText(h.start_time)} · ${html(h.location||'장소 미정')} · ${h.source==='admin'?'관리자 대신 등록':'학생 직접 신청'}</div>${h.reason?`<p class="reason">${html(h.reason)}</p>`:''}<div class="meta">${!h.waived?'면제 미적용 · 출석 규칙에 따라 처리':h.checked_at?'출석 완료 · 지각비 $0':h.kind==='absence'?'결석 면제 처리':'지각비 면제 · 출석 여부 별도 확인'}</div></div>`;
   }).join(''):'<p class="muted small">아직 면제 신청 내역이 없어요.</p>';
  }catch(e){message('practiceMsg',e.message,'error');}
 }
 $('practiceList').addEventListener('click',async e=>{
  const apply=e.target.closest('button[data-notice]');if(apply){openNotice(apply.dataset.notice);return;}
  const cancel=e.target.closest('button[data-cancel-notice]');if(!cancel)return;
  if(!confirm('이 날짜의 면제 신청을 취소할까요?'))return;
  try{await api('/api/student/exemptions/'+encodeURIComponent(cancel.dataset.cancelNotice),{method:'DELETE'});message('practiceMsg','면제 신청을 취소했습니다.');await Promise.all([refreshStudentNotices(),refresh()]);}
  catch(err){message('practiceMsg',err.message,'error');}
 });
 $('noticeForm').addEventListener('submit',async e=>{
  e.preventDefault();const btn=$('submitNotice');btn.disabled=true;
  try{await api('/api/student/exemptions',{method:'POST',body:{practice_date:e.currentTarget.dataset.day,kind:$('noticeKind').value,reason:$('noticeReason').value}});
      closeNotice();message('practiceMsg','정오 이전 신청이 접수되어 자동 면제됐어요.');await Promise.all([refreshStudentNotices(),refresh()]);}
  catch(err){message('noticeMsg',err.message,'error');}
  finally{btn.disabled=false;}
 });
 await refreshStudentNotices();
 await refresh();setInterval(refresh,20000);
 $('changePassword').addEventListener('click',async()=>{
  try{await api('/api/me/password',{method:'POST',body:{old_password:$('oldPassword').value,new_password:$('newPassword').value}});message('passwordMsg','비밀번호가 변경되었습니다.');$('oldPassword').value='';$('newPassword').value='';}
  catch(e){message('passwordMsg',e.message,'error');}
 });
}

async function initScan(){
 linkLogout();const u=await who('student');if(!u)return;
 const token=new URLSearchParams(location.search).get('code');
 const retry=$('retryScan');
 if(!token){$('scanTitle').textContent='QR 코드가 필요해요';$('scanExplain').textContent='관리자가 보여주는 오늘의 QR 코드를 스캔해 주세요.';hide('scanIcon');return;}
 async function submit(){
  retry.disabled=true;hide('scanError');hide('scanResult');$('scanIcon').textContent='📡';$('scanTitle').textContent='위치를 확인하고 있어요';$('scanExplain').textContent='위치 접근을 허용하면 자동으로 출석됩니다.';
  try{
   const geo=await getLocation();
   $('scanTitle').textContent='출석 정보를 저장하고 있어요';$('scanExplain').textContent='서버 시간으로 출석을 기록합니다.';
   const data=await api('/api/checkin',{method:'POST',body:{token,...geo}});
   const fee=data.fee_dollars||0;
   $('scanIcon').textContent=fee?'🕒':'✅';$('scanTitle').textContent=data.duplicate?'이미 오늘 출석했어요!':fee?'출석 완료 · 지각':'출석 완료!';
   $('scanExplain').textContent=`${u.name} · 출석 시간 ${at(data.checked_at)}${data.distance_m!==undefined?' · 거리 약 '+data.distance_m+'m':''}`;
   $('scanResult').className='balance '+(fee?'orange':'');$('scanResult').innerHTML=`<span>오늘의 지각비</span><strong>${fmtMoney(fee)}</strong><div class="small muted">${fee?'지각비가 자동 계산되었습니다.':'정상 출석이에요!'}</div>`;
   retry.classList.add('hidden');
  }catch(e){$('scanIcon').textContent='⚠️';$('scanTitle').textContent='출석을 완료하지 못했어요';$('scanExplain').textContent='아래 오류를 확인한 뒤 다시 시도해 주세요.';message('scanError',e.message,'error');reveal('retryScan');}
  finally{retry.disabled=false;}
 }
 retry.addEventListener('click',submit);await submit();
}

async function initAdmin(){
 linkLogout();const u=await who('admin');if(!u)return;
 $('adminName').textContent=u.name;
 let serverTs=Date.now(),browserTs=performance.now(),stationOwner=false,watcher=null,geoLast=null,geoAge=0,locationTimer=null;
 let rosterData=[],qrShown=false,stationOnline=false,qrVersion=null,autoAnchorAttempted=false;
 const day=$('day'),manualDay=$('manualDay');
 function serverClock(){const dt=new Date(serverTs+(performance.now()-browserTs));$('clock').textContent=dt.toLocaleTimeString('en-US',{timeZone:'America/New_York',hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'});}
 setInterval(serverClock,1000);
 const setLoading=(button,loading,label)=>{button.disabled=loading;button.textContent=loading?'처리 중...':label;};
 function setStationState(d){
  stationOwner=Boolean(d.station_owner&&d.station_active);
  stationOnline=Boolean(d.station_active&&d.station_live);
  $('stationStatus').className='pill '+(stationOnline?'':'gray');
  $('stationStatus').textContent=stationOnline?(stationOwner?'QR 활성화 · 위치 기준':'QR 공유 중'):'비활성';
  $('startStation').textContent=stationOnline&&!stationOwner?'📍 이 기기를 위치 기준으로':stationOwner?'📍 위치 새로고침':'📍 QR 시작';
  $('startStation').disabled=!d.practice_today;
  $('stopStation').disabled=!stationOwner;
  // The QR image only changes if the daily token changes, not when GPS owner changes.
  if(d.qr_version!==qrVersion){
   qrVersion=d.qr_version;qrShown=false;hide('qrImg');reveal('qrPlaceholder');
  }
  // Any admin screen displays the same QR; the last device pressing QR Start owns GPS.
  if(d.qr_available && !qrShown){
   $('qrImg').src='/api/admin/qr.png?x='+Date.now();$('qrImg').onload=()=>{reveal('qrImg');hide('qrPlaceholder');qrShown=true;};
   $('qrImg').onerror=()=>{qrShown=false;hide('qrImg');reveal('qrPlaceholder');};
  }else if(!d.qr_available){hide('qrImg');reveal('qrPlaceholder');qrShown=false;}
  if(stationOwner&&watcher===null)startGpsLoop();
  if(!stationOwner&&watcher!==null){navigator.geolocation.clearWatch(watcher);watcher=null;}
  // The latest admin device to DISPLAY the shared QR becomes its GPS anchor.
  // Request location once per page load; do not steal the anchor every refresh.
  if(d.qr_available && stationOnline && !stationOwner && !autoAnchorAttempted){
   autoAnchorAttempted=true;
   (async()=>{
    try{
     const pos=await getLocation();
     await api('/api/admin/start',{method:'POST',body:pos});
     geoLast=pos;geoAge=Date.now();stationOwner=true;startGpsLoop();
     message('stationMsg','이 기기가 가장 최근에 QR을 연 기기로 등록됐어요. 이 기기의 위치가 출석 기준입니다.');
    }catch(err){
     message('stationMsg','공유 QR은 표시되지만 위치 기준 변경에는 이 기기의 위치 권한이 필요합니다: '+err.message,'warn');
    }finally{await refresh();}
   })();
  }
 }
 function paintRoster(d){
  rosterData=d.students;const currentProxy=$('proxyStudent').value;$('proxyStudent').innerHTML=d.students.map(p=>`<option value="${p.id}">${html(p.name)} (${html(p.username)})</option>`).join('');if(currentProxy&&d.students.some(p=>String(p.id)===currentProxy))$('proxyStudent').value=currentProxy;$('present').textContent=d.present;$('total').textContent=d.total;$('absent').textContent=d.unexcused_absent;$('fees').textContent=d.total_fees;
  $('roster').innerHTML=d.students.map(p=>`<tr><td><strong>${html(p.name)}</strong><div class="small muted">${html(p.username)}</div></td><td><span class="pill ${!p.checked_at?'gray':p.fee_dollars?'orange':''}">${!p.checked_at?(p.exemption_kind==='absence'&&p.exemption_waived?'결석 면제':p.exemption_kind==='late'&&p.exemption_waived?'미출석 · 지각 면제':p.exemption_kind?'사전 연락 · 면제 아님':'미출석'):((p.exemption_kind&&p.exemption_waived)||p.admin_excused)?'면제 출석':p.fee_dollars?'지각':'출석'}</span></td><td class="nobr">${p.checked_at?html(at(p.checked_at)):'—'}</td><td class="nobr"><strong class="money ${p.fee_dollars?'':'zero'}">${p.checked_at?fmtMoney(p.fee_dollars):'—'}</strong>${p.checked_at&&p.fee_dollars>0?`<label class="fine-paid"><input type="checkbox" data-fee-paid="${p.id}" ${p.fee_paid?'checked':''} aria-label="${html(p.name)} 지각비 수납 완료">수납 완료</label>`:''}</td><td><div class="actions"><button class="btn ghost sm" data-op="edit" data-id="${p.id}">출석 수정</button><button class="btn ghost sm" data-op="password" data-id="${p.id}">비번 재설정</button><button class="btn danger sm" data-op="deactivate" data-id="${p.id}">삭제</button></div></td></tr>`).join('')||'<tr><td colspan="5">아직 등록된 학생이 없습니다.</td></tr>';
  const options=d.students.filter(p=>!p.checked_at).map(p=>`<option value="${p.id}">${html(p.name)} (${html(p.username)})</option>`).join('');$('manualStudent').innerHTML=options||'<option value="">대상 없음</option>';
 }
 async function refresh(){
  try{
   const d=await api('/api/admin/overview?date='+encodeURIComponent(day.value));
   serverTs=new Date(d.now).getTime();browserTs=performance.now();serverClock();
   paintRoster(d);setStationState(d);
   $('export').href='/api/admin/export.csv?date='+encodeURIComponent(day.value);
  }catch(e){message('rosterMsg',e.message,'error');}
 }
 const c=await api('/api/public/config');day.value=c.now.slice(0,10);manualDay.value=day.value;
 day.addEventListener('change',refresh);$('refresh').addEventListener('click',refresh);
 function startGpsLoop(){
  if(watcher!==null||!navigator.geolocation)return;
  watcher=navigator.geolocation.watchPosition(p=>{geoLast={lat:p.coords.latitude,lon:p.coords.longitude,accuracy:p.coords.accuracy};geoAge=Date.now();},()=>{message('stationMsg','관리자 위치 업데이트에 실패했습니다. GPS 권한을 확인하세요.','warn');},{enableHighAccuracy:true,maximumAge:0,timeout:20000});
  if(!locationTimer)locationTimer=setInterval(async()=>{
   if(!stationOwner)return;
   try{
    const pos=geoLast && Date.now()-geoAge<=10000 ?geoLast:await getLocation();
    await api('/api/admin/location',{method:'POST',body:pos});
   }catch(e){message('stationMsg','위치 갱신 오류: '+e.message,'warn');}
  },7000);
 }
 $('startStation').addEventListener('click',async()=>{
  const button=$('startStation');setLoading(button,true,'📍 QR 시작');hide('stationMsg');
  try{
   const pos=await getLocation();
   await api('/api/admin/start',{method:'POST',body:pos});
   geoLast=pos;geoAge=Date.now();stationOwner=true;startGpsLoop();
   message('stationMsg','이 기기가 최신 QR 위치 기준으로 설정됐어요. 다른 기기에도 같은 QR이 표시됩니다.');
   await refresh();
  }catch(e){message('stationMsg',e.message,'error');}finally{setLoading(button,false,'📍 QR 시작');await refresh();}
 });
 $('stopStation').addEventListener('click',async()=>{
  if(!confirm('오늘의 QR 인증을 중지할까요? 중지한 동안은 출석할 수 없습니다.'))return;
  try{await api('/api/admin/stop',{method:'POST'});stationOwner=false;if(watcher!==null){navigator.geolocation.clearWatch(watcher);watcher=null;}message('stationMsg','QR 인증이 중지되었습니다.');await refresh();}catch(e){message('stationMsg',e.message,'error');}
 });
 $('roster').addEventListener('click',async event=>{
  const btn=event.target.closest('button[data-op]');if(!btn)return;
  const id=Number(btn.dataset.id),op=btn.dataset.op,person=rosterData.find(s=>s.id===id);if(!person)return;
  if(op==='password'){
   if(!confirm(person.name+' 학생의 비밀번호를 새로 발급할까요?'))return;
   try{const result=await api(`/api/admin/students/${id}/reset`,{method:'POST'});message('rosterMsg',`${result.name} 학생의 새 로그인 정보\n아이디: ${result.username}\n임시 비밀번호: ${result.password}\n이 비밀번호는 개인적으로 전달하세요.`);}catch(e){message('rosterMsg',e.message,'error');}
  }else if(op==='edit'){
   openAttendanceEdit(person);
  }else if(op==='deactivate'){
   if(!confirm(person.name+' 학생의 계정을 비활성화할까요? 기록은 유지됩니다.'))return;
   try{await api(`/api/admin/students/${id}`,{method:'DELETE'});message('rosterMsg',person.name+' 학생의 계정을 비활성화했습니다.');await refresh();}catch(e){message('rosterMsg',e.message,'error');}
  }
 });
 $('addStudent').addEventListener('click',async()=>{
  try{const result=await api('/api/admin/students',{method:'POST',body:{name:$('newName').value,username:$('newUsername').value,password:$('newPassword').value||null}});
   message('addResult',`등록 완료: ${result.name}\n아이디: ${result.username}\n초기 비밀번호: ${result.password}\n이 정보를 학생에게 안전하게 전달하세요.`);$('newName').value='';$('newUsername').value='';$('newPassword').value='';await refresh();}
  catch(e){message('addResult',e.message,'error');}
 });
 $('importStudents').addEventListener('click',async()=>{
  try{const result=await api('/api/admin/students/import',{method:'POST',body:{csv_text:$('importText').value}});
   message('importResult',`${result.created.length}명 등록 완료\n`+result.created.map(x=>`${x.name} (${x.username}): ${x.password}`).join('\n')+'\n\n이 비밀번호들은 한 번만 표시되므로 안전하게 전달하세요.');$('importText').value='';await refresh();}
  catch(e){message('importResult',e.message,'error');}
 });
 $('manualCheckin').addEventListener('click',async()=>{
  try{await api('/api/admin/attendance/manual',{method:'POST',body:{student_id:Number($('manualStudent').value),attendance_date:$('manualDay').value,note:$('manualNote').value}});
   message('manualMsg','수동 출석이 기록되었습니다.');$('manualNote').value='';await refresh();}
  catch(e){message('manualMsg',e.message,'error');}
 });

 let filterNotices='all',adminNotices=[],practiceRows=[];
 $('practiceDay').value=c.now.slice(0,10);
 $('practiceTime').value='18:00';
 $('practiceKind').value='practice';
 function renderSchedules(){
  $('scheduleList').innerHTML=practiceRows.length?practiceRows.map(p=>`<div class="practice-item"><div class="details"><strong>${html(practiceDateText(p.practice_date))}</strong><div class="meta">${eventKindText(p.event_kind)} · ${eventTimeText(p.start_time)} · ${html(p.location||'장소 미정')} · 면제 신청 ${Number(p.notice_count||0)}건</div></div><div class="practice-actions"><button class="btn ghost sm" type="button" data-edit-practice="${html(p.practice_date)}">수정</button><button class="btn danger sm" type="button" data-remove-practice="${html(p.practice_date)}">삭제</button></div></div>`).join(''):'<p class="muted small">아직 연습 일정이 없어요. 위에서 날짜를 등록하세요.</p>';
 }
 function renderAdminNotices(){
  const today=c.now.slice(0,10);
  const shown=adminNotices.filter(n=>filterNotices==='all'||(filterNotices==='upcoming'?n.practice_date>=today:n.practice_date<today));
  $('exemptionList').innerHTML=shown.length?shown.map(n=>{
     const tag=(n.kind==='absence'?'결석':'지각')+(n.waived?' 면제':' · 기한 후 연락');
     return `<div class="notice-card"><div class="row between"><div><strong>${html(n.name)}</strong> <span class="small muted">${html(n.username)}</span></div><span class="pill ${n.waived?'':'gray'}">${n.waived?'✓ ':''}${tag}</span></div><div class="meta">${html(practiceDateText(n.practice_date))} · ${html(n.location||'장소 미정')} · ${n.source==='admin'?'관리자 대신 등록':'학생 직접 신청'}</div>${n.reason?`<p class="reason">${html(n.reason)}</p>`:''}<div class="meta">${!n.waived?'면제 미적용 · 기존 출석 규칙대로 처리':n.checked_at?'출석 완료 · 지각비 $0':n.kind==='absence'?'결석 면제':'지각비 면제 · 미출석 시 결석 별도'}</div>${n.source==='admin'?`<button type="button" class="btn ghost sm" data-proxy-edit="${n.student_id}|${html(n.practice_date)}">등록 내용 수정</button>`:''}</div>`;
  }).join(''):'<p class="muted small">해당하는 면제 신청이 없습니다.</p>';
 }
 async function refreshAdminNotices(){
  try{const [p,n]=await Promise.all([api('/api/admin/practices'),api('/api/admin/exemptions')]);practiceRows=p;adminNotices=n;const keep=$('proxyPractice').value;$('proxyPractice').innerHTML=p.map(x=>`<option value="${html(x.practice_date)}">${html(practiceDateText(x.practice_date))} · ${eventKindText(x.event_kind)} ${eventTimeText(x.start_time)} · ${html(x.location||'장소 미정')}</option>`).join('');if(p.some(x=>x.practice_date===keep))$('proxyPractice').value=keep;renderSchedules();renderAdminNotices();}
  catch(e){message('adminExemptionMsg',e.message,'error');}
 }
 $('savePractice').addEventListener('click',async()=>{
  const dayValue=$('practiceDay').value;if(!dayValue){message('scheduleMsg','연습 날짜를 선택하세요.','error');return;}
  const btn=$('savePractice');btn.disabled=true;
  try{await api('/api/admin/practices',{method:'POST',body:{practice_date:dayValue,location:$('practiceLocation').value,start_time:$('practiceTime').value,event_kind:$('practiceKind').value}});
      message('scheduleMsg','연습 일정을 저장했습니다. 학생의 면제 신청 화면에 표시됩니다.');$('practiceLocation').value='';await refreshAdminNotices();}
  catch(e){message('scheduleMsg',e.message,'error');}finally{btn.disabled=false;}
 });
 $('scheduleList').addEventListener('click',async e=>{
  const edit=e.target.closest('button[data-edit-practice]');if(edit){const p=practiceRows.find(p=>p.practice_date===edit.dataset.editPractice);if(p){$('practiceDay').value=p.practice_date;$('practiceTime').value=p.start_time||'18:00';$('practiceKind').value=p.event_kind||'practice';$('practiceLocation').value=p.location||'';$('practiceDay').focus();}return;}
  const btn=e.target.closest('button[data-remove-practice]');if(!btn)return;
  if(!confirm('연습 일정을 삭제할까요? 해당 날짜에 면제 신청이나 출석 기록이 있으면 삭제할 수 없습니다.'))return;
  try{await api('/api/admin/practices/'+encodeURIComponent(btn.dataset.removePractice),{method:'DELETE'});message('scheduleMsg','연습 일정을 삭제했습니다.');await refreshAdminNotices();}
  catch(err){message('scheduleMsg',err.message,'error');}
 });
 [['filterNoticesAll','all'],['filterNoticesUpcoming','upcoming'],['filterNoticesPast','past']].forEach(([id,choice])=>$(id).addEventListener('click',()=>{filterNotices=choice;renderAdminNotices();}));
 await refreshAdminNotices();
 $('saveProxyNotice').addEventListener('click',async()=>{
  const studentId=Number($('proxyStudent').value),practiceDate=$('proxyPractice').value;
  if(!studentId||!practiceDate){message('proxyNoticeMsg','학생과 연습 날짜를 선택해 주세요.','error');return;}
  const button=$('saveProxyNotice');button.disabled=true;
  try{await api('/api/admin/exemptions/manual',{method:'POST',body:{student_id:studentId,practice_date:practiceDate,kind:$('proxyKind').value,waived:$('proxyWaived').value==='true',reason:$('proxyReason').value}});
   message('proxyNoticeMsg','학생 대신 연락을 등록했습니다.');$('proxyReason').value='';await Promise.all([refreshAdminNotices(),refresh()]);}
  catch(e){message('proxyNoticeMsg',e.message,'error');}finally{button.disabled=false;}
 });
 $('exemptionList').addEventListener('click',e=>{
  const b=e.target.closest('button[data-proxy-edit]');if(!b)return;
  const [id,day]=b.dataset.proxyEdit.split('|');const n=adminNotices.find(x=>String(x.student_id)===id&&x.practice_date===day);
  if(!n)return;$('proxyStudent').value=id;$('proxyPractice').value=day;$('proxyKind').value=n.kind;$('proxyWaived').value=n.waived?'true':'false';$('proxyReason').value=n.reason||'';
  $('adminProxyNoticeSection').scrollIntoView({behavior:'smooth',block:'center'});
 });
 
 const editDialog=$('attendanceEditDialog');
 function openAttendanceEdit(person){
   $('attendanceEditForm').dataset.studentId=String(person.id);
   $('attendanceEditSubtitle').textContent=person.name+' · '+day.value;
   $('attendanceEditStatus').value=!person.checked_at?'absent':(person.exemption_kind||person.admin_excused)?'excused':person.fee_dollars?'late':'on_time';
   $('attendanceEditFee').value=person.fee_dollars||0;
   $('attendanceEditFee').disabled=$('attendanceEditStatus').value!=='late';
   $('attendanceEditReason').value='';hide('attendanceEditMsg');editDialog.showModal();
 }
 function closeAttendanceEdit(){editDialog.close();}
 $('closeAttendanceEdit').addEventListener('click',closeAttendanceEdit);
 $('cancelAttendanceEdit').addEventListener('click',closeAttendanceEdit);
 $('attendanceEditStatus').addEventListener('change',()=>{
   const late=$('attendanceEditStatus').value==='late';$('attendanceEditFee').disabled=!late;
   if(!late)$('attendanceEditFee').value=0;
 });
 $('attendanceEditForm').addEventListener('submit',async e=>{
   e.preventDefault();const btn=$('saveAttendanceEdit');btn.disabled=true;
   const studentId=Number(e.currentTarget.dataset.studentId);
   try{
    await api('/api/admin/attendance/'+studentId,{method:'PATCH',body:{attendance_date:day.value,status:$('attendanceEditStatus').value,fee_dollars:Number($('attendanceEditFee').value||0),reason:$('attendanceEditReason').value.trim()}});
    closeAttendanceEdit();message('rosterMsg','출석 기록을 수정했습니다. 변경 이력도 저장됐습니다.');
    await Promise.all([refresh(),refreshBudget(),refreshEditAudit()]);
   }catch(err){message('attendanceEditMsg',err.message,'error');}finally{btn.disabled=false;}
 });
 $('roster').addEventListener('change',async e=>{
   const checkbox=e.target.closest('input[data-fee-paid]');if(!checkbox)return;
   checkbox.disabled=true;
   try{
    await api('/api/admin/attendance/payment',{method:'POST',body:{attendance_date:day.value,student_id:Number(checkbox.dataset.feePaid),paid:checkbox.checked}});
    message('rosterMsg',checkbox.checked?'지각비 수납 완료: 예산 수입에 반영됐습니다.':'수납 확인 취소: 예산 수입에서 제외됐습니다.');
    await Promise.all([refresh(),refreshBudget(),refreshEditAudit()]);
   }catch(err){checkbox.checked=!checkbox.checked;message('rosterMsg',err.message,'error');}
   finally{checkbox.disabled=false;}
 });
 const dollars=cents=>'$'+(Number(cents||0)/100).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
 async function refreshBudget(){
   try{
    const data=await api('/api/admin/budget');const t=data.summary;
    $('budgetIncome').textContent=dollars(t.income_cents);
    $('budgetExpense').textContent=dollars(t.expense_cents);
    $('budgetBalance').textContent=dollars(t.balance_cents);
    $('budgetUnpaid').textContent=dollars(t.fine_unpaid_cents);
    $('budgetFineSummary').textContent='지각비 수납액: '+dollars(t.fine_received_cents)+' · 미수금: '+dollars(t.fine_unpaid_cents)+' · 기타 수입: '+dollars(t.other_income_cents);
    $('budgetEntries').innerHTML=data.entries.length?data.entries.map(e=>`<div class="budget-entry"><div><strong>${html(e.category)}</strong> <span class="pill ${e.kind==='expense'?'orange':''}">${e.kind==='income'?'수입':'지출'}</span><div class="small muted">${html(e.entry_date)}${e.note?' · '+html(e.note):''}</div></div><div class="row"><strong>${e.kind==='income'?'+':'−'}${dollars(e.amount_cents)}</strong><button type="button" class="btn ghost sm" data-void-budget="${e.id}">삭제</button></div></div>`).join(''):'<p class="muted small">등록된 거래가 없습니다.</p>';
    $('budgetFines').innerHTML=data.paid_fines.length?data.paid_fines.map(e=>`<div class="budget-entry"><div><strong>${html(e.name)} · 지각비</strong><div class="small muted">출석일 ${html(e.attendance_date)} · 수납 ${html(at(e.fee_paid_at))}</div></div><strong>+${fmtMoney(e.fee_dollars)}</strong></div>`).join(''):'<p class="muted small">수납 처리된 지각비가 없습니다.</p>';
   }catch(err){message('budgetMsg',err.message,'error');}
 }
 async function refreshEditAudit(){
   try{
    const rows=await api('/api/admin/attendance/edits');
    $('attendanceEdits').innerHTML=rows.length?rows.map(e=>`<div class="budget-entry"><div><strong>${html(e.name)}</strong> <span class="small muted">${html(e.attendance_date)}</span><div class="small muted">${html(e.reason)} · ${html(at(e.edited_at))}</div></div></div>`).join(''):'<p class="muted small">아직 수정 내역이 없습니다.</p>';
   }catch(err){$('attendanceEdits').textContent=err.message;}
 }
 $('budgetDate').value=c.now.slice(0,10);
 $('budgetForm').addEventListener('submit',async e=>{
   e.preventDefault();const button=e.currentTarget.querySelector('button[type="submit"]');button.disabled=true;
   try{
    const value=Number($('budgetAmount').value);const cents=Math.round(value*100);
    if(!Number.isFinite(value)||cents<1||Math.abs(cents/100-value)>0.00001)throw Error('금액은 소수점 두 자리까지 입력해 주세요.');
    await api('/api/admin/budget/entries',{method:'POST',body:{entry_date:$('budgetDate').value,kind:$('budgetKind').value,category:$('budgetCategory').value,amount_cents:cents,note:$('budgetNote').value}});
    $('budgetAmount').value='';$('budgetCategory').value='';$('budgetNote').value='';message('budgetMsg','거래가 예산 장부에 등록됐습니다.');await refreshBudget();
   }catch(err){message('budgetMsg',err.message,'error');}finally{button.disabled=false;}
 });
 $('budgetEntries').addEventListener('click',async e=>{
   const button=e.target.closest('button[data-void-budget]');if(!button)return;
   if(!confirm('이 예산 거래를 삭제 처리할까요? (기록은 보존됩니다)'))return;
   try{await api('/api/admin/budget/entries/'+button.dataset.voidBudget,{method:'DELETE'});message('budgetMsg','거래가 삭제 처리됐습니다.');await refreshBudget();}
   catch(err){message('budgetMsg',err.message,'error');}
 });
 await Promise.all([refreshBudget(),refreshEditAudit()]);
 await refresh();setInterval(refresh,12000);
}
(async function(){try{
 const p=location.pathname;if(p==='/')await initIndex();else if(p==='/student')await initStudent();else if(p==='/scan')await initScan();else if(p==='/admin')await initAdmin();
}catch(e){console.error(e);alert('화면 오류: '+e.message);}})();
