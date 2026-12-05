"""Interactive Focus Bento Grid cho dashboard phao E-PO.

6 thẻ thông số: 1 thẻ Mở rộng (Active) + 5 thẻ Thu gọn (Compact).
Click thẻ thu gọn -> hoán đổi vị trí với thẻ đang mở rộng bằng FLIP animation.
"""
import json
import re
import unicodedata

import pandas as pd
import streamlit.components.v1 as components

# Đường cong điện áp pin LiFePO4 4S (12.8V danh định) -> % dung lượng ước tính
LIFEPO4_4S_CURVE = [
    (10.0, 0), (12.0, 5), (12.5, 9), (12.8, 14), (12.9, 17),
    (13.0, 30), (13.1, 40), (13.2, 70), (13.3, 90), (13.4, 99), (13.6, 100),
]
CHARGING_CURRENT_A = 0.05  # dòng > ngưỡng này coi là đang sạc


def battery_pct(volt: float) -> int:
    """Nội suy tuyến tính % pin từ điện áp (LiFePO4 4S)."""
    pts = LIFEPO4_4S_CURVE
    if volt <= pts[0][0]:
        return 0
    if volt >= pts[-1][0]:
        return 100
    for (v0, p0), (v1, p1) in zip(pts, pts[1:]):
        if v0 <= volt <= v1:
            return int(round(p0 + (p1 - p0) * (volt - v0) / (v1 - v0)))
    return 0


def _norm(s) -> str:
    s = unicodedata.normalize("NFD", str(s)).replace("đ", "d").replace("Đ", "D")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def light_info(val):
    """Trả về (key, nhãn tiếng Việt). key: on | blink | off | lost."""
    if val is None or (not isinstance(val, str) and pd.isna(val)):
        return "lost", "Mất kết nối"
    s = _norm(val)
    if s in ("", "none", "null", "undefined", "nan", "na", "matketnoi", "loi", "error", "offline"):
        return "lost", "Mất kết nối"
    if "nhapnhay" in s or "blink" in s or "flash" in s:
        return "blink", "Nhấp nháy"
    if s in ("1", "true", "on", "bat", "sang", "mo", "den", "batden", "dangsang", "dangbat"):
        return "on", "Đang sáng"
    if s in ("0", "false", "off", "tat", "tatden", "khongsang", "dangtat"):
        return "off", "Đang tắt"
    return "on", str(val)  # trạng thái khác: hiển thị nguyên chữ gốc


def _f(x) -> float:
    try:
        v = float(x)
        return 0.0 if v != v else v
    except Exception:
        return 0.0


def build_bento_data(latest, is_alert: bool, charge_txt: str) -> dict:
    volt = _f(latest["DienAp"])
    amp = _f(latest["DongDien"])
    key, label = light_info(latest["TrangThaiDen"])

    charge_val, charge_unit = charge_txt, ""
    m = re.match(r"^(\d+(?:[.,]\d+)?)\s+([^\d:]+)$", charge_txt.strip())
    if m:
        charge_val, charge_unit = m.group(1), m.group(2)

    return {
        "tilt": _f(latest["GocNghieng"]),
        "volt": volt,
        "pct": battery_pct(volt),
        "amp": amp,
        "wh": _f(latest["SanLuong"]),
        "charge_val": charge_val,
        "charge_unit": charge_unit,
        "charging": amp > CHARGING_CURRENT_A,
        "light_key": key,
        "light_label": label,
        "alert": bool(is_alert),
    }


def render_bento(data: dict, colors: dict, height: int = 560):
    css_vars = ";".join(f"--{k}:{v}" for k, v in colors.items())
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = TEMPLATE.replace("/*DATA*/null", payload).replace("/*VARS*/", css_vars)
    components.html(html, height=height, scrolling=False)


