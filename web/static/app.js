'use strict';
const $=id=>document.getElementById(id);
const all=s=>[...document.querySelectorAll(s)];
const txt=(id,text)=>{if($(id).textContent!==text) $(id).textContent=text};
const clock=t=>new Date(t).toLocaleTimeString('ru-RU',{hour12:false});
const date=t=>new Date(t).toLocaleDateString('ru-RU',{day:'2-digit',month:'2-digit'})+' '+clock(t);
const temp=(n,p=0)=>Number.isFinite(n)?Number(n.toFixed(p)).toLocaleString('ru-RU'):'—';
const deg=n=>temp(n,1)+' °C';
const flow=n=>n.toFixed(1).replace('.',',');
let state, draft, range=15, waiting=false, serverDown=false, responseAt=0, seq=0, pending, page='overview';
let hoverX, noteTimer;
const offline=()=>serverDown || !state || !!state.issue || !state.last ||
    Date.now()-responseAt+state.now-state.stamp>=state.stale || Date.now()<responseAt;
const limits=()=>{
  const s=state?.last;
  if(!s||s.target===null) return [0,0];
  return state.mode==='control'?[Math.max(s.min,Math.ceil(s.target-3)),Math.min(s.max,Math.floor(s.target+3))]:[s.min,s.max];
};
function notice(text) {
  txt('notice',text);$('notice').hidden=false;
  clearTimeout(noteTimer);noteTimer=setTimeout(()=>$('notice').hidden=true,5500);
}
function show(next) {
  page=next;
  all('.page').forEach(n=>n.hidden=n.id!==page);
  all('nav button').forEach(n=>{
    if(n.dataset.go===page) n.setAttribute('aria-current','page');else n.removeAttribute('aria-current');
  });
  window.scrollTo(0,0);
  paint();
}
all('[data-go]').forEach(n=>n.onclick=()=>show(n.dataset.go));
all('[data-window]').forEach(n=>n.onclick=()=>{
  range=Number(n.dataset.window);
  all('[data-window]').forEach(b=>b.setAttribute('aria-pressed',String(b===n)));
  const period=range===60?'час':range+' минут';
  $('plot').setAttribute('aria-label','Температура подачи и уставка за '+period);
  chart();
});

function renderSetpoint(){
  const s=state?.last;
  const [lo,hi]=limits();
  const down=offline(), busy=waiting||state?.busy;
  const locked=down||!!state?.lock||busy;
  const v=down?null:draft;
  const valid=Number.isFinite(v);
  const changed=valid && v!==s.target;
  const writable=state?.local && ['control','demo'].includes(state.mode);
  const editable=writable && !locked && valid;

  txt('value',valid?temp(v,1):'—');
  txt('setpointLabel',changed?'Новая уставка':'Уставка');
  $('value').classList.toggle('changed',changed);
  $('steps').hidden=!writable;
  $('minus').disabled=!editable||v<=lo;
  $('plus').disabled=!editable||v>=hi;
  $('set').disabled=!editable||!changed||v>hi||v<lo;
  $('steps').title=editable?'Доступно от '+lo+' до '+hi+' °C':'';
  $('draftActions').hidden=!changed||!editable;
  // A problem already shown in the status line needs no second copy here.
  const reason=state?.lock!==s?.block?state?.lock:'';
  const note=down||!writable?'':busy?'Проверяем ответ…':reason||
    (changed?'Сейчас '+deg(s.target)+'. Допустимо от '+lo+' до '+hi+' °C.':'');
  txt('controlNote',note);
  $('edit').hidden=!note;
}
function shift(by) {
  const [lo,hi]=limits();
  draft=Math.max(lo,Math.min(hi,by>0?Math.floor(draft)+1:Math.ceil(draft)-1));
  renderSetpoint();
}
$('reset').onclick=()=>{
  draft=state.last.target;
  renderSetpoint();
  ($('plus').disabled?$('minus'):$('plus')).focus();
};
$('minus').onclick=()=>shift(-1);
$('plus').onclick=()=>shift(1);
$('set').onclick=()=>{
  if(offline()||state.lock||state.busy||waiting||$('set').disabled) return;
  pending={value:draft,epoch:state.epoch,version:state.version};
  txt('change',deg(state.last.target)+' → '+deg(draft));
  txt('summary',state.mode==='demo'?'Изменение действует только в симуляторе. Котёл не подключён.':
    'Команда изменит уставку подачи на реальном контроллере. Сверьте значение с согласованными границами.');
  $('confirm').showModal();
};
$('apply').onclick=async()=>{
  $('confirm').close();
  if(offline()||!pending||pending.epoch!==state.epoch||pending.version!==state.version) return notice('Показания изменились. Проверьте уставку ещё раз.');
  await send('target',pending);
};
$('pause').onclick=()=>send('demo',{paused:!state.demoPaused});

