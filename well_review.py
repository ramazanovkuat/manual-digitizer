"""Review real scan intervals. Analysis and decisions never write digitizer projects."""
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from threading import Lock
from datetime import datetime, timezone
import json
import math
import os
import re
import numpy as np
from PIL import Image
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

LABELS = {'mark':'Направление', 'memo':'Пометка', 'axis':'Проверить шкалу',
          'gap':'Разрыв записи', 'scales':'Расхождение шкал', 'jump':'Возможный перескок',
          'edge':'Пик у края', 'weak':'Слабый след', 'repeat':'Расхождение записей',
          'order':'Перекрытие участков', 'blank':'Нет точек'}
STATES = {'open','approved','empty','fix','later','corrected'}

def digest(obj):
    return sha256(json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()[:24]

def fmt(x):
    return f'{x:.2f}'.rstrip('0').rstrip('.').replace('.',',')

def sequence(mask):
    hit = np.flatnonzero(mask)
    return np.split(hit,np.flatnonzero(np.diff(hit)>1)+1) if hit.size else []

def natural(name):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)',name)]

def axis(marks,log=False):
    if not marks or len(marks)<2: return None
    try:
        x,v = np.array(sorted(marks),float).T
        if not np.all(np.isfinite(x+v)) or np.any(np.diff(x)<=0):return None
        if not (np.all(np.diff(v)>0) or np.all(np.diff(v)<0)) or (log and min(v)<=0):return None
        if log:v=np.log(v)
        def value(t):
            i=(x.searchsorted(t)-1).clip(0,len(x)-2)
            result=v[i]+(np.asarray(t)-x[i])*(v[i+1]-v[i])/(x[i+1]-x[i])
            return np.exp(result) if log else result
        return value
    except (ValueError,TypeError,IndexError):
        return None

def method(c):
    name=c.get('groupName') or c.get('name','')
    # Only match unambiguous methods. Distinct instruments and pens stay separate.
    label=name.split(' · ')[0].strip().lower().replace('ё','е')
    return label if label in {'гк','нгк','ггк','ак','бк','мбк','пс','дс','гз','пз','δt','dt','t1','t2','т1','т2','d'} else ''

def family(c,j):
    return c.get('scaleGroup') or str(j)

def flatten(c):
    parts=[p for p in c.get('parts',[]) if p]
    if not parts:return np.empty((4,0))
    return np.array([(p[0],p[1],p[2] if len(p)>2 else 1,j)
                     for j,part in enumerate(parts) for p in part],float).T

def depth_rows(c,y):
    if not c.get('depthTies'):return y
    rows,aligned=np.asarray(c['depthTies']).T
    return np.where((y>rows[0])&(y<rows[-1]),np.interp(y,rows,aligned),y)

def value_vector(c,x,y,t):
    if c.get('scaleZeroPx'):
        rows,offsets=np.asarray(c['scaleZeroPx']).T
        x=x-np.interp(y,rows,offsets,left=0,right=0)
    v=np.full_like(x,np.nan)
    for tag in np.unique(t):
        suf=str(int(tag)) if tag>1 else ''
        func=axis(c.get('x'+suf),c.get('kind'+suf)=='log')
        if func is not None:v[t==tag]=func(x[t==tag])
    for lo,hi in c.get('scaleBands') or []:
        if not any(len(p)>2 for part in c['parts'] for p in part):
            v[(y>=lo)&(y<hi)]*=5
    if c.get('scaleGain'):
        rows,gains=np.asarray(c['scaleGain']).T
        primary=t<=1
        v[primary]*=np.interp(y[primary],rows,gains,left=1,right=1)
    return v

def line_samples(y,v,parts,rows):
    # Do not bridge breaks or continue curves past their recorded ends.
    a=np.full_like(rows,np.nan,dtype=float)
    if not len(y):return a
    for seg in np.split(np.arange(len(y)),np.flatnonzero(np.diff(parts))+1):
        if len(seg)<2:continue
        if y[seg[0]]>y[seg[-1]]:seg=seg[::-1]
        l,r=rows.searchsorted([y[seg[0]]-1e-6,y[seg[-1]]+1e-6])
        if l<r:a[l:r]=np.interp(rows[l:r],y[seg],v[seg])
    return a

