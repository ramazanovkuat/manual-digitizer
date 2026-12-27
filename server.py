"""Local manual digitizer. Launch with the project's .venv-pylog Python."""
from pathlib import Path
from functools import lru_cache
from threading import Lock
import hashlib, io, json, logging, os
from PIL import Image
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import Response, FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

BASE = Path(__file__).resolve().parent
SOURCE = BASE.parents[1] / 'digitalization' / 'скважины_25'
STATE = BASE / 'projects'
STATE.mkdir(exist_ok=True)
Image.MAX_IMAGE_PIXELS = None
app = FastAPI(docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost','127.0.0.1'])
files = {}
catalog = []
for path in sorted(SOURCE.glob('* 1/*')):
    if path.suffix.lower() not in {'.jpg','.jpeg','.png','.tif','.tiff'}: continue
    key = hashlib.sha256(str(path.relative_to(SOURCE)).encode()).hexdigest()[:20]
    files[key] = path
    with Image.open(path) as im:
        catalog.append(dict(id=key,well=path.parent.name,name=path.stem,w=im.width,h=im.height))

RECTIFIED = BASE / 'rectified'
RECTIFIED.mkdir(exist_ok=True)
for info in RECTIFIED.glob('*.json'):
    try:
        meta=json.loads(info.read_text())
        path=RECTIFIED/(meta['id']+'.png')
        if path.exists():
            files[meta['id']]=path
            catalog.append(meta)
    except (ValueError, KeyError, OSError):
        continue

@app.get('/')
def index(): return FileResponse(BASE / 'index.html', headers={'Cache-Control':'no-cache'})

@app.get('/review')
def review_page():
    return FileResponse(BASE / 'review.html', headers={'Cache-Control':'no-cache'})


TRASH = BASE / 'deleted-sheets.json'
catalog_lock = Lock()


def deleted_ids():
    return set(json.loads(TRASH.read_text())) if TRASH.exists() else set()


@app.get('/catalog')
def list_scans(review: bool = False):
    with catalog_lock:
        hidden = deleted_ids()
        by_id = {sheet['id']: sheet for sheet in catalog}
        visible = []
        for sheet in catalog:
            if sheet['id'] in hidden:
                continue
            original = sheet
            while original.get('source_id') in by_id:
                original = by_id[original['source_id']]
            drawing = project(sheet['id'])[1]['drawing'] or {}
            count = sum(any(curve.get('parts', [])) for curve in drawing.get('curves', []))
            extra = {}
            if review:
                def scale_issue(marks, log=False):
                    if not marks or len(marks) < 2:
                        return 'мало отметок'
                    import math
                    if not all(isinstance(m, list) and len(m) == 2 and
                               all(isinstance(v, (int, float)) and math.isfinite(v) for v in m) for m in marks):
                        return 'ошибка отметки'
                    ordered = sorted(marks)
                    if len({x for x, _ in ordered}) != len(ordered):
                        return 'совпадают координаты'
                    values = [v for _, v in ordered]
                    if log and min(values) <= 0:
                        return 'логарифм ≤ 0'
                    if not (all(a < b for a,b in zip(values, values[1:])) or
                            all(a > b for a,b in zip(values, values[1:]))):
                        return 'нарушен порядок значений'
                    return ''
                extra['depth_issue'] = scale_issue(drawing.get('y'))
                def curve_issue(c):
                    tags={p[2] if len(p)>2 else 1 for part in c.get('parts',[]) for p in part} or {1}
                    for tag in sorted(tags):
                        suffix=str(tag) if isinstance(tag,int) and tag>1 else ''
                        issue=scale_issue(c.get('x'+suffix),c.get('kind'+suffix)=='log')
                        if issue:return f'Шкала {tag}: {issue}'
                    return ''
                extra['curve_issues']=[curve_issue(c) for c in drawing.get('curves',[])]
            visible.append(dict(sheet, **extra, group_id=original['id'], group_name=original['name'], marked_curves=count))
        return visible


@app.get('/deleted-sheets')
def deleted_sheets():
    with catalog_lock:
        hidden = deleted_ids()
        return [sheet for sheet in catalog if sheet['id'] in hidden]


@app.post('/sheet-state/{key}/{action}')
def set_sheet_state(key: str, action: str, req: Request):
    if req.headers.get('origin') not in {'http://localhost:8784','http://127.0.0.1:8784'}:
        raise HTTPException(403)
    if key not in files or action not in {'remove','restore'}:
        raise HTTPException(404)
    with catalog_lock:
        hidden = deleted_ids()
        if action == 'remove':
            hidden.add(key)
        else:
            hidden.discard(key)
        tmp = TRASH.with_suffix('.tmp')
        tmp.write_text(json.dumps(sorted(hidden)))
        os.replace(tmp, TRASH)
    return {'id': key}


@lru_cache(maxsize=1)
def source(key):
    with Image.open(files[key]) as im: return im.convert('RGB')

@lru_cache(maxsize=384)
def tile_bytes(key, level, x, y):
    im=source(key); step=2**level; side=512*step
    rect=(x*side,y*side,min((x+1)*side,im.width),min((y+1)*side,im.height))
    if rect[0]>=rect[2] or rect[1]>=rect[3]:raise HTTPException(404)
    img=im.crop(rect)
    if step>1:img=img.resize(tuple((v+step-1)//step for v in img.size),Image.Resampling.LANCZOS)
    buf=io.BytesIO();img.save(buf,'PNG');return buf.getvalue()

image_lock=Lock()
@app.get('/tile/{key}/{level}/{x}/{y}')
def tile(key:str,level:int,x:int,y:int):
    if key not in files or not 0<=level<=8 or min(x,y)<0:raise HTTPException(404)
    with image_lock: data=tile_bytes(key,level,x,y)
    return Response(data,media_type='image/png',headers={'Cache-Control':'private,max-age=86400'})

def valid_local_scale(points,neutral):
    return (isinstance(points,list) and len(points)>=2 and
            all(isinstance(pair,list) and len(pair)==2 and
                all(type(v) in (float,int) and math.isfinite(v) for v in pair) for pair in points)
            and points[0][1]==points[-1][1]==neutral and all(a[0]<b[0] for a,b in zip(points,points[1:])))

def valid_scale_gain(gains):
    return valid_local_scale(gains,1) and all(factor>0 for _,factor in gains)

def valid_depth_ties(ties):
    return (isinstance(ties,list) and len(ties)>=2 and
            all(isinstance(p,list) and len(p)==2 and
                all(type(v) in (float,int) and math.isfinite(v) for v in p) for p in ties)
            and ties[0][0]==ties[0][1] and ties[-1][0]==ties[-1][1]
            and all(a[0]<b[0] and a[1]<b[1] for a,b in zip(ties,ties[1:])))

save_lock=Lock()
def project(key):
    if key not in files:raise HTTPException(404)
    p=STATE/(key+'.json')
    return p,json.loads(p.read_text()) if p.exists() else {'revision':0,'drawing':None}

@app.get('/project/{key}')
def load(key:str):return project(key)[1]

@app.post('/project/{key}')
async def save(key:str,req:Request):
    if req.headers.get('origin') not in {'http://localhost:8784','http://127.0.0.1:8784'}:raise HTTPException(403)
    d=await req.json()
    with save_lock:
        p,old=project(key)
        if old['revision']!=d.get('revision'):raise HTTPException(409,'Проект изменён в другой вкладке')
        if not isinstance(d.get('drawing',{}).get('curves'),list):raise HTTPException(400)
        for curve in d['drawing']['curves']:
            ties=curve.get('depthTies')
            if ties is not None and not valid_depth_ties(ties):
                raise HTTPException(422,'Проверьте границы и порядок привязок глубины.')
            shift=curve.get('scaleZeroPx')
            if shift is not None and not valid_local_scale(shift,0):
                raise HTTPException(422,'Проверьте границы и сдвиг нуля шкалы.')
            gains=curve.get('scaleGain')
            if gains is not None and not valid_scale_gain(gains):
                raise HTTPException(422,'Проверьте границы и коэффициенты локальной поправки шкалы.')
        d['revision']+=1
        tmp=p.with_suffix('.tmp');tmp.write_text(json.dumps(d,ensure_ascii=False));os.replace(tmp,p)
        return {'revision':d['revision']}


from typing import Literal
from pydantic import BaseModel, Field

class Region(BaseModel):
    model: Literal["kgs","rogii","rogii_more","rogii_ensemble","rogii_directional_calibrated"] = "kgs"
    tracing: Literal["standard","continuous"] = "standard"
    use_color: bool = False
    box: tuple[int, int, int, int]
    pins: list[tuple[int, int]] = Field(default_factory=list, max_length=128)

trace_lock = Lock()

def select_ink_color(crop, ink, pins):
    """Select ink matching the hue near the first pin, if visible across the ROI."""
    import cv2
    import numpy as np

    lab = cv2.cvtColor(np.asarray(crop).astype(np.float32) / 255, cv2.COLOR_RGB2LAB)
    chroma = lab[:, :, 1:]
    # Remove the paper tint before comparing pigment directions.
    paper = lab[:, :, 0] >= np.percentile(lab[:, :, 0], 75)
    chroma = chroma - np.median(chroma[paper], axis=0)
    y, x = np.rint(pins[0]).astype(int)
    yy, xx = np.nonzero(ink[max(0,y-3):y+4, max(0,x-3):x+4])
    if not len(yy):
        return ink, False
    yy += max(0,y-3)
    xx += max(0,x-3)
    nearest = np.argmin((xx-x)**2 + (yy-y)**2)
    target = chroma[yy[nearest], xx[nearest]]
    strength = np.linalg.norm(target)
    if strength < 10:
        return ink, False
    magnitude = np.linalg.norm(chroma, axis=2)
    projection = (chroma @ target) / strength
    matches = (projection >= max(5, min(15, strength * .25))) & (projection >= .78 * magnitude)
    selected = ink * matches
    if np.mean(selected.any(axis=1)) < .55:
        return ink, False
    return selected, True


def color_path(selected, result, pins, continuous):
    """Minimum-cost path with a linear horizontal movement penalty."""
    import cv2
    import numpy as np

    height, width = selected.shape
    prob = cv2.resize(result['prob_map'], (width, height))
    baseline = np.interp(np.arange(height), result['rows'], result['x'])
    cols = np.arange(width)
    distance = abs(cols[None, :] - baseline[:, None])
    cost = 3.0 * (1 - selected) + .35 * (1 - prob) + .008 * np.minimum(distance, 80)
    for row, col in pins:
        y = min(height-1, round(row))
        cost[y] += 8 * abs(cols - col)
    penalty = .075 if continuous else .045
    offset = cols * penalty
    by_row = np.empty_like(cost)
    by_row[0] = cost[0]
    for y in range(1, height):
        prev = by_row[y-1]
        left = np.minimum.accumulate(prev - offset) + offset
        right = np.minimum.accumulate((prev + offset)[::-1])[::-1] - offset
        by_row[y] = cost[y] + np.minimum(left, right)
    path = np.empty(height, dtype=int)
    path[-1] = by_row[-1].argmin()
    for y in range(height-2, -1, -1):
        path[y] = np.argmin(by_row[y] + penalty * abs(cols - path[y+1]))
    return path, np.arange(height)


@app.post('/trace/{key}')
def region_trace(key: str, region: Region):
    import cv2
    import numpy as np
    from pylogdigitizer.curve_tracing import trace_track

    if key not in files:
        raise HTTPException(404)
    x0,y0,x1,y1 = region.box
    with Image.open(files[key]) as scan:
        if not (0 <= x0 < x1 <= scan.width and 0 <= y0 < y1 <= scan.height):
            raise HTTPException(422,'Область выходит за скан.')
    width, height = x1-x0, y1-y0
    ratio = min(1, 640/width, 1800/height)
    size = (round(width*ratio),round(height*ratio))
    if min(size)<24 or width*height>24000000:
        raise HTTPException(422,'Выделите более компактный участок шириной и высотой от 24 пикселей.')
    if any(not (x0<=x<x1 and y0<=y<y1) for x,y in region.pins):
        raise HTTPException(422,'Опорная точка вне области.')
    with trace_lock:
        if region.model in {"rogii_ensemble", "rogii_directional_calibrated"}:
            from ensemble_trace import trace_region

            margin_x = round(96 / ratio)
            margin_y = round(256 / ratio)
            with image_lock:
                scan = source(key)
                context = (max(0, x0 - margin_x), max(0, y0 - margin_y),
                           min(scan.width, x1 + margin_x), min(scan.height, y1 + margin_y))
                crop = scan.crop(context)
            try:
                parts, color_used, method = trace_region(
                    crop, context, region.box, region.pins, ratio, region.use_color,
                    region.tracing == "continuous", select_ink_color,
                    calibrated=region.model == "rogii_directional_calibrated",
                )
            except (ImportError, OSError, RuntimeError) as error:
                logging.getLogger(__name__).exception("Could not run model %s", region.model)
                raise HTTPException(503, 'Ансамбль ROGII не загрузился. Проверьте журнал сервера.') from error
            if not parts:
                raise HTTPException(422, 'Ансамбль не нашёл штрих в области. Уточните рамку или опорные точки.')
            return {'color_used': color_used, 'parts': parts, 'method': method}
        with image_lock:
            crop = source(key).crop(region.box).resize(size,Image.Resampling.LANCZOS)
        gray = np.asarray(crop).min(axis=2)
        ink = cv2.adaptiveThreshold(gray,1,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,cv2.THRESH_BINARY_INV,23,10)
        if ink.sum()<12:
            raise HTTPException(422,'Штрих не обнаружен. Выберите другой участок.')
        sx,sy = size[0]/width,size[1]/height
        pins = [((y-y0)*sy,(x-x0)*sx) for x,y in region.pins]
        color_used = False
        if region.use_color and pins:
            color_ink, color_used = select_ink_color(crop, ink, pins)
        folder = {'kgs': 'native-model', 'rogii': 'rogii-roi', 'rogii_more': 'rogii-roi-more'}[region.model]
        weights = BASE.parent/'experiments/pylogdigitizer'/folder/'unet.pt'
        if not weights.is_file():
            raise HTTPException(503,'Файл весов выбранной модели отсутствует.')
        result = trace_track(ink, fy=1,fx=2,max_step=12,min_area=10,cost_mode='blend',
                             ml_model=str(weights),ml_weight=0.35,anchors_px=pins,
                             seg_weight=5.0 if region.tracing == 'continuous' else 3.0)
        if result['prob_map'] is None:
            raise HTTPException(503,'Модель U-Net не загрузилась.')
        xs, rows = result['x'], result['rows']
        if color_used:
            xs, rows = color_path(color_ink, result, pins, region.tracing == 'continuous')
        points = np.column_stack((xs/sx, rows/sy)).astype(np.float32)
        vertices = cv2.approxPolyDP(points,0.8/ratio,False).reshape(-1,2)
        return {'color_used': color_used, 'points':[[min(x1-1,x0+max(0,round(float(x)))),min(y1-1,y0+max(0,round(float(y))))] for x,y in vertices]}


class GridAlignment(BaseModel):
    left: int
    right: int
    anchors: list[tuple[float, float]]
    interval: float

@app.post('/grid-alignment/{key}')
def grid_alignment(key: str, data: GridAlignment):
    import numpy as np
    if key not in files:
        raise HTTPException(404)
    if len(data.anchors) < 2 or not (0 < data.interval < 10000):
        raise HTTPException(422, 'Нужны минимум две отметки и положительный шаг.')
    marks = sorted(data.anchors)
    if any(not np.isfinite(p) or not np.isfinite(v) for p,v in marks):
        raise HTTPException(422, 'Недопустимая отметка.')
    with image_lock:
        im=source(key)
        left=max(0,data.left);right=min(im.width,data.right)
        top=max(0,int(marks[0][0]));bottom=min(im.height,int(marks[-1][0])+1)
        if right-left<30 or bottom-top<20 or (right-left)*(bottom-top)>30000000:
            raise HTTPException(422, 'Уменьшите видимую ширину или диапазон отметок.')
        gray=np.asarray(im.crop((left,top,right,bottom)).convert('L'),dtype=np.float32)
    # Compare each row with its immediate neighbours to suppress paper shading.
    darkness=255-gray
    score=np.mean(darkness,axis=1)
    import cv2
    baseline=cv2.GaussianBlur(score.reshape(-1,1),(1,0),3).ravel()
    strength=score-baseline
    proposals=[]
    for (p0,v0),(p1,v1) in zip(marks,marks[1:]):
        if p1<=p0 or v1<=v0:
            raise HTTPException(422, 'Глубина должна возрастать сверху вниз.')
        count=int(np.floor((v1-v0)/data.interval))
        if count>500:
            raise HTTPException(422, 'Увеличьте шаг сетки.')
        spacing=(p1-p0)*data.interval/(v1-v0)
        if spacing<5:
            raise HTTPException(422, 'Шаг слишком мал для разрешения скана.')
        radius=max(2,min(18,int(spacing*.22)))
        for j in range(1,count+1):
            value=v0+j*data.interval
            if value>=v1-1e-8: break
            expected=p0+(p1-p0)*(value-v0)/(v1-v0)
            lo=max(0,int(expected-radius)-top);hi=min(len(strength),int(expected+radius+1)-top)
            if hi<=lo: continue
            idx=lo+int(np.argmax(strength[lo:hi]))
            if strength[idx]<1.5: continue
            proposals.append([idx+top,round(value,8)])
    return {'points':proposals}

def fit_alignment_angle(points, direction):
    """Orthogonal least squares through every anchor, independent of click order."""
    import math
    if not 2 <= len(points) <= 128 or any(not math.isfinite(v) for p in points for v in p):
        raise HTTPException(422,'Выберите от 2 до 128 корректных точек одной линии сетки.')
    xs,ys=zip(*points)
    if math.hypot(max(xs)-min(xs),max(ys)-min(ys)) < 20:
        raise HTTPException(422,'Разнесите точки минимум на 20 пикселей исходного скана.')
    cx,cy=sum(xs)/len(xs),sum(ys)/len(ys)
    xx=sum((x-cx)**2 for x in xs);yy=sum((y-cy)**2 for y in ys)
    xy=sum((x-cx)*(y-cy) for x,y in points)
    theta=math.degrees(.5*math.atan2(2*xy,xx-yy))
    angle=((theta-(0 if direction=='horizontal' else 90)+90)%180)-90
    if abs(angle)>20:
        raise HTTPException(422,'Наклон больше 20°. Проверьте выбранное направление линии.')
    return angle

def straighten_grid(im, points, direction):
    """Translate scan rows (or columns) onto the mean anchor coordinate."""
    import math
    import numpy as np
    vertical = direction == 'vertical'
    coords = sorted((y,x) if vertical else (x,y) for x,y in points)
    along, across = np.asarray(coords).T
    if np.any(np.diff(along)<=0) or along[-1]-along[0]<20:
        raise HTTPException(422,'Разнесите отметки вдоль линии: нужны разные координаты и интервал от 20 px.')
    target = across.mean()
    shifts = target-across
    pad = math.ceil(max(0,-shifts.min()))
    src = im if vertical else im.transpose(Image.Transpose.TRANSPOSE)
    w,h = src.size
    width = w+pad+math.ceil(max(0,shifts.max()))
    def offset(t):
        return float(np.interp(t,along,shifts))+pad
    def transform(x,y):
        return [x+offset(y),y] if vertical else [x,y+offset(x)]
    # Pillow uses pixel edges for mesh coordinates; our marks are pixel centres.
    edges = sorted({0,h,*(min(h,math.ceil(t+.5)) for t in along)})
    mesh = []
    for top,bottom in zip(edges,edges[1:]):
        mid=(top+bottom)/2-.5
        j=np.searchsorted(along,mid)
        slope=(shifts[j]-shifts[j-1])/(along[j]-along[j-1]) if 0<j<len(along) else 0
        a=offset(mid)+(top-.5-mid)*slope
        b=a+(bottom-top)*slope
        mesh.append(((0,top,width,bottom),(-a,top,-b,bottom,width-b,bottom,width-a,top)))
    out=src.transform((width,h),Image.Transform.MESH,mesh,Image.Resampling.BICUBIC,fillcolor='white')
    return (out if vertical else out.transpose(Image.Transpose.TRANSPOSE)),transform,along.tolist()


def warp_part(part, transform, knots, axis):
    import bisect
    result=[]
    for i,point in enumerate(part):
        x,y=point[:2]
        if i and knots:
            a,b=part[i-1],part[i]
            t0,t1=a[axis],b[axis]
            lo,hi=sorted((t0,t1))
            inside=knots[bisect.bisect_right(knots,lo):bisect.bisect_left(knots,hi)]
            for t in (inside if t1>=t0 else reversed(inside)):
                f=(t-t0)/(t1-t0)
                result.append(transform(a[0]+f*(x-a[0]),a[1]+f*(y-a[1]))+(a if f<.5 else b)[2:])
        result.append(transform(x,y)+point[2:])
    return result


class Rectification(BaseModel):
    points: list[tuple[float,float]] = Field(min_length=2,max_length=128)
    direction: Literal['horizontal','vertical']
    revision: int

@app.post('/rectify/{key}')
def rectify(key:str, data:Rectification, req:Request):
    import math, copy, uuid
    if req.headers.get('origin') not in {'http://localhost:8784','http://127.0.0.1:8784'}:
        raise HTTPException(403)
    if key not in files: raise HTTPException(404)
    local=len(data.points)>=3
    angle=0 if local else fit_alignment_angle(data.points,data.direction)
    with save_lock:
        _,saved=project(key)
        if saved['revision']!=data.revision: raise HTTPException(409,'Данные изменились в другой вкладке.')
        drawing=copy.deepcopy(saved['drawing'])
        with image_lock:
            im=source(key)
            w,h=im.size
            if any(not (0<=x<w and 0<=y<h) for x,y in data.points):
                raise HTTPException(422,'Точки должны находиться внутри скана.')
            knots=[]
            if local:
                rotated,transform,knots=straighten_grid(im,data.points,data.direction)
            else:
                rotated=im.rotate(angle,resample=Image.Resampling.BICUBIC,expand=True,fillcolor='white')
                cosine,sine=math.cos(math.radians(angle)),math.sin(math.radians(angle))
                def transform(x,y):
                    return [cosine*(x-w/2)+sine*(y-h/2)+nw/2,
                            -sine*(x-w/2)+cosine*(y-h/2)+nh/2]
            nw,nh=rotated.size
            new_id=uuid.uuid4().hex[:20]
            path=RECTIFIED/(new_id+'.png')
            temp=RECTIFIED/(new_id+'.tmp')
            rotated.save(temp,format='PNG')
            os.replace(temp,path)
        if drawing:
            for curve in drawing.get('curves',[]):
                curve['parts']=[warp_part(part,transform,knots,int(data.direction=='vertical')) for part in curve.get('parts',[])]
                if curve.get('scaleBands'):
                    curve['scaleBands']=[[transform(w/2,y)[1] for y in pair] for pair in curve['scaleBands']]
                if curve.get('scaleGain'):
                    curve['scaleGain']=[[transform(w/2,y)[1],gain] for y,gain in curve['scaleGain']]
                if curve.get('depthTies'):
                    curve['depthTies']=[[transform(w/2,y)[1],transform(w/2,row)[1]] for y,row in curve['depthTies']]
                if curve.get('scaleZeroPx'):
                    curve['scaleZeroPx']=[[transform(w/2,y)[1],transform(w/2+dx,y)[0]-transform(w/2,y)[0]]
                                          for y,dx in curve['scaleZeroPx']]
                for entry in curve.get('pointLog',[]):
                    if 'point' in entry:entry['point']=transform(*entry['point'])
                for key_axis in (k for k in curve if k=='x' or re.fullmatch(r'x[1-9]\d*',k)):
                    if curve.get(key_axis):
                        curve[key_axis]=[[transform(x,h/2)[0],value] for x,value in curve[key_axis]]
            if drawing.get('y'):
                drawing['y']=[[transform(w/2,y)[1],value] for y,value in drawing['y']]
        original=next(item for item in catalog if item['id']==key)
        meta={'id':new_id,'well':original['well'],'name':original['name']+' · выровнен',
              'w':nw,'h':nh,'source_id':key,'rotation_degrees':angle,'alignment_method':'piecewise_shift' if local else 'rotation','alignment_points':data.points,'alignment_direction':data.direction}
        try:
            (STATE/(new_id+'.json')).write_text(json.dumps({'revision':0,'drawing':drawing},ensure_ascii=False))
            (RECTIFIED/(new_id+'.json')).write_text(json.dumps(meta,ensure_ascii=False))
        except Exception:
            path.unlink(missing_ok=True)
            (STATE/(new_id+'.json')).unlink(missing_ok=True)
            raise
        files[new_id]=path;catalog.append(meta)
    return meta



Interpolation = Literal['none', 'linear', 'pchip']

class CurveExport(BaseModel):
    interpolation: Interpolation | None = None
    drawing: dict
    curve_index: int
    step: float = 0.1
    format: Literal['las','xlsx']

import math, re
import numpy as np

def convert(axis,p,log=False):
    if len(axis)<2:return None
    a=sorted(axis)
    i=max(0,min(len(a)-2,int(np.searchsorted([v[0] for v in a],p,side='right'))-1))
    p0,v0=a[i];p1,v1=a[i+1]
    if p0==p1 or (log and (v0<=0 or v1<=0)):raise HTTPException(422,'Проверьте отметки шкалы.')
    t=(p-p0)/(p1-p0)
    return float(v0*math.exp(math.log(v1/v0)*t) if log else v0+(v1-v0)*t)

def depth_row(curve,y):
    # The ink stays at its original scan row. Calibrate only the measurement depth.
    ties=curve.get('depthTies')
    return convert(ties,y) if ties and ties[0][0]<y<ties[-1][0] else y

def point_value(curve,point):
    x,y=point[:2]
    # Signed horizontal offset of the scale relative to the reference axis, in scan pixels.
    shift=curve.get('scaleZeroPx')
    if shift and shift[0][0]<=y<=shift[-1][0]:
        x-=convert(shift,y)
    tag=point[2] if len(point)>2 else None
    if isinstance(tag,int) and tag>1:
        return convert(curve.get(f'x{tag}') or [],x,curve.get(f'kind{tag}')=='log')
    value=scaled_reading(curve.get('x') or [],x,y,curve.get('kind')=='log',[] if tag else curve.get('scaleBands',[]))
    gains=curve.get('scaleGain')
    if value is not None and gains and gains[0][0]<=y<=gains[-1][0]:
        value*=convert(gains,y)
    return value

def scaled_reading(axis,x,y,log,bands):
    value=convert(axis,x,log)
    return value*5 if value is not None and any(a<=y<b for a,b in bands) else value

def sample_curve(parts,depth_axis,value_axis,log,step,interpolation="linear",bands=None,curve=None):
    if curve and (bands or curve.get('depthTies') or curve.get('scaleZeroPx') or curve.get('scaleGain') or any(len(p)>2 and isinstance(p[2],int) and p[2]>1 for part in parts for p in part)):
        parts=[[(point_value(curve,p),depth_row(curve,p[1])) for p in part] for part in parts]
        if any(v is None for part in parts for v,_ in part):
            raise HTTPException(422,'Задайте минимум две отметки для каждой используемой шкалы.')
        value_axis,log,bands=[[0,0],[1,1]],False,None
    else:
        parts=[[p[:2] for p in part] for part in parts]
    if len(depth_axis)<2 or len(value_axis)<2:
        raise HTTPException(422,'Для LAS задайте минимум две отметки глубины и значения.')
    if not math.isfinite(step) or step<=0:
        raise HTTPException(422,'Шаг LAS должен быть положительным.')
    if bands:
        parts=[[(scaled_reading(value_axis,x,y,log,bands),y) for x,y in part] for part in parts]
        value_axis,log=[[0,0],[1,1]],False
    segments=[]
    for part in parts:
        points=[(convert(depth_axis,y),x) for x,y in part]
        if not points:continue
        if len(points)==1:
            if interpolation=="none":segments.append(points)
            continue
        differences=np.diff([p[0] for p in points])
        if not (np.all(differences>0) or np.all(differences<0)):
            raise HTTPException(422,'В участке глубина точек должна строго возрастать или убывать. Проверьте кривую.')
        if differences[0]<0:points.reverse()
        segments.append(points)
    if not segments: raise HTTPException(422,'Для LAS нужен участок как минимум из двух точек.')
    segments.sort(key=lambda part:part[0][0])
    if any(a[-1][0]>=b[0][0] for a,b in zip(segments,segments[1:])):
        raise HTTPException(422,'Участки перекрываются по глубине. Исправьте их перед экспортом LAS.')
    if interpolation=="none":
        pts=[(z,convert(value_axis,x,log)) for segment in segments for z,x in segment]
        return np.asarray(pts,dtype=float).T
    start=math.ceil(segments[0][0][0]/step-1e-8)*step
    end=segments[-1][-1][0]
    count=int(math.floor((end-start)/step+1e-8))+1
    if count<=0 or count>1000000:raise HTTPException(422,'Измените шаг LAS: слишком мало или слишком много отсчётов.')
    depths=start+np.arange(count)*step
    values=np.full(count,np.nan)
    for part in segments:
        arr=np.asarray(part,dtype=float)
        selected=(depths>=arr[0,0]-1e-9)&(depths<=arr[-1,0]+1e-9)
        inverse=sorted((value,pixel) for pixel,value in depth_axis)
        rows=np.array([convert(inverse,float(depth)) for depth in depths[selected]])
        source_rows=np.array([convert(inverse,float(depth)) for depth in arr[:,0]])
        order=np.argsort(source_rows)
        if interpolation == 'pchip':
            from scipy.interpolate import PchipInterpolator
            pixels = PchipInterpolator(source_rows[order], arr[order,1])(rows)
        else:
            pixels = np.interp(rows,source_rows[order],arr[order,1])
        values[selected]=[convert(value_axis,float(x),log) for x in pixels]
    return depths,values

def export_grid(ranges, step, method, limit):
    if method == 'none':
        grid = np.unique(np.concatenate(ranges))
        if len(grid) <= limit:
            return grid
    else:
        first = min(round(r[0]/step) for r in ranges)
        last = max(round(r[-1]/step) for r in ranges)
        if last-first+1 <= limit:
            return np.arange(first,last+1)*step
    raise HTTPException(422, 'Слишком много отсчётов для экспорта.')


def align_values(grid, depths, values, step, method):
    column = np.full(len(grid), np.nan)
    if len(depths):
        if method == 'none':
            column[np.searchsorted(grid, depths)] = values
        else:
            start = round((depths[0]-grid[0])/step)
            column[start:start+len(values)] = values
    return column


def sample_sheet(wb, columns):
    from openpyxl.cell import WriteOnlyCell
    ws = wb.create_sheet('Отсчёты')
    ws.freeze_panes = 'B2'
    header = []
    for name in ['Глубина, м', *columns]:
        cell = WriteOnlyCell(ws, value=name)
        cell.data_type = 's'
        header.append(cell)
    ws.append(header)
    return ws


@app.post('/export/{key}')
def export_curve(key: str, data: CurveExport, req: Request):
    if req.headers.get('origin') not in {'http://localhost:8784','http://127.0.0.1:8784'}:
        raise HTTPException(403)
    if key not in files: raise HTTPException(404)
    curves=data.drawing.get('curves',[])
    if not 0<=data.curve_index<len(curves): raise HTTPException(422,'Выберите кривую.')
    curve=curves[data.curve_index]
    parts=[part for part in curve.get('parts',[]) if part]
    if not parts: raise HTTPException(422,'В выбранной кривой нет точек.')
    depth_axis=data.drawing.get('y') or []
    value_axis=curve.get('x') or []
    name=str(curve.get('name') or 'CURVE')
    unit=str(curve.get('unit') or '')
    log=curve.get('kind')=='log'
    safe=lambda text: re.sub(r'[\r\n:]',' ',text)
    well=next(item['well'] for item in catalog if item['id']==key)
    if data.format=='xlsx':
        from openpyxl import Workbook
        wb=Workbook();ws=wb.active;ws.title='Кривая'
        ws.append(['Скважина','Кривая','Участок','Точка','X, пикс.','Y, пикс.','Глубина, м','Значение','Единица'])
        for segment,part in enumerate(parts,1):
            for point,p in enumerate(part,1):
                x,y=p[:2]
                ws.append([well,name,segment,point,x,y,convert(depth_axis,y),point_value(curve,p),unit])
                for cell in (ws.cell(ws.max_row,1),ws.cell(ws.max_row,2),ws.cell(ws.max_row,9)):
                    cell.data_type='s'
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for column,width in {'A':24,'B':22,'C':12,'D':12,'E':16,'F':16,'G':18,'H':18,'I':18}.items():
            ws.column_dimensions[column].width=width
        if data.interpolation in ('linear','pchip'):
            sampled = sample_sheet(wb, [f'{name} ({unit})' if unit else name])
            try:
                depths, values = sample_curve(parts,depth_axis,value_axis,log,data.step,data.interpolation,curve.get("scaleBands"),curve)
            except HTTPException as exc:
                sampled.append([exc.detail])
            else:
                for z, v in zip(depths, values):
                    sampled.append([float(z), float(v) if np.isfinite(v) else None])
        buf=io.BytesIO();wb.save(buf)
        return Response(buf.getvalue(),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    depths,values=sample_curve(parts,depth_axis,value_axis,log,data.step,data.interpolation or "linear",curve.get("scaleBands"),curve)
    import lasio
    las=lasio.LASFile()
    las.well.WELL.value=safe(well)
    las.append_curve('DEPT',depths,unit='M',descr='Depth')
    mnemonic=re.sub(r'[^A-Za-z0-9_]+','_',name).strip('_') or 'CURVE'
    if mnemonic.upper() in ('DEPT','DEPTH'): mnemonic='CURVE'
    las.append_curve(mnemonic,values,unit=safe(unit),descr='Digitized curve')
    las.well.STRT.value=float(depths[0]);las.well.STOP.value=float(depths[-1]);las.well.STEP.value=data.step
    output=io.StringIO();las.write(output,version=2.0,STEP=0 if data.interpolation=="none" else data.step,fmt="%.17g" if data.interpolation=="none" else "%.10g")
    return Response(output.getvalue().encode('utf-8'),media_type='application/octet-stream')

@app.get('/curve-interpolation.js')
def curve_interpolation_script():
    return FileResponse(BASE / 'curve-interpolation.js', media_type='text/javascript', headers={'Cache-Control':'no-cache'})


@app.get('/review-plot.js')
def review_plot_script():
    return FileResponse(BASE / 'review-plot.js', media_type='text/javascript')


class ReviewLas(BaseModel):
    interpolation: Interpolation = "linear"
    revision: int
    indices: list[int]
    step: float = Field(gt=0)


@app.post('/review-las/{key}')
def review_las(key: str, data: ReviewLas):
    import lasio
    saved = project(key)[1]
    if saved['revision'] != data.revision:
        raise HTTPException(409, 'Разметка изменилась. Обновите страницу перед экспортом.')
    drawing = saved['drawing'] or {}
    curves = drawing.get('curves', [])
    if not data.indices or len(set(data.indices)) != len(data.indices) or any(i < 0 or i >= len(curves) for i in data.indices):
        raise HTTPException(422, 'Выберите кривые для LAS.')
    columns = []
    for i in data.indices:
        c = curves[i]
        try:
            depths, values = sample_curve(c.get('parts') or [], drawing.get('y') or [],
                                          c.get('x') or [], c.get('kind') == 'log', data.step, data.interpolation,c.get('scaleBands'),c)
        except HTTPException as error:
            raise HTTPException(422, f'{c["name"]} — {error.detail}') from error
        columns.append((i, c, depths, values))
    grid = export_grid([col[2] for col in columns], data.step, data.interpolation, 5_000_000//len(columns))
    las = lasio.LASFile()
    las.well.WELL.value = next(s['well'] for s in catalog if s['id'] == key)
    las.append_curve('DEPT', grid, unit='M', descr='Depth')
    for i, c, depths, values in columns:
        data_column = align_values(grid, depths, values, data.step, data.interpolation)
        name = re.sub(r'[\r\n:]',' ', c['name'])
        mnemonic = re.sub(r'[^\w]+','_',name).strip('_').upper() or 'CURVE'
        if mnemonic in las.keys():
            mnemonic += f'_{i+1}'
        while mnemonic in las.keys():
            mnemonic += '_'
        las.append_curve(mnemonic, data_column, unit=re.sub(r'[\r\n:]',' ',c.get('unit') or ''), descr=name)
    out = io.StringIO()
    las.write(out,version=2.0,STEP=0 if data.interpolation=='none' else data.step,fmt='%.17g' if data.interpolation=='none' else '%.10g')
    return Response(out.getvalue().encode('utf-8'),media_type='application/octet-stream')


@app.get('/export-center')
def export_center():
    return FileResponse(BASE / 'export-center.html', headers={'Cache-Control':'no-cache'})


def selected_wells(sheets, names):
    unknown=set(names)-{sheet['well'] for sheet in sheets}
    if unknown:
        raise HTTPException(404,'Скважина не найдена: '+', '.join(sorted(unknown)))
    return [sheet for sheet in sheets if sheet['well'] in names]


@app.get('/export-check')
def export_check(req: Request):
    names=req.query_params.getlist('well')
    if not names:
        raise HTTPException(422,'Выберите скважины.')
    result=[]
    sheets=selected_wells(list_scans(review=True),names)
    if req.query_params.getlist('sheet'):sheets=ordered_selection(sheets,req.query_params.getlist('sheet'))
    for sheet in sheets:
        curves=(project(sheet['id'])[1]['drawing'] or {}).get('curves',[])
        issues=[]
        if sheet['depth_issue']:
            issues.append('Шкала глубины: '+sheet['depth_issue'])
        if not sheet['marked_curves']:
            issues.append('Нет размеченных кривых.')
        for i,c in enumerate(curves):
            notes=[]
            parts=[part for part in c.get('parts',[]) if part]
            if not parts:
                notes.append('нет точек')
            else:
                if i<len(sheet['curve_issues']) and sheet['curve_issues'][i]:
                    notes.append(sheet['curve_issues'][i])
                if not (c.get('unit') or '').strip():
                    notes.append('не указана единица измерения')
                ranges=[]
                for part in parts:
                    ys=[point[1] for point in part]
                    if len(ys)==1:
                        notes.append('участок из одной точки')
                    elif not (all(a<b for a,b in zip(ys,ys[1:])) or all(a>b for a,b in zip(ys,ys[1:]))):
                        notes.append('повтор или обратный ход глубины')
                    ranges.append((min(ys),max(ys)))
                ranges.sort()
                if any(a[1]>=b[0] for a,b in zip(ranges,ranges[1:])):
                    notes.append('участки перекрываются по глубине')
            if notes:
                issues.append((c.get('name') or f'Кривая {i+1}')+' — '+', '.join(dict.fromkeys(notes)))
        result.append(dict(id=sheet['id'],well=sheet['well'],name=sheet['name'],issues=issues))
    return result


def ordered_selection(sheets, ids):
    by_id={sheet['id']:sheet for sheet in sheets}
    if len(set(ids))!=len(ids) or any(key not in by_id for key in ids):
        raise HTTPException(422,'Проверьте список планшетов и обновите каталог.')
    return [by_id[key] for key in ids]


def stitch_channels(sequence,step,method):
    channels={}
    report=[]
    for sheet in sequence:
        report.append(sheet['name']+' ['+sheet['id']+']')
        drawing=project(sheet['id'])[1]['drawing'] or {}
        occurrences={}
        for c in drawing.get('curves',[]):
            name=c.get('name') or 'Кривая'
            unit=(c.get('unit') or '').strip()
            key=(name.strip().casefold(),unit)
            occurrences[key]=occurrences.get(key,0)+1
            try:
                depths,values=sample_curve(c.get('parts',[]),drawing.get('y') or [],c.get('x') or [],c.get('kind')=='log',step,method,c.get('scaleBands'),c)
            except (HTTPException,ArithmeticError,ValueError) as e:
                report.append('  '+name+' — пропущена: '+str(getattr(e,'detail',e)))
                continue
            if not len(depths):continue
            label=(name,unit,occurrences[key])
            channels.setdefault((*key,occurrences[key]),(label,[]))[1].append((sheet['id'],depths,values))
    return channels,report

def stitch_grid(channels,step,method):
    return export_grid([z for _,parts in channels.values() for _,z,_ in parts],step,method,min(1000000,5000000//len(channels)))


def stitch_column(parts,grid,step,method,watch=()):
    merged=np.full(len(grid),np.nan)
    sources={}
    for key,depths,values in parts:
        column=align_values(grid,depths,values,step,method)
        valid=np.isfinite(column)
        merged[valid]=column[valid]
        if key in watch:sources[key]=column
    return merged,sources


@app.get('/stitch-preview')
def stitch_preview(req: Request,left:str,right:str,step:float=0.1,interpolation:Interpolation='linear'):
    if not math.isfinite(step) or step<=0:raise HTTPException(422,'Проверьте шаг глубины.')
    sheets=ordered_selection(list_scans(),req.query_params.getlist('sheet'))
    ids=[s['id'] for s in sheets]
    if left==right or left not in ids or right not in ids or len({s['well'] for s in sheets})!=1:
        raise HTTPException(422,'Выберите два планшета одной скважины.')
    channels,report=stitch_channels(sheets,step,interpolation)
    result=[]
    if channels:
        grid=stitch_grid(channels,step,interpolation)
        for (name,unit,n),parts in channels.values():
            if not {left,right}<={key for key,_,_ in parts}:continue
            merged,sources=stitch_column(parts,grid,step,interpolation,(left,right))
            a,b=sources[left],sources[right]
            ai,bi=np.flatnonzero(np.isfinite(a)),np.flatnonzero(np.isfinite(b))
            if not len(ai) or not len(bi):continue
            lo,hi=max(ai[0],bi[0]),min(ai[-1],bi[-1])
            if lo>hi:continue
            # Include adjoining samples so the transition at each edge is visible.
            start,end=max(0,lo-4),min(len(grid)-1,hi+4)
            idx=np.unique(np.r_[np.linspace(start,end,min(1200,end-start+1),dtype=int),lo,hi])
            rows=[[float(grid[i]),*[float(c[i]) if np.isfinite(c[i]) else None for c in (a,b,merged)]] for i in idx]
            result.append(dict(name=name if n==1 else f'{name} ({n})',unit=unit,rows=rows,
                               interval=[float(grid[lo]),float(grid[hi])],total=int(end-start+1),
                               common=int(np.count_nonzero(np.isfinite(a[lo:hi+1])&np.isfinite(b[lo:hi+1])))))
    return dict(channels=result,issues=[line for line in report if '— пропущена:' in line])


def stitched_export(sheets,step,method):
    import zipfile
    import lasio
    from openpyxl import Workbook
    wells={}
    for sheet in sheets:
        wells.setdefault(sheet['well'],[]).append(sheet)
    archive=io.BytesIO()
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as out:
        for well,sequence in wells.items():
            channels,report=stitch_channels(sequence,step,method)
            folder=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',well).strip('. ') or 'Скважина'
            if channels:
                grid=stitch_grid(channels,step,method)
                las=lasio.LASFile();las.well.WELL.value=well
                las.append_curve('DEPT',grid,unit='M')
                columns=[grid];headers=['Глубина, м']
                for i,((name,unit,number),parts) in enumerate(channels.values(),1):
                    merged,_=stitch_column(parts,grid,step,method)
                    label=name if number==1 else f'{name} ({number})'
                    base=re.sub(r'[^A-Za-z0-9_]+','_',label).strip('_').upper() or f'CURVE_{i}'
                    mnemonic=base
                    while mnemonic in las.keys():mnemonic+='_'
                    las.append_curve(mnemonic,merged,unit=re.sub(r'[\r\n:]',' ',unit),descr=re.sub(r'[\r\n:]',' ',label))
                    columns.append(merged);headers.append(label+(f' ({unit})' if unit else ''))
                text=io.StringIO();las.write(text,version=2.0,STEP=0 if method=='none' else step,fmt='%.17g')
                out.writestr(folder+'/Сборка.las',text.getvalue())
                wb=Workbook(write_only=True);ws=wb.create_sheet('Сборка');ws.append(headers)
                for row in zip(*columns):ws.append([float(v) if np.isfinite(v) else None for v in row])
                buf=io.BytesIO();wb.save(buf);out.writestr(folder+'/Сборка.xlsx',buf.getvalue())
            else:report.append('Нет кривых для экспорта.')
            out.writestr(folder+'/Планшеты и замечания.txt','\n'.join(report))
    return Response(archive.getvalue(),media_type='application/zip')


@app.post('/batch-export')
def batch_export(req: Request, step: float = 0.1, well_name: str | None = None, interpolation: Interpolation | None = None):
    import zipfile
    import lasio
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    if req.headers.get('origin') not in {'http://localhost:8784','http://127.0.0.1:8784'}:
        raise HTTPException(403)
    if not math.isfinite(step) or step <= 0:
        raise HTTPException(422, 'Укажите положительный шаг LAS.')
    report = []
    sheets = list_scans()
    requested=req.query_params.getlist('well')
    if requested:
        sheets=selected_wells(sheets,requested)
    if well_name is not None:
        sheets = [sheet for sheet in sheets if sheet['well'] == well_name]
        if not sheets:
            raise HTTPException(404, 'Скважина не найдена.')
    if req.query_params.get('layout')=='stitched':
        ids=req.query_params.getlist('sheet')
        if not ids:raise HTTPException(422,'Добавьте планшеты в сборку.')
        return stitched_export(ordered_selection(sheets,ids),step,interpolation or 'linear')
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as zipout:
        for sheet in sheets:
            drawing = project(sheet['id'])[1]['drawing'] or {}
            curves = drawing.get('curves', [])
            well, name = sheet['well'], sheet['name']
            clean = lambda v: re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', v).strip('. ') or '_'
            path = f"{clean(well)}/{clean(name)} [{sheet['id']}]"
            wb = Workbook(write_only=True)
            ws = wb.create_sheet('Точки')
            ws.freeze_panes = 'A2'
            ws.append(['№ кривой','Кривая','Единица','Участок','Точка','X, пикс.','Y, пикс.','Глубина, м','Значение'])
            columns = []
            used = {'DEPT','DEPTH'}
            depth_axis = drawing.get('y') or []
            for number, curve in enumerate(curves, 1):
                title = str(curve.get('name') or f'Кривая {number}')
                unit = str(curve.get('unit') or '')
                parts = [part for part in curve.get('parts', []) if part]
                axis = curve.get('x') or []
                log = curve.get('kind') == 'log'
                def optional_value(axis, pixel, log=False, bands=(), row=0):
                    try:
                        return scaled_reading(axis,pixel,row,log,bands)
                    except (HTTPException, ArithmeticError, ValueError):
                        return None
                for j, part in enumerate(parts, 1):
                    for i,p in enumerate(part, 1):
                        x,y=p[:2]
                        labels = [WriteOnlyCell(ws,value=v) for v in (title,unit)]
                        for cell in labels:
                            cell.data_type = 's'
                        try:
                            value=point_value(curve,p)
                        except (HTTPException, ArithmeticError, ValueError):
                            value=None
                        ws.append([number,*labels,j,i,x,y,optional_value(depth_axis,depth_row(curve,y)),value])
                base = re.sub(r'[^A-Za-z0-9_]+','_',title).strip('_').upper() or f'CURVE_{number}'
                mnemonic = base
                suffix = 1
                while mnemonic in used:
                    suffix += 1
                    mnemonic = f'{base}_{suffix}'
                used.add(mnemonic)
                try:
                    depths, values = sample_curve(parts,depth_axis,axis,log,step,interpolation or "linear",curve.get("scaleBands"),curve)
                except (HTTPException, ArithmeticError, ValueError) as exc:
                    depths = values = np.array([])
                    report.append(f'{path} / {title} ({mnemonic}): {getattr(exc,"detail",str(exc))}')
                columns.append((mnemonic, title, unit, depths, values))
            ranges = [c[3] for c in columns if len(c[3])]
            grid = None
            if ranges:
                try:
                    grid = export_grid(ranges, step, interpolation, 1_000_000)
                except HTTPException as exc:
                    report.append(f'{path} — {exc.detail}')
            else:
                report.append(path+' — LAS отсутствует: нет кривых с доступными отсчётами.')
            if grid is not None:
                las = lasio.LASFile()
                las.well.WELL.value = well
                las.append_curve('DEPT',grid,unit='M',descr='Depth')
                for mnemonic,title,unit,depths,values in columns:
                    merged = align_values(grid, depths, values, step, interpolation)
                    las.append_curve(mnemonic,merged,unit=re.sub(r'[\r\n:]',' ',unit),descr=re.sub(r'[\r\n:]',' ',title))
                if interpolation in ('linear','pchip'):
                    sampled = sample_sheet(wb, [f'{t} ({u})' if u else t for _,t,u,_,_ in columns])
                    for row in zip(*(c.data for c in las.curves)):
                        sampled.append([float(v) if np.isfinite(v) else None for v in row])
                out = io.StringIO()
                las.write(out,version=2.0,STEP=0 if interpolation=='none' else step,
                          fmt='%.17g' if interpolation=='none' else '%.10g')
                zipout.writestr(path+'.las',out.getvalue())
            book = io.BytesIO()
            wb.save(book)
            zipout.writestr(path+'.xlsx', book.getvalue())
        if report:
            zipout.writestr('Отчёт.txt','\n'.join(report))
    return Response(archive.getvalue(),media_type='application/zip')

class ContinuationRequest(BaseModel):
    revision: int
    curve_index: int = Field(ge=0)
    length: int = Field(ge=20, le=10000)


@app.post('/continue-curve/{key}')
def continue_curve(key: str, data: ContinuationRequest):
    from continuation import predict
    saved = project(key)[1]
    if saved['revision'] != data.revision:
        raise HTTPException(409, 'Разметка изменилась. Обновите лист.')
    curves = (saved['drawing'] or {}).get('curves', [])
    if data.curve_index >= len(curves):
        raise HTTPException(422, 'Выберите сохранённую кривую.')
    with trace_lock:
        with image_lock:
            scan = source(key)
        try:
            points = predict(scan, [[p[:2] for p in part] for part in curves[data.curve_index]['parts']], data.length)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    return {'points': points}


from well_review import register as register_well_review
register_well_review(app, BASE, list_scans, load, files)

if __name__=='__main__':uvicorn.run(app,host='127.0.0.1',port=8784)