function chart(){
  if(!state||page!=='overview') return;
  const w=$('plot').clientWidth,h=$('plot').clientHeight;
  if(!w) return;
  const end=state.now, ms=range*60000, start=end-ms, left=34,right=w-5,top=10,bottom=h-28;
  const data=state.history.filter(a=>a[0]>=start);
  const points=data.filter(a=>a[1]!==null);
  const vs=points.flatMap(a=>a.slice(1,3)).filter(Number.isFinite);
  const low=vs.length?Math.min(...vs):30, high=vs.length?Math.max(...vs):60;
  const step=Math.max(1,Math.ceil((high-low+1.5)/4));
  const min=Math.round((high+low)/2-step*2);
  const X=t=>left+(t-start)/ms*(right-left);
  const Y=v=>bottom-(v-min)/(4*step)*(bottom-top);
  let markup='';
  const label=(x,y,v,anchor='start')=>'<text x="'+x+'" y="'+y+'" text-anchor="'+anchor+'">'+v+'</text>';
  for(let i=0;i<=4;i++){
    const v=min+step*i,y=Y(v);
    markup+='<path class="grid" d="M'+left+' '+y+'H'+right+'"/>'+label(0,y+4,v+'°');
  }
  const ticks=w>500?(range===60?6:5):3;
  for(let i=0;i<=ticks;i++){
    const t=start+ms*i/ticks;
    markup+=label(X(t)+(i===ticks?5:0),h-4,i===ticks?'Сейчас':clock(t).slice(0,5),i===ticks?'end':i===0?'start':'middle');
  }
  // Draw each run separately so a connection loss leaves a gap.
  for(const col of [2,1]){
    let group=[];
    function append(){
      if(!group.length)return;
      const a=group[0],last=group.at(-1);
      const path='M'+X(a[0])+' '+Y(a[col])+group.slice(1).map(v=>col===1?'L'+X(v[0])+' '+Y(v[col]):'H'+X(v[0])+'V'+Y(v[col])).join('');
      markup+='<path d="'+path+'" class="series'+(col===2?' target':'')+'"/>';
      if(col===1 && (group.length===1||last===points.at(-1))) markup+='<circle cx="'+X(last[0])+'" cy="'+Y(last[1])+'" r="3.8"/>';
      group=[];
    }
    for(const v of data) {
      if(v[col]==null || (group.length && v[0]-group.at(-1)[0]>10500)) append();
      if(v[col]!=null) group.push(v);
    }
    append();
  }
  if(!points.length) markup=label(w/2,h/2,'Нет показаний за этот период','middle');
  $('tip').hidden=true;
  if(hoverX!==undefined && points.length) {
    const near=points.reduce((a,b)=>Math.abs(X(a[0])-hoverX)<Math.abs(X(b[0])-hoverX)?a:b);
    const x=X(near[0]);
    if(Math.abs(x-hoverX)<Math.max(6,(right-left)*5700/ms)) {
      markup+='<path class="cursor" d="M'+x+' '+top+'V'+bottom+'"/><circle cx="'+x+'" cy="'+Y(near[1])+'" r="4"/>';
      txt('tip',clock(near[0])+' · '+deg(near[1])+(near[3]?' · Пламя':' · Нет пламени'));
      $('tip').hidden=false;
      const width=$('tip').offsetWidth;
      $('tip').style.left=Math.min(w-width,Math.max(x-width/2,0))+'px';
    }
  }
  $('trend').innerHTML=markup;
}
$('plot').onpointermove=e=>{hoverX=e.clientX-$('plot').getBoundingClientRect().left;chart()};
$('plot').onpointerleave=()=>{hoverX=undefined;chart()};
new ResizeObserver(chart).observe($('plot'));