class Sheet:
    def __init__(self,meta,doc,path):
        self.meta=meta
        self.curves=doc.get('curves') or []
        self.rows=doc.get('y') or []
        self.depth=axis(self.rows)
        self.items=[]
        self.data=[flatten(c) for c in self.curves]
        self.group=defaultdict(list)
        self.pen=[]
        self.series=[]
        for j,c in enumerate(self.curves):
            self.group[family(c,j)].append(j)
        self.path=path

    def add(self,j,kind,a,b,priority,why,x=None,peer=None,ref='',**info):
        a,b=sorted((int(round(a)),int(round(b))))
        a=max(0,min(self.meta['h']-1,a));b=max(a,min(self.meta['h']-1,b))
        if x is None and j>=0:
            xs,ys,*_=self.data[j]
            if len(xs):
                sel=(ys>=a-2)&(ys<=b+2)
                x=float(np.median(xs[sel])) if np.any(sel) else xs[np.argmin(abs(ys-(a+b)/2))]
        depth=[round(float(self.depth(z)),3)for z in [a,b]] if self.depth else None
        self.items.append(dict(sheet=self.meta['id'],curve=j,kind=kind,lo=a,hi=b,depth=depth,
                         priority=priority,why=why,x=round(float(x if x is not None else self.meta['w']/2)),
                         peer=peer,ref=ref,**info))

    def analyze(self):
        if not self.curves:
            self.add(-1,'blank',0,80,2,'На планшете ещё нет оцифрованных кривых.')
            return
        if self.depth is None:self.add(0,'axis',0,120,0,'Нет однозначной привязки глубины. Проверьте подписанные деления.')
        for j,c in enumerate(self.curves):
            x,y,t,p=self.data[j]
            for field,kind in [('reviewStrokes','mark'),('textNotes','memo')]:
                for n in c.get(field) or []:
                    if n.get('sheet',self.meta['id'])!=self.meta['id'] or not n.get('points'):continue
                    ax,ay=np.asarray(n['points'])[:,:2].T
                    self.add(j,kind,min(ay),max(ay),0,n.get('text') or 'Оранжевая линия показывает направление, отмеченное в редакторе.',
                             float(np.mean(ax)),ref=n.get('id',''),annotation=n['points'])
            if not len(y):
                self.add(j,'blank',0,80,2,'У этой кривой пока нет точек.')
                self.pen.append(np.array([]))
                continue
            v=value_vector(c,x,y,t);self.pen.append(v)
            if np.any(~np.isfinite(v)):
                bad=np.flatnonzero(~np.isfinite(v))[0]
                self.add(j,'axis',y[bad],y[bad]+60,0,'Значение не определяется. Проверьте деления и тип шкалы.',x[bad])
            for i in np.flatnonzero((np.diff(y)<=0)&(np.diff(p)!=0))[:10]:
                self.add(j,'order',y[i+1],y[i],1,'Участки идут с возвратом по глубине. Возможна ошибка при выгрузке.',x[i])
        for js in self.group.values():self.check_group(js)
        # One grayscale decode per sheet. Only sample small windows along the lines.
        with Image.open(self.path) as im:gray=np.asarray(im.convert('L'))
        for j,(x,y,t,p) in enumerate(self.data):
            if len(y)>4:self.check_ink(j,x,y,t,p,gray)
        self.make_series()

    def check_group(self,js):
        intervals=[]
        for j in js:
            for pr in self.curves[j].get('parts',[]):
                if pr:
                    a,b=sorted((pr[0],pr[-1]),key=lambda v:v[1])
                    lo,hi=depth_rows(self.curves[j],np.array([a[1],b[1]]))
                    intervals.append((float(lo),float(hi),j,a[0],b[0]))
        if not intervals:return
        intervals.sort()
        _,end,prev,_,right=intervals[0]
        for lo,hi,j,left,last in intervals[1:]:
            delta=lo-end
            dh=abs(self.depth(lo)-self.depth(end)) if self.depth else None
            if delta>2 and (dh>=.38 if dh is not None else delta>=9):
                span=(fmt(dh)+' м')if dh is not None else f'{int(delta)} пикс.'
                cover='Ни одна шкала не покрывает этот интервал.' if len(js)>1 else 'Сверьте концы штрихов на бумаге.'
                self.add(prev,'gap',end,lo,1 if (dh>=1 if dh is not None else delta>=20)else 2,
                         f'Между точками {span}. {cover}',(left+right)/2,
                         peer=[self.meta['id'],j] if j!=prev else None,
                         anchors=[[right,end],[left,lo]] if prev==j else None)
            if hi>end:end,prev,right=hi,j,last
        if len(js)<2:return
        # Compare actual measurements on coincident rows, with units and scale tags applied.
        grid=np.arange(self.meta['h'])
        by={}
        for j in js:
            x,y,t,p=self.data[j]
            by[j]=line_samples(depth_rows(self.curves[j],y),self.pen[j],p,grid)
        for ki,j in enumerate(js):
            for other in js[ki+1:]:
                v,w=by[j],by[other]
                if not np.isfinite(v+w).any():continue
                amp=np.nanpercentile(abs(v[np.isfinite(v+w)]),80)
                err=abs(v-w)/np.maximum(np.maximum(abs(v),abs(w)),max(.0001,.15*amp))
                both=np.flatnonzero(np.isfinite(err))
                for seg in np.split(both,np.flatnonzero(np.diff(both)>10)+1):
                    if len(seg)<8:continue
                    # Select the largest sustained discrepancy per section, not one row per peak.
                    chunks=np.array_split(seg,1+len(seg)//2200)
                    for chunk in chunks:
                        smooth=np.convolve(err[chunk],np.ones(7)/7,mode='same')
                        z=int(smooth.argmax());i=int(chunk[z])
                        if smooth[z]<.22:continue
                        if j==js[0] and self.curves[j].get('inputScale',1)>1:key,peer=other,j
                        else:key,peer=j,other
                        unit=self.curves[j].get('unit','')
                        self.add(key,'scales',max(chunk[0],i-11),min(chunk[-1],i+11),2,
                             f'На одной строке {fmt(v[i])} и {fmt(w[i])} {unit}. Проверьте выход за шкалу и положение нуля.',
                             peer=[self.meta['id'],peer],focus=i)

    def excursion(self,j,i):
        """Find both boundaries of a short detour along another recorded curve."""
        x,y,t,p=self.data[j]
        # A single real peak can have two steep sides. Require an independent
        # trace between the jumps, and separation on both outside rows.
        around=np.flatnonzero((abs(y-y[i])<=65)&(p==p[i])&(t==t[i]))
        if len(around)<7:return
        edges=around[:-1][(abs(np.diff(x[around]))>=22)&(np.diff(around)==1)]
        for k in sorted(edges,key=lambda k:abs(y[k]-y[i])):
            a,b=sorted((int(i),int(k)))
            if b-a<5 or (x[a+1]-x[a])*(x[b+1]-x[b])>=0:continue
            sl=slice(a,b+2)
            if np.any(np.diff(p[sl])) or np.any(np.diff(t[sl])) or np.any(np.diff(y[sl])<=0) or np.any(np.diff(y[sl])>3):continue
            for other,(ox,oy,ot,op) in enumerate(self.data):
                if other==j or not len(oy):continue
                near=(oy>=y[a]-3)&(oy<=y[b+1]+3)
                if near.sum()<5 or np.any(np.diff(op[near])) or np.any(np.diff(ot[near])):continue
                if np.any(np.diff(oy[near])<=0) or np.any(np.diff(oy[near])>3):continue
                gap=abs(x[sl]-np.interp(y[sl],oy[near],ox[near],left=np.nan,right=np.nan))
                if (gap[0]>16 and gap[-1]>16 and gap[1]<=6 and gap[-2]<=6
                        and np.mean(gap[1:-1]<=5)>=.75):
                    return [round(float(y[a])),round(float(y[b+1]))]

    def check_ink(self,j,x,y,t,p,g):
        h,w=g.shape
        def at(a,b):
            return g[np.clip(b,0,h-1),np.clip(a,0,w-1)].astype(np.float32)
        ix=x.round().astype(int);iy=y.round().astype(int)
        center=np.minimum.reduce([at(ix+dx,iy+dy) for dx in (-2,0,2)for dy in (-1,0,1)])
        back=np.maximum.reduce([at(ix+dx,iy)for dx in (-18,18,-11,11)])
        diff=back-center
        # Exclude flat pale photos with insufficient local contrast.
        if np.percentile(diff,70)<26:return
        events=[]
        for seg in sequence(diff<max(10,np.percentile(diff,65)*.17)):
            if len(seg)<7 or np.any(np.diff(p[seg])) or np.ptp(y[seg])<5:continue
            events.append((len(seg),seg[0],seg[-1]))
        for size,i,r in sorted(events,reverse=True)[:5]:
            self.add(j,'weak',y[i],y[r],3,f'Вдоль {size} точек низкий контраст. Возможны бледный штрих, сетка или склейка.',x[i])
        # Flag only lateral excursions lacking a dark stroke along the chord.
        dx=abs(np.diff(x));dy=np.diff(y)
        idx=np.flatnonzero((dx>max(34,w*.035))&(np.diff(t)==0)&(np.diff(p)==0)&(dy>=0)&(dy<3.2))
        if len(idx):
            xx=np.rint(x[idx,None]+(x[idx+1]-x[idx])[:,None]*np.linspace(.08,.92,25)).astype(int)
            yy=iy[idx,None]
            dark=np.minimum.reduce([at(xx,yy+u)for u in range(-2,4)])
            top=np.maximum(at(xx,yy-7),at(xx,yy+8))
            bad=np.mean(top-dark<max(12,np.percentile(diff,65)*.2),axis=1)
            marked=[]
            for q in np.argsort(-(bad*dx[idx])):
                i=idx[q]
                if bad[q]<.54 or any(abs(y[i]-u)<50 for u in marked):continue
                marked.append(y[i])
                span=self.excursion(j,i)
                why=('Между двумя скачками линия совпадает с соседней кривой. Сверьте вход и выход.' if span else
                     f'Смещение на {round(dx[i])} пикс. Отмечено место скачка. Границы можно уточнить кнопкой «Интервал».')
                self.add(j,'jump',y[i],y[i+1],1,why,excursion=span,
                         x=(x[i]+x[i+1])/2,anchors=[[x[i],y[i]],[x[i+1],y[i+1]]])
                if len(marked)>=6:break
        # Horizontal plateaus near the maximum can be a saturated instrument.
        if np.ptp(x)>.2*w:
            hi=max(np.percentile(x,98),max(x)-w*.055)
            flat=(dx<=2.1)&(dy>0)&(dy<2)&(np.diff(p)==0)&(x[:-1]>=hi)
            for seg in sorted(sequence(flat),key=len,reverse=True)[:4]:
                if len(seg)<10 or np.ptp(x[seg])>8:continue
                i,r=seg[0],seg[-1]+1
                peers=[k for k in self.group[family(self.curves[j],j)]if k!=j and
                       np.any((self.data[k][1]>=y[i])&(self.data[k][1]<=y[r]))]
                self.add(j,'edge',y[i],y[r],2,'Перо идёт вдоль правой границы диапазона. Сверьте вершину с другой шкалой или сканом.',
                         x[i],peer=[self.meta['id'],peers[0]] if peers else None)

    def make_series(self):
        if self.depth is None:return
        for js in self.group.values():
            j=js[0];c=self.curves[j];m=method(c)
            if not m or not len(self.data[j][1]):continue
            lo,hi=sorted(self.depth(np.array([min(self.data[j][1]),max(self.data[j][1])])))
            if not 10<hi-lo<30000:continue
            start=math.ceil(lo*5)
            ds=np.arange(start,math.floor(hi*5)+1)/5
            back=axis([[z,y]for y,z in self.rows])
            if not back:continue
            y=back(ds)
            if y[0]>y[-1]:continue
            v=np.full_like(ds,np.nan)
            for k in js:
                _,ys,_,part=self.data[k]
                val=line_samples(depth_rows(self.curves[k],ys),self.pen[k],part,y)
                v[np.isfinite(val)]=val[np.isfinite(val)]
            self.series.append((j,m,start,v,back))

def repeats(sheets):
    logs=defaultdict(list)
    for s in sheets:
        for j,m,start,v,back in s.series:
            key=(m,s.curves[j].get('unit',''))
            for o,k,off,w,other_back in logs[key]:
                lo=max(start,off);hi=min(start+len(v),off+len(w))
                if hi-lo<60:continue
                a=v[lo-start:hi-start];b=w[lo-off:hi-off]
                good=np.isfinite(a+b)
                if good.sum()<55:continue
                # One example per pair. Compare shape, never shift depth or change calibration.
                candidates=[]
                for l in range(0,len(a)-54,50):
                    r=min(len(a),l+100);mask=good[l:r]
                    if mask.sum()<55:continue
                    aa=a[l:r][mask];bb=b[l:r][mask]
                    if min(np.ptp(aa),np.ptp(bb))<1e-6:continue
                    rho=np.corrcoef(aa,bb)[0,1]
                    if np.isfinite(rho) and rho<.28:candidates.append((rho,l,r))
                if not candidates:continue
                rho,l,r=min(candidates)
                top,bot=(lo+l)/5,(lo+r-1)/5
                s.add(j,'repeat',back(top),back(bot),3,
                      f'Форма записей на общих глубинах различается (r = {fmt(rho)}). Сверьте пики и привязку. Сдвиг не применялся.',
                      peer=[o.meta['id'],k],peerRows=[float(other_back(top)),float(other_back(bot))])
            logs[key].append((s,j,start,v,back))

def curve_key(sheet,j):
    if j<0:return 'empty'
    c=sheet.curves[j]
    return (c.get('scaleGroup') or c.get('name',''))+'|'+str(c.get('inputScale',1))+'|'+str(j)

def fingerprint(item,lookup):
    pieces=[]
    for sid,j in [[item['sheet'],item['curve']]]+([item['peer']] if item.get('peer') else []):
        sh=lookup.get(sid)
        if sh is None or j<0 or j>=len(sh.data):continue
        a,b=(item['lo'],item['hi']) if sid==item['sheet'] else item.get('peerRows',[0,0])
        arr=sh.data[j]
        sub=arr[:3,(arr[1]>=min(a,b)-10)&(arr[1]<=max(a,b)+10)]
        c=sh.curves[j]
        pieces.append((curve_key(sh,j),sh.rows,sub.tolist(),{k:v for k,v in c.items() if re.fullmatch('x[0-9]*|kind[0-9]*|unit|scaleBands',k)}))
        # A local adjustment must not reopen decisions on the rest of the sheet.
        if c.get('depthTies'):
            tied=depth_rows(c,sub[1])
            if np.any(tied!=sub[1]):pieces.append(('depthTies',tied.tolist()))
        if c.get('scaleZeroPx'):
            rows,offsets=np.asarray(c['scaleZeroPx']).T
            shifts=np.interp(sub[1],rows,offsets,left=0,right=0)
            if np.any(shifts!=0):pieces.append(('scaleZeroPx',shifts.tolist()))
        if c.get('scaleGain'):
            rows,gains=np.asarray(c['scaleGain']).T
            factors=np.interp(sub[1,sub[2]<=1],rows,gains,left=1,right=1)
            if np.any(factors!=1):pieces.append(('scaleGain',factors.tolist()))
    return digest(pieces)

def analyze(metas,load,files):
    sheets=[];index=[];lookup={}
    for meta in sorted(metas,key=lambda m:natural(m['name'])):
        key=meta['id'];obj=load(key)
        sh=Sheet(meta,obj['drawing']or{},files[key])
        sh.analyze()
        lookup[key]=sh
        sheets.append(sh)
        index.append({**meta,'revision':obj['revision'],'rows':sh.rows,
                      'curves':[dict(name=c['name'],unit=c.get('unit',''),group=c.get('scaleGroup'),
                                     method=method(c),scale=c.get('inputScale',1),
                                     span=[float(min(z[1])),float(max(z[1]))] if len(z[1])else None)
                                for c,z in zip(sh.curves,sh.data)]})
    repeats(sheets)
    out={}
    for sh in sheets:
        for item in sh.items:
            if item['kind'] in ('jump','weak','gap','edge'):
                annotation=next((it for it in sh.items if it['kind'] in ('mark','memo') and it['curve']==item['curve']
                                 and it['lo']<=item['lo'] and it['hi']>=item['hi']),None)
                if annotation:
                    annotation['why']+=' '+item['why']
                    continue
            item['key']=curve_key(sh,item['curve'])
            item['id']=digest([item[k]for k in ('sheet','key','kind','ref','lo','hi','peer')])
            item['sig']=fingerprint(item,lookup)
            out[item['id']]=item
    return index,out,lookup

def proposal(path,item,curve):
    # This is only an on-demand preview. Never pass it to the drawing persistence API.
    lo,hi=item['lo'],item['hi'];x,y,_,_=flatten(curve)
    if not len(y) or hi-lo>580:return None
    left=np.flatnonzero(y<=lo-4);right=np.flatnonzero(y>=hi+4)
    if not len(left) or not len(right):return None
    i,j=left[-1],right[0];y0,y1=int(y[i]),int(y[j]);x0,x1=int(x[i]),int(x[j])
    if not 6<=y1-y0<=640 or max(lo-y0,y1-hi)>30:return None
    with Image.open(path)as im:
        a=max(0,min(x0,x1,item['x'])-85);b=min(im.width,max(x0,x1,item['x'])+86)
        if not (a<=x0<b and a<=x1<b and 0<=y0<y1<im.height):return None
        rgb=np.asarray(im.crop((a,y0,b,y1+1)),np.float32)
    from scipy.ndimage import uniform_filter,gaussian_filter
    # Prefer the same ink colour as the ends and penalize jumps, while allowing peaks.
    bg=uniform_filter(rgb,(13,27,1));contrast=bg-rgb
    color=np.mean([contrast[0,x0-a],contrast[-1,x1-a]],axis=0).clip(5)
    guide=np.linspace(x0,x1,len(rgb))
    guided=item['kind']=='mark' and len(item.get('annotation',[]))>1
    if guided:
        hints=defaultdict(list)
        for u,v in item['annotation']:hints[v].append(u)
        ys=sorted(hints)
        guide=np.interp(np.arange(y0,y1+1),[y0,*ys,y1],[x0,*[np.median(hints[t]) for t in ys],x1])
    # Infer a pen tint from the indicated path when pigment is distinguishable.
    # This avoids switching from a faint red stroke to an adjacent black line.
    columns=np.clip(guide.round().astype(int)-a,0,b-a-1)
    neighbours=rgb[np.arange(len(rgb))[:,None],np.clip(columns[:,None]+np.arange(-5,6),0,b-a-1)]
    hue=neighbours-neighbours.mean(axis=2,keepdims=True)
    tone=np.percentile(hue,85,axis=1).mean(axis=0)
    channel=int(np.argmax(tone))
    gray_score=contrast@color/color.sum()
    if guided and tone[channel]>11 and np.ptp(tone)>10:
        tint=rgb[:,:,channel]-rgb.mean(axis=2)
        score=.35*gray_score+2.6*tint
    else:score=gray_score
    score=gaussian_filter(score,.85)
    score=np.clip(score/max(np.percentile(score,98),20),0,1.3)
    distance=abs(np.arange(a,b)-guide[:,None])
    cost=score-(.038 if guided else .0015)*distance
    best=np.full(b-a,-1e8);best[x0-a]=0
    lim=min(96,max(10,math.ceil(float(np.max(abs(np.diff(guide)))))+5))
    trail=[];cols=np.arange(b-a)
    delta=np.arange(-lim,lim+1)
    take=cols[:,None]+lim+delta
    for row in cost[1:]:
        options=np.pad(best,lim,constant_values=-1e8)[take]-.049*abs(delta)
        pick=options.argmax(axis=1);trail.append(delta[pick])
        best=row+options[cols,pick]
    pos=x1-a;xs=[pos]
    for moves in reversed(trail):
        pos=pos+moves[pos];xs.append(int(pos))
    xs.reverse()
    if np.mean(score[np.arange(len(xs)),xs]>.24)<.43:return None
    return [[int(xx+a),y0+u]for u,xx in enumerate(xs)]

def review_span(item,lookup,strokes,interval):
    """Keep the original detector ID separate from the region the user reviews."""
    sh=lookup[item['sheet']]
    lo,hi=item.get('excursion') or (item['lo'],item['hi'])
    if strokes:
        rows=[point[1] for path in strokes for point in path]
        lo=min(lo,math.floor(min(rows)))
        hi=min(sh.meta['h']-1,max(hi,math.ceil(max(rows))))
    result=dict(item,autoInterval=[lo,hi],interval=interval)
    if interval:lo,hi=interval
    if (lo,hi)==(item['lo'],item['hi']):return result
    result.update(lo=lo,hi=hi,depth=[round(float(sh.depth(z)),3) for z in [lo,hi]] if sh.depth else None)
    result.pop('focus',None)
    if item['curve']>=0:
        x,y,*_=sh.data[item['curve']]
        sub=x[(y>=lo)&(y<=hi)]
        if len(sub):result['x']=round(float((min(sub)+max(sub))/2))
    if item.get('peer') and item['peer'][0]!=item['sheet'] and sh.depth is not None:
        peer=lookup[item['peer'][0]]
        to_row=axis([[z,y]for y,z in peer.rows])
        if to_row:result['peerRows']=[float(to_row(sh.depth(z))) for z in [lo,hi]]
    return result

def register(app,base,catalog,load,files):
    state_dir=base/'well-review-state'
    lock=Lock()
    cache_lock=Lock()
    def meta_for(well):
        ms=[s for s in catalog() if s['well']==well]
        if not ms:raise HTTPException(404,'Скважина не найдена.')
        return ms
    def statepath(well):
        return state_dir/(digest(well)+'.json')
    def read(well):
        p=statepath(well)
        return json.loads(p.read_text()) if p.is_file()else {'well':well,'version':0,'records':{}}
    def stamp(ms):
        return tuple((m['id'],(base/'projects'/(m['id']+'.json')).stat().st_mtime_ns if
                      (base/'projects'/(m['id']+'.json')).is_file() else 0)for m in ms)
    @lru_cache(maxsize=3)
    def build(well,stamps):
        ms=meta_for(well)
        res=analyze(ms,load,files)
        if stamp(ms)!=stamps:raise HTTPException(409,'Разметка менялась во время проверки. Повторите анализ.')
        return res
    def current(well):
        ms=meta_for(well)
        with cache_lock:
            stamps=stamp(ms)
            return digest(stamps),build(well,stamps)
    def merged(data,stored):
        index,found,lookup=data
        result={}
        for uid in found.keys()|stored['records'].keys():
            record=stored['records'].get(uid) or {}
            item=found.get(uid) or record.get('item')
            if not item:continue
            sh=lookup.get(item['sheet'])
            if sh is None or item['curve']>=len(sh.data) or curve_key(sh,item['curve'])!=item['key']:continue
            if uid not in found:
                if item.get('peer'):
                    target=lookup.get(item['peer'][0])
                    if not target or item['peer'][1]>=len(target.curves):continue
                if item['kind'] in ('mark','memo') and not record.get('strokes') and not record.get('note'):continue
                item={**item,'sig':fingerprint(item,lookup),'historical':True}
            item=review_span(item,lookup,record.get('strokes',[]),record.get('interval'))
            if record.get('scoped'):item['sig']=fingerprint(item,lookup)
            st=record.get('state','open')
            changed=bool(record and record['sig']!=item['sig'])
            if changed:st='corrected'
            result[uid]={**item,'state':st,'changed':changed,'note':record.get('note',''),
                         'strokes':record.get('strokes',[]),'updated':record.get('updated','')}
        return result
    @app.get('/well-review')
    def page():return FileResponse(base/'well-review.html',headers={'Cache-Control':'no-store'})
    @app.get('/well-review.js')
    def script():return FileResponse(base/'well-review.js',media_type='text/javascript',headers={'Cache-Control':'no-cache'})
    @app.get('/well-review/queue')
    def get_review(well:str):
        token,data=current(well);stored=read(well)
        return dict(version=stored['version'],well=well,token=token,labels=LABELS,sheets=data[0],
                    items=list(merged(data,stored).values()))
    @app.get('/well-review/version')
    def version(well:str):
        return dict(token=digest(stamp(meta_for(well))),version=read(well)['version'])
    @app.get('/well-review/variant')
    def variant(well:str,uid:str,token:str):
        now,data=current(well)
        if now!=token:raise HTTPException(409,'Обновите очередь перед сравнением.')
        item=merged(data,read(well)).get(uid)
        if not item or item.get('historical') or item['curve']<0:return {'points':None}
        points=proposal(files[item['sheet']],item,data[2][item['sheet']].curves[item['curve']])
        return {'points':points}
    @app.post('/well-review/decision')
    def save_review(req:Request,body:dict):
        if req.headers.get('origin') not in {'http://localhost:8784','http://127.0.0.1:8784'}:
            raise HTTPException(403)
        well=body.get('well');uid=body.get('id');st=body.get('state')
        if not isinstance(well,str)or not isinstance(uid,str)or not isinstance(st,str)or st not in STATES:raise HTTPException(422,'Некорректное решение.')
        token,data=current(well)
        with lock:
            doc=read(well)
            if doc['version']!=body.get('version') or token!=body.get('token') or token!=digest(stamp(meta_for(well))):
                raise HTTPException(409,'Есть новые правки. Сначала обновите очередь.')
            item=merged(data,doc).get(uid)
            if not item:raise HTTPException(404,'Интервал больше не найден.')
            note=body.get('note','');strokes=body.get('strokes',[])
            meta=data[2][item['sheet']].meta
            if not isinstance(note,str) or len(note)>3000:raise HTTPException(422,'Допустимо до 3000 знаков.')
            if (not isinstance(strokes,list) or len(strokes)>100 or
                any(not isinstance(s,list) or not 1<=len(s)<=5000 or any(not isinstance(p,list) or len(p)!=2 or
                    any(type(v)not in (int,float) or not 0<=v<limit for v,limit in zip(p,[meta['w'],meta['h']]))for p in s)for s in strokes)):
                raise HTTPException(422,'Проверьте границы и размер пометки.')
            interval=body.get('interval',item.get('interval'))
            if interval is not None and (not isinstance(interval,list) or len(interval)!=2 or
                any(type(v) is not int for v in interval) or not 0<=interval[0]<interval[1]<meta['h']):
                raise HTTPException(422,'Выберите интервал в пределах планшета.')
            clean=data[1].get(uid) or doc['records'][uid]['item']
            if st=='open' and not note and not strokes and interval is None and uid in data[1]:
                doc['records'].pop(uid,None)
            else:
                scope=review_span(clean,data[2],strokes,interval)
                doc['records'][uid]=dict(item=clean,state=st,note=note,strokes=strokes,interval=interval,
                                         sig=fingerprint(scope,data[2]),scoped=True,
                                         updated=datetime.now(timezone.utc).isoformat())
            doc['version']+=1
            state_dir.mkdir(exist_ok=True)
            file=statepath(well);tmp=file.with_suffix('.tmp')
            tmp.write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))
            os.replace(tmp,file)
            return {'version':doc['version'],'item':merged(data,doc).get(uid)}