TEMPLATE = r"""<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8">
<style>
@import url('https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;500;600;700&display=swap');
:root{/*VARS*/}
*{box-sizing:border-box;margin:0;padding:0}
html,body{background:transparent;color:var(--text);overflow:hidden;
  font-family:'Be Vietnam Pro',-apple-system,'Segoe UI',sans-serif}
.grid{display:grid;gap:14px;padding:2px;
  grid-template-columns:repeat(4,minmax(0,1fr));grid-template-rows:repeat(3,170px)}

/* ---------- Vị trí ô ---------- */
.is-active{grid-column:1/3;grid-row:1/4}
.slot-0{grid-column:3/5;grid-row:1}
.slot-1{grid-column:3;grid-row:2}.slot-2{grid-column:4;grid-row:2}
.slot-3{grid-column:3;grid-row:3}.slot-4{grid-column:4;grid-row:3}
@media (max-width:820px){
  .grid{grid-template-columns:repeat(2,minmax(0,1fr));grid-template-rows:520px repeat(3,162px)}
  .is-active{grid-column:1/3;grid-row:1}
  .slot-0{grid-column:1/3;grid-row:2}
  .slot-1{grid-column:1;grid-row:3}.slot-2{grid-column:2;grid-row:3}
  .slot-3{grid-column:1;grid-row:4}.slot-4{grid-column:2;grid-row:4}
}

/* ---------- Thẻ ---------- */
.card{position:relative;overflow:hidden;min-width:0;background:var(--panel);
  border:1px solid var(--line);border-radius:16px;box-shadow:var(--shadow);outline:none;
  transition:border-color .2s ease,background-color .2s ease,box-shadow .2s ease}
.card::before{content:"";position:absolute;left:0;top:0;bottom:0;width:4px;
  background:var(--accent,var(--volt));opacity:0;transition:opacity .28s ease;z-index:2}
.card.is-active::before{opacity:1}
.card:not(.is-active){cursor:pointer}
.card:not(.is-active):hover,.card:not(.is-active):focus-visible{
  border-color:var(--volt);box-shadow:0 0 0 1px var(--volt),0 6px 18px rgba(0,0,0,.18)}
.card.settling{z-index:5}
.card.settling::before{opacity:0;transition:none}

.c-compact,.c-active{height:100%;transition:opacity .28s ease}
.card.settling .c-compact,.card.settling .c-active{opacity:0;transition:none}
.card:not(.is-active) .c-active{display:none}
.card.is-active .c-compact{display:none}

/* ---------- Compact ---------- */
.c-compact{padding:16px 18px;display:flex;flex-direction:column;justify-content:space-between}
.k-head{display:flex;align-items:center;gap:8px;font-size:.85rem;font-weight:500;color:var(--muted)}
.k-head svg{flex:none;color:var(--accent)}
.k-val{font-size:2rem;font-weight:600;letter-spacing:-.6px;line-height:1.1;
  font-variant-numeric:tabular-nums;display:flex;align-items:baseline;flex-wrap:wrap;gap:0 4px}
.k-val.txt{font-size:1.35rem;letter-spacing:-.2px;align-items:center}
.k-val small{font-size:.95rem;font-weight:500;color:var(--muted)}
.k-desc{font-size:.78rem;color:var(--muted);line-height:1.4;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}

/* ---------- Active ---------- */
.c-active{padding:22px 26px 18px 30px;display:flex;flex-direction:column;min-height:0}
.a-head{display:flex;align-items:center;gap:8px;font-size:.95rem;font-weight:500;color:var(--muted)}
.a-head svg{color:var(--accent)}
.a-val{font-size:3.6rem;font-weight:600;line-height:1.05;letter-spacing:-1.5px;margin:8px 0 10px;
  font-variant-numeric:tabular-nums;display:flex;align-items:center;flex-wrap:wrap;gap:6px 0}
.a-val.txt{font-size:2.3rem;letter-spacing:-.6px}
.a-val small{font-size:1.5rem;font-weight:500;color:var(--muted);margin-left:5px;letter-spacing:0}
sup.deg{font-size:.5em;font-weight:500;color:var(--muted);vertical-align:top;
  line-height:1.15;margin-left:3px;letter-spacing:0}
.badge{display:inline-flex;align-items:center;gap:8px;align-self:flex-start;
  font-size:.88rem;font-weight:600;color:var(--b);padding:6px 14px;border-radius:999px;
  background:color-mix(in srgb,var(--b) 14%,transparent)}
.badge i{width:8px;height:8px;border-radius:50%;background:var(--b)}
.pct{display:inline-block;font-size:.8rem;font-weight:600;letter-spacing:0;line-height:1;
  color:var(--pc);padding:5px 10px;border-radius:999px;margin-left:10px;
  background:color-mix(in srgb,var(--pc) 15%,transparent);white-space:nowrap}
.k-val .pct{font-size:.72rem;padding:4px 8px;margin-left:6px}
.dot{display:inline-block;width:11px;height:11px;border-radius:50%;margin-right:10px;flex:none}
.dot.glow{box-shadow:0 0 10px currentColor}
.a-desc{font-size:.85rem;color:var(--muted);line-height:1.55;margin-top:12px;max-width:46ch}
.a-visual{flex:1;min-height:0;display:flex;align-items:center;justify-content:center;margin-top:6px}
.a-visual svg{width:100%;height:100%;max-height:100%}
@media (max-width:820px){
  .a-val{font-size:2.9rem}.a-val.txt{font-size:2rem}
  .c-active{padding:18px 18px 14px 22px}
  .a-desc{font-size:.8rem;line-height:1.5;margin-top:10px}
}

/* ---------- Hoạt ảnh SVG ---------- */
@keyframes bob{0%,100%{transform:translateY(-3px)}50%{transform:translateY(5px)}}
@keyframes drift{from{transform:translateX(0)}to{transform:translateX(-60px)}}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes flash{0%,100%{opacity:1}50%{opacity:.2}}
@keyframes pulse{0%,100%{opacity:.5;transform:scale(1)}50%{opacity:1;transform:scale(1.15)}}
@keyframes beam{0%,100%{opacity:.08}50%{opacity:.3}}
.bob{animation:bob 3.6s ease-in-out infinite}
.wave1{animation:drift 3.2s linear infinite}
.wave2{animation:drift 5s linear infinite reverse}
.spin{animation:spin 3s linear infinite}
.flash{animation:flash 1s ease-in-out infinite}
.glow{animation:pulse 1.8s ease-in-out infinite}
.beam{animation:beam 1.8s ease-in-out infinite}
@media (prefers-reduced-motion:reduce){*{animation:none!important}}
</style></head>
<body>
<div class="grid" id="grid"></div>
<script>
(function(){
const D = /*DATA*/null;
const f=(n,d)=>Number(n).toFixed(d);
const fWh=n=>{const v=Number(n);if(!v)return '0.0';if(Math.abs(v)<1)return v.toFixed(4);if(Math.abs(v)<10)return v.toFixed(2);return v.toFixed(1);};
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pctColor=p=>p<20?'var(--alert)':(p<50?'var(--energy)':'var(--ok)');

/* ---------- Icon ---------- */
const ic=p=>`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;
const ICON={
  tilt:ic('<path d="M3 20h18M3 20 17 6M9 20a8 8 0 0 0-2.3-5.7"/>'),
  volt:ic('<path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z"/>'),
  amp:ic('<path d="M17.7 7.7a2.5 2.5 0 1 1 1.8 4.3H2"/><path d="M9.6 4.6A2 2 0 1 1 11 8H2"/><path d="M12.6 19.4A2 2 0 1 0 14 16H2"/>'),
  wh:ic('<rect x="1" y="6" width="18" height="12" rx="2"/><line x1="23" y1="13" x2="23" y2="11"/><path d="M11 6 7 12h6l-4 6"/>'),
  charge:ic('<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>'),
  light:ic('<path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.3 1 2.3h6c0-1 .4-1.8 1-2.3A7 7 0 0 0 12 2z"/>')
};

/* ---------- Sóng ---------- */
function wave(y,x0,n,closed){
  let p=`M${x0} ${y} q 15 -9 30 0`+' t 30 0'.repeat(n);
  return closed?p+` V 230 H ${x0} Z`:p;
}

/* ---------- Hình minh họa chuyển động ---------- */
function tiltSvg(){
  const a=Math.max(-60,Math.min(60,D.tilt));
  const lamp=D.alert?'var(--alert)':'var(--ok)';
  return `<svg viewBox="0 0 240 210" preserveAspectRatio="xMidYMid meet">
    <line x1="10" y1="125" x2="230" y2="125" stroke="var(--muted)" stroke-dasharray="3 5" opacity=".5"/>
    <path class="wave2" d="${wave(129,-120,16,true)}" fill="var(--water)" opacity=".3"/>
    <g class="bob"><g transform="rotate(${a} 120 125)">
      <line x1="120" y1="52" x2="120" y2="30" stroke="var(--muted)" stroke-width="3" stroke-linecap="round"/>
      <circle cx="120" cy="23" r="8" fill="${lamp}"/>
      <rect x="97" y="50" width="46" height="132" rx="21" fill="#ff7a3d"/>
      <rect x="97" y="86" width="46" height="16" fill="#fff4e8"/>
      <rect x="97" y="136" width="46" height="16" fill="#fff4e8" opacity=".9"/>
    </g></g>
    <path class="wave1" d="${wave(125,-120,16,true)}" fill="var(--water)" opacity="${'var(--wop)'}" stroke="var(--volt)" stroke-width="2"/>
  </svg>`;
}
function voltSvg(){
  const maxV=D.volt<=5?5:(D.volt<=15?15:30);
  const ratio=Math.max(0,Math.min(1,D.volt/maxV));
  const col=D.volt<=0.1?'var(--muted)':(D.volt<2.5?'var(--energy)':'var(--volt)');
  const arcLen=219.9,dash=(arcLen*ratio).toFixed(1);
  const deg=(-90+180*ratio).toFixed(1);
  return `<svg viewBox="0 0 240 190">
    <path d="M50 135 A70 70 0 0 1 190 135" fill="none" stroke="var(--line)" stroke-width="14" stroke-linecap="round"/>
    <path d="M50 135 A70 70 0 0 1 190 135" fill="none" stroke="${col}" stroke-width="14" stroke-linecap="round" stroke-dasharray="${dash} ${arcLen}"/>
    <g transform="rotate(${deg} 120 135)">
      <line x1="120" y1="135" x2="120" y2="76" stroke="var(--text)" stroke-width="3.5" stroke-linecap="round"/>
    </g>
    <circle cx="120" cy="135" r="7" fill="${col}"/>
    <circle cx="120" cy="135" r="14" fill="${col}" opacity=".18" class="${D.volt>0.1?'glow':''}" style="transform-origin:120px 135px"/>
    <text x="50" y="158" text-anchor="middle" fill="var(--muted)" font-size="11">0V</text>
    <text x="120" y="48" text-anchor="middle" fill="var(--muted)" font-size="11">${maxV/2}V</text>
    <text x="190" y="158" text-anchor="middle" fill="var(--muted)" font-size="11">${maxV}V</text>
    <text x="120" y="176" text-anchor="middle" fill="var(--text)" font-size="14" font-weight="600">${f(D.volt,2)} V đầu vào</text>
  </svg>`;
}
function turbSvg(){
  const on=D.amp>0.02,dur=on?Math.max(0.5,Math.min(8,3/D.amp)):6;
  const blades=[0,120,240].map(r=>`<path transform="rotate(${r} 100 80)" d="M100 80 C 90 52 94 26 100 8 C 106 26 110 52 100 80Z" fill="var(--volt)"/>`).join('');
  return `<svg viewBox="0 0 200 200">
    <path d="M97 84 L103 84 L106 182 L94 182Z" fill="var(--muted)" opacity=".7"/>
    <g class="spin" style="transform-origin:100px 80px;animation-duration:${dur}s;animation-play-state:${on?'running':'paused'}">${blades}</g>
    <circle cx="100" cy="80" r="8" fill="var(--panel)" stroke="var(--volt)" stroke-width="3"/>
    <path class="wave1" d="${wave(178,-120,16,true)}" fill="var(--water)" opacity="var(--wop)" stroke="var(--volt)" stroke-width="2"/>
  </svg>`;
}
function energyStep(v){return v<1?1:(v<10?10:100);}
function energySvg(){
  const step=energyStep(D.wh),prog=(D.wh%step)/step,next=(Math.floor(D.wh/step)+1)*step,w=Math.max(4,200*prog);
  const pctTxt=prog*100<1&&prog>0?(prog*100).toFixed(2):Math.round(prog*100);
  return `<svg viewBox="0 0 240 200">
    <g class="glow" style="transform-origin:120px 70px">
      <circle cx="120" cy="70" r="50" fill="var(--energy)" opacity=".16"/>
      <circle cx="120" cy="70" r="36" fill="none" stroke="var(--energy)" stroke-width="3"/>
      <polygon points="127,42 104,76 118,76 112,100 137,64 122,64" fill="var(--energy)"/>
    </g>
    <path class="wave1" d="${wave(128,-120,16,false)}" fill="none" stroke="var(--volt)" stroke-width="2" opacity=".8"/>
    <path class="wave2" d="${wave(140,-120,16,false)}" fill="none" stroke="var(--volt)" stroke-width="2" opacity=".45"/>
    <text x="20" y="160" fill="var(--muted)" font-size="11">Mốc tiếp theo: ${next} Wh</text>
    <text x="220" y="160" text-anchor="end" fill="var(--text)" font-size="11" font-weight="600">${pctTxt}%</text>
    <rect x="20" y="168" width="200" height="10" rx="5" fill="var(--line)"/>
    <rect x="20" y="168" width="${w}" height="10" rx="5" fill="var(--energy)"/>
  </svg>`;
}
function clockSvg(){
  const n=new Date(),s=n.getSeconds()+n.getMilliseconds()/1000,m=n.getMinutes()*60+s,h=(n.getHours()%12)*3600+m;
  const hand=(len,w,cyc,t,col)=>`<line x1="100" y1="100" x2="100" y2="${100-len}" stroke="${col}" stroke-width="${w}" stroke-linecap="round" style="transform-origin:100px 100px;animation:spin ${cyc}s linear infinite;animation-delay:-${t}s"/>`;
  let ticks='';for(let i=0;i<12;i++)ticks+=`<line x1="100" y1="22" x2="100" y2="${i%3?27:32}" stroke="var(--muted)" stroke-width="${i%3?2:3}" stroke-linecap="round" transform="rotate(${i*30} 100 100)"/>`;
  return `<svg viewBox="0 0 200 200">
    <circle cx="100" cy="100" r="92" fill="none" stroke="var(--line)" stroke-width="6"/>
    ${D.charging?`<circle cx="100" cy="100" r="92" fill="none" stroke="var(--ok)" stroke-width="6" stroke-linecap="round" stroke-dasharray="150 430" style="transform-origin:100px 100px;animation:spin 3s linear infinite"/>`:''}
    <circle cx="100" cy="100" r="82" fill="var(--bg)"/>
    ${ticks}
    ${hand(46,5,43200,h,'var(--text)')}
    ${hand(64,3.5,3600,m,'var(--text)')}
    ${hand(70,2,60,s,'var(--energy)')}
    <circle cx="100" cy="100" r="5" fill="var(--energy)"/>
  </svg>`;
}
function lightSvg(){
  const k=D.light_key,on=(k==='on'||k==='blink');
  const col=on?'var(--energy)':(k==='lost'?'var(--alert)':'#4a5b6c');
  const dur=k==='blink'?'0.8s':'1.8s';
  return `<svg viewBox="0 0 200 200">
    ${on?`<polygon class="beam" style="animation-duration:${dur}" points="100,71 0,34 0,108" fill="var(--energy)"/><polygon class="beam" style="animation-duration:${dur}" points="100,71 200,34 200,108" fill="var(--energy)"/>`:''}
    ${on?`<circle class="glow" style="transform-origin:100px 71px;animation-duration:${dur}" cx="100" cy="71" r="34" fill="var(--energy)" opacity=".4"/>`:''}
    <polygon points="78,182 122,182 112,84 88,84" fill="#e8eef4"/>
    <polygon points="85.3,110 114.7,110 116.8,130 83.2,130" fill="var(--alert)"/>
    <polygon points="81.1,150 118.9,150 121,170 79,170" fill="var(--alert)"/>
    <polygon points="84,58 100,42 116,58" fill="var(--muted)"/>
    <rect x="88" y="58" width="24" height="26" rx="3" fill="${col}" ${k==='lost'?'stroke="var(--alert)" stroke-dasharray="3 3"':''}/>
    ${k==='lost'?'<text x="100" y="78" text-anchor="middle" font-size="20" font-weight="700" fill="#fff">!</text>':''}
    <path class="wave1" d="${wave(182,-120,16,true)}" fill="var(--water)" opacity="var(--wop)" stroke="var(--volt)" stroke-width="2"/>
  </svg>`;
}

/* ---------- Định nghĩa 6 thẻ ---------- */
function build(){
  const lk=D.light_key,LC={on:'var(--energy)',blink:'var(--energy)',off:'var(--muted)',lost:'var(--alert)'}[lk];
  const ll=D.light_label;
  let tl='Ngưỡng an toàn là ±35°. Số liệu lấy từ cảm biến góc IMU theo thời gian thực.';
  if(D.alert)tl+=' Phao đang ở mức cảnh báo — nên kiểm tra và hỗ trợ phao sớm.';
  else if(Math.abs(D.tilt)>25)tl+=' Góc nghiêng đang tiến gần ngưỡng, cần theo dõi thêm.';
  const vb=D.volt<=0.1?['Chưa có điện áp vào','var(--muted)']:D.volt<2.5?['Điện áp đầu vào thấp','var(--energy)']:D.charging?['Đang cấp điện ổn định','var(--ok)']:['Có điện áp đầu vào','var(--volt)'];
  const chargeTxt=D.charge_unit===''&&String(D.charge_val).length>8;
  return {
    tilt:{title:'Góc nghiêng phao',accent:D.alert?'var(--alert)':'var(--ok)',
      val:`${f(D.tilt,1)}<sup class="deg">°</sup>`,short:'Ngưỡng an toàn ±35° · cảm biến IMU',
      badge:[D.alert?'Cảnh báo lật phao':'Phao đang ổn định',D.alert?'var(--alert)':'var(--ok)'],long:tl,visual:tiltSvg()},
    volt:{title:'Điện áp đầu vào',accent:'var(--volt)',val:`${f(D.volt,2)}<small>V</small>`,
      short:'Nguồn cấp từ cụm Hybrid gió – sóng',
      badge:vb,long:'Điện áp đầu vào đo trực tiếp từ hệ thống thu năng lượng Hybrid (gió – sóng biển) cấp vào bộ chuyển đổi và nạp cho thiết bị hàng hải.',visual:voltSvg()},
    amp:{title:'Dòng nạp tuabin',accent:'var(--volt)',val:`${f(D.amp,2)}<small>A</small>`,short:'Máy phát năng lượng sóng biển',
      badge:D.charging?['Tuabin đang phát điện','var(--ok)']:['Tuabin chưa nạp','var(--muted)'],
      long:'Dòng điện do tuabin năng lượng sóng nạp vào pin. Cánh quạt minh họa quay nhanh hơn khi dòng nạp lớn hơn.',visual:turbSvg()},
    wh:{title:'Tổng sản lượng',accent:'var(--energy)',val:`${fWh(D.wh)}<small>Wh</small>`,short:'Tích lũy từ khi thả phao',
      badge:D.charging?['Đang tích lũy năng lượng','var(--energy)']:['Sản lượng đã ghi nhận','var(--muted)'],
      long:`Tổng điện năng mà hệ thống đã thu được từ sóng biển kể từ khi thả phao. Thanh tiến trình thể hiện quãng đến mốc ${energyStep(D.wh)} Wh kế tiếp.`,visual:energySvg()},
    charge:{title:'Thời gian sạc',accent:'var(--ok)',txt:chargeTxt,
      val:`${esc(D.charge_val)}${D.charge_unit?`<small>${esc(D.charge_unit)}</small>`:''}`,short:'Thời gian nạp pin của tuabin',
      badge:D.charging?['Đang sạc','var(--ok)']:['Chưa sạc','var(--muted)'],
      long:'Thời gian nạp pin của tuabin ghi nhận từ cảm biến. Vòng xanh quanh đồng hồ quay khi pin đang được sạc.',visual:clockSvg()},
    light:{title:'Trạng thái đèn',accent:LC,txt:true,
      val:`<span class="dot ${(lk==='on'||lk==='blink')?'glow':''}" style="background:${LC};color:${LC}"></span>${esc(ll)}`,short:'Đèn tín hiệu hàng hải',
      badge:[lk==='lost'?'Mất kết nối':(lk==='off'?'Đèn đang tắt':lk==='blink'?'Đèn đang nhấp nháy':'Đèn đang sáng'),LC],
      long:lk==='lost'?'Không nhận được dữ liệu trạng thái đèn từ phao. Hãy kiểm tra kết nối cảm biến và đường truyền.':'Đèn tín hiệu giúp tàu thuyền nhận biết vị trí phao vào ban đêm hoặc khi tầm nhìn kém.',visual:lightSvg()}
  };
}

const compactHtml=c=>`<div class="c-compact"><div class="k-head">${ICON[c.id]}<span>${c.title}</span></div>
  <div class="k-val ${c.txt?'txt':''}">${c.val}${c.extra||''}</div><div class="k-desc">${c.short}</div></div>`;
const activeHtml=c=>`<div class="c-active"><div class="a-head">${ICON[c.id]}<span>${c.title}</span></div>
  <div class="a-val ${c.txt?'txt':''}">${c.val}${c.extra||''}</div>
  <span class="badge" style="--b:${c.badge[1]}"><i></i>${c.badge[0]}</span>
  <p class="a-desc">${c.long}</p><div class="a-visual">${c.visual}</div></div>`;

/* ---------- Trạng thái (lưu để không mất khi dữ liệu làm mới) ---------- */
const ORDER=['tilt','volt','amp','wh','charge','light'],KEY='epo_bento_v1';
const store={get(){try{return window.localStorage.getItem(KEY)}catch(e){return null}},
             set(v){try{window.localStorage.setItem(KEY,v)}catch(e){}}};
function loadState(){
  try{const s=JSON.parse(store.get());
    if(s&&ORDER.includes(s.active)&&Array.isArray(s.slots)&&s.slots.length===5
       &&[s.active,...s.slots].slice().sort().join()===ORDER.slice().sort().join())return s;}catch(e){}
  return {active:'tilt',slots:['volt','amp','wh','charge','light']};
}
const state=loadState();
const grid=document.getElementById('grid'),defs=build(),els={};

ORDER.forEach(id=>{
  const c=defs[id];c.id=id;
  const el=document.createElement('div');
  el.className='card';el.tabIndex=0;el.setAttribute('role','button');
  el.style.setProperty('--accent',c.accent);
  el.innerHTML=compactHtml(c)+activeHtml(c);
  el.addEventListener('click',()=>select(id));
  el.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select(id);}});
  grid.appendChild(el);els[id]=el;
});

function applyLayout(){
  ORDER.forEach(id=>{
    const el=els[id],act=id===state.active;
    el.classList.toggle('is-active',act);
    for(let i=0;i<5;i++)el.classList.remove('slot-'+i);
    if(!act)el.classList.add('slot-'+state.slots.indexOf(id));
    el.setAttribute('aria-pressed',act);
  });
}
function fit(){
  try{if(window.frameElement)window.frameElement.style.height=(grid.offsetHeight+6)+'px';}catch(e){}
}

/* ---------- FLIP animation ---------- */
const reduce=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;
function select(id){
  if(id===state.active)return;
  const old=state.active,first={};
  ORDER.forEach(k=>first[k]=els[k].getBoundingClientRect());
  state.slots[state.slots.indexOf(id)]=old;state.active=id;
  store.set(JSON.stringify(state));
  const movers=[id,old];
  if(!reduce)movers.forEach(k=>{els[k].classList.add('settling');});
  applyLayout();
  if(reduce)return;
  const EASE='cubic-bezier(0.22, 1, 0.36, 1)',DUR=420;
  ORDER.forEach(k=>{
    const el=els[k],a=first[k],b=el.getBoundingClientRect();
    const dx=a.left-b.left,dy=a.top-b.top,sx=a.width/b.width,sy=a.height/b.height;
    if(!dx&&!dy&&sx===1&&sy===1)return;
    const anim=el.animate([
      {transformOrigin:'top left',transform:`translate(${dx}px,${dy}px) scale(${sx},${sy})`},
      {transformOrigin:'top left',transform:'none'}
    ],{duration:DUR,easing:EASE});
    if(movers.includes(k)){
      const done=()=>requestAnimationFrame(()=>el.classList.remove('settling'));
      anim.onfinish=done;anim.oncancel=done;
    }
  });
}

applyLayout();fit();
window.addEventListener('resize',fit);
})();
</script></body></html>
"""

