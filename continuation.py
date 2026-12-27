"""Learn the ink of one annotated curve and follow it below its last point."""
import cv2
import numpy as np


def references(parts):
    rows = {}
    for part in parts:
        if not part:
            continue
        points = np.asarray(part, dtype=float)
        if points.ndim != 2 or points.shape[1] != 2 or not np.isfinite(points).all():
            raise ValueError('Есть некорректные координаты разметки.')
        points = points[np.argsort(points[:, 1], kind='stable')]
        x, y = points.T
        depths = np.arange(np.ceil(y[0]), np.floor(y[-1])+1, dtype=int)
        rows.update(zip(depths, np.interp(depths, y, x)))
    if len(rows) < 40:
        raise ValueError('Нужен размеченный участок хотя бы на 40 строк скана.')
    return rows


def ink_codes(tile):
    # Difference from locally estimated paper, in each RGB channel.
    paper = cv2.dilate(tile, np.ones((9, 9), np.uint8))
    contrast = cv2.subtract(paper, tile)
    bins = (contrast.astype(np.int32) // 8)
    return (bins[:,:,0]*32 + bins[:,:,1])*32 + bins[:,:,2], contrast.max(axis=2)


def fit(scan, rows):
    rng = np.random.default_rng(315)
    pos, neg = [], []
    depths = sorted(rows)
    for y in np.asarray(depths)[np.linspace(0,len(depths)-1,min(900,len(depths)),dtype=int)]:
        x = int(round(rows[y]))
        left, top = max(0,x-50), max(0,y-5)
        tile = np.asarray(scan.crop((left,top,min(scan.width,x+51),min(scan.height,y+6))))
        codes, strength = ink_codes(tile)
        row = codes[y-top]
        cols = np.arange(len(row))
        near = cols[abs(cols-(x-left))<=2]
        best = near[strength[y-top,near].argmax()]
        if strength[y-top,best]<10:
            continue
        pos.append(row[best])
        others = cols[abs(cols-(x-left))>=8]
        if len(others):
            neg.extend(row[rng.choice(others,10)])
    if len(pos)<24 or not neg:
        raise ValueError('Вдоль разметки мало различимых штрихов. Проверьте положение точек.')
    from scipy.ndimage import gaussian_filter
    def density(codes):
        counts=np.bincount(codes,minlength=32768).reshape(32,32,32)
        smooth=gaussian_filter(counts.astype('float32'),sigma=1.25,mode='reflect')
        return smooth.ravel()/len(codes)
    signal, background=density(pos), density(neg)
    # Unseen colours default to weak evidence even when negatives are sparse.
    return (signal+.000001)/(signal+background+.00002)


def predict(scan, parts, length):
    rows=references(parts)
    last=max((p for part in parts for p in part),key=lambda p:p[1])
    x0,y0=np.rint(last).astype(int)
    if not (0<=x0<scan.width and 0<=y0<scan.height):
        raise ValueError('Последняя точка находится за пределами скана. Для продолжения нужна конечная точка на изображении.')
    rows={y:x for y,x in rows.items() if 0<=y<scan.height and 0<=round(x)<scan.width}
    if len(rows)<40:
        raise ValueError('Для обучения нужны минимум 40 размеченных строк внутри скана.')
    end=min(scan.height-1,y0+length)
    if end-y0<2:
        raise ValueError('Кривая уже дошла до нижнего края листа.')
    xs=np.asarray(list(rows.values()))
    pad=max(100,int(np.ptp(xs)*.7))
    left=max(0,int(xs.min())-pad)
    right=min(scan.width,int(xs.max())+pad+1)
    if (right-left)*(end-y0+1)>18_000_000:
        raise ValueError('Уменьшите длину продолжения для этого широкого листа.')
    lut=fit(scan,rows)
    probs=np.empty((end-y0+1,right-left),np.float32)
    for i in range(0,len(probs),256):
        j=min(i+256,len(probs))
        top=max(0,y0+i-4)
        tile=np.asarray(scan.crop((left,top,right,min(scan.height,y0+j+4))))
        codes,_=ink_codes(tile)
        probs[i:j]=lut[codes[y0+i-top:y0+j-top]]
    cost=-np.log(probs)
    cols=np.arange(right-left)
    # A repeated stroke at the same x can be a frame or a grid column. A
    # real, sustained vertical curve still has support and can be followed.
    from scipy.ndimage import maximum_filter, uniform_filter1d
    ink=probs>=.55
    occupied=maximum_filter(ink,size=(1,5))
    persistence=uniform_filter1d(occupied.astype(np.float32),161,axis=0,mode='nearest')
    rail=np.clip((persistence-.82)/.18,0,1)
    historical_distance=np.maximum(np.maximum(xs.min()-left-cols,cols-(xs.max()-left)),0)
    cost+=rail*(.55+3*np.minimum(historical_distance/50,1)).astype(np.float32)
    del rail, persistence, occupied, ink
    # Horizontal travel across paper costs more than travel along a visible peak.
    local_ink=maximum_filter(probs,size=(3,3))
    toll=np.cumsum(.03+.38*np.clip((.60-local_ink)/.60,0,1),axis=1,dtype=np.float32)
    cost[0]=np.inf
    cost[0,x0-left]=0
    for i in range(1,len(cost)):
        prev=cost[i-1]
        offset=toll[i]
        cost[i]+=np.minimum(np.minimum.accumulate(prev-offset)+offset,
                            np.minimum.accumulate((prev+offset)[::-1])[::-1]-offset)
    path=np.empty(len(cost),int)
    path[-1]=cost[-1].argmin()
    for i in range(len(cost)-2,-1,-1):
        offset=toll[i+1]
        path[i]=np.argmin(cost[i]+abs(offset-offset[path[i+1]]))
    supported=probs[np.arange(len(path)),path]>=.55
    gaps=np.flatnonzero(np.convolve(~supported,np.ones(min(12,len(path)),int),'valid')>=min(12,len(path)))
    stop=int(gaps[0]) if len(gaps) else len(path)
    if stop<3 or not supported[1:stop].any():
        raise ValueError('Под последней точкой модель не нашла уверенного продолжения.')
    stop=np.flatnonzero(supported[:stop])[-1]+1
    pts=np.column_stack((path[:stop]+left,np.arange(y0,y0+stop))).astype('float32')
    pts[0]=last
    return cv2.approxPolyDP(pts,.6,False).reshape(-1,2).tolist()
