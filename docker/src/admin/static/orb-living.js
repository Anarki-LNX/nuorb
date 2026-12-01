// NuOrb „Living Intelligence“: der Orb des Admin-Panels. Eigener Renderer (WebGL1, ohne Bibliotheken), /ui/orb.js bleibt
// für die Sprachoberfläche. Fünf Schichten: Glaskörper mit Energienebel, Schleier, Energiefäden (echte 3D-Kurven) als deren
// Saum, Funken auf diesen Fäden, vorderes Glas. Alle teilen dieselbe Form, dieselben Phasen und dieselben Impulse.
// Keine Schleife: Jede Bewegung hängt an Phasen mit unpassenden Geschwindigkeiten, die nahtlos bei 2π umlaufen.
// Sprache: analyse() wertet genau die Datei aus, die der Player abspielt, lokal und ohne AudioContext. createFollower()
// liest sie an der Abspielposition des Players. Die Wiedergabe selbst läuft nie durch diesen Code.
// Reine Teile (Feder, WAV, Analyse, Uhr) haben kein DOM und laufen auch in Node (Tests): module.exports.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api; else root.NuOrbLiving = api;
})(typeof window !== "undefined" ? window : globalThis, function () {
  "use strict";
  const TAU = Math.PI * 2, EXT = 1.62;               // halbe Canvasbreite in Orb-Radien: Platz für Aura und Bewegung
  const PULSES = 6, clamp = (x, a, b) => Math.min(b, Math.max(a, x));

  // ---------------- Bewegung
  // Gedämpfte Feder, in kleinen Schritten gerechnet: bleibt auch nach einer langen Pause stabil
  function spring(stiff, damp, n = 1) {
    const x = new Array(n).fill(0), v = new Array(n).fill(0), c = 2 * damp * Math.sqrt(stiff);
    return { x, v, step(to, dt) {
      const k = Math.max(1, Math.ceil(dt / 0.008)), h = dt / k;
      for (let s = 0; s < k; s++) for (let i = 0; i < n; i++) { v[i] += (stiff * (to[i] - x[i]) - c * v[i]) * h; x[i] += v[i] * h; }
      return x;
    } };
  }
  // Nähe des Zeigers in Orb-Radien: 1 über der Kugel, weich auf 0 bei 3,4 Radien. look zeigt zum Zeiger, höchstens Länge 1.
  function attention(dx, dy) {
    const d = Math.hypot(dx, dy), t = clamp((3.4 - d) / 2.4, 0, 1), near = t * t * (3 - 2 * t), m = near / Math.max(d, 1);
    return { near, look: [dx * m, dy * m] };
  }

  // ---------------- Sprache
  // WAV (PCM 8, 16, 24, 32 Bit oder Float32) zu Mono. Alles andere: null.
  function parseWav(buf) {
    const d = new DataView(buf), tag = (o) => String.fromCharCode(d.getUint8(o), d.getUint8(o + 1), d.getUint8(o + 2), d.getUint8(o + 3));
    if (buf.byteLength < 44 || tag(0) !== "RIFF" || tag(8) !== "WAVE") return null;
    let o = 12, f = null;
    while (o + 8 <= buf.byteLength) {
      const id = tag(o), size = d.getUint32(o + 4, true), at = o + 8;
      if (id === "fmt " && at + 16 <= buf.byteLength) {
        let kind = d.getUint16(at, true);
        if (kind === 0xfffe && size >= 26 && at + 26 <= buf.byteLength) kind = d.getUint16(at + 24, true);
        f = { kind, ch: d.getUint16(at + 2, true), rate: d.getUint32(at + 4, true), bits: d.getUint16(at + 14, true) };
      } else if (id === "data" && f) {
        const step = f.bits / 8, read = f.kind === 3 && f.bits === 32 ? (p) => d.getFloat32(p, true)
          : f.kind !== 1 ? null : f.bits === 16 ? (p) => d.getInt16(p, true) / 32768 : f.bits === 8 ? (p) => (d.getUint8(p) - 128) / 128
          : f.bits === 24 ? (p) => ((d.getUint8(p) | d.getUint8(p + 1) << 8 | d.getInt8(p + 2) << 16) / 8388608)
          : f.bits === 32 ? (p) => d.getInt32(p, true) / 2147483648 : null;
        if (!read || !f.ch || f.rate < 4000 || f.rate > 384000) return null;
        // gestreamte WAV-Dateien nennen manchmal eine zu große Länge: nie über das Ende hinaus lesen
        const n = Math.floor(Math.min(size, buf.byteLength - at) / (step * f.ch)), data = new Float32Array(n);
        for (let i = 0; i < n; i++) { let s = 0; for (let c = 0; c < f.ch; c++) s += read(at + (i * f.ch + c) * step); data[i] = s / f.ch; }
        return n ? { rate: f.rate, data } : null;
      }
      o = at + size + (size & 1);
    }
    return null;
  }
  // Filter zweiter Ordnung (Butterworth), Hoch- oder Tiefpass
  function biquad(type, freq, rate) {
    const w = TAU * Math.min(freq, rate * 0.45) / rate, cos = Math.cos(w), a = Math.sin(w) / Math.SQRT2, a0 = 1 + a;
    const b1 = (type === "low" ? 1 - cos : -(1 + cos)) / a0, b0 = Math.abs(b1) / 2, a1 = -2 * cos / a0, a2 = (1 - a) / a0;
    let x1 = 0, x2 = 0, y1 = 0, y2 = 0;
    return (x) => { const y = b0 * x + b1 * x1 + b0 * x2 - a1 * y1 - a2 * y2; x2 = x1; x1 = x; y2 = y1; y1 = y; return y; };
  }
  const HOP = 0.01;                                    // ein Messwert je 10 ms
  function quantile(a, q) { const s = Float32Array.from(a).sort(); return s.length ? s[Math.min(s.length - 1, Math.floor(s.length * q))] : 0; }
  // Spur einer Aufnahme: Lautstärke, Tiefen (Grundton), Mitten (Vokale), Höhen (Zischlaute) und Silbenanfänge mit Betonung
  function analyse(data, rate) {
    const hop = Math.max(1, Math.round(rate * HOP)), n = Math.ceil(data.length / hop);
    const raw = { level: new Float32Array(n), low: new Float32Array(n), mid: new Float32Array(n), high: new Float32Array(n) };
    // Je Grenze zwei Filter hintereinander (24 dB je Oktave): Ein Band soll nicht auf das Nachbarband reagieren
    const twice = (type, freq) => { const a = biquad(type, freq, rate), b = biquad(type, freq, rate); return (x) => b(a(x)); };
    const lp = twice("low", 280), m1 = twice("high", 280), m2 = twice("low", 2600), hp = twice("high", 2600);
    for (let i = 0, p = 0; i < n; i++) {
      let e = 0, l = 0, m = 0, h = 0, c = 0;
      for (; c < hop && p < data.length; c++, p++) {
        const x = data[p], a = lp(x), b = m2(m1(x)), g = hp(x);
        e += x * x; l += a * a; m += b * b; h += g * g;
      }
      raw.level[i] = Math.sqrt(e / c); raw.low[i] = Math.sqrt(l / c); raw.mid[i] = Math.sqrt(m / c); raw.high[i] = Math.sqrt(h / c);
    }
    // Auf die Stimme beziehen, aber nie Rauschen hochziehen. Leise Aufnahmen bleiben auch leiser.
    const top = quantile(raw.level, 0.95), floor = { level: 0.02, low: 0.012, mid: 0.01, high: 0.004 };
    const share = { level: 0, low: 0.22, mid: 0.25, high: 0.1 };       // ein Band, das in der Stimme fehlt, wird nicht hochgezogen
    const gain = clamp(0.55 + top * 4, 0.55, 1), track = { hop: HOP * (hop / (rate * HOP)), length: data.length / rate, n };
    for (const k of ["level", "low", "mid", "high"]) {
      const ref = Math.max(quantile(raw[k], 0.95), floor[k], top * share[k]), out = track[k] = new Float32Array(n);
      const up = k === "high" ? 0.95 : 0.8, down = { level: 0.2, low: 0.14, mid: 0.22, high: 0.4 }[k];
      let y = 0;
      for (let i = 0; i < n; i++) {
        const x = Math.pow(clamp((raw[k][i] / ref - 0.06) / 0.94, 0, 1.15), 0.8) * gain;
        y += (x - y) * (x > y ? up : down); out[i] = y;
      }
    }
    // Silben: Anstieg der Vokalenergie. Betonung: wie laut die Silbe gegenüber den letzten ist.
    const env = new Float32Array(n), hits = track.hits = [], refE = Math.max(quantile(raw.mid, 0.95), floor.mid);
    for (let i = 0; i < n; i++) {
      let s = 0, c = 0;
      for (let j = Math.max(0, i - 2); j <= Math.min(n - 1, i + 2); j++) { s += raw.mid[j] + 0.5 * raw.low[j]; c++; }
      env[i] = Math.min(1.4, s / c / refE);
    }
    const rise = (i) => (i < 0 || i >= n ? 0 : Math.max(0, env[i] - env[Math.max(0, i - 5)]));
    let last = -99, mean = 0.6;
    for (let i = 1; i < n; i++) {
      const r = rise(i);
      if (r < 0.13 || i - last < 10) continue;
      let best = true, peak = 0;
      for (let j = i - 4; j <= i + 4; j++) if (rise(j) > r || (j < i && rise(j) === r)) { best = false; break; }
      if (!best) continue;
      for (let j = i; j < Math.min(n, i + 15); j++) peak = Math.max(peak, env[j]);
      hits.push({ t: Math.max(0, i - 2) * track.hop, s: clamp(0.5 * (peak / mean) + 0.35 * r, 0.2, 1) * gain });
      mean += (peak - mean) * 0.25; last = i;
    }
    return track;
  }
  function sample(track, t) {
    const x = t / track.hop, i = Math.floor(x), f = x - i, out = {};
    for (const k of ["level", "low", "mid", "high"]) {
      const a = track[k];
      out[k] = t < 0 || i >= track.n ? 0 : a[i] + ((i + 1 < track.n ? a[i + 1] : 0) - a[i]) * f;
    }
    return out;
  }
  // Folgt einem <audio>: dieselbe Position, Pause, Lautstärke und Stummschaltung. currentTime springt je nach Browser in
  // Stufen, dazwischen wird höchstens 0,12 s vorausgerechnet. Nach Ende oder Stopp liefert read() null, der Orb klingt aus.
  function createFollower(player, now) {
    let track = null, seen = -1, at = 0, prev = 0, next = 0;
    return {
      play(t) { track = t || null; seen = -1; prev = 0; next = 0; },
      stop() { track = null; },
      read() {
        if (!track || player.ended) return null;
        const ms = now(), ct = player.currentTime || 0;
        if (ct !== seen) { seen = ct; at = ms; }
        const t = player.paused ? ct : ct + Math.min(0.12, Math.max(0, (ms - at) / 1000) * (player.playbackRate || 1));
        if (player.paused || t <= 0) return { level: 0, low: 0, mid: 0, high: 0, hits: [], t };
        const vol = player.muted ? 0 : clamp(player.volume === undefined ? 1 : player.volume, 0, 1), out = sample(track, t), hits = [];
        if (t < prev - 0.2) { next = 0; while (next < track.hits.length && track.hits[next].t <= t) next++; }   // zurückgespult
        while (next < track.hits.length && track.hits[next].t <= t) {
          if (vol && t - track.hits[next].t < 0.25) hits.push(track.hits[next].s * vol);      // nach einem Sprung nichts nachholen
          next++;
        }
        prev = t;
        for (const k of ["level", "low", "mid", "high"]) out[k] *= vol;
        out.hits = hits; out.t = t;
        return out;
      },
    };
  }

  // ---------------- Shader
  const COMMON = `
uniform vec2 uOff; uniform vec4 uBulge; uniform vec4 uA; uniform vec4 uM; uniform vec4 uN; uniform float uP[12];
// uA: Lautstärke, Tiefen, Mitten, Höhen · uM: zuhören, denken, sprechen, arbeiten · uN: Freigabe, Fehler, offline, Bewegung
float rad(vec2 d){
 float a=atan(d.y,d.x),b=max(dot(d,uBulge.xy),0.);
 return 1.+uBulge.w+uBulge.z*(b*b*b-.28)+uN.w*(.0045*sin(2.*a+uP[0])+.0035*sin(3.*a-uP[1])
  +uA.z*.011*sin(4.*a+uP[8])*sin(3.*a-uP[9])+uA.w*.0035*sin(11.*a+uP[10]));}
`;
  const ACC = `
uniform vec3 uC0; uniform vec3 uC1; uniform vec3 uC2;   // tief, Hauptfarbe, Licht
`;
  const HEAD = "#ifdef GL_FRAGMENT_PRECISION_HIGH\nprecision highp float;\n#else\nprecision mediump float;\n#endif\n";
  const QUAD = "attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}";

  // Hinten: Körper, Nebel, Kern und Aura
  const BODY = HEAD + COMMON + ACC + `
uniform vec2 uRes; uniform mat3 uRot; uniform vec2 uLook; uniform float uNear,uSteps,uGlow; uniform vec2 uHit[6];
float field(vec3 x){
 vec3 w=x*1.75;
 w+=.62*sin(w.yzx*1.15+vec3(uP[2],uP[3],uP[4]));
 w+=(.30+.22*uA.z)*sin(w.zxy*2.05+vec3(uP[5],uP[6],uP[7]));
 float g=abs(dot(sin(w),cos(w.yzx)));
 float m=1.-smoothstep(0.,.62-.14*uM.y,g);
 return m*m*(.35+.65*m*m);}
void main(){
 vec2 q=(gl_FragCoord.xy-.5*uRes)/(.5*min(uRes.x,uRes.y))*${EXT}-uOff;
 float l=length(q);vec2 d=q/max(l,1e-4);float R=rad(d),s=l/R;
 float px=2.*${EXT}/min(uRes.x,uRes.y);
 float inside=1.-smoothstep(1.-px,1.+px,s);
 float ign=fract(52.9829189*fract(dot(gl_FragCoord.xy,vec2(.06711056,.00583715))));
 vec3 col=vec3(0.);
 if(inside>0.){
  float c=min(s,.9995);vec3 n=vec3(d*c,sqrt(1.-c*c));
  vec3 rd=refract(vec3(0.,0.,-1.),n,.80);
  float len=-2.*dot(n,rd),dt=len/uSteps,t=dt*ign;
  vec3 core=vec3(uLook*.16*uNear,.05);
  float neb=0.,deep=0.,kern=0.;
  for(int i=0;i<18;i++){
   if(float(i)>=uSteps)break;
   vec3 x=n+rd*t;float r=length(x);
   float shell=smoothstep(1.,.52,r),f=field(uRot*x*(1.+.28*uM.y));
   float hit=0.;
   for(int j=0;j<6;j++){float k=(r-uHit[j].x*1.12)/.17;hit+=uHit[j].y*exp(-k*k);}
   float front=.5+.5*x.z;
   neb+=f*shell*(.30+.70*front)*(1.+1.5*hit)*dt;
   deep+=f*shell*(1.-front)*dt;
   vec3 y=x-core;float yy=dot(y,y);kern+=(exp(-yy*(15.-6.*uA.y))*(.30+1.15*f)+.55*exp(-yy*70.))*(1.+.8*hit)*dt;
   t+=dt;
  }
  neb=neb/(1.+2.2*neb);deep=deep/(1.+2.2*deep);       // dichte Stellen sättigen weich: keine hellen Streifen
  float z=n.z;
  vec3 blau=vec3(uC0.x*.7,uC0.y*.62,uC0.z*1.25);
  col=blau*(.10+.10*z)+uC0*.42*(1.-z)*(1.-z);
  col+=blau*deep*5.2+mix(blau,uC1,.40)*neb*(2.05+.85*uA.z+.40*uM.y+.28*uNear+.25*uM.w);
  col+=mix(uC1,uC0,.35)*neb*neb*(.95+.7*uA.z);
  float k2=kern*(.46+1.75*uA.y+.95*uM.y+.45*uA.x);k2=1.-exp(-k2*1.25);
  col+=mix(mix(uC0*3.,uC1,smoothstep(0.,.55,k2)),uC2,smoothstep(.62,1.,k2)*.55)*k2*(.68-.24*min(uA.x,1.));
  // Licht sammelt sich gegenüber der Lichtquelle, wie in echtem Glas
  float ca=max(dot(d,normalize(vec2(.45,-.9)-uLook*.5)),0.);
  col+=uC1*pow(ca,3.)*smoothstep(.55,.97,s)*(1.-smoothstep(.97,1.,s))*.13;
 }
 float o=max(s-1.,0.),fade=1.-smoothstep(1.02,${(EXT - 0.04).toFixed(2)},l);
 float ang=.86+.14*sin(2.*atan(d.y,d.x)+uP[1]);
 vec3 aura=uC1*(exp(-o*4.2)*(.085+.13*uA.x+.045*uNear)+exp(-o*15.)*.13)*ang*fade*fade*(1.-inside)*uGlow;
 vec3 rgb=col*inside*uGlow+aura+(ign-.5)/300.;
 gl_FragColor=vec4(max(rgb,0.),inside*.97);}`;

  // Vorn: Kante, Reflexe, zarte Farbzerlegung
  const GLASS = HEAD + COMMON + ACC + `
uniform vec2 uRes; uniform vec2 uLook; uniform float uNear,uGlow;
void main(){
 vec2 q=(gl_FragCoord.xy-.5*uRes)/(.5*min(uRes.x,uRes.y))*${EXT}-uOff;
 float l=length(q);vec2 d=q/max(l,1e-4);float s=l/rad(d);
 float px=2.*${EXT}/min(uRes.x,uRes.y),w=max(.0048,px*.95);
 float c=min(s,.9995),z=sqrt(1.-c*c),in1=1.-smoothstep(1.-px,1.+px,s);
 vec2 L=normalize(vec2(-.5,.85)+uLook*1.1);
 float lit=.64+.36*dot(d,L)+.10*pow(max(-dot(d,L),0.),3.);
 vec3 e=(vec3(s-.9965,s-1.,s-1.0035))/w;
 vec3 line=exp(-e*e);
 vec3 col=mix(uC1,uC2,.45)*line*lit*(.92+.30*uA.x);
 col+=mix(uC0*2.4,uC1,pow(1.-z,1.5))*pow(1.-z,2.1)*in1*.62*(.55+.6*lit)*(1.+.35*uA.x);
 col+=uC1*exp(-abs(s-1.)*30.)*.17*lit;
 // zwei weiche Reflexe: Fläche oben, schmale Sichel an der Innenseite
 vec3 n=vec3(d*c,z),H=normalize(vec3(L*.72,1.));
 float sp=max(dot(n,H),0.);
 col+=mix(uC1,uC2,.5)*(pow(sp,7.)*.014+pow(sp,520.)*.07)*in1;
 float arc=exp(-pow((s-.935)/.022,2.))*pow(max(dot(d,L),0.),7.);
 col+=mix(uC1,uC2,.35)*arc*.13*in1;
 gl_FragColor=vec4(col*uGlow,0.);}`;

  // Energiefäden und Funken: dieselbe Kurve, derselbe Raum
  const CURVE = COMMON + `
uniform mat3 uRot; uniform vec2 uLook,uDrag; uniform float uNear,uFlow; uniform vec2 uHit[6];
vec3 curve(float th,float f,float s,out float hit){
 float size=.95,sp=s*(1.+.55*uA.z+.35*uA.x-.35*uM.y);
 // Offene Raumkurven: Die Form schwankt nur begrenzt, darum fällt keine zu einer Linie zusammen. Frei dreht sich ihr Raum.
 vec3 p;float w1,w2;
 if(f<.5){w1=uP[0];w2=uP[1];p=vec3(sin(th),sin(th+1.57+.5*sin(uP[2])+sp*.16),.82*sin(2.*th+.9*sin(uP[3])+sp*.42));}
 else if(f<1.5){w1=uP[4]+2.1;w2=uP[5];p=vec3(.86*sin(2.*th+.8*sin(uP[6])+sp*.40),sin(th+sp*.12),cos(th+.5*sin(uP[7])));}
 else if(f<2.5){w1=uP[6]+4.;w2=uP[3];size=.84;p=vec3(sin(th+sp*.14),.72*sin(3.*th+1.1*sin(uP[0])+sp*.38),cos(th+.4*sin(uP[5])+sp*.20));}
 else{w1=uP[9];w2=uP[2];size=.54+.17*uA.y;                // Kern: ein Kleeblattknoten
  p=vec3(sin(th)+2.*sin(2.*th+sp*.16),cos(th)-2.*cos(2.*th+sp*.16),-1.5*sin(3.*th+.5*sin(uP[7])+sp*.3))*.42;}
 p+=(.22+.20*uA.z)*sin(p.yzx*1.7+vec3(uP[8],uP[4],uP[1])+sp*.40);
 float ca=cos(w1),sa=sin(w1),cb=cos(.9*sin(w2)+f),sb=sin(.9*sin(w2)+f);
 p=vec3(ca*p.x+sa*p.z,p.y,ca*p.z-sa*p.x);p=vec3(p.x,cb*p.y-sb*p.z,sb*p.y+cb*p.z);
 p*=size/sqrt(.42+dot(p,p));
 p*=1.-.26*uM.y*(.5+.5*sin(f*2.1+uP[4]));
 // arbeiten: dieselben Fäden ordnen sich zu Bahnen
 float la=s*(.13+.03*f),cl=sqrt(1.-la*la),ti=f*1.05-.55,tk=.55-.42*f+.12*sin(uP[4]);
 vec3 o=vec3(cos(th)*cl,la,sin(th)*cl)*(.92-.145*f);
 o=vec3(o.x,o.y*cos(tk)-o.z*sin(tk),o.y*sin(tk)+o.z*cos(tk));
 o=vec3(o.x*cos(ti)-o.y*sin(ti),o.x*sin(ti)+o.y*cos(ti),o.z);
 p=mix(p,o,uM.w*.93);
 p.z*=1.-.30*uM.x;
 float fein=1./(1.+s*s*.8);
 p+=normalize(p+1e-4)*(uA.z*.085*fein*sin(th*5.+uP[8]*2.+s*1.2)+uM.x*uA.x*.07*sin(length(p.xy)*11.-uP[10]*3.))*uN.w;
 p+=uA.w*.017*fein*fein*sin(vec3(13.,11.,9.)*th+uP[10]*vec3(3.,4.,5.)+s*2.)*uN.w;
 float r=length(p);hit=0.;
 for(int j=0;j<6;j++){float x=(r-uHit[j].x*1.12)/.17;hit+=uHit[j].y*exp(-x*x);}
 p*=1.+.17*hit*uN.w;
 p=uRot*p;
 // zum Zeiger hin: alles ein wenig, das Nahe deutlich. uDrag zieht das Innere weich nach.
 vec3 a=vec3(uLook,.45),da=a-p;
 p+=uNear*vec3(uLook,0.)*.045+da*uNear*.26*exp(-dot(da,da)*1.5);
 p.xy-=uDrag*(1.15-r)*.9;
 return p*(.955/max(.955,length(p)));}
vec2 see(vec3 p){                                  // Perspektive, Wölbung des Glases, Form der Oberfläche
 vec2 v=p.xy*(1.+.12*p.z);float r=length(v);
 v*=1.+.09*(1.-min(r*r,1.));r=length(v);
 v*=min(1.,.972/max(r,1e-4));
 return v*rad(v/max(r,1e-4))+uOff;}
`;
  // Schleier: gewölbte Fläche zwischen den Fäden eines Bündels. Streifend gesehen leuchtet sie, von vorn ist sie fast klar.
  const VEIL_V = "attribute vec3 a;\n" + CURVE + `
uniform vec2 uRes; varying float vI,vS,vD,vH;
void main(){
 float th=a.x*${TAU.toFixed(6)},w=a.z*3.3,hit,h2;
 vec3 p=curve(th,a.y,w,hit),du=curve(th+.03,a.y,w,h2)-p,ds=curve(th,a.y,w+.10,h2)-p;
 vec3 n=cross(du,ds);n/=max(length(n),1e-6);
 float edge=min(1.-abs(n.z),.93),depth=.5+.5*p.z,m=min(uRes.x,uRes.y);
 vec2 v=see(p);
 gl_Position=vec4(v/${EXT}*m/uRes,0.,1.);
 float run=.5+.5*sin(th*2.-uFlow+a.y*2.4+w*.5),run2=.5+.5*sin(th*3.+uP[5]*2.+w*1.3);
 vI=(.30+1.05*edge*edge*edge)*(.52+.62*run*run+.30*run2*run2+1.5*hit+.55*uA.z+.30*uA.x+.22*uNear+.20*uM.y+.25*uM.w);
 vI=vI/(1.+.55*vI);vI*=(1.-.58*min(uA.x,1.)+.16*min(hit,1.))*mix(.30,1.,depth)   // beim Sprechen trägt die Bewegung, nicht die Helligkeit
  *(1.-.5*smoothstep(.75,.97,length(p.xy)));
 vS=a.z;vD=depth;vH=clamp(.35*hit+.12*edge*run,0.,.5);}`;
  const VEIL_F = HEAD + ACC + `
uniform float uGlow;
varying float vI,vS,vD,vH;
void main(){
 float f=1.-vS*vS,silk=.84+.16*sin(vS*31.);
 vec3 c=mix(mix(vec3(uC0.x,uC0.y*1.1,uC0.z*2.1),uC1,.22+.50*vD),uC2,vH);
 gl_FragColor=vec4(c*vI*f*f*silk*.74*uGlow,0.);}`;
  const THREAD_V = "attribute vec4 a;attribute float b;\n" + CURVE + `
uniform vec2 uRes; uniform float uWide;
varying float vX,vI,vD,vH;
void main(){
 float th=a.x*${TAU.toFixed(6)},hit,h2;
 vec3 p=curve(th,a.z,a.w,hit),p2=curve(th+.012,a.z,a.w,h2);
 vec2 v=see(p),t=see(p2)-v;float run0=length(t);t/=max(run0,1e-5);
 float depth=.5+.5*p.z,m=min(uRes.x,uRes.y);
 float lead=exp(-a.w*a.w*16.);                      // in der Mitte des Bündels: der helle Hauptfaden
 float wide=uWide*(.55+.70*depth)*(1.+.42*lead);
 v+=vec2(-t.y,t.x)*a.y*wide*2.*${EXT}/m;
 gl_Position=vec4(v/${EXT}*m/uRes,0.,1.);
 // Licht wandert die Fäden entlang, jeder mit eigenem Versatz
 float run=.5+.5*sin(th*2.-uFlow+b*${TAU.toFixed(6)});
 float run2=.5+.5*sin(th*3.+uP[7]*2.+b*11.);
 float spark=pow(.5+.5*sin(th*13.-uP[10]*6.+b*31.),18.);
 vI=.17+.62*pow(run,4.)+.26*pow(run2,4.)+1.15*hit+uA.w*spark*1.9+.26*uA.x+.15*uNear+.28*uM.w+.10*uM.y;
 vI=vI/(1.+.28*vI);                                  // Licht sättigt weich, nichts brennt aus
 vI*=mix(.13,1.10,depth*depth)*(.52*(1.-.62*a.w*a.w)+.25*lead);
 vI*=smoothstep(.0006,.0070,run0);                // zeigt der Faden zum Betrachter, verblasst er statt zu knicken
 float e=length(p.xy);vI*=1.-.55*smoothstep(.70,.97,e);
 vX=a.y;vD=depth;vH=clamp((.10+.30*lead)*pow(run,4.)+.42*hit+.5*uA.w*spark,0.,.85);}`;
  const THREAD_F = HEAD + ACC + `
uniform float uGlow,uThin;
varying float vX,vI,vD,vH;
void main(){
 float x=vX*vX;
 float g=exp(-x*uThin)+.17*exp(-x*4.5)*(1.-x);
 vec3 c=mix(mix(uC0*1.7,uC1,smoothstep(.1,.75,vD)),uC2,vH);
 gl_FragColor=vec4(c*g*vI*.37*uGlow,0.);}`;
  const SPARK_V = "attribute vec4 a;\n" + CURVE + `
uniform vec2 uRes; varying float vI;
void main(){
 float hit,th=(a.x*${TAU.toFixed(6)})+uFlow*(a.y>.5?1.:-1.);
 vec3 p=curve(th,a.z,a.w*1.7,hit);
 float depth=.5+.5*p.z,m=min(uRes.x,uRes.y);
 vec2 v=see(p);
 gl_Position=vec4(v/${EXT}*m/uRes,0.,1.);
 float tw=.5+.5*sin(uP[9]*3.+a.x*47.);
 gl_PointSize=m*(.0075+.0085*depth)*(1.+.7*hit+.4*uA.w);
 vI=(.10+.55*tw*tw)*depth*depth*(1.+1.6*hit+1.2*uA.w)*(1.-smoothstep(.80,.97,length(p.xy)));}`;
  const SPARK_F = HEAD + ACC + `
uniform float uGlow; varying float vI;
void main(){
 vec2 q=gl_PointCoord*2.-1.;float r=dot(q,q);if(r>1.)discard;
 gl_FragColor=vec4(mix(uC1,uC2,.6)*(exp(-r*14.)+.16*(1.-r)*(1.-r))*vI*uGlow,0.);}`;

  // ---------------- Farben je Zustand: tief, Hauptfarbe, Licht
  const COLORS = {
    base: [[.008, .092, .150], [.15, .80, .98], [.84, .98, 1]], think: [[.016, .090, .185], [.26, .72, 1], [.84, .95, 1]],
    ask: [[.120, .070, .020], [1, .72, .34], [1, .95, .82]], err: [[.120, .030, .040], [.98, .43, .42], [1, .88, .84]],
    off: [[.035, .050, .060], [.42, .52, .58], [.78, .84, .88]],
  };
  const RATES = [.111, .137, .173, .089, .211, .151, .067, .193, .127, .241, .307, .163];    // rad/s, ohne gemeinsamen Teiler
  const QUALITY = [{ steps: 7, px: 560 }, { steps: 11, px: 840 }, { steps: 16, px: 1280 }];
  const STATES = ["listening", "thinking", "speaking", "working", "approval", "error", "offline"];

  // opt: voice() -> {level, low, mid, high, hits} oder null · level() -> 0..1 (Eingang beim Zuhören)
  //      area: Element, dessen Bereich auf Berührung reagiert · drawn(ok) nach dem Selbsttest · win (Tests)
  function create(canvas, opt) {
    opt = opt || {};
    const win = opt.win || window, doc = win.document, now = () => win.performance.now();
    const reduce = win.matchMedia("(prefers-reduced-motion: reduce)");
    const mix = {}; for (const s of STATES) mix[s] = 0;
    const au = { level: 0, low: 0, mid: 0, high: 0 }, pulses = [], phase = RATES.map((_, i) => (opt.seed === undefined ? Math.random() * TAU : (opt.seed + i * 1.7) % TAU));   // jedes Mal eine andere Form
    const S = { off: spring(34, .62, 2), look: spring(22, .78, 2), near: spring(16, 1, 1), bulge: spring(60, .48, 2), drag: spring(26, .46, 2), press: spring(40, .5, 1) };
    let state = "idle", calm = reduce.matches, dead = false, held = false, seen = true, raf = 0, last = 0, clock = 0, flow = 0, yaw = .4, frames = 0;
    let gl = null, ctx = null, G = null, kind = "none", checked = false, lost = 0, q = 2, cap = 2, slow = 0, fast = 0, lifts = 0, avg = 16.7, cpu = 0, noticed = -9;
    const ptr = { on: false, x: 0, y: 0, vx: 0, vy: 0, t: 0, down: false };
    let rect = null, rectAt = -1e9;
    const cleanup = [], listen = (t, n, f, o) => { t.addEventListener(n, f, o); cleanup.push(() => t.removeEventListener(n, f, o)); };

    // ---- WebGL
    function build() {
      const shader = (type, src) => {
        const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(gl.getShaderInfoLog(s) || "shader");
        return s;
      };
      const program = (vs, fs) => {
        const p = gl.createProgram(), a = shader(gl.VERTEX_SHADER, vs), b = shader(gl.FRAGMENT_SHADER, fs);
        gl.attachShader(p, a); gl.attachShader(p, b); gl.linkProgram(p);
        if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) throw new Error(gl.getProgramInfoLog(p) || "link");
        gl.deleteShader(a); gl.deleteShader(b);
        const u = {}, n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS) || 0;
        for (let i = 0; i < n; i++) { const name = gl.getActiveUniform(p, i).name; u[name.replace("[0]", "")] = gl.getUniformLocation(p, name); }
        return { p, u, at: (x) => gl.getAttribLocation(p, x) };
      };
      const buffer = (data) => { const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW); return b; };
      const hash = (i) => { const x = Math.sin(i * 127.1 + 11.7) * 43758.5453; return x - Math.floor(x); };
      // Vier Bündel, je Bündel eng benachbarte Fäden: zusammen wirken sie wie ein fließender Schleier
      const SEG = 220, plan = [[0, 19], [1, 17], [2, 15], [3, 11]], v = [];
      let id = 0;
      for (const [f, count] of plan) for (let c = 0; c < count; c++, id++) {
        const s = count > 1 ? c / (count - 1) * 2 - 1 : 0, r = c / count * .22 + f * .27 + hash(id) * .05;
        for (let i = 0; i <= SEG; i++) for (const side of [-1, 1]) {
          const one = [i / SEG, side, f, s, r];
          if (i === 0 && side === -1 && v.length) v.push(...v.slice(-5), ...one);      // unsichtbare Naht zwischen zwei Streifen
          v.push(...one);
        }
      }
      // Schleier als Gitter (ein Streifen je Bahn)
      const U = 150, W = 12, veil = [];
      for (let f = 0; f < 4; f++) for (let k = 0; k < W; k++) for (let i = 0; i <= U; i++) for (const c of [0, 1]) {
        const one = [i / U, f, (k + c) / W * 2 - 1];
        if (i === 0 && c === 0 && veil.length) veil.push(...veil.slice(-3), ...one);
        veil.push(...one);
      }
      const dots = [];
      for (let i = 0; i < 84; i++) dots.push(hash(i + 500), hash(i + 900), Math.floor(hash(i + 300) * 4), hash(i + 700) * 2 - 1);
      G = { body: program(QUAD, BODY), glass: program(QUAD, GLASS), veil: program(VEIL_V, VEIL_F), thread: program(THREAD_V, THREAD_F), spark: program(SPARK_V, SPARK_F),
            quad: buffer(new Float32Array([-1, -1, 3, -1, -1, 3])), lines: buffer(new Float32Array(v)), count: v.length / 5, sheet: buffer(new Float32Array(veil)), sheetCount: veil.length / 3, dots: buffer(new Float32Array(dots)), dotCount: dots.length / 4 };
      gl.disable(gl.DEPTH_TEST); gl.enable(gl.BLEND); gl.clearColor(0, 0, 0, 0);
    }
    const uni = { uA: new Float32Array(4), uM: new Float32Array(4), uN: new Float32Array(4), uP: new Float32Array(12), uHit: new Float32Array(12), uRot: new Float32Array(9),
                  uC0: new Float32Array(3), uC1: new Float32Array(3), uC2: new Float32Array(3), uOff: new Float32Array(2), uLook: new Float32Array(2), uDrag: new Float32Array(2),
                  uBulge: new Float32Array(4), uRes: new Float32Array(2), uNear: 0, uFlow: 0, uSteps: 16, uGlow: 1, uWide: 4, uThin: 40 };
    function use(prog, buf, attrs, stride) {
      gl.useProgram(prog.p); gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      for (const [name, size, off] of attrs) { const l = prog.at(name); if (l >= 0) { gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, size, gl.FLOAT, false, stride * 4, off * 4); } }
      for (const name in prog.u) {
        const x = uni[name], l = prog.u[name];
        if (name === "uRot") gl.uniformMatrix3fv(l, false, x);
        else if (name === "uP") gl.uniform1fv(l, x);
        else if (name === "uHit") gl.uniform2fv(l, x);
        else if (typeof x === "number") gl.uniform1f(l, x);
        else gl[`uniform${x.length}fv`](l, x);
      }
      return () => { for (const [name] of attrs) { const l = prog.at(name); if (l >= 0) gl.disableVertexAttribArray(l); } };
    }
    function drawGl(w, h) {
      gl.viewport(0, 0, w, h); gl.clear(gl.COLOR_BUFFER_BIT);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      let off = use(G.body, G.quad, [["p", 2, 0]], 2); gl.drawArrays(gl.TRIANGLES, 0, 3); off();
      gl.blendFunc(gl.ONE, gl.ONE);                       // Licht addiert sich, die Deckkraft bleibt die des Körpers
      off = use(G.veil, G.sheet, [["a", 3, 0]], 3); gl.drawArrays(gl.TRIANGLE_STRIP, 0, G.sheetCount); off();
      off = use(G.thread, G.lines, [["a", 4, 0], ["b", 1, 4]], 5); gl.drawArrays(gl.TRIANGLE_STRIP, 0, G.count); off();
      off = use(G.spark, G.dots, [["a", 4, 0]], 4); gl.drawArrays(gl.POINTS, 0, G.dotCount); off();
      off = use(G.glass, G.quad, [["p", 2, 0]], 2); gl.drawArrays(gl.TRIANGLES, 0, 3); off();
    }

    // ---- Ersatz ohne WebGL: dieselben Phasen, Impulse und Federn, einfacher gezeichnet
    function draw2d(w, h) {
      const c = ctx, m = Math.min(w, h), R = m / 2 / EXT, cx = w / 2 + uni.uOff[0] * R, cy = h / 2 - uni.uOff[1] * R;
      const rgb = (x, a) => `rgba(${Math.round(x[0] * 255)},${Math.round(x[1] * 255)},${Math.round(x[2] * 255)},${a})`, r = R * (1 + uni.uBulge[3]);
      c.globalCompositeOperation = "source-over"; c.clearRect(0, 0, w, h);
      let g = c.createRadialGradient(cx, cy, r * .98, cx, cy, R * (EXT - .06));
      g.addColorStop(0, rgb(uni.uC1, .26 + .2 * au.level)); g.addColorStop(.25, rgb(uni.uC1, .07)); g.addColorStop(1, rgb(uni.uC1, 0));
      c.fillStyle = g; c.fillRect(0, 0, w, h);
      g = c.createRadialGradient(cx, cy, 0, cx, cy, r);
      g.addColorStop(0, rgb(uni.uC0.map((x) => x * (.9 + au.low)), 1)); g.addColorStop(.72, rgb(uni.uC0.map((x) => x * .5), 1)); g.addColorStop(.95, rgb(uni.uC0.map((x) => x * 1.7), 1)); g.addColorStop(1, rgb(uni.uC1, .95));
      c.beginPath(); c.arc(cx, cy, r, 0, TAU); c.fillStyle = g; c.fill();
      c.save(); c.clip(); c.globalCompositeOperation = "lighter"; c.lineWidth = Math.max(.7, m * .0016);
      const p = phase, move = uni.uN[3], spread = 1 + .6 * au.mid;
      for (let f = 0; f < 3; f++) for (let k = -3; k <= 3; k++) {
        const s = k / 3 * spread, size = (f === 2 ? .5 + .2 * au.low : .82) * (1 - .22 * mix.thinking);
        let hit = 0;
        c.beginPath();
        for (let i = 0; i <= 90; i++) {
          const t = i / 90 * TAU;
          let x = Math.sin((1 + f % 2) * t + p[f] + s * .34), y = Math.sin((2 + f) % 3 * t + t + p[f + 3] + s * .46), z = Math.cos((f + 1) * t + p[f + 6]);
          const n = size / Math.sqrt(.42 + x * x + y * y + z * z); x *= n; y *= n; z *= n;
          const d = Math.hypot(x, y, z); let b = 0;
          for (const u of pulses) b += u.s * u.e * Math.exp(-(((d - u.age * 1.12) / .17) ** 2));
          hit = Math.max(hit, b);
          const q1 = (1 + move * (.16 * b + .08 * au.mid * Math.sin(5 * t + p[8]))) * (1 + .12 * z);
          const X = cx + (x * q1 + uni.uLook[0] * uni.uNear * .1) * r, Y = cy - (y * q1 + uni.uLook[1] * uni.uNear * .1) * r;
          if (i) c.lineTo(X, Y); else c.moveTo(X, Y);
        }
        c.strokeStyle = rgb(hit > .3 ? uni.uC2 : uni.uC1, Math.min(.8, .10 + .16 * au.level + .42 * hit)); c.stroke();
      }
      c.restore();
      c.globalCompositeOperation = "lighter"; c.strokeStyle = rgb(uni.uC1, .9); c.lineWidth = Math.max(1.2, m * .004);
      c.beginPath(); c.arc(cx, cy, r, 0, TAU); c.stroke();
      c.globalCompositeOperation = "source-over";
    }
    function to2d(why) {
      if (dead || kind === "2d") return;
      win.console.warn("NuOrb: Orb ohne WebGL,", why);
      const c = canvas.cloneNode(false);                  // ein Canvas mit WebGL-Kontext gibt keinen 2D-Kontext mehr her
      if (io) io.unobserve(canvas);
      ro.unobserve(canvas); canvas.replaceWith(c); canvas = c; bind();
      gl = null; G = null; ctx = c.getContext("2d"); kind = ctx ? "2d" : "none"; checked = false; frames = 0;
      canvas.dataset.renderer = kind;
      if (!ctx) return finish(false);
      ro.observe(canvas); if (io) io.observe(canvas);
      resize(); wake();
    }
    function finish(ok) { checked = true; if (opt.drawn) opt.drawn(ok); if (!ok) { kind = "none"; wake(); } }
    // Die Mitte der Kugel muss deckend sein. Sonst zeichnet der Treiber nichts.
    function check() {
      try {
        if (gl) {
          const px = new Uint8Array(4);
          gl.readPixels(canvas.width >> 1, canvas.height >> 1, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
          if (px[3] < 128) return to2d("leeres Bild");
        } else if (ctx.getImageData(canvas.width >> 1, canvas.height >> 1, 1, 1).data[3] < 128) return finish(false);
        finish(true);
      } catch (e) { if (gl) to2d(e.message); else finish(false); }
    }
    function start() {
      try {
        gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: true, antialias: true, depth: false, stencil: false, powerPreference: "default" });
        if (gl) { build(); kind = "webgl"; }
      } catch (e) { win.console.warn("NuOrb: Orb-Shader", e.message); gl = null; }
      canvas.dataset.renderer = kind;
    }
    function bind() {
      canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); if (dead) return; G = null; wake(); if (++lost > 2) to2d("Grafikkontext mehrfach verloren"); });
      canvas.addEventListener("webglcontextrestored", () => { if (dead || kind !== "webgl") return; try { build(); checked = false; frames = 0; wake(); } catch (e) { to2d(e.message); } });
    }

    // ---- Größe und Qualität
    let css = 0;
    function resize() {
      const w = canvas.clientWidth, h = canvas.clientHeight;
      css = Math.min(w, h);
      if (!css) return;
      const dpr = win.devicePixelRatio || 1, k = Math.min(dpr, css < 240 ? 3 : 2, (kind === "2d" ? 700 : QUALITY[q].px) / css);
      const W = Math.max(8, Math.round(w * k)), H = Math.max(8, Math.round(h * k));
      if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
      rectAt = -1e9;
    }
    function adapt(dt) {
      avg += (dt - avg) * .06;
      if (calm || kind !== "webgl") return;
      if (dt > 23) { fast = 0; if (++slow > 36 && q > 0) { q--; slow = 0; lifts++; resize(); } } else {
        slow = Math.max(0, slow - 1);
        if (++fast > 600 && q < cap && lifts < 3) { q++; fast = 0; resize(); }          // höchstens dreimal wieder hoch: kein Pendeln
      }
    }

    // ---- Zeiger: nur lauschen, nie etwas abfangen
    function move(e) {
      if (e.pointerType === "touch" && !ptr.down) return;
      const t = now(), dt = Math.max(4, t - ptr.t);
      if (ptr.on && dt < 120) { ptr.vx += ((e.clientX - ptr.x) / dt - ptr.vx) * .4; ptr.vy += ((e.clientY - ptr.y) / dt - ptr.vy) * .4; } else { ptr.vx = ptr.vy = 0; }
      ptr.on = true; ptr.x = e.clientX; ptr.y = e.clientY; ptr.t = t;
    }
    const gone = () => { ptr.on = ptr.down = false; ptr.vx = ptr.vy = 0; };
    listen(win, "pointermove", move, { passive: true });
    listen(doc.documentElement, "pointerleave", gone, { passive: true });
    listen(win, "blur", gone);
    listen(opt.area || canvas, "pointerdown", (e) => { ptr.down = true; move(e); pulse(.45); }, { passive: true });
    for (const n of ["pointerup", "pointercancel"]) listen(win, n, (e) => { ptr.down = false; if (e.pointerType === "touch") gone(); }, { passive: true });
    function pulse(s) { if (calm) return; pulses.unshift({ age: 0, s, e: 1 }); if (pulses.length > PULSES) pulses.length = PULSES; }

    // ---- Ein Bild
    function advance(dt) {
      const ease = (k) => 1 - Math.exp(-dt * k), amount = calm ? .12 : 1;
      for (const s of STATES) mix[s] += ((state === s ? 1 : 0) - mix[s]) * ease(2.6);
      const v = state === "speaking" && opt.voice ? opt.voice() : null;
      const inp = state === "listening" && opt.level ? clamp(opt.level() || 0, 0, 1) : 0;
      const to = v || { level: inp, low: inp * .4, mid: inp * .5, high: inp * .3 };
      // Die Spur ist schon geglättet: hier nur noch schnell folgen und am Ende weich ausklingen
      for (const k in au) au[k] += (to[k] - au[k]) * (v ? ease(to[k] > au[k] ? 60 : 26) : ease(3.4));
      if (v) for (const s of v.hits) pulse(s);
      for (const p of pulses) { p.age += dt; p.e = Math.min(1, p.age / .035) * Math.exp(-p.age * 2.5); }
      while (pulses.length && pulses[pulses.length - 1].age > 1.8) pulses.pop();

      // Zeiger: Lage des Orbs höchstens alle 250 ms neu lesen, nur wenn es einen Zeiger gibt
      let near = 0, look = [0, 0], push = [0, 0];
      const t = now();
      if (ptr.on && !calm && css) {
        if (!rect || t - rectAt > 250) { rect = canvas.getBoundingClientRect(); rectAt = t; }
        const R = css / 2 / EXT, a = attention((ptr.x - rect.left - rect.width / 2) / R, -(ptr.y - rect.top - rect.height / 2) / R);
        near = a.near; look = a.look;
        if (t - ptr.t < 80) push = [clamp(ptr.vx * 1.1, -1, 1) * near * .20, clamp(-ptr.vy * 1.1, -1, 1) * near * .20];
        if (near > .45 && S.near.x[0] < .25 && clock - noticed > 3) { noticed = clock; pulse(.38); }     // bemerkt, dass jemand kommt
      } else if (!calm) look = [.10 * Math.sin(phase[6]), .08 * Math.sin(phase[3] + 1)];                // schaut sich ruhig um
      S.near.step([near], dt); S.look.step(look, dt); S.drag.step(push, dt); S.press.step([ptr.down && near > .5 ? 1 : 0], dt);
      S.off.step([look[0] * .062 * near, look[1] * .062 * near], dt); S.bulge.step([look[0] * near, look[1] * near], dt);

      // Phasen einzeln fortschreiben: Ändert sich das Tempo, springt nichts
      const tempo = 1 + mix.thinking * 2.1 + mix.working * .9 + mix.listening * .25 - mix.offline * .6 - mix.error * .3;
      for (let i = 0; i < 12; i++) {
        const own = 1 + (i >= 8 ? au.mid * 2.6 + au.high * 1.6 : i >= 4 ? au.mid * 1.3 : au.low * .9) + S.near.x[0] * .25;
        phase[i] = (phase[i] + RATES[i] * tempo * own * amount * dt) % TAU;
      }
      flow = (flow + dt * amount * (.42 + mix.thinking * 1.2 + mix.working * 1.5 + au.mid * 1.8 + S.near.x[0] * .25)) % TAU;
      yaw = (yaw + dt * amount * (.045 + mix.thinking * .22 + mix.working * .12)) % TAU;
      clock += dt;

      // Alles für die Grafikkarte
      uni.uA.set([au.level, au.low, au.mid, au.high]);
      uni.uM.set([mix.listening, mix.thinking, mix.speaking, mix.working]);
      uni.uN.set([mix.approval, mix.error, mix.offline, calm ? 0 : 1]);
      uni.uP.set(phase); uni.uFlow = flow; uni.uNear = clamp(S.near.x[0], 0, 1);
      uni.uLook.set(S.look.x); uni.uOff.set(S.off.x); uni.uDrag.set(S.drag.x);
      for (let i = 0; i < PULSES; i++) { const p = pulses[i]; uni.uHit[2 * i] = p ? p.age : 9; uni.uHit[2 * i + 1] = p ? p.s * p.e : 0; }
      const b = S.bulge.x, bl = Math.hypot(b[0], b[1]), breath = calm ? 0 : .0065 * Math.sin(phase[8] * 1) + .004 * Math.sin(phase[10]);
      uni.uBulge.set([bl > 1e-4 ? b[0] / bl : 1, bl > 1e-4 ? b[1] / bl : 0, Math.min(bl, 1.3) * .040, breath + (calm ? 0 : au.level * .016) - S.press.x[0] * .018]);
      const ry = yaw + S.look.x[0] * .42, rx = .22 * Math.sin(phase[3]) - S.look.x[1] * .36, cy = Math.cos(ry), sy = Math.sin(ry), cx = Math.cos(rx), sx = Math.sin(rx);
      uni.uRot.set([cy, sx * sy, -cx * sy, 0, cx, sx, sy, -sx * cy, cx * cy]);
      for (let c = 0; c < 3; c++) for (let i = 0; i < 3; i++) {
        let x = COLORS.base[c][i];
        for (const [k, m] of [["think", mix.thinking * .8], ["off", mix.offline], ["err", mix.error], ["ask", mix.approval * .85]]) x += (COLORS[k][c][i] - x) * m;
        uni[`uC${c}`][i] = x;
      }
      const ask = calm ? 0 : mix.approval * .10 * Math.sin(phase[10] * 1);
      uni.uGlow = (1 + .10 * mix.thinking + .06 * mix.working + ask) * (1 - .38 * mix.offline) * (calm ? 1 + .25 * au.level : 1);
      const m = Math.min(canvas.width, canvas.height), base = clamp(m * .0068, 2.6, 8.5);
      uni.uRes.set([canvas.width, canvas.height]); uni.uSteps = QUALITY[q].steps;
      uni.uWide = base; uni.uThin = clamp(base * base * 1.35, 8, 60);                                  // feiner Kern, etwa ein Pixel breit
    }
    function frame(t) {
      raf = 0;
      if (!active()) return;
      raf = win.requestAnimationFrame(frame);
      const gap = calm ? 80 : css && css < 150 ? 30 : 0, dt = t - last;
      if (last && dt < gap - 2) return;
      if (last) adapt(dt);
      const step = last ? Math.min(.1, dt / 1000) : 1 / 60, a = now();
      last = t;
      if (!css) { resize(); if (!css) return; }
      advance(step);
      try {
        if (kind === "webgl") drawGl(canvas.width, canvas.height); else draw2d(canvas.width, canvas.height);
        frames++;
        if (!checked && frames > 1) check();
      } catch (e) { if (kind === "webgl") to2d(e.message); else finish(false); }
      cpu += (now() - a - cpu) * .06;
    }
    const active = () => !dead && !held && seen && !doc.hidden && (kind === "2d" || (kind === "webgl" && !!G));
    function wake() {                                     // genau eine Schleife, und nur solange jemand sie sehen kann
      if (active()) { if (!raf) { last = 0; raf = win.requestAnimationFrame(frame); } } else if (raf) { win.cancelAnimationFrame(raf); raf = 0; }
    }
    const ro = new win.ResizeObserver(resize);
    const io = win.IntersectionObserver ? new win.IntersectionObserver((l) => { for (const e of l) if (e.target === canvas) seen = e.isIntersecting; wake(); }) : null;
    listen(doc, "visibilitychange", () => { if (doc.hidden) gone(); wake(); });
    listen(reduce, "change", () => { calm = reduce.matches; if (calm) pulses.length = 0; });

    bind(); start();
    if (kind === "webgl") { ro.observe(canvas); if (io) io.observe(canvas); resize(); wake(); } else to2d("kein WebGL");

    return {
      set(o) { if (o && o.state !== undefined) state = STATES.includes(o.state) ? o.state : "idle"; },
      run(v) { held = !v; wake(); },
      pulse,
      destroy() {
        if (dead) return;
        dead = true; wake();
        cleanup.forEach((f) => f()); cleanup.length = 0;
        ro.disconnect(); if (io) io.disconnect();
        if (gl && !gl.isContextLost()) {
          if (G) { for (const k of ["body", "glass", "veil", "thread", "spark"]) gl.deleteProgram(G[k].p); for (const k of ["quad", "lines", "sheet", "dots"]) gl.deleteBuffer(G[k]); }
          const x = gl.getExtension("WEBGL_lose_context"); if (x) x.loseContext();
        }
        G = null;
      },
      get drawing() { return raf !== 0; },
      get renderer() { return kind; },
      stats: () => ({ renderer: kind, state, quality: q, width: canvas.width, height: canvas.height, css, frames, ms: avg, cpu, calm,
                      near: S.near.x[0], off: [...S.off.x], look: [...S.look.x], drag: [...S.drag.x], audio: { ...au }, pulses: pulses.length }),
      _fallback: () => to2d("Test"),
    };
  }

  return { create, spring, attention, parseWav, analyse, sample, createFollower, COLORS, STATES, RATES, QUALITY, EXT, HOP };
});
