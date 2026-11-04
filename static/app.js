'use strict';
const $ = id => document.getElementById(id);
const html = v => String(v ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const fmtMoney = x => '$' + Number(x || 0).toLocaleString('en-US');
const at = iso => iso ? new Date(iso).toLocaleTimeString('ko-KR',{timeZone:'America/New_York',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}) : '—';
const md = iso => iso ? new Date(iso).toLocaleDateString('ko-KR',{timeZone:'America/New_York',year:'numeric',month:'long',day:'numeric',weekday:'long'}) : '';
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
function getLocation(){return new Promise((resolve,reject)=>{
  if(!navigator.geolocation){reject(Error('이 브라우저는 GPS를 지원하지 않습니다.'));return;}
  if(!isSecureContext){reject(Error('GPS를 이용하려면 HTTPS 사이트로 접속해야 합니다. (PC의 localhost 예외)'));return;}
  navigator.geolocation.getCurrentPosition(p=>resolve({lat:p.coords.latitude,lon:p.coords.longitude,accuracy:p.coords.accuracy}),
    e=>reject(Error(e.code===1?'위치 접근이 거부되었습니다. 브라우저 설정에서 위치 사용을 허용하세요.':
             e.code===3?'위치 확인 시간이 초과되었습니다. GPS를 켜고 다시 시도하세요.':'현재 위치를 확인할 수 없습니다. 실내에서는 창가로 이동해 보세요.')),
    {enableHighAccuracy:true,timeout:20000,maximumAge:0});
});}

async function initIndex(){
 try{
  const config=await api('/api/public/config');
  $('rule').textContent='오후 6시 집합 · 지각비는 QR 출석 시 서버 시간 기준으로 자동 계산됩니다.';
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
   if(status.checkin){
    const fee=status.checkin.fee_dollars||0;
    $('statusPill').className='pill '+(fee?'orange':'');$('statusPill').textContent=fee?'지각 출석':'출석 완료';
    $('todayBox').innerHTML=`<div class="statusicon">${fee?'🕒':'✅'}</div><h2>${fee?'지각 출석이 기록됐어요':'출석 완료!'}</h2><p class="sub">출석 시간: <strong>${html(at(status.checkin.checked_at))}</strong></p><div class="balance ${fee?'orange':''}"><span>지각비</span><strong>${fmtMoney(fee)}</strong></div>`;
   }else{
    $('statusPill').className='pill gray';$('statusPill').textContent='미출석';
    $('todayBox').innerHTML=`<div class="statusicon">🏀</div><h2>아직 출석 전이에요</h2><p class="sub">관리자가 보여주는 QR 코드를 스캔하세요.</p><div class="balance"><span>현재 예상 지각비 · 서버 시간</span><strong>${fmtMoney(status.current_fee)}</strong></div>`;
   }
   $('history').innerHTML=hist.length?hist.map(r=>`<div class="mutedcard row between"><div><strong>${html(r.attendance_date)}</strong><div class="small muted">${html(at(r.checked_at))} · ${r.method==='manual'?'관리자 수동':'QR 출석'}</div></div><strong class="${r.fee_dollars?'money':'money zero'}">${fmtMoney(r.fee_dollars)}</strong></div>`).join(''):'<p class="muted small">아직 출석 기록이 없습니다.</p>';
  }catch(e){$('todayBox').textContent=e.message;}
 }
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
 let rosterData=[],qrShown=false;
 const day=$('day'),manualDay=$('manualDay');
 function serverClock(){const dt=new Date(serverTs+(performance.now()-browserTs));$('clock').textContent=dt.toLocaleTimeString('en-US',{timeZone:'America/New_York',hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'});}
 setInterval(serverClock,1000);
 const setLoading=(button,loading,label)=>{button.disabled=loading;button.textContent=loading?'처리 중...':label;};
 function setStationState(d){
  stationOwner=d.station_owner&&d.station_active;const live=stationOwner&&d.station_live;
  $('stationStatus').className='pill '+(live?'':'gray');$('stationStatus').textContent=live?'QR 활성화':'비활성';
  $('startStation').textContent=stationOwner?'📍 위치 새로고침':'📍 QR 시작';$('stopStation').disabled=!stationOwner;
  if(d.qr_available && !qrShown){
   $('qrImg').src='/api/admin/qr.png?x='+Date.now();$('qrImg').onload=()=>{reveal('qrImg');hide('qrPlaceholder');qrShown=true;};
   $('qrImg').onerror=()=>{qrShown=false;hide('qrImg');reveal('qrPlaceholder');};
  }else if(!d.qr_available){hide('qrImg');reveal('qrPlaceholder');qrShown=false;}
  if(stationOwner&&watcher===null)startGpsLoop();
 }
 function paintRoster(d){
  rosterData=d.students;$('present').textContent=d.present;$('total').textContent=d.total;$('absent').textContent=d.total-d.present;$('fees').textContent=d.total_fees;
  $('roster').innerHTML=d.students.map(p=>`<tr><td><strong>${html(p.name)}</strong><div class="small muted">${html(p.username)}</div></td><td><span class="pill ${!p.checked_at?'gray':p.fee_dollars?'orange':''}">${!p.checked_at?'미출석':p.fee_dollars?'지각':'출석'}</span></td><td class="nobr">${p.checked_at?html(at(p.checked_at)):'—'}</td><td class="nobr"><strong class="money ${p.fee_dollars?'':'zero'}">${p.checked_at?fmtMoney(p.fee_dollars):'—'}</strong></td><td><div class="actions"><button class="btn ghost sm" data-op="password" data-id="${p.id}">비번 재설정</button><button class="btn danger sm" data-op="deactivate" data-id="${p.id}">삭제</button></div></td></tr>`).join('')||'<tr><td colspan="5">아직 등록된 학생이 없습니다.</td></tr>';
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
   const pos=await getLocation();await api('/api/admin/start',{method:'POST',body:pos});
   geoLast=pos;geoAge=Date.now();stationOwner=true;startGpsLoop();
   message('stationMsg','QR 표시 기기가 등록되었습니다. 위치가 계속 업데이트됩니다.');qrShown=false;await refresh();
  }catch(e){message('stationMsg',e.message,'error');}finally{setLoading(button,false,'📍 QR 시작');}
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
 await refresh();setInterval(refresh,12000);
}
(async function(){try{
 const p=location.pathname;if(p==='/')await initIndex();else if(p==='/student')await initStudent();else if(p==='/scan')await initScan();else if(p==='/admin')await initAdmin();
}catch(e){console.error(e);alert('화면 오류: '+e.message);}})();