function events(){
  const short=page==='overview', box=$(short?'recent':'records');
  const list=short?state.events.slice(0,3):state.events;
  box.replaceChildren(...list.map(event=>{
    const row=document.createElement('div'), info=document.createElement('span'),when=document.createElement('time');
    row.className=event.type==='lost'?'event lost':'event';
    when.dateTime=new Date(event.time).toISOString();
    info.textContent=event.text;
    when.textContent=short?clock(event.time):date(event.time);
    row.append(when,info);
    return row;
  }));
}

const mainMetrics=[['operation','Режим'],['return_temp','Обратка','°C'],['modulation','Модуляция','%']];
const extraMetrics=[
 ['heating_request','Отопление разрешено'],['heating','Отопление активно'],['dhw_request','ГВС разрешено'],['dhw','ГВС активно'],
 ['dhw_temp','Температура ГВС','°C'],['dhw_flow','Расход ГВС','л/мин'],['outside','На улице','°C'],['exhaust','Дымовые газы','°C'],
 ['power','Мощность','кВт'],['calculated','Расчётное задание','°C'],['tank','Бойлер','°C'],['errors_ot','Ошибочные пакеты OT'],
 ['fault','Ошибка'],['fault_code','Код ошибки'],['diagnostic','Диагностика'],['diagnostic_code','Код или маска']
];
function renderMeasures(s){
  for(const [id,items] of [['metrics',mainMetrics],['extra',extraMetrics]]){
    const box=$(id);
    if(!box.children.length)for(const [,label] of items){
      const metric=document.createElement('div');metric.className='measure';
      metric.append(document.createElement('span'),document.createElement('strong'));
      metric.firstChild.textContent=label;box.append(metric);
    }
    items.forEach(([key,,unit],i)=>{
      const v=s[key],output=box.children[i].lastChild;
      output.textContent=v==null?'—':typeof v==='boolean'?(v?'Да':'Нет'):typeof v==='number'?v.toLocaleString('ru-RU'):v;
      if(unit && v!=null){const u=document.createElement('small');u.textContent=' '+unit;output.append(u)}
    });
  }
}
$('more').onclick=()=>{
  const hidden=$('allmetrics').hidden=!$('allmetrics').hidden;
  $('more').setAttribute('aria-expanded',String(!hidden));txt('more',hidden?'Все параметры':'Свернуть');
};
function paint(){
  const down=offline(), e=state?.issue;
  const noServer=serverDown||!state||Date.now()-responseAt>=(state?.stale||6000);
  const warning=noServer?'Связь панели с сервером потеряна. Проверьте запуск приложения.':
      e?.message|| (down?'Нет свежих показаний. Ждём новый ответ.':state?.last?.block);
  $('alert').hidden=!warning;
  if(warning) txt('alert',warning+(down&&state?.last?' Последние данные от '+clock(state.stamp)+' устарели.':''));
  const demo=state?.mode==='demo',none=state?.mode==='none',rtu=state?.adapter==='nevoton';
  txt('status',!noServer && none?'Не настроено':down?'Нет связи':state.last.block?'Проверить':'На связи');
  $('status').className=down||state.last.block?'bad':'ok';
  txt('stamp',state?.stamp?clock(state.stamp):'');
  if(state?.stamp) $('stamp').dateTime=new Date(state.stamp).toISOString();
  if(!state) {
    txt('mode','Нет данных');
    return;
  }
  const mode=none?'Без устройства':demo?'Демо-режим':state.mode==='monitor'||!state.local?'Наблюдение':'Управление';
  txt('mode',mode);
  const device=rtu?'NEVOTON':'OTGateway';
  const access=state.mode==='control'&&state.local?'Управление реальным котлом':'Только чтение';
  txt('foot',demo?'Симулятор. Котёл не подключён.'+(!state.local?' По сети доступно только чтение.':''):
      none?'Нет подключения':device+' · '+access);
  if($('confirm').open && (down||state.lock||pending?.version!==state.version||pending?.epoch!==state.epoch)){
    $('confirm').close();notice('Состояние изменилось. Отправка отменена.');
  }
  txt('temp',down?'—':flow(state.last.temp));
  txt('flame',down?'—':state.last.flame?'Работает':'Выключена');
  txt('pressure',down?'—':temp(state.last.pressure,2));
  renderMeasures(down?{}:state.last);
  const esp=!noServer && (!down||['ot','sensor','units'].includes(e?.code));
  if(page==='link') {
    txt('from',demo?'Симулятор':none?'Не настроен':rtu?'NEVOTON · Modbus RTU':'OTGateway · REST');
    txt('transport',demo?'Симуляция':none?'—':rtu?'RS-485':'Wi-Fi · ESP32-C6');
    txt('gateway',esp?'На связи':'Нет подтверждения');
    txt('ot',down?(e?.code==='ot'?'Нет ответа':'Нет подтверждения'):demo?'Имитация обмена':'На связи');
    txt('packet',state.stamp?date(state.stamp):'—');
    txt('reading',state.last?deg(state.last.temp)+(down?' · устарело':''):'—');
    txt('period',none?'—':state.interval+' с');
    txt('details','Если данные не обновляются 6 секунд, панель блокирует команды. При ошибке блокировка срабатывает сразу. Опрос продолжается автоматически.'+(rtu?' Шлюз регистрирует потерю OT через 7 секунд.':''));
    txt('testTitle',none?'Настройка приложения':demo?'Проверка потери связи':'Работа контроллера');
    txt('testHelp',none?'Запустите python run.py demo для знакомства с панелью. Для оборудования выберите адаптер в инструкции README.':demo?'При остановке симулятора панель скроет устаревшие показания и заблокирует команды. Здесь же можно восстановить обмен.':
      'Ведущий OpenTherm может продолжать работу при закрытии приложения. Режим наблюдения ограничивает только этот сервер. Настройки контроллера и поведение котла при обрыве связи проверяйте с мастером.');
    $('pause').hidden=!demo||!state.local;$('pause').disabled=waiting||noServer;
    txt('pause',state.demoPaused?'Восстановить связь':'Прервать обмен');
  } else events();
  renderSetpoint();chart();
}
async function transport(route,body) {
  const post=!!body;
  const res=await fetch('/api/'+(route==='state'?'status?panel=true':route==='target'?'setpoint':route),{
    method:post?'POST':'GET',cache:'no-store',signal:AbortSignal.timeout(post?19000:2600),
    headers:post?{'Content-Type':'application/json','X-Kontur':state.csrf}:{},
    body:post?JSON.stringify(body):undefined
  });
  const result=await res.json();
  if(!res.ok) throw new Error(result.error||'Проверьте параметры команды.');
  return result;
}
function update(s) {
  if(!state||offline()||state.epoch!==s.epoch || state.version!==s.version || s.issue || s.lock) draft=s.last?.target;
  state=s;responseAt=Date.now();serverDown=false;
  paint();
}
let polling=false;
async function sync(){
  if(waiting||polling)return;
  polling=true;
  const request=++seq;
  try {
    const data=await transport('state');
    if(seq===request)update(data);
  }catch{if(seq===request){serverDown=true;paint()}}
  finally{polling=false}
}
async function send(route,body){
  if(waiting||serverDown)return;
  waiting=true;seq++;paint();
  try{
    const s=await transport(route,body);
    update(s);
    if(route==='target')notice((s.mode==='demo'?'Симулятор принял уставку ':'Контроллер подтвердил уставку ')+deg(body.value));
  }catch(e){
    serverDown=true;
    notice(e.name==='TimeoutError'||e.name==='TypeError'?'Нет ответа. Сверьте результат перед новой командой.':e.message);
  }finally{waiting=false;paint();sync()}
}
window.addEventListener('pageshow',sync);
document.addEventListener('visibilitychange',()=>{if(!document.hidden){paint();sync()}});
setInterval(sync,1000);
setInterval(()=>{if(offline() && state && $('status').className!=='bad')paint()},400);
sync();
