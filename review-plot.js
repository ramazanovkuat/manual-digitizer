'use strict';
const tracks=$('tracks'),plot=$('plot'),axisCache=new WeakMap();
const chosen=()=>d.curves.map((_,i)=>i).filter(i=>visible[i]);
function trackAxis(c,i){
 if(axisCache.has(c))return axisCache.get(c);
 const physical=!sheet.curve_issues[i],log=physical&&c.kind==='log',marks=physical?[...c.x].sort((a,b)=>a[0]-b[0]):[];
 let low=Infinity,high=-Infinity;
 for(const [x] of marks){low=Math.min(low,x);high=Math.max(high,x)}
 for(const part of c.parts||[])for(const [x] of part){low=Math.min(low,x);high=Math.max(high,x)}
 if(!Number.isFinite(low)){low=0;high=sheet.w}if(low===high)high=low+1;
 // Interpolate in axis space. This keeps logarithmic and multi-anchor scales faithful to the scan.
 const coord=x=>{
  if(!physical)return x;
  let k=1;while(k<marks.length-1&&marks[k][0]<x)k++;
  const [p,a]=marks[k-1],[q,b]=marks[k],t=(x-p)/(q-p);
  return log?Math.log(a)+t*(Math.log(b)-Math.log(a)):a+t*(b-a)
 };
 const a=coord(low),b=coord(high),display=v=>fmt(log?Math.exp(v):v);
 const axis={fraction:x=>(coord(x)-a)/(b-a),left:display(a),right:display(b),unit:physical?(c.unit||''):'px',log};
 axisCache.set(c,axis);return axis
}
function drawReviewTracks(){
 if(!d)return;
 const ids=chosen(),n=ids.length;
 $('selection').textContent='Выбрано: '+n+' из '+d.curves.length;
 for(const id of ['saveLas','saveCsv','savePng'])$(id).disabled=!n;
 $('savePng').disabled=!n||!$('compareOn').checked;
 if(!$('compareOn').checked)return;
 const cw=Math.max(tracks.clientWidth,65+120*n),h=view.clientHeight,ratio=devicePixelRatio||1;
 plot.style.width=cw+'px';plot.style.height=h+'px';plot.width=Math.round(cw*ratio);plot.height=Math.round(h*ratio);
 const p=plot.getContext('2d');p.scale(ratio,ratio);p.fillStyle='#fff';p.fillRect(0,0,cw,h);
 const gutter=63,lane=(cw-gutter)/Math.max(1,n),top=view.scrollTop;
 const interval=72;const depth=y=>sheet.depth_issue?fmt(y):fmt(value(d.y,y,false));
 p.font='11px system-ui';p.textBaseline='middle';
 for(let sy=interval-(top%interval);sy<h;sy+=interval){p.strokeStyle='#d6e1da';p.beginPath();p.moveTo(gutter,sy);p.lineTo(cw,sy);p.stroke();p.fillStyle='#486356';p.fillText(depth((top+sy)/scale),3,sy)}
 ids.forEach((i,index)=>{
  const c=physicalCurve(d.curves[i],i),axis=trackAxis(c,i),left=gutter+lane*index,x=v=>left+7+axis.fraction(v)*(lane-14);
  p.save();p.beginPath();p.rect(left,0,lane,h);p.clip();
  for(let k=0;k<4;k++){const pos=left+lane*k/4;p.strokeStyle=k?'#edf1ec':'#afc4b8';p.beginPath();p.moveTo(pos,0);p.lineTo(pos,h);p.stroke()}
  p.strokeStyle=p.fillStyle=color(c,i);p.lineWidth=1.65;paintTrace(p,c,x,top,h);
  p.fillStyle='#f7faf7';p.fillRect(left+1,0,lane-2,41);p.fillStyle=color(c,i);p.font='bold 12px system-ui';
  p.fillText(c.name+(axis.unit?' · '+axis.unit:''),left+5,10,lane-10);p.font='11px system-ui';p.fillStyle='#456050';
  p.fillText(axis.left,left+5,29);p.textAlign='right';p.fillText(axis.right,left+lane-5,29);
  if(axis.log){p.textAlign='center';p.fillText('log',left+lane/2,29)}p.restore()
 });
 p.fillStyle='#f7faf7';p.fillRect(0,0,gutter,40);p.fillStyle='#344e43';p.fillText(sheet.depth_issue?'Y, px':'Глуб., м',3,15);
 if(!n)p.fillText('Выберите кривую в таблице',gutter,60);
 if(selectedY!==null){const y=selectedY*scale-top;p.strokeStyle='#006d75';p.setLineDash([2,3]);p.beginPath();p.moveTo(0,y);p.lineTo(cw,y);p.stroke()}
}
window.drawReviewTracks=drawReviewTracks;
tracks.addEventListener('wheel',e=>{if(!e.deltaY||e.shiftKey||e.ctrlKey)return;e.preventDefault();view.scrollTop+=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?view.clientHeight:1)},{passive:false});
let touch=null;
tracks.addEventListener('touchstart',e=>{touch=e.touches[0].clientY},{passive:true});
tracks.addEventListener('touchmove',e=>{if(touch===null)return;const y=e.touches[0].clientY;view.scrollTop+=touch-y;touch=y},{passive:true});
tracks.onclick=e=>{if(!d)return;selectedY=Math.max(0,Math.min(sheet.h-1,Math.round((e.clientY-plot.getBoundingClientRect().top+view.scrollTop)/scale)));readings();schedule()};
$('compareOn').onchange=()=>{const row=view.scrollTop/scale;$('compare').classList.toggle('solo',!$('compareOn').checked);layout();view.scrollTop=row*scale;schedule()};
$('originalOn').onchange=()=>plane.classList.toggle('noScan',!$('originalOn').checked);
const scanStyle=document.createElement('style');scanStyle.textContent='.noScan img{visibility:hidden}';document.head.append(scanStyle);
function saveBlob(blob,ext){
 const link=document.createElement('a'),url=URL.createObjectURL(blob);link.href=url;link.download=sheet.well+' '+sheet.name+'.'+ext;link.click();setTimeout(()=>URL.revokeObjectURL(url),10000)
}
$('useInterp').onchange=()=>{
 const off=!$('useInterp').checked;
 $('interpMethod').disabled=off;
 $('outputStep').disabled=off;
 if(d){readings();schedule()}
};
$('interpMethod').onchange=()=>{if(d){readings();schedule()}};
$('saveLas').onclick=async()=>{
 const id=sheet.id,indices=chosen(),step=$('useInterp').checked?Number($('outputStep').value):0.1,status=$('saveStatus');
 try{if(!Number.isFinite(step)||step<=0)throw Error('Введите положительный шаг в метрах.');
 if(sheet.depth_issue||indices.some(i=>sheet.curve_issues[i]))throw Error('Проверьте калибровку выбранных кривых и глубины.');
 status.textContent='Подготовка LAS…';const res=await fetch('/review-las/'+id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision,indices,step,interpolation:$('useInterp').checked?$('interpMethod').value:'none'})});
 if(!res.ok){const error=await res.json();throw Error(typeof error.detail==='string'?error.detail:'Ошибка экспорта LAS')}
 const blob=await res.blob();if(sheet?.id===id){saveBlob(blob,'las');status.textContent='LAS передан на скачивание.'}
 }catch(e){if(sheet?.id===id)status.textContent=e.message}
};
$('saveCsv').onclick=()=>{
 const rows=[['Скважина','Лист','Кривая','Участок','X_px','Y_px','Глубина_м','Значение','Единица']];
 for(const i of chosen()){const c=d.curves[i];c.parts.forEach((part,k)=>{for(const [x,y,tag] of part)rows.push([sheet.well,sheet.name,c.name,k+1,x,y,sheet.depth_issue?'':value(d.y,depthRow(c,y),false),sheet.curve_issues[i]?'':scaledReading(c,x,y,value,tag),c.unit||''])})}
 saveBlob(new Blob(['\uFEFF',rows.map(row=>row.map(v=>'"'+String(v).replaceAll('"','""')+'"').join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}),'csv');$('saveStatus').textContent='CSV передан на скачивание.'
};
$('savePng').onclick=()=>{
 draw();const scan=$('originalOn').checked;if(scan&&[...tiles.values()].some(im=>!im.complete||!im.naturalWidth)){$('saveStatus').textContent='Дождитесь загрузки скана.';return}
 const image=document.createElement('canvas'),w=view.clientWidth,h=view.clientHeight;image.width=w+Math.round(parseFloat(plot.style.width));image.height=h+36;
 const p=image.getContext('2d');p.fillStyle='white';p.fillRect(0,0,image.width,image.height);p.fillStyle='#173b34';p.font='bold 15px system-ui';p.fillText(sheet.well+' · '+sheet.name,8,23);
 p.save();p.translate(0,36);p.beginPath();p.rect(0,0,w,h);p.clip();
 if(scan)for(const im of tiles.values())p.drawImage(im,parseFloat(im.style.left)-view.scrollLeft,parseFloat(im.style.top)-view.scrollTop,parseFloat(im.style.width),parseFloat(im.style.height));
 p.drawImage(canvas,0,0,w,h);p.restore();p.drawImage(plot,w,36,image.width-w,h);
 const id=sheet.id;image.toBlob(blob=>{if(sheet?.id!==id)return;if(blob)saveBlob(blob,'png');$('saveStatus').textContent=blob?'PNG передан на скачивание.':'Не удалось создать PNG.'})
};
if(d)schedule();
