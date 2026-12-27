'use strict';
const $=id=>document.getElementById(id);
const qs=new URLSearchParams(location.search);
const labels={open:'К проверке',approved:'Подтверждено',empty:'Нет данных',fix:'На правку',later:'Отложено',corrected:'Повторная проверка'};
const priorities=['Ваша пометка','Высокий приоритет','Средний приоритет','Низкий приоритет'];
const fmt=(x,n=2)=>Number(x).toLocaleString('ru-RU',{maximumFractionDigits:n,useGrouping:false});
const key=(id,j)=>id+'/'+j;
const cmp=(a,b)=>a.localeCompare(b,'ru',{numeric:true});
const cut=(s,n)=>s.length>n?s.slice(0,n-1)+'…':s;
const bound=(n,a,b)=>Math.max(a,Math.min(n,b));
const pressed=id=>$(id).getAttribute('aria-pressed')==='true';
const toggle=(id,on=!pressed(id))=>$(id).setAttribute('aria-pressed',String(on));
function el(tag,txt,cls=''){let c=document.createElement(tag);c.textContent=txt;c.className=cls;return c}
function options(id,items,v){
 const tag=$(id),prior=v??tag.value;
 tag.replaceChildren(...items.map(([a,b])=>new Option(b,a)));
 if(items.some(([a])=>String(a)===prior))tag.value=prior;
}
function notify(text,bad=false){$('notice').textContent=text;$('notice').className=bad?'bad':''}
function warn(text){
 $('dirtyBar').hidden=!text;$('dirtyBar').textContent=text;
}
async function request(path,init={}){
 const r=await fetch(path,{cache:'no-store',...init});
 if(!r.ok){const obj=await r.json().catch(()=>({}));throw Error(typeof obj.detail==='string'?obj.detail:'Ошибка загрузки '+r.status)}
 return r.json()
}
let data,sheets=new Map(),filtered=[],current,session=0,display=0,loading=false,saving=false,stale=false;
let active,other,strokes=[],variant,variantShown=false,drawing=null,dirty=false,hover=null;
let interval=null;
function bounds(){
 const curve=active?.d.curves[active.j],z=sheetOf(current).z;
 const rows=current.autoInterval||[current.lo,current.hi];
 const [lo,hi]=drawing?.band||interval||(current.kind==='scales'?rows.map(y=>depthRow(curve,y,true)):rows);
 return {lo,hi,depth:z?[z(depthRow(curve,lo)),z(depthRow(curve,hi))]:null}
}
function setReviewInterval(value){
 interval=value;variant=null;variantShown=false;toggle('alt',false);$('alt').textContent='Другой вариант';
 changed();colorLabel();paint();
 const link=new URL($('edit').href);
 link.searchParams.set('y',Math.max(0,bounds().lo-120));$('edit').href=link;
 notify('Границы изменены. Нажмите «На правку» или «Сохранить».')
}
const docs=new Map(),tiles=new Map(),numSheets=new Map();
const sheetOf=i=>sheets.get(i.sheet);
const nameOf=i=>sheetOf(i)?.curves[i.curve]?.name||'Весь планшет';
const sheetName=s=>/^1 \(\d+\)$/.test(s.name)?'№ '+s.name.slice(3,-1):s.name;
const range=i=>{
 const [a,b]=i.depth||[i.lo,i.hi];return fmt(a)+(a!==b?'–'+fmt(b):'')+(i.depth?' м':' px')
};
const score=i=>i.kind==='mark'?-2:i.kind==='memo'?-1:i.priority;
const depth=i=>i.depth?.[0]??1e6+i.lo;
const eligible=i=>['open','corrected'].includes(i.state);
function stats(){
 const n=data.items.length,completed=data.items.filter(i=>['approved','empty'].includes(i.state)).length;
 $('progressText').textContent=completed+' из '+n;$('progress').max=n||1;$('progress').value=completed;
 $('counts').replaceChildren(el('span','На правку '+data.items.filter(i=>i.state==='fix').length),el('span','·  Отложено '+data.items.filter(i=>i.state==='later').length),el('span','·  Повторно '+data.items.filter(i=>i.state==='corrected').length));
 const count=data.sheets.reduce((q,s)=>q+s.curves.length,0);
 $('scope').textContent=data.sheets.length+' планш.  /  '+count+' линий со шкалами';
 for(const opt of $('status').options){
  let n1=data.items.filter(i=>opt.value==='todo'?eligible(i):opt.value==='all'||opt.value===i.state).length;
  opt.textContent=({todo:'К проверке',all:'Все статусы',...labels}[opt.value]||'')+'  ·  '+n1
 }
}
function curveOptions(){
 const s=sheets.get($('sheetFilter').value);
 const names=new Set((s?[s]:data.sheets).flatMap(s=>s.curves.map(c=>c.name)));
 options('curveFilter',[['','Все кривые'],...[...names].sort(cmp).map(n=>[n,n])])
}
function updateFilters(){
 options('sheetFilter',[['','Планшеты'],...data.sheets.map(s=>[s.id,sheetName(s)])]);
 curveOptions();
 options('kind',[['','Причины'],...Object.entries(data.labels).filter(([id])=>data.items.some(i=>i.kind===id))]);
}
function list(){
 stats();
 const st=$('status').value,level=$('level').value,k=$('kind').value,s=$('sheetFilter').value,c=$('curveFilter').value,sort=$('sort').value;
 filtered=data.items.filter(i=>(st==='todo'?eligible(i):st==='all'||i.state===st)&&(!s||i.sheet===s)&&(!c||nameOf(i)===c)&&(!k||i.kind===k)&&(level===''||String(i.priority)===level));
 const bySheet=(a,b)=>numSheets.get(a.sheet)-numSheets.get(b.sheet);
 filtered.sort((a,b)=>(sort==='priority'?score(a)-score(b):sort==='sheet'?bySheet(a,b):0)||depth(a)-depth(b)||bySheet(a,b)||a.curve-b.curve||cmp(a.kind,b.kind));
 $('total').textContent='Интервалы · '+filtered.length;
 const items=document.createDocumentFragment();
 for(const it of filtered){
  const btn=el('button','');btn.dataset.id=it.id;
  const top=el('div','','row spread');top.append(el('strong',range(it)),el('small',sheetName(sheetOf(it))));
  const line=el('div',nameOf(it),'itemName');line.title=line.textContent;
  const title=el('div','','row spread');title.append(el('span',data.labels[it.kind],'level p'+it.priority));
  if(it.state!=='open')title.append(el('small',labels[it.state],['approved','empty'].includes(it.state)?'ok':''));
  btn.append(top,line,title);btn.onclick=()=>choose(it);items.append(btn)
 }
 if(!filtered.length)items.append(el('div','Нет интервалов по выбранным условиям.','none'));
 $('list').replaceChildren(items);
}
function pickButtons(){
 const pos=filtered.indexOf(current);
 $('position').textContent=pos<0?'—':(pos+1)+' / '+filtered.length;
 $('prev').disabled=pos<=0;$('next').disabled=pos>=filtered.length-1||pos<0;
 const old=$('list').querySelector('[aria-current=true]');if(old)old.removeAttribute('aria-current');
 const btn=$('list').querySelector('[data-id="'+current?.id+'"]');
 if(btn){btn.setAttribute('aria-current','true');btn.scrollIntoView({block:'nearest'})}
}
function busy(){
 const locked=loading||saving;
 for(const id of ['refresh','well','download','clear'])$(id).disabled=locked||(!data&&id==='download');
 $('actions').inert=locked||stale||!active;
 $('list').inert=locked;$('tools').inert=locked||!active;$('views').inert=locked||!active;
 document.querySelector('.filters').inert=locked||!data;
 $('undoStroke').disabled=!strokes.length;
 $('reset').hidden=current?.state==='open';
 $('alt').disabled=!current||!['gap','mark','jump','weak','edge','memo'].includes(current.kind)||current.historical||current.hi-current.lo>580||interval!==current.interval;
 $('restoreInterval').disabled=!interval||stale;
 $('interval').disabled=stale;
 $('store').disabled=!dirty;
}
function blank(title,body,reset=true){
 $('board').hidden=true;$('blank').hidden=false;$('blankTitle').textContent=title;$('blankText').textContent=body;$('clear').hidden=!reset;
}
function canLeave(){
 if(saving||loading)return false;
 if(!dirty)return true;
 if(!confirm('Перейти без сохранения границ, комментария или направления?'))return false;
 dirty=false;return true
}
function resetFilters(){
 for(const id of ['sheetFilter','curveFilter','level','kind'])$(id).value='';
 $('status').value='todo';$('sort').value='priority';if(data)curveOptions()
}
function rerender(){
 if(!canLeave()){restoreFilters();return}
 rememberFilters();list();choose(filtered.includes(current)?current:filtered[0],true)
}
const filterIds=['sheetFilter','curveFilter','level','kind','status','sort'];let filters=[];
function rememberFilters(){filters=filterIds.map(id=>$(id).value)}
function restoreFilters(){filterIds.forEach((id,j)=>{$(id).value=filters[j];if(j===0)curveOptions()})}
for(const id of filterIds)$(id).onchange=()=>{if(id==='sheetFilter')curveOptions();rerender()};
$('clear').onclick=()=>{resetFilters();$('status').value='all';rerender()};
function changed(){dirty=true;busy();notify('Сохраните решение или комментарий. Точки кривой останутся без изменений.')}
function updateURL(){
 const p=new URLSearchParams({well:data.well});if(current)p.set('id',current.id);
 if($('status').value!=='todo')p.set('status',$('status').value);
 history.replaceState(null,'','?'+p)
}
async function load(well,id){
 const ticket=++session;display++;loading=true;stale=false;dirty=false;warn('');busy();
 const same=data?.well===well;
 blank('Сверяю кривые со сканами…','Проверяю разрывы, направления, шкалы и повторные записи.',false);
 try{
  const fresh=await request('/well-review/queue?'+new URLSearchParams({well}));
  if(ticket!==session)return;
  data=fresh;$('back').href='/?sheet='+data.sheets[0].id;docs.clear();sheets=new Map(data.sheets.map(s=>[s.id,s]));numSheets.clear();
  data.sheets.forEach((s,j)=>{numSheets.set(s.id,j);s.z=scale(s.rows);s.y=scale(s.rows.map(([y,z])=>[z,y]))});
  if(!same)resetFilters();updateFilters();
  let selected=id&&data.items.find(i=>i.id===id);
  const requested=ticket===1&&qs.get('status');
  if(requested&&[...$('status').options].some(o=>o.value===requested))$('status').value=requested;
  else if(!same&&selected&&!eligible(selected))$('status').value=selected.state;
  if(same&&selected&&selected.changed)$('status').value='corrected';
  rememberFilters();list();loading=false;
  await choose(filtered.includes(selected)?selected:filtered[0],true);
 }catch(e){if(ticket===session){blank('Не удалось собрать очередь',e.message,false);warn(e.message)}}
 finally{if(ticket===session){loading=false;busy()}}
}
function scale(pairs){
 if(!pairs||pairs.length<2)return null;
 const a=[...pairs].sort((a,b)=>a[0]-b[0]);const direction=Math.sign(a[1][1]-a[0][1]);
 if(!direction||a.some((p,i)=>i&&(a[i-1][0]===p[0]||Math.sign(p[1]-a[i-1][1])!==direction)))return null;
 return v=>{
  let l=0,r=a.length-1;while(r-l>1){let i=(l+r)>>1;if(a[i][0]>v)r=i;else l=i}
  return a[l][1]+(v-a[l][0])*(a[r][1]-a[l][1])/(a[r][0]-a[l][0])
 }
}
async function doc(s){
 if(!docs.has(s.id)){
  docs.set(s.id,request('/project/'+s.id).then(r=>{
   if(r.revision!==s.revision)throw Error('Разметка уже изменена. Обновите очередь.');
   return r.drawing||{curves:[]}
  }));if(docs.size>6)docs.delete(docs.keys().next().value)
 }
 return docs.get(s.id)
}
function comparators(it){
 let s=sheetOf(it),c=s.curves[it.curve];const ret=[['','Исходный скан']];
 let priority=[],nearby=[],within=[];
 for(const a of data.sheets)for(const [j,z]of a.curves.entries()){
  if(!c||!z.span||a===s&&j===it.curve)continue;
  const match=it.peer&&it.peer[0]===a.id&&it.peer[1]===j;
  if(a!==s){
   if(!a.y||!a.z||!s.z||!it.depth)continue;
   const ends=z.span.map(a.z).sort((a,b)=>a-b);
   if(ends[1]<Math.min(...it.depth)||ends[0]>Math.max(...it.depth))continue
  }
  const opt=[key(a.id,j),sheetName(a)+' · '+z.name];
  if(match||a===s&&c.group&&z.group===c.group)priority.push(opt);
  else if(c.method&&z.method===c.method)nearby.push(opt);
  else if(a===s)within.push(opt)
 }
 options('compare',[...ret,...priority,...nearby,...within],it.peer?key(...it.peer):'');
}
function colorLabel(){
 $('tag').className='level p'+current.priority;$('tag').textContent=data.labels[current.kind]+'   ·   '+priorities[current.priority];
 $('flag').textContent=labels[current.state];
 $('heading').textContent=sheetName(sheetOf(current))+'   /   '+nameOf(current)+'   ·   '+range(bounds());
 const message=current.changed&&current.historical?'Сверьте исправленный участок со сканом.' :
  (current.changed?'Разметка изменилась после решения. ':current.historical?'При повторной проверке признак исчез. ':'')+current.why;
 $('reason').textContent=(interval?'Границы заданы вручную. ':'')+message;
}
let compareSerial=0;
async function loadOther(){
 const ticket=++compareSerial;
 const val=$('compare').value;other=null;
 if(val){
  const [id,j]=val.split('/'),s=sheets.get(id),d=await doc(s);
  if(ticket!==compareSerial||val!==$('compare').value)return;
  other={s,d,j:+j}
 }
 $('refLabel').textContent=other?'Сравнение':'Без разметки';
 if(active){centerPeer();paint()}
}
$('compare').onchange=()=>loadOther().catch(e=>warn(e.message));
async function choose(item,force=false,feedback=''){
 if(!force&&!canLeave())return;
 const ticket=++display;compareSerial++;current=item;active=null;other=null;drawing=null;hover=null;
 interval=item?.interval??null;toggle('interval',false);document.body.classList.remove('ranging');
 strokes=item?structuredClone(item.strokes):[];variant=null;variantShown=false;dirty=false;toggle('alt',false);toggle('pen',false);document.body.classList.remove('pen');
 $('alt').textContent='Другой вариант';busy();pickButtons();updateURL();
 if(!item){
  blank('Очередь по этому фильтру пуста',feedback||'Выберите другой статус или сбросьте фильтры.');return
 }
 document.body.classList.remove('queued');
 $('blank').hidden=true;$('board').hidden=false;
 colorLabel();$('note').value=item.note;$('name').textContent=nameOf(item);$('rightLabel').textContent='Оцифровка';
 const s=sheetOf(item);comparators(item);
 const params=new URLSearchParams({sheet:s.id,y:Math.max(0,Math.floor(item.lo-120)),review:item.id,reviewWell:data.well});
 if(item.curve>=0){params.set('curve',item.curve);params.set('solo','1')}
 $('edit').href='/?'+params;$('back').href='/?sheet='+s.id;
 notify(feedback||'Загружаю фрагмент…');
 for(const id of ['raw','trace'])$(id).getContext('2d').clearRect(0,0,$(id).width,$(id).height);
 try{
  const [d]=await Promise.all([doc(s),loadOther()]);if(ticket!==display)return;
  active={s,d,j:item.curve};fit();busy();
  notify(feedback||'Масштаб — колесом, перемещение — перетаскиванием.')
 }catch(e){if(ticket===display){stale=true;warn(e.message);busy()}}
}
function step(n){
 if(!current)return;const pos=filtered.indexOf(current)+n;
 if(pos>=0&&pos<filtered.length)choose(filtered[pos])
}
$('prev').onclick=()=>step(-1);$('next').onclick=()=>step(1);
$('well').onchange=()=>{if(!canLeave()){$('well').value=data.well;return}load($('well').value)};
$('refresh').onclick=()=>{if(canLeave())load($('well').value,current?.id)};
$('mobile').onclick=()=>document.body.classList.toggle('queued');
// The two panels share a vertical viewport. Align by depth even across grid changes.
let cx=0,cy=0,zoom=1,peerX=0,frame=0;
function middle(a){return a.focus??(a.lo+a.hi)/2}
function mapRow(src,dst,y){
 if(!src||!dst)return y;
 const row=depthRow(src.d.curves[src.j],y);
 return depthRow(dst.d.curves[dst.j],src.s===dst.s?row:dst.s.y(src.s.z(row)),true)
}
function toPeer(y){return mapRow(active,other,y)}
function fromPeer(y){return mapRow(other,active,y)}
function getCenter(ctx,y){
 let min=Infinity,x=ctx.s.w/2;
 for(const part of ctx.d.curves[ctx.j]?.parts||[]){
  for(const p of part){const q=Math.abs(y-p[1]);if(q<min){min=q;x=p[0]}}
 }
 return x
}
function extent(ctx,lo,hi){
 let min=Infinity,max=-Infinity;
 for(const p of ctx.d.curves[ctx.j]?.parts||[])for(const [x,y] of p){
  if(y>=lo&&y<=hi){min=Math.min(x,min);max=Math.max(x,max)}
 }
 return min>max?null:[min,max]
}
function centerPeer(){
 if(!active)return;
 if(!other){peerX=current.x;return}
 const {lo,hi}=bounds();
 const ends=[toPeer(lo-12),toPeer(hi+12)].sort((a,b)=>a-b);
 const span=extent(other,...ends);
 peerX=span?(span[0]+span[1])/2:getCenter(other,toPeer((lo+hi)/2))
}
function fit(){
 if(!active)return;
 const {lo,hi}=bounds();
 cx=current.x;cy=interval?(lo+hi)/2:current.kind==='scales'?depthRow(active.d.curves[active.j],middle(current),true):middle(current);
 const h=$('trace').clientHeight,w=$('trace').clientWidth;
 const samples=extent(active,lo-12,hi+12)||[];
 if(interval&&samples.length)cx=(samples[0]+samples[1])/2;
 let span=0;for(const x of samples)span=Math.max(span,Math.abs(cx-x));
 centerPeer();
 if(other){
  const ends=[toPeer(lo-12),toPeer(hi+12)].sort((a,b)=>a-b);
  for(const x of extent(other,...ends)||[])span=Math.max(span,Math.abs(peerX-x))
 }
 zoom=bound(Math.min(w/(2*span+86),h/(2*Math.max(hi-cy,cy-lo)+82),2.1),.10,3);
 paint()
}
function paint(){
 if(!frame)frame=requestAnimationFrame(()=>{frame=0;if(!active||!current||$('board').hidden)return;
  $('zoomval').textContent=Math.round(100*zoom)+'%';
  panel($('raw'),true);panel($('trace'),false)
 })
}
function tile(url){
 if(!tiles.has(url)){
  let pic=new Image();pic.onload=paint;pic.onerror=()=>{pic.failed=true;paint()};
  pic.src=url;tiles.set(url,pic);
  if(tiles.size>115)tiles.delete(tiles.keys().next().value)
 }
 return tiles.get(url)
}
function canvasSize(canvas){
 const dpr=Math.min(window.devicePixelRatio||1,2),w=canvas.clientWidth,h=canvas.clientHeight;
 const ctx=canvas.getContext('2d');
 if(canvas.width!==Math.round(w*dpr)||canvas.height!==Math.round(h*dpr)){
  canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr)
 }
 ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);return [ctx,w,h]
}
function valueAt(c,y){
 if(!c)return '';
 let found=[];
 for(const part of c.parts||[]){
  if(!part.length||y<Math.min(part[0][1],part.at(-1)[1])||y>Math.max(part[0][1],part.at(-1)[1]))continue;
  let p=part[0],x=p[0],t=p[2]||1;
  for(let i=1;i<part.length;i++){
   const q=part[i];if((y-p[1])*(y-q[1])<=0){
    if((c.scaleGain?.length||c.scaleZeroPx?.length)&&q[1]!==p[1]){
     const read=(marks,u,isLog)=>{
      const convert=scale(isLog&&marks?marks.map(([px,v])=>[px,Math.log(v)]):marks);
      return convert?(isLog?Math.exp(convert(u)):convert(u)):NaN;
     };
     const a=scaledReading(c,p[0],p[1],read,p[2]),b=scaledReading(c,q[0],q[1],read,q[2]);
     const v=a+(b-a)*(y-p[1])/(q[1]-p[1]);
     return Number.isFinite(v)?fmt(v,3)+' '+(c.unit||''):'нет значения'
    }
    if((p[2]||1)!==(q[2]||1))return 'переход шкалы';
    x=p[0]+(q[0]-p[0])*(y-p[1])/(q[1]-p[1]||1);t=p[2]||1;break
   }p=q
  }
  const sf=t>1?t:'',axis=c['x'+sf],log=c['kind'+sf]==='log';
  const f=scale(log&&axis?axis.map(([u,v])=>[u,Math.log(v)]):axis);
  if(!f)found.push(fmt(x,1)+' px');
  else{
   const u=x-scaleZeroPx(c,y);
   let v=(log?Math.exp(f(u)):f(u))*scaleGain(c,y,t);
   if(!p[2]&&c.scaleBands?.some(([a,b])=>y>=a&&y<b))v*=5;
   found.push(fmt(v,3)+' '+(c.unit||''))
  }
 }
 return found.length?found.join(' / '):'нет значения'
}
function panel(canvas,left){
 const [g,w,h]=canvasSize(canvas);if(!w||!h)return;
 const compare=left&&other,view=compare?other:active;
 const centerX=compare?peerX+cx-current.x:cx;
 const mapY=compare?fromPeer:y=>y;
 const screenX=x=>(x-centerX)*zoom+w/2;
 const screenY=y=>(mapY(y)-cy)*zoom+h/2;
 const toY=px=>compare?toPeer(cy+(px-h/2)/zoom):cy+(px-h/2)/zoom;
 const y1=toY(0),y2=toY(h),top=Math.min(y1,y2),bot=Math.max(y1,y2);
 const level=bound(Math.floor(Math.log2(1/zoom)),0,5),side=512*2**level;
 const sheet=view.s;
 g.fillStyle='#e7edeb';g.fillRect(0,0,w,h);
 let pending=false,error=false;
 const l=Math.max(0,Math.floor((centerX-w/(zoom*2))/side)),r=Math.min(Math.ceil(sheet.w/side),1+Math.floor((centerX+w/(zoom*2))/side));
 for(let xt=l;xt<r;xt++)for(let yt=Math.max(0,Math.floor(top/side));yt<Math.min(Math.ceil(sheet.h/side),1+Math.floor(bot/side));yt++){
  const pic=tile('/tile/'+sheet.id+'/'+level+'/'+xt+'/'+yt);
  if(pic.failed){error=true;continue}
  if(!pic.complete||!pic.naturalWidth){pending=true;continue}
  const a=xt*side,b=yt*side,end=Math.min(b+side,sheet.h),sw=Math.min(side,sheet.w-a)*zoom;
  const stops=[b,end];
  if(compare){
   for(const [yy]of view.d.curves[view.j]?.depthTies||[])if(yy>b&&yy<end)stops.push(yy);
   for(const [row]of active.d.curves[active.j]?.depthTies||[]){const yy=toPeer(row);if(yy>b&&yy<end)stops.push(yy)}
  }
  if(compare&&view.s!==active.s){
   for(const [yy]of view.s.rows)if(yy>b&&yy<end)stops.push(yy);
   for(const [,d]of active.s.rows){const yy=view.s.y(d);if(yy>b&&yy<end)stops.push(yy)}
  }
  if(stops.length>2)stops.sort((a,b)=>a-b)
  for(let j=1;j<stops.length;j++){
   const u=stops[j-1],v=stops[j];if(v<=u)continue;
   const sy=screenY(u),ey=screenY(v);
   g.save();g.translate(screenX(a),sy);g.scale(1,ey>=sy?1:-1);
   g.drawImage(pic,0,(u-b)*pic.height/(end-b),pic.width,(v-u)*pic.height/(end-b),0,0,sw+.4,Math.abs(ey-sy)+.4);
   g.restore()
  }
 }
 const region=bounds();
 const yTop=(region.lo-cy)*zoom+h/2,yBottom=(region.hi-cy)*zoom+h/2;
 function line(pts,color,thick,dash=[]){
  if(!pts?.length)return;
  g.setLineDash(dash);g.lineWidth=thick;g.lineJoin='round';g.lineCap='round';g.strokeStyle=color;g.beginPath();let lastTag=null;
  for(const [x,y,tag]of pts){
   const u=screenX(x),v=screenY(y);if(lastTag===null||(tag||1)!==lastTag)g.moveTo(u,v);else g.lineTo(u,v);
   lastTag=tag||1
  }
  if(pts.length===1){const x=screenX(pts[0][0]),y=screenY(pts[0][1]);g.lineTo(x+.5,y)}
  g.stroke();g.setLineDash([])
 }
 function curve(c,color,thick){
  for(const part of c.parts||[]){
   if(!part.length)continue;
   const a=part[0][1],b=part.at(-1)[1];
   if(Math.min(a,b)>bot+8||Math.max(a,b)<top-8)continue;
   let from=0,to=part.length;
   if(a<=b){while(from<to-1&&part[from+1][1]<top)from++;while(to>from+1&&part[to-2][1]>bot)to--}
   line(part.slice(from,to),color,thick)
  }
 }
 const selected=view.d.curves[view.j];
 if(!left||compare){
  if(pressed('all'))for(const c of view.d.curves)if(c!==selected)curve(c,c.color||'#007479',1.45);
  if(selected)curve(selected,compare?'#9334b8':'#0066e5',1.9);
  if(!left){
   for(const n of selected?.reviewStrokes||[])if(n.sheet===sheet.id)line(n.points,'#f87802',3.3);
   for(const n of selected?.textNotes||[]){
    if(n.sheet!==sheet.id||!n.points||n.points.length<2)continue;
    const a=n.points[0],b=n.points[1];g.strokeStyle='#6b3fd2';g.lineWidth=2;
    g.strokeRect(screenX(a[0]),screenY(a[1]),(b[0]-a[0])*zoom,(b[1]-a[1])*zoom)
   }
   for(const a of strokes)line(a,'#ff7600',3.3);
   if(drawing?.pen)line(drawing.pts,'#ff7600',3.3);
   if(variantShown&&variant){line(variant,'#fff9',4);line(variant,'#be166c',2.4,[6,3])}
  }
 }
 // Indicate the interval without painting over the underlying pen.
 const manual=interval||drawing?.band;
 const ink=manual?'#923e0b':'#075a55';
 g.strokeStyle=ink+'bd';g.lineWidth=1;g.setLineDash([6,5]);
 for(const y of [yTop,yBottom]){g.beginPath();g.moveTo(0,y);g.lineTo(w,y);g.stroke()}
 g.setLineDash([]);g.fillStyle=ink;g.fillRect(0,yTop,4,Math.max(1,yBottom-yTop));
 if(drawing?.band){g.fillStyle='#fa790d16';g.fillRect(0,yTop,w,yBottom-yTop)}
 const label=(txt,px,py,fill)=>{
  g.font='600 11px -apple-system,Arial';const len=g.measureText(txt).width+14;
  g.fillStyle=fill;g.beginPath();g.roundRect(px,py,len,20,4);g.fill();
  g.fillStyle='white';g.fillText(txt,px+7,py+14)
 };
 if(yTop>=20&&yTop<h)label(region.depth?fmt(region.depth[0])+' м':region.lo+' px',6,yTop-22,ink+'ed');
 if(yBottom>0&&yBottom<=h-22&&region.hi!==region.lo)label(region.depth?fmt(region.depth[1])+' м':region.hi+' px',6,yBottom+2,ink+'ed');
 if(hover!==null){g.strokeStyle='#1f3142bb';g.beginPath();g.moveTo(0,hover);g.lineTo(w,hover);g.stroke()}
 if(error||pending)label(error?'Не загрузился скан':'Загрузка…',8,8,'#2b4245de');
 const y=toY(hover??h/2);
 const depthText=sheet.z?fmt(sheet.z(depthRow(selected,y)))+' м':fmt(y,0)+' px';
 const read=$(left?'readRaw':'readTrace');
 read.textContent=depthText+'   ·   '+(left&&!compare?'Исходный скан':valueAt(selected,y))+(left?'':variantShown?'   ·   Розовый пунктир — вариант':strokes.length||current.kind==='mark'?'   ·   Оранжевый — направление':'');
 read.title=read.textContent
}
function zoomBy(f,x=0,y=0){
 if(!active)return;
 const old=zoom;zoom=bound(zoom*f,.08,12);
 cx+=x*(1/old-1/zoom);cy+=y*(1/old-1/zoom);paint()
}
$('plus').onclick=()=>zoomBy(1.33);$('minus').onclick=()=>zoomBy(1/1.33);
$('fit').onclick=fit;$('all').onclick=()=>{toggle('all');paint()};
$('interval').onclick=()=>{
 if(pressed('pen'))$('pen').click();
 toggle('interval');document.body.classList.toggle('ranging',pressed('interval'));
 notify(pressed('interval')?'Протяните по глубине на любом скане. У границы можно потянуть только её.':'Перетаскивайте скан для перемещения.')
};
$('restoreInterval').onclick=()=>setReviewInterval(null);
$('pen').onclick=()=>{
 if(pressed('interval'))$('interval').click();
 toggle('pen');document.body.classList.toggle('pen',pressed('pen'));
 notify(pressed('pen')?'Проведите линию справа и нажмите «На правку». Разметка не изменится.':'Перетаскивайте скан для перемещения.')
};
$('undoStroke').onclick=()=>{strokes.pop();changed();paint()};
$('note').oninput=changed;
$('cross').onclick=()=>{if(!$('note').value.includes('Пересечение с кривой'))$('note').value+=($('note').value?' · ':'')+'Пересечение с кривой';changed()};
for(const canvas of [$('raw'),$('trace')]){
 function point(e){
  const r=canvas.getBoundingClientRect();return [e.clientX-r.left-r.width/2,e.clientY-r.top-r.height/2]
 }
 function sample(e){
  const [x,y]=point(e);return [bound(Math.round(cx+x/zoom),0,active.s.w-1),bound(Math.round(cy+y/zoom),0,active.s.h-1)]
 }
 canvas.onwheel=e=>{if(!active)return;e.preventDefault();zoomBy(Math.exp(-bound(e.deltaY,-150,150)*.002),...point(e))};
 canvas.onpointerdown=e=>{
  if(!active||e.button!==0||drawing||saving)return;
  const pen=canvas===$('trace')&&pressed('pen')&&!stale;
  drawing={id:e.pointerId,x:e.clientX,y:e.clientY,cx,cy,peerX,pen,pts:pen?[sample(e)]:[]};
  if(pressed('interval')&&!stale){
   const y=sample(e)[1],{lo,hi}=bounds();
   const edge=Math.min(Math.abs(y-lo),Math.abs(y-hi))*zoom<=6 && (hi-lo)*zoom>12;
   drawing.start=edge?(Math.abs(y-lo)<Math.abs(y-hi)?hi:lo):y;
   drawing.band=[lo,hi]
  }
  canvas.setPointerCapture(e.pointerId);paint()
 };
 canvas.onpointermove=e=>{
  if(!active)return;
  hover=e.clientY-canvas.getBoundingClientRect().top;
  if(drawing&&drawing.id===e.pointerId){
   const p=drawing;
   if(p.band){
    p.band=[p.start,sample(e)[1]].sort((a,b)=>a-b)
   }else if(p.pen){
    const v=sample(e),last=p.pts.at(-1);
    if((v[0]!==last[0]||v[1]!==last[1])&&p.pts.length<5000)p.pts.push(v)
   }else{
    const dx=(p.x-e.clientX)/zoom;
    if(canvas===$('raw')&&other)peerX=p.peerX+dx;else cx=bound(p.cx+dx,0,active.s.w);
    cy=bound(p.cy+(p.y-e.clientY)/zoom,0,active.s.h)
   }
  }paint()
 };
 canvas.onpointerup=e=>{
  if(!drawing||drawing.id!==e.pointerId)return;
  if(drawing.band){
   const {start,y}=drawing,end=sample(e)[1];drawing=null;
   if(start!==end&&Math.abs(e.clientY-y)>2){
    $('interval').click();setReviewInterval([Math.min(start,end),Math.max(start,end)])
   }else notify('Протяните по глубине от начала до конца интервала.');
   paint();return
  }
  if(drawing.pen&&drawing.pts.length>1){strokes.push(drawing.pts);changed();notify('Направление добавлено. Нажмите «На правку» или «Сохранить».')}
  drawing=null;paint()
 };
 canvas.onpointercancel=()=>{drawing=null;paint()};canvas.onpointerleave=()=>{hover=null;paint()}
}
new ResizeObserver(paint).observe($('views'));
$('alt').onclick=async()=>{
 const ticket=display;
 if(variantShown){variantShown=false;toggle('alt',false);$('alt').textContent='Другой вариант';paint();notify('Предпросмотр скрыт.');return}
 try{
  $('alt').disabled=true;notify('Ищу возможный ход штриха…');
  const obj=await request('/well-review/variant?'+new URLSearchParams({well:data.well,uid:current.id,token:data.token}));
  if(ticket!==display)return;
  if(!obj.points){notify('Не хватает видимого штриха. Укажите направление вручную.',true);return}
  variant=obj.points;variantShown=true;toggle('alt',true);$('alt').textContent='Скрыть вариант';
  notify(strokes.length?'Розовый пунктир для сравнения. Приоритет у вашего направления.':'Розовый пунктир — предположение. Кнопка «На правку» сохранит его как подсказку.');paint()
 }catch(e){if(ticket===display)notify(e.message,true)}
 finally{if(ticket===display)busy()}
};
async function save(state,advance=true){
 if(!active||!current||stale||saving||loading||drawing)return;
 const item=current,idx=filtered.indexOf(item),previous=filtered[idx+1],payload=structuredClone(strokes);
 let note=$('note').value.trim();
 if(variantShown&&variant&&state==='fix'&&!payload.length){payload.push(variant);note=(note?note+' · ':'')+'Сверить предложенный вариант'}
 if(state==='empty'&&!note)note='Пустой интервал';
 saving=true;busy();notify('Сохранение…');
 try{
  const body={well:data.well,id:item.id,state,note,interval,strokes:payload,version:data.version,token:data.token};
  const result=await request('/well-review/decision',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  data.version=result.version;Object.assign(item,result.item||{state,note,strokes:payload});interval=item.interval;
  dirty=false;strokes=structuredClone(item.strokes);$('note').value=item.note;list();updateURL();
  const msg='Сохранено · '+labels[state];
  if(advance||!filtered.includes(item)){
   let next=advance&&filtered.includes(previous)?previous:filtered.includes(item)?item:filtered[Math.min(idx,filtered.length-1)];
   await choose(next,true,msg)
  }else{pickButtons();colorLabel();notify(msg);paint()}
  if(!current&&state!=='open')$('blankText').textContent=msg+'. Остальные решения доступны через фильтр статусов.'
 }catch(e){warn(e.message+' Решение не записано.');notify('Не удалось сохранить.',true)}
 finally{saving=false;busy()}
}
$('store').onclick=()=>save(strokes.length&&current.state==='open'?'fix':current.state,false);
for(const b of document.querySelectorAll('[data-state]'))b.onclick=()=>save(b.dataset.state);
$('download').onclick=()=>{
 if(!data)return;
 const rows=data.items.filter(i=>i.updated||i.note||i.strokes.length).map(i=>({
  ...i,sheetName:sheetOf(i).name,curveName:nameOf(i),reason:data.labels[i.kind],status:labels[i.state],
  editor:location.origin+'/?'+new URLSearchParams({sheet:i.sheet,curve:i.curve,y:Math.max(0,i.lo-120),review:i.id,reviewWell:data.well})
 }));
 const file=new Blob([JSON.stringify({well:data.well,version:data.version,items:rows},null,2)],{type:'application/json'});
 const a=el('a','');a.href=URL.createObjectURL(file);a.download='Проверка — '+data.well+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)
};
window.addEventListener('keydown',e=>{
 if(e.ctrlKey||e.altKey||e.metaKey||e.target.matches('input,textarea,select')||!active||saving||loading||e.repeat)return;
 const actions={ArrowLeft:()=>step(-1),ArrowRight:()=>step(1),Digit1:()=>save('approved'),Digit2:()=>save('fix'),Digit3:()=>save('empty'),Digit4:()=>save('later'),KeyD:()=>$('pen').click(),KeyI:()=>$('interval').click(),Escape:()=>{if(drawing){drawing=null;paint()}else if(pressed('pen'))$('pen').click();else if(pressed('interval'))$('interval').click()}};
 if(actions[e.code]){e.preventDefault();actions[e.code]()}
});
window.addEventListener('beforeunload',e=>{if(dirty||saving){e.preventDefault();e.returnValue=''}});
async function checkVersion(){
 if(!data||stale||saving||loading||document.hidden)return;
 const gen=session,stamp=data.version;
 try{
  const v=await request('/well-review/version?'+new URLSearchParams({well:data.well}));
  if(gen!==session||data.version!==stamp||saving)return;
  if(v.version!==stamp||v.token!==data.token){
   stale=true;busy();warn('Изменились разметка или решения. Нажмите «Обновить» для повторной проверки.'+(dirty?' Скопируйте несохранённый комментарий перед обновлением.':''))
  }
 }catch(e){warn('Не удалось проверить актуальность. '+e.message)}
}
window.addEventListener('focus',checkVersion);setInterval(checkVersion,18000);
async function start(){
 busy();
 try{
  const catalog=await request('/catalog');const wells=[...new Set(catalog.map(s=>s.well))].sort(cmp);
  const desired=qs.get('well')||catalog.find(s=>s.id===qs.get('sheet'))?.well||wells[0];
  options('well',wells.map(w=>[w,w]),desired);
  if(!wells.length)throw Error('Нет доступных скважин');
  await load($('well').value,qs.get('id'))
 }catch(e){blank('Не удалось загрузить каталог',e.message,false)}
}
start();
