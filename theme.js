/* Общая настройка внешнего вида для всех Mini App (index, join, sub). Всё хранится на устройстве. */
(()=>{
const D=document,R=D.documentElement,tg=window.Telegram&&Telegram.WebApp,$=id=>D.getElementById(id);
const ls={get:k=>{try{return localStorage.getItem(k)}catch(e){return null}},set:(k,v)=>{try{localStorage.setItem(k,v);return 1}catch(e){return 0}},del:k=>{try{localStorage.removeItem(k)}catch(e){}}};
const buzz=()=>{try{tg.HapticFeedback.impactOccurred('light')}catch(e){}};
const ACC=['#4f6bed','#0d9488','#e11d48','#d97706','#7c3aed','#475569','#0ea5e9','#16a34a','#db2777','#ea580c','#84cc16','#111827','#06b6d4','#f43f5e','#8b5cf6','#a16207'];
const BGS=['','#ffffff','#fdf6e3','#e8f0fe','#fce7f3','#0f1115','#000000','#1a1023','#0b1d2a'];
const GR=['linear-gradient(160deg,#667eea,#764ba2)','linear-gradient(160deg,#f093fb,#f5576c)','linear-gradient(160deg,#4facfe,#00f2fe)','linear-gradient(160deg,#43e97b,#38f9d7)','linear-gradient(160deg,#fa709a,#fee140)','linear-gradient(160deg,#232526,#414345)'];
const KEYS=['mode','acc','bg','wp','wpd','wpbl','r','fs'];
const num=(k,d)=>{const v=ls.get(k);return v==null||v===''||isNaN(+v)?d:+v};
const lum=h=>{const n=parseInt(h.slice(1),16),f=c=>{c/=255;return c<=.03928?c/12.92:Math.pow((c+.055)/1.055,2.4)};return .2126*f(n>>16)+.7152*f(n>>8&255)+.0722*f(n&255)};
const accent=()=>{let v=ls.get('acc')||'';return v[0]==='#'?v:ACC[+v]||ACC[0]};

const st=D.createElement('style');st.textContent=`
main{zoom:var(--fs,1)}
.btn,.card .fk,.bdg.win{color:var(--on,#fff)!important}
.cr .card,.cr .tasks,.cr .wr,.cr .step,.cr input:not([type=range]):not([type=color]),.cr textarea,.cr .btn,.cr .ib,.cr .seg,.cr .th,.cr .cd div,.cr .t a,.cr .add button,.cr .pop,.cr .chk-btn{border-radius:var(--r)!important}
.pop{width:min(290px,calc(100vw - 36px));max-height:min(72vh,580px);overflow-y:auto;overscroll-behavior:contain}
.dots{flex-wrap:wrap}
.cdot{position:relative;width:28px;height:28px;border-radius:50%;overflow:hidden;margin:0;background:conic-gradient(red,#ff0,lime,cyan,blue,magenta,red);box-shadow:0 0 0 2px var(--sf)}
.pop .cdot input{position:absolute;inset:-8px;width:44px;height:44px;padding:0!important;border:0!important;opacity:0;cursor:pointer}
.pop label.rg{display:grid;gap:2px;margin:0 0 8px;font-size:13px;font-weight:500;color:var(--mu)}
.pop .wp{margin-top:10px}
`;D.head.appendChild(st);

/* разметка: если на странице нет шапки с настройками, создаём свою кнопку */
let pop=$('pop');
if(!pop){const b=D.createElement('button');b.id='ap';b.className='ib';b.style.cssText='position:fixed;top:calc(env(safe-area-inset-top,0px) + 12px);right:12px;z-index:25';b.innerHTML='<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 0 1 0 16z" fill="currentColor"/></svg>';pop=D.createElement('div');pop.id='pop';pop.className='pop';pop.style.cssText='position:fixed;top:calc(env(safe-area-inset-top,0px) + 60px);right:12px;z-index:25';D.body.append(b,pop)}
if(!$('wall')){const w=D.createElement('div');w.id='wall';w.className='wall';D.body.prepend(w)}
pop.innerHTML=`<p>Тема</p><div class="seg" id="sm" style="--n:3"><i class="th"></i><button data-v="auto">Авто</button><button data-v="light">Светлая</button><button data-v="dark">Тёмная</button></div>
<p>Цвет акцента</p><div class="dots" id="dots"></div>
<p style="margin-top:14px">Цвет фона</p><div class="dots" id="bgs"></div>
<p style="margin-top:14px">Обои</p><div class="dots" id="gr"></div>
<div class="wp"><button id="wpb">Своё фото</button><button id="wpr">Убрать</button></div><input type="file" id="wpf" accept="image/*" hidden>
<label class="rg">Затемнение обоев<input type="range" id="wpd" min="0" max="90"></label>
<label class="rg">Размытие обоев<input type="range" id="wpbl" min="0" max="20"></label>
<label class="rg">Скругление углов<input type="range" id="rr" min="0" max="28"></label>
<label class="rg">Размер текста<input type="range" id="fs" min="85" max="125"></label>
<div class="wp"><button id="rs">Сбросить всё</button></div>`;

function set(k,v){R.classList.add('tt');v==null||v===''&&k!=='acc'&&k!=='mode'?ls.del(k):ls.set(k,v);apply();setTimeout(()=>R.classList.remove('tt'),480)}
function dot(box,c,key,fn){const b=D.createElement('button');b.style.setProperty('--c',c);b.dataset.k=key;b.onclick=()=>{fn();buzz()};box.appendChild(b)}
ACC.forEach(c=>dot($('dots'),c,c,()=>set('acc',c)));
BGS.forEach(c=>dot($('bgs'),c||'linear-gradient(135deg,#fff 50%,#0f1115 50%)',c,()=>set('bg',c)));
GR.forEach((g,i)=>dot($('gr'),g,'g'+i,()=>set('wp','g'+i)));
$('dots').insertAdjacentHTML('beforeend','<label class="cdot" title="Свой цвет"><input type="color" id="cpa"></label>');
$('bgs').insertAdjacentHTML('beforeend','<label class="cdot" title="Свой цвет"><input type="color" id="cpb"></label>');
$('cpa').oninput=e=>set('acc',e.target.value);
$('cpb').oninput=e=>set('bg',e.target.value);
[...$('sm').querySelectorAll('button')].forEach(b=>b.onclick=()=>{set('mode',b.dataset.v);buzz()});
requestAnimationFrame(()=>requestAnimationFrame(()=>$('sm').classList.add('rdy')));
[['wpd','wpd'],['wpbl','wpbl'],['rr','r'],['fs','fs']].forEach(([i,k])=>$(i).oninput=e=>set(k,e.target.value));
const tq=$('tq');if(tq)tq.onclick=()=>{set('mode',R.dataset.t==='dark'?'light':'dark');buzz()};
$('rs').onclick=()=>{KEYS.forEach(ls.del);apply();buzz()};
$('wpr').onclick=()=>{set('wp',null);buzz()};

/* свои обои: фото ужимается и хранится на устройстве; если не влезло, пробуем меньше */
function flash(t){const b=$('wpb');b.textContent=t;setTimeout(()=>b.textContent='Своё фото',2200)}
function load(f){const img=new Image(),u=URL.createObjectURL(f);
  img.onload=()=>{URL.revokeObjectURL(u);
    for(const [px,q] of [[1280,.82],[960,.7],[720,.6],[480,.5]]){
      const k=Math.min(1,px/Math.max(img.width,img.height)),c=D.createElement('canvas');c.width=Math.round(img.width*k);c.height=Math.round(img.height*k);
      c.getContext('2d').drawImage(img,0,0,c.width,c.height);
      if(ls.set('wp',c.toDataURL('image/jpeg',q))){apply();return}}
    flash('Фото не поместилось')};
  img.onerror=()=>{URL.revokeObjectURL(u);flash('Не удалось открыть фото')};img.src=u}
$('wpb').onclick=()=>$('wpf').click();
$('wpf').onchange=e=>{const f=e.target.files&&e.target.files[0];e.target.value='';if(f)load(f)};

/* открытие панели */
const ap=$('ap');if(ap)ap.onclick=e=>{e.stopPropagation();pop.classList.toggle('on')};
D.addEventListener('click',e=>{if(!pop.contains(e.target))pop.classList.remove('on')});

function sync(){
  const a=accent().toLowerCase(),bg=(ls.get('bg')||'').toLowerCase(),wp=ls.get('wp'),m=ls.get('mode')||'auto';
  const on=(sel,v)=>D.querySelectorAll(sel+' button').forEach(b=>b.classList.toggle('on',b.dataset.k===v));
  on('#dots',a);on('#bgs',bg);on('#gr',wp||'-');
  const u=(id,v)=>{const e=$(id);if(e&&e!==D.activeElement)e.value=v};
  u('wpd',num('wpd',45));u('wpbl',num('wpbl',0));u('rr',num('r',14));u('fs',num('fs',100));u('cpa',a);u('cpb',/^#[0-9a-f]{6}$/.test(bg)?bg:'#f4f5f7');
  const bs=[...$('sm').querySelectorAll('button')],i=Math.max(0,bs.findIndex(b=>b.dataset.v===m));
  $('sm').style.setProperty('--i',i);bs.forEach((b,j)=>b.classList.toggle('on',j===i));
  $('wpr').style.display=wp?'':'none';
}
function apply(){
  const m=ls.get('mode')||'auto',sys=(tg&&tg.colorScheme)||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light'),dark=m==='auto'?sys==='dark':m==='dark';
  R.dataset.t=dark?'dark':'light';
  const a=accent(),bg=ls.get('bg'),r=num('r',-1),wp=ls.get('wp'),w=$('wall');
  R.style.setProperty('--a',a);R.style.setProperty('--on',lum(a)>.5?'#111':'#fff');
  bg?R.style.setProperty('--bg',bg):R.style.removeProperty('--bg');
  R.classList.toggle('cr',r>=0);if(r>=0)R.style.setProperty('--r',r+'px');
  R.style.setProperty('--fs',num('fs',100)/100);
  w.style.backgroundImage=!wp?'':wp[0]==='g'?GR[+wp.slice(1)]:'url('+wp+')';w.classList.toggle('on',!!wp);
  w.style.setProperty('--dim',num('wpd',45)/100);w.style.setProperty('--bl',num('wpbl',0)+'px');
  R.classList.toggle('hasw',!!wp);
  try{const c=getComputedStyle(R).getPropertyValue('--bg').trim();tg.setHeaderColor(c);tg.setBackgroundColor(c)}catch(e){}
  sync();
}
apply();
try{tg.onEvent('themeChanged',apply)}catch(e){}
try{matchMedia('(prefers-color-scheme:dark)').addEventListener('change',apply)}catch(e){}
})();
