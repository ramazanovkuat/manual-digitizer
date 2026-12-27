function cubicSlopes(part){
 const slope=[],h=[],m=[];
 for(let k=1;k<part.length;k++){
  const dy=part[k][1]-part[k-1][1];
  if(!dy||(k>1&&Math.sign(dy)!==Math.sign(part[1][1]-part[0][1])))return null;
  h.push(Math.abs(dy));m.push((part[k][0]-part[k-1][0])/dy);
 }
 const end=(a,b,f,g)=>{
  const v=((2*a+b)*f-a*g)/(a+b);
  if(Math.sign(v)!==Math.sign(f))return 0;
  if(Math.sign(f)!==Math.sign(g)&&Math.abs(v)>3*Math.abs(f))return 3*f;
  return v;
 };
 if(m.length===1)slope.push(m[0],m[0]);
 if(m.length>1){
  slope.push(end(h[0],h[1],m[0],m[1]));
  for(let k=1;k<m.length;k++){
   const w1=2*h[k]+h[k-1],w2=h[k]+2*h[k-1];
   slope.push(m[k]*m[k-1]<=0?0:(w1+w2)/(w1/m[k-1]+w2/m[k]));
  }
  const j=m.length-1;slope.push(end(h[j],h[j-1],m[j],m[j-1]));
 }
 return slope;
}
function curveX(part,k,t,slopes){
 const [x,y]=part[k-1],[xx,yy]=part[k],dx=xx-x;
 if(!slopes)return x+t*dx;
 const h=yy-y;
 return x+t*t*(3-2*t)*dx+t*(1-t)*h*((1-t)*slopes[k-1]-t*slopes[k]);
}

function rangeFactor(curve,y){
 return curve.scaleBands?.some(([lo,hi])=>lo<=y && y<hi)?5:1;
}
function scaleSuffix(tag){return Number.isSafeInteger(tag)&&tag>1?String(tag):''}
function pointAxis(curve,tag){
 const suffix=scaleSuffix(tag);
 return [curve['x'+suffix],curve['kind'+suffix]==='log'];
}
// Primary scale calibration is local to the scan rows. Never move the digitized trace.
function scaleGain(curve,y,tag){
 return tag>1?1:localScaleAt(curve?.scaleGain,y,1);
}
// Negative offset means the grid zero is to the left of the reference zero.
function scaleZeroPx(curve,y){return localScaleAt(curve?.scaleZeroPx,y,0)}
function localScaleAt(a,y,neutral){
 if(!a?.length||y<a[0][0]||y>a.at(-1)[0])return neutral;
 let lo=0,hi=a.length-1;
 while(hi-lo>1){const mid=(lo+hi)>>1;if(y<a[mid][0])hi=mid;else lo=mid}
 const [y0,g0]=a[lo],[y1,g1]=a[hi];
 return g0+(g1-g0)*(y-y0)/(y1-y0);
}
// Ties are monotone scan-row / depth-row pairs with fixed end points.
function depthRow(curve,y,inverse=false){
 const a=curve?.depthTies;
 if(!a?.length||y<=a[0][0]||y>=a.at(-1)[0])return y;
 const i=inverse?1:0,j=1-i;
 let lo=0,hi=a.length-1;
 while(hi-lo>1){const mid=(lo+hi)>>1;if(y<a[mid][i])hi=mid;else lo=mid}
 return a[lo][j]+(a[hi][j]-a[lo][j])*(y-a[lo][i])/(a[hi][i]-a[lo][i]);
}
function scaledReading(curve,x,y,convert,tag){
 const [axis,log]=pointAxis(curve,tag),raw=convert(axis,x-scaleZeroPx(curve,y),log);
 return Number.isFinite(raw)?raw*scaleGain(curve,y,tag)*(tag?1:rangeFactor(curve,y)):raw;
}
