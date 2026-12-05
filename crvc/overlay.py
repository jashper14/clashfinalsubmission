"""Live overlay: a local web page (http://localhost:8765) that shows what was
heard, what was played, hand, elixir and reaction time.  Works as an OBS
"Browser Source" for streamers, and has a text box for typed commands.

Standard library only (Server-Sent Events, no websockets dependency).
"""

from __future__ import annotations

import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .arena import resolve
from .controller import Controller, encode_jpeg

PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CRVC Battle Desk</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Lilita+One&family=Nunito:wght@700;800;900&display=swap" rel="stylesheet">
<style>
:root{--sky:#1b4f9c;--deep:#0d2a5c;--ink:#081a3a;--panel:#14376f;--panel2:#0f2c5a;--edge:#061331;
--gold:#ffcf3f;--gold-d:#c98b00;--blue:#43a4ff;--blue-d:#1666c4;--pink:#e040d8;--pink-d:#8f1a8f;
--red:#ff4b55;--red-d:#a3121c;--green:#5fdc4a;--green-d:#2b8a1c;--txt:#fff;--dim:#a9c3ec}
*{box-sizing:border-box}
body{margin:0;color:var(--txt);font:700 15px/1.35 Nunito,"Segoe UI",sans-serif;
 background:var(--deep) repeating-linear-gradient(135deg,rgba(255,255,255,.035) 0 22px,transparent 22px 44px);min-height:100vh}
body.transparent{background:transparent}
.t{font-family:"Lilita One","Arial Black",sans-serif;font-weight:400;letter-spacing:.5px;
 text-shadow:0 2px 0 var(--edge),2px 0 0 var(--edge),-2px 0 0 var(--edge),0 -2px 0 var(--edge),0 4px 0 rgba(0,0,0,.35)}
header{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 16px;background:linear-gradient(#2a6ad0,#1b4f9c);
 border-bottom:4px solid var(--edge);box-shadow:0 4px 0 rgba(0,0,0,.25)}
header h1{margin:0 10px 0 0;font-size:26px}
.chip{font:800 12px Nunito,sans-serif;text-transform:uppercase;padding:4px 10px;border-radius:6px;background:var(--ink);
 border:2px solid var(--edge);color:var(--dim)}
.chip.live{color:var(--green)}#pausedPill{display:none;color:var(--red)}
#mic.on{color:var(--green)}#mic.off{color:var(--red)}
.banner{margin:14px 16px 0;padding:12px 18px;border-radius:10px;border:3px solid var(--edge);display:flex;align-items:center;
 justify-content:space-between;gap:12px;box-shadow:0 5px 0 var(--edge);background:var(--panel)}
.banner b{font-size:28px}.banner span{color:var(--dim)}
.banner.battle{background:linear-gradient(#c8312f,#8e1a1f)}.banner.over{background:linear-gradient(#4a4f63,#2b2f3d)}
.banner.home,.banner.starting{background:linear-gradient(#e6a400,#b77700)}
main{display:grid;grid-template-columns:minmax(260px,380px) 1fr;gap:16px;padding:16px}
@media(max-width:860px){main{grid-template-columns:1fr}}
.col{display:flex;flex-direction:column;gap:16px}
.panel{background:var(--panel);border:3px solid var(--edge);border-radius:10px;padding:12px 14px 14px;
 box-shadow:inset 0 2px 0 rgba(255,255,255,.12),0 5px 0 var(--edge)}
.panel h2{margin:-12px -14px 12px;padding:6px 14px;font-size:18px;background:var(--panel2);border-bottom:3px solid var(--edge);border-radius:7px 7px 0 0}
#screen{width:100%;display:block;border:3px solid var(--edge);border-radius:6px;background:#000;min-height:220px}
.heard{font-size:24px;min-height:34px}.partial{color:var(--dim);font-style:italic;min-height:20px}
.detail{color:var(--dim);font-size:12.5px}
.row{display:flex;gap:10px;margin-top:12px;flex-wrap:wrap}
.stat{flex:1;min-width:110px;background:var(--ink);border:2px solid var(--edge);border-radius:8px;padding:8px 10px;text-align:center}
.stat b{display:block;font-size:24px}.stat span{color:var(--dim);font-size:11.5px;text-transform:uppercase}
.hand{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.slot{aspect-ratio:3/4;background:linear-gradient(#2c6fd6,#174a9b);border:3px solid var(--edge);border-radius:8px;
 display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:4px;font-size:13px;
 box-shadow:inset 0 0 0 2px rgba(255,255,255,.18)}
.slot small{color:var(--dim);font-size:10.5px}.slot.unk{background:var(--ink);color:var(--dim)}
.elixir{display:flex;align-items:center;gap:8px;margin-top:6px}
.drop{width:38px;height:38px;flex:none;border-radius:50% 50% 50% 0;transform:rotate(-45deg);background:var(--pink);
 border:3px solid var(--edge);display:flex;align-items:center;justify-content:center}
.drop span{transform:rotate(45deg);font-size:18px}
.cells{flex:1;display:grid;grid-template-columns:repeat(10,1fr);gap:3px;background:var(--ink);border:3px solid var(--edge);border-radius:8px;padding:3px}
.cells i{height:18px;border-radius:3px;background:#2b1640}.cells i.on{background:var(--pink);box-shadow:inset 0 3px 0 rgba(255,255,255,.35)}
.jobs{list-style:none;margin:0;padding:0;max-height:330px;overflow:auto}
.jobs li{display:flex;justify-content:space-between;gap:10px;padding:8px 6px;border-bottom:2px solid var(--panel2)}
.st{font:800 11px Nunito,sans-serif;text-transform:uppercase;padding:2px 7px;border-radius:5px;height:fit-content;border:2px solid var(--edge)}
.st.done{background:var(--green-d)}.st.failed{background:var(--red-d)}.st.waiting,.st.running,.st.queued{background:var(--gold-d)}.st.cancelled,.st.unconfirmed{background:var(--ink)}
.early{color:var(--gold);margin-right:6px}
form{display:flex;gap:8px;margin-top:12px}
input{flex:1;background:var(--ink);color:#fff;border:3px solid var(--edge);border-radius:8px;padding:10px;font:700 15px Nunito,sans-serif}
.btn{font:400 18px "Lilita One","Arial Black",sans-serif;color:#fff;border:3px solid var(--edge);border-radius:9px;padding:8px 18px;cursor:pointer;
 background:var(--blue);box-shadow:inset 0 -5px 0 var(--blue-d),0 4px 0 var(--edge);text-shadow:0 2px 0 var(--edge)}
.btn:active{transform:translateY(3px);box-shadow:inset 0 -3px 0 var(--blue-d),0 1px 0 var(--edge)}
.btn.gold{background:var(--gold);box-shadow:inset 0 -5px 0 var(--gold-d),0 4px 0 var(--edge)}
.btn.green{background:var(--green);box-shadow:inset 0 -5px 0 var(--green-d),0 4px 0 var(--edge)}
.btn.red{background:var(--red);box-shadow:inset 0 -5px 0 var(--red-d),0 4px 0 var(--edge)}
.advice b{font-size:28px;display:block}.advice.flash{background:#6b5410}.advice .go{color:var(--green)}
.log{font:12px Consolas,monospace;color:var(--dim);max-height:130px;overflow:auto;white-space:pre-wrap}
#report{display:none;position:fixed;inset:0;background:rgba(4,12,30,.78);z-index:9;overflow:auto;padding:24px 12px}
#report .sheet{max-width:860px;margin:0 auto;background:var(--panel);border:4px solid var(--edge);border-radius:14px;box-shadow:0 8px 0 var(--edge)}
#report .top{padding:14px 18px;background:linear-gradient(#2a6ad0,#1b4f9c);border-bottom:4px solid var(--edge);border-radius:10px 10px 0 0;
 display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
#report .top b{font-size:30px}#report .body{padding:16px 18px 20px}
.timeline{display:flex;height:26px;border:3px solid var(--edge);border-radius:7px;overflow:hidden;margin:8px 0 4px}
.timeline i{flex:1}.p-pushing{background:var(--red)}.p-defending{background:var(--blue)}.p-sitting{background:var(--gold)}.p-short{background:var(--dim)}
.key{display:flex;gap:14px;font-size:12px;color:var(--dim)}.key i{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:4px;vertical-align:-1px;border:2px solid var(--edge)}
.tips{margin:8px 0 0;padding-left:20px}.tips li{margin:6px 0}
.prob{height:22px;background:var(--ink);border:3px solid var(--edge);border-radius:7px;overflow:hidden}.prob div{height:100%;background:var(--green)}
h3{margin:18px 0 4px;font-size:19px}
</style></head><body>
<header><h1 class="t">Battle Desk</h1><span id="conn" class="chip">connecting</span><span id="mic" class="chip">mic</span>
<span id="fps" class="chip">- fps</span><span id="backend" class="chip"></span><span id="pausedPill" class="chip">paused: say "resume"</span></header>
<div id="banner" class="banner home"><div><b id="phaseT" class="t">Home</b><br><span id="phaseS">Say "battle" to start a match</span></div>
 <div><button class="btn gold" id="bBattle">Battle</button> <button class="btn red" id="bEnd" style="display:none">End match</button>
 <button class="btn green" id="bNext" style="display:none">Next battle</button></div></div>
<main>
 <section class="col"><div class="panel"><h2 class="t">Arena</h2><img id="screen" alt="live game capture"></div>
  <div class="panel"><h2 class="t">Hand</h2><div id="hand" class="hand"></div>
   <div class="elixir"><div class="drop"><span id="elx" class="t">0</span></div><div class="cells" id="cells"></div></div></div></section>
 <section class="col">
  <div class="panel advice" id="advice"><h2 class="t">Next move</h2><b id="adv" class="t">No threat</b><div id="advwhy" class="detail">Say "suggest" any time, then "confirm" to play it</div></div>
  <div class="panel" id="deckPanel" style="display:none"><h2 class="t">Deck idea</h2><div id="deck"></div></div>
  <div class="panel"><h2 class="t">Callout</h2><div id="heard" class="heard t">"Valkyrie middle, then fireball right bridge"</div>
   <div id="partial" class="partial"></div><div id="zone" class="detail"></div>
   <div class="row"><div class="stat"><b id="react" class="t">-</b><span>reaction</span></div>
   <div class="stat"><b id="asr" class="t">-</b><span>speech</span></div><div class="stat"><b id="decide" class="t">-</b><span>decide + tap</span></div></div>
   <form id="f"><input id="cmd" placeholder="Type a command" autocomplete="off"><button class="btn">Send</button></form></div>
  <div class="panel"><h2 class="t">This session</h2><div class="row" style="margin-top:0">
   <div class="stat"><b id="s_n" class="t">0</b><span>cards played</span></div><div class="stat"><b id="s_med" class="t">-</b><span>median reaction</span></div>
   <div class="stat"><b id="s_early" class="t">0</b><span>landed mid-sentence</span></div><div class="stat"><b id="s_ok" class="t">-</b><span>success</span></div></div></div>
  <div class="panel"><h2 class="t">Plays</h2><ul id="jobs" class="jobs"></ul></div>
  <div class="panel"><h2 class="t">Log</h2><div id="log" class="log"></div></div>
 </section>
</main>
<div id="report"><div class="sheet"><div class="top"><b class="t">Battle report</b><span id="rWhen" class="detail"></span>
 <div><button class="btn green" id="rWon">I won</button> <button class="btn red" id="rLost">I lost</button></div></div>
 <div class="body"><div class="row" id="rStats" style="margin-top:0"></div>
 <h3 class="t">How the match went</h3><div class="detail">Each block is 10 seconds, grouped by k-means on elixir held, elixir spent and where you played</div>
 <div class="timeline" id="rTime"></div>
 <div class="key"><span><i class="p-pushing"></i>pushing</span><span><i class="p-defending"></i>defending</span><span><i class="p-sitting"></i>sitting on elixir</span></div>
 <h3 class="t">Win model</h3><div id="rModel"></div>
 <h3 class="t">What to fix</h3><ul class="tips" id="rTips"></ul>
 <h3 class="t">Cards played</h3><div id="rCards" class="detail"></div>
 <div style="margin-top:18px;display:flex;gap:10px;flex-wrap:wrap"><button class="btn green" id="rNext">Next battle (mic on)</button><button class="btn" id="rClose">Close</button></div>
 </div></div></div>
<script>
const $=id=>document.getElementById(id);
if(new URLSearchParams(location.search).has('transparent'))document.body.classList.add('transparent');
$('cells').innerHTML='<i></i>'.repeat(10);
const jobs={},final={};
function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function act(a){return fetch('/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:a})})}
function stats(){const v=Object.values(final);const done=v.filter(j=>j.status==='done');
  $('s_n').textContent=done.length;$('s_early').textContent=done.filter(j=>j.early).length;
  $('s_ok').textContent=v.length?Math.round(100*done.length/v.length)+'%':'-';
  const r=done.filter(j=>j.latency).map(j=>j.latency.reaction_ms).sort((a,b)=>a-b);
  $('s_med').textContent=r.length?r[Math.floor(r.length/2)]+' ms':'-'}
function renderJob(j){let li=jobs[j.id];
  if(!li){li=document.createElement('li');jobs[j.id]=li;$('jobs').prepend(li)}
  const lat=j.latency?` · ${j.latency.reaction_ms} ms`:'';const ahead=j.ahead_ms?` · ${j.ahead_ms} ms before you finished`:'';
  if(['done','failed','cancelled','unconfirmed'].includes(j.status))final[j.id]=j;stats();
  li.innerHTML=`<div><div>${j.early?'<span class="early">early</span>':''}${esc(j.desc)}</div><div class="detail">${esc(j.detail||'')}${lat}${ahead}</div></div><span class="st ${esc(j.status)}">${esc(j.status)}</span>`;
  if(j.latency){$('react').textContent=j.latency.reaction_ms+' ms';$('asr').textContent=j.early?'early':(j.latency.asr_ms?j.latency.asr_ms+' ms':'typed');$('decide').textContent=(j.latency.decide_ms+j.latency.tap_ms).toFixed(0)+' ms'}}
const PH={home:['Home','Say "battle" to start a match'],starting:['Starting','Tapped Battle, finding a match'],
 battle:['Battle','Listening for your callouts'],over:['Match over','Microphone is off. Nothing is heard or recorded']};
function phase(p){const [t,s]=PH[p]||[p,''];$('banner').className='banner '+p;$('phaseT').textContent=t;$('phaseS').textContent=s;
  $('bBattle').style.display=(p==='home'||p==='starting')?'':'none';$('bEnd').style.display=p==='battle'?'':'none';$('bNext').style.display=p==='over'?'':'none'}
const NICE={plays_per_min:'play rate',spent_per_min:'elixir spent per minute',leak_share:'time at full elixir',avg_elixir:'elixir held',attack_share:'attacking',lane_balance:'using both lanes',voice_accuracy:'voice accuracy'};
function report(m){$('report').style.display='block';$('rWhen').textContent=m.time;
  const mm=Math.floor(m.duration_s/60)+':'+String(m.duration_s%60).padStart(2,'0');
  const acc=m.heard?Math.round(100*(m.heard-m.voice_errors)/m.heard)+'%':'-';
  const tiles=[[mm,'length'],[m.plays,'cards played'],[m.elixir_spent,'elixir spent'],[m.leak_s+' s','at full elixir'],
   [acc,'callouts understood'],[m.median_reaction_ms!=null?m.median_reaction_ms+' ms':'-','median reaction']];
  $('rStats').innerHTML=tiles.map(([b,s])=>`<div class="stat"><b class="t">${esc(b)}</b><span>${esc(s)}</span></div>`).join('');
  $('rTime').innerHTML=m.phases.map(p=>`<i class="p-${p.phase.split(' ')[0]}" title="${p.t}s: ${esc(p.phase)}"></i>`).join('');
  const md=m.model;
  $('rModel').innerHTML=md.ready?`<div class="prob"><div style="width:${md.win_prob*100}%"></div></div>
   <div class="detail">Win chance from how you played: <b>${Math.round(md.win_prob*100)}%</b>. Logistic regression trained on your ${md.labelled} labelled matches (fits ${Math.round(md.train_accuracy*100)}% of them).
   ${md.hurt.length?'Hurt you: '+md.hurt.map(k=>NICE[k]).join(', ')+'. ':''}${md.helped.length?'Helped: '+md.helped.map(k=>NICE[k]).join(', ')+'.':''}</div>`
   :`<div class="detail">Learning from you: ${md.labelled} labelled match${md.labelled==1?'':'es'} so far, ${md.need} more (with at least one win and one loss) and it starts predicting. Press "I won" or "I lost" above, or set a Clash Royale API token and it labels matches by itself.</div>`;
  $('rTips').innerHTML=m.insights.map(t=>`<li>${esc(t)}</li>`).join('');
  $('rCards').textContent=Object.entries(m.cards).sort((a,b)=>b[1]-a[1]).map(([c,n])=>`${c} ×${n}`).join('   ')||'none'}
function connect(){const es=new EventSource('/events');
  es.onopen=()=>{$('conn').textContent='live';$('conn').className='chip live'};
  es.onerror=()=>{$('conn').textContent='reconnecting';$('conn').className='chip'};
  es.onmessage=e=>{const m=JSON.parse(e.data);
    if(m.type==='state'){$('fps').textContent=m.fps+' fps';
      $('hand').innerHTML=m.hand.map((s,i)=>`<div class="slot ${s.card?'':'unk'}"><small>${i+1}</small><span class="t">${esc(s.card||'?')}</span><small>${s.score}</small></div>`).join('');
      $('elx').textContent=Math.floor(m.elixir);[...$('cells').children].forEach((c,i)=>c.classList.toggle('on',i<Math.floor(m.elixir)))}
    else if(m.type==='heard'){$('heard').textContent='"'+m.text+'"';$('partial').textContent=m.commands.join('  |  ')}
    else if(m.type==='partial'){$('partial').textContent=m.text+' ...'}
    else if(m.type==='advice'){$('adv').textContent=m.card?m.card+' \u2192 '+m.where:'No threat, save elixir';
      $('advwhy').innerHTML=m.card?esc(m.reason)+(m.affordable?' <span class="go">say "confirm"</span>':' (waiting for elixir)'):'Say "suggest" any time, then "confirm" to play it';
      $('advice').classList.toggle('flash',!!m.highlight)}
    else if(m.type==='deck'){$('deckPanel').style.display='block';
      $('deck').innerHTML=`<b>${m.deck.map(esc).join(', ')}</b><div class="detail">average elixir ${m.old_avg} \u2192 ${m.avg} · from ${m.battles} battles<br>${m.reasons.map(esc).join('<br>')}</div>`}
    else if(m.type==='job'){renderJob(m)}
    else if(m.type==='zone'){$('zone').textContent=`zone: ${m.zone} → tile ${m.tile[0]},${m.tile[1]}${m.card?' ('+m.card+')':''}`}
    else if(m.type==='log'){const l=$('log');l.textContent=(m.msg+'\n'+l.textContent).slice(0,4000)}
    else if(m.type==='hello'){$('backend').textContent=m.backend;phase(m.phase);mic(m.mic)}
    else if(m.type==='paused'){$('pausedPill').style.display=m.paused?'inline-block':'none'}
    else if(m.type==='phase'){phase(m.phase);if(m.phase==='battle')$('report').style.display='none'}
    else if(m.type==='mic'){mic(m.on)}
    else if(m.type==='report'){report(m)}
    else if(m.type==='result'){$('rWhen').textContent+=` · labelled ${m.result?'won':'lost'} (${m.source})`}
  }}
function mic(on){if(on==null)return;$('mic').textContent=on?'mic on':'mic off';$('mic').className='chip '+(on?'on':'off')}
connect();
setInterval(()=>{const i=new Image();i.onload=()=>{$('screen').src=i.src};i.src='/frame.jpg?'+Date.now()},150);
$('f').onsubmit=e=>{e.preventDefault();const t=$('cmd').value.trim();if(!t)return;
  fetch('/say',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:t})});$('cmd').value=''};
$('bBattle').onclick=()=>act('battle');$('bEnd').onclick=()=>act('end');
$('bNext').onclick=$('rNext').onclick=()=>{act('next');$('report').style.display='none'};
$('rClose').onclick=()=>$('report').style.display='none';
$('rWon').onclick=()=>act('won');$('rLost').onclick=()=>act('lost');
</script></body></html>"""


def annotate(frame, controller: Controller):
    """Draw where the controller just tapped (card slot -> arena target)."""
    import time

    import cv2

    taps = [t for t in controller.taps if time.time() - t["t"] < 2.0]
    advice = controller.advice
    if not taps and not advice:
        return frame
    out = frame.copy()
    scale = max(1, frame.shape[0] // 640)
    if advice:
        target = resolve(advice.location, advice.card)
        p = controller.cfg.layout_for(frame.shape[1], frame.shape[0]).arena_rect.to_pixel(target.tx, target.ty)
        cv2.circle(out, p, 20 * scale, (0, 255, 0), 3 * scale)
        cv2.putText(out, advice.card.name, (max(p[0] - 40 * scale, 4), p[1] - 26 * scale), cv2.FONT_HERSHEY_SIMPLEX,
                    0.6 * scale, (0, 255, 0), 2 * scale, cv2.LINE_AA)
    for t in taps:
        age = time.time() - t["t"]
        r = int((14 + age * 20) * scale)
        cv2.circle(out, (t["x"], t["y"]), r, (0, 255, 255), 3 * scale)
        cv2.drawMarker(out, (t["x"], t["y"]), (0, 0, 255), cv2.MARKER_CROSS, 18 * scale, 3 * scale)
        cv2.putText(out, t["label"], (t["x"] + r + 4, t["y"] + 6), cv2.FONT_HERSHEY_SIMPLEX,
                    0.6 * scale, (0, 255, 255), 2 * scale, cv2.LINE_AA)
    return out


class _Handler(BaseHTTPRequestHandler):
    controller: Controller = None  # set by serve()

    def log_message(self, *args):  # keep the console clean
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        if path == "/frame.jpg":
            snap = self.controller.snap
            if snap.frame is None:
                return self._send(204, b"", "image/jpeg")
            return self._send(200, encode_jpeg(annotate(snap.frame, self.controller)), "image/jpeg")
        if path == "/history":
            return self._send(200, json.dumps(self.controller.history).encode(), "application/json")
        if path == "/events":
            return self._events()
        return self._send(404, b"not found", "text/plain")

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/action":
            return self._action()
        if path != "/say":
            return self._send(404, b"not found", "text/plain")
        length = int(self.headers.get("Content-Length") or 0)
        if length > 10_000:
            return self._send(413, b"too large", "text/plain")
        raw = self.rfile.read(length).decode("utf-8", "replace")
        try:
            text = json.loads(raw).get("text", "")
        except (json.JSONDecodeError, AttributeError):
            text = parse_qs(raw).get("text", [""])[0]
        cmds = self.controller.submit_text(str(text)[:300])
        return self._send(200, json.dumps([c.describe() for c in cmds]).encode(), "application/json")

    def _action(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1000:
            return self._send(413, b"too large", "text/plain")
        try:
            action = json.loads(self.rfile.read(length).decode("utf-8", "replace")).get("action", "")
        except (json.JSONDecodeError, AttributeError):
            return self._send(400, b"bad request", "text/plain")
        c = self.controller
        if action == "battle":
            c.start_battle()
        elif action == "end":
            c.match.end_now()
        elif action == "next":
            c.home()
        elif action in ("won", "lost"):
            c.set_result(int(action == "won"))
        else:
            return self._send(400, b"unknown action", "text/plain")
        return self._send(200, b"ok", "text/plain")

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        bus = self.controller.bus
        q = bus.subscribe()
        try:
            hello = {"type": "hello", "backend": self.controller.device.name, "phase": self.controller.match.phase,
                     "mic": getattr(self.controller, "mic_live", None)}
            self.wfile.write(f"data: {json.dumps(hello)}\n\n".encode())
            if self.controller.match.phase == "over" and self.controller.last_report:
                late = {"type": "report", **self.controller.last_report}
                self.wfile.write(f"data: {json.dumps(late, default=str)}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                    self.wfile.write(f"data: {json.dumps(msg, default=str)}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            bus.unsubscribe(q)


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        import sys

        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError)):
            return  # browser tab closed / refreshed
        super().handle_error(request, client_address)


def serve(controller: Controller, port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    handler = type("Handler", (_Handler,), {"controller": controller})
    for attempt in range(20):  # port busy (e.g. an old run still open)? try the next one
        try:
            server = _QuietServer((host, port + attempt), handler)
            break
        except OSError:
            if attempt == 19:
                raise
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="overlay", daemon=True).start()
    return server
