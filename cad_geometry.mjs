/** Pure CAD spatial helpers, shared between Three.js and Node tests. */

const ALT_HEIGHT = /^z\s*=\s*(\d+(?:\.\d+)?|\.\d+)\s*([xy])$/i;
const EPS = 1e-9;

// All top-level objects, irrespective of shape kind, use the same exact
// image-relative EMU geometry. One scalar preserves every XY proportion.
export function worldRectFromEmu(item,scale=1) {
  const b=item.bounds_emu;
  if(!b || ![b.x,b.y,b.width,b.height,scale,item.rotation_degrees??0].every(Number.isFinite)
    || b.width<=0 || b.height<=0 || scale<=0)
    throw new Error('Invalid saved XLSX geometry: '+(item.name||item.shape_kind||item.type));
  const unit=scale/9525;
  return {x:b.x*unit,y:-b.y*unit,width:b.width*unit,height:b.height*unit,
    rotation:-(item.rotation_degrees??0)*Math.PI/180};
}

// DrawingML ellipse is inscribed in its saved local rectangle.
// The same semiaxes drive the fill, outline and spatial relations.
export function ellipseRadii(width,height) {
  return {rx:width/2,ry:height/2};
}


/**
 * Rectangle's alternative text (DrawingML cNvPr@descr/title) defines height.
 * z=0.5x means half the x/width, z=0.2y means 0.2 * height.
 * The visible shape label is never parsed as a height directive.
 */
export function rectangleHeight(altText, width, height) {
  const description=typeof altText==='string'
    ? altText : (altText?.description || altText?.title || '');
  const clean=String(description).replaceAll('_x000D_','').trim();
  const match=ALT_HEIGHT.exec(clean);
  if(!match) return 0;
  const fraction=Number(match[1]);
  if(!Number.isFinite(fraction)||fraction<0) return 0;
  const length=match[2].toLowerCase()==='x' ? width : height;
  const depth=fraction*length;
  return Number.isFinite(depth) ? depth : 0;
}

export function rectangleSpecs(items, toRect) {
  return items.filter(item => item.type === 'shape' && item.shape_kind === 'rectangle')
    .map(item => {
      const rect = toRect(item);
      return {
        rect,
        depth: rectangleHeight(item.alt_text, rect.width, rect.height),
        centerX: rect.x + rect.width / 2,
        centerY: rect.y - rect.height / 2,
        label: item.text || item.name || 'rectangle',
      };
    });
}

export function localPoint(x, y, spec) {
  const dx = x - spec.centerX, dy = y - spec.centerY;
  const angle = spec.rect.rotation;
  return {
    x: dx * Math.cos(angle) + dy * Math.sin(angle),
    y: -dx * Math.sin(angle) + dy * Math.cos(angle),
  };
}

export function pointInsideRotatedRectangle(x, y, spec) {
  const local = localPoint(x, y, spec);
  return Math.abs(local.x) <= spec.rect.width / 2 + EPS &&
    Math.abs(local.y) <= spec.rect.height / 2 + EPS;
}

// Exact ellipse/rotated rectangle relation. First test containment using
// the ellipse support extents on the rectangle's two local axes. Otherwise
// transform the rectangle into ellipse-normalized space (unit disk).
// Its four segments and interior give the exact intersection, no sampling.
export function ellipseRectangleRelation(ellipse,toRect,spec) {
  const rect=toRect(ellipse);
  const {rx,ry}=ellipseRadii(rect.width,rect.height);
  if(!(rx>0 && ry>0)) throw new Error('Invalid ellipse semiaxes');
  const center=localPoint(rect.x+rx,rect.y-ry,spec);
  const angle=(rect.rotation||0)-spec.rect.rotation;
  const c=Math.cos(angle),s=Math.sin(angle);
  const hw=spec.rect.width/2,hh=spec.rect.height/2;
  const ex=Math.hypot(rx*c,ry*s),ey=Math.hypot(rx*s,ry*c);
  if(Math.abs(center.x)+ex<=hw*(1+EPS) && Math.abs(center.y)+ey<=hh*(1+EPS))
    return 'inside';
  if(Math.abs(center.x)<=hw && Math.abs(center.y)<=hh) return 'partial';
  const corners=[[-hw,-hh],[hw,-hh],[hw,hh],[-hw,hh]].map(([x,y])=>{
    const dx=x-center.x,dy=y-center.y;
    return [(c*dx+s*dy)/rx,(-s*dx+c*dy)/ry];
  });
  for(let i=0;i<4;i++) {
    const [ax,ay]=corners[i],[bx,by]=corners[(i+1)%4];
    const dx=bx-ax,dy=by-ay;
    const length2=dx*dx+dy*dy;
    const t=length2>0?Math.max(0,Math.min(1,-(ax*dx+ay*dy)/length2)):0;
    if(Math.hypot(ax+t*dx,ay+t*dy)<=1+EPS) return 'partial';
  }
  return 'outside';
}

export function rectangleOverlap(a, b) {
  // SAT for rotated rectangles. Shared edges are not positive-area overlaps.
  const axes = [a, b].flatMap(spec => {
    const c = Math.cos(spec.rect.rotation), s = Math.sin(spec.rect.rotation);
    return [[c, s], [-s, c]];
  });
  const extent = (spec, ax, ay) => {
    const c = Math.cos(spec.rect.rotation), s = Math.sin(spec.rect.rotation);
    return spec.rect.width / 2 * Math.abs(c * ax + s * ay) +
      spec.rect.height / 2 * Math.abs(-s * ax + c * ay);
  };
  for (const [ax, ay] of axes) {
    const gap = Math.abs((a.centerX - b.centerX) * ax + (a.centerY - b.centerY) * ay);
    if (gap >= extent(a,ax,ay) + extent(b,ax,ay) - EPS) return false;
  }
  return true;
}

export function ellipseElevation(ellipse, toRect, rectangles) {
  const intersecting = rectangles.filter(spec =>
    ellipseRectangleRelation(ellipse, toRect, spec) !== 'outside');
  if (intersecting.length > 1) {
    throw new Error('Ellipse intersects multiple rectangles');
  }
  if (intersecting.length === 0) return 0;
  return intersecting[0].depth *
    (ellipseRectangleRelation(ellipse, toRect, intersecting[0]) === 'inside' ? 1 : 0.5);
}
