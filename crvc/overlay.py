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
<title>CRVC - Voice Controller Overlay</title>
<style>
:root{--bg:#0f1220;--card:#181c2e;--line:#2a3050;--txt:#e9ecf8;--dim:#8f97b8;--pink:#d93be0;--ok:#3ddc84;--warn:#ffcc4d;--bad:#ff5c6c;--blue:#5aa9ff}
*{box-sizing:border-box}body{margin:0;font:15px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--txt)}
body.transparent{background:transparent}
header{display:flex;align-items:center;gap:12px;padding:12px 18px;border-bottom:1px solid var(--line)}
header h1{font-size:17px;margin:0;letter-spacing:.3px}.pill{padding:2px 10px;border-radius:99px;background:var(--card);border:1px solid var(--line);color:var(--dim);font-size:12px}
.pill.live{color:var(--ok);border-color:var(--ok)}
main{display:grid;grid-template-columns:minmax(260px,360px) 1fr;gap:16px;padding:16px}
@media(max-width:820px){main{grid-template-columns:1fr}}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.panel h2{font-size:12px;text-transform:uppercase;letter-spacing:1px;color:var(--dim);margin:0 0 10px}
#screen{width:100%;border-radius:8px;display:block;background:#000;min-height:200px}
.heard{font-size:24px;font-weight:650;min-height:34px}.partial{color:var(--dim);font-style:italic;min-height:20px}
.big{display:flex;gap:12px;margin-top:12px}.metric{flex:1;background:#11152a;border:1px solid var(--line);border-radius:10px;padding:10px}
.metric b{display:block;font-size:26px}.metric span{color:var(--dim);font-size:12px}
.hand{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.slot{background:#11152a;border:1px solid var(--line);border-radius:8px;padding:8px;text-align:center;min-height:58px}
.slot small{display:block;color:var(--dim);font-size:11px}.slot.unk{color:var(--dim)}
.elixir{height:18px;border-radius:9px;background:#2a1c33;overflow:hidden;margin-top:6px}
.elixir div{height:100%;background:linear-gradient(90deg,#b522c4,var(--pink));width:0;transition:width .15s}
.jobs{list-style:none;margin:0;padding:0;max-height:380px;overflow:auto}
.jobs li{display:flex;justify-content:space-between;gap:10px;padding:8px 10px;border-bottom:1px solid var(--line)}
.st{font-weight:700;font-size:12px;text-transform:uppercase}.st.done{color:var(--ok)}.st.failed{color:var(--bad)}.st.waiting,.st.running,.st.queued{color:var(--warn)}.st.cancelled{color:var(--dim)}
.detail{color:var(--dim);font-size:12px}
form{display:flex;gap:8px;margin-top:12px}input{flex:1;background:#11152a;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:10px;font-size:15px}
button{background:var(--blue);color:#06101f;border:0;border-radius:8px;padding:0 16px;font-weight:700;cursor:pointer}
.early{color:#ffd84d;font-weight:800;margin-right:6px}#pausedPill{display:none;color:var(--bad);border-color:var(--bad)}
.advice{border-color:var(--warn)}.advice b{font-size:30px;display:block;line-height:1.2}.advice.flash{background:#3a3313}.advice .go{color:var(--ok);font-weight:700}
.log{font:12px ui-monospace,Menlo,monospace;color:var(--dim);max-height:140px;overflow:auto;white-space:pre-wrap}
</style></head><body>
<header><h1>Voice-to-Action Controller</h1><span id="conn" class="pill">connecting</span><span id="fps" class="pill">- fps</span><span id="backend" class="pill"></span><span id="pausedPill" class="pill">PAUSED - say "resume"</span></header>
<main>
 <section class="panel"><h2>Game screen</h2><img id="screen" alt="live game capture"></section>
 <section style="display:flex;flex-direction:column;gap:16px">
  <div class="panel advice" id="advice"><h2>Suggested move</h2><b id="adv">No threat</b><div id="advwhy" class="detail">Say "suggest" any time, then "confirm" to play it</div></div>
  <div class="panel" id="deckPanel" style="display:none"><h2>Suggested deck</h2><div id="deck"></div></div>
  <div class="panel"><h2>Heard</h2><div id="heard" class="heard">Say a command, e.g. "Valkyrie middle, then fireball right bridge"</div>
   <div id="partial" class="partial"></div>
   <div id="zone" class="detail"></div>
   <div class="big"><div class="metric"><b id="react">-</b><span>reaction (speech end to tap)</span></div>
   <div class="metric"><b id="asr">-</b><span>speech recognition</span></div><div class="metric"><b id="decide">-</b><span>decide + tap</span></div></div>
   <form id="f"><input id="cmd" placeholder="Type a command (same grammar as voice)" autocomplete="off"><button>Send</button></form>
  </div>
  <div class="panel"><h2>Hand</h2><div id="hand" class="hand"></div>
   <h2 style="margin-top:14px">Elixir <span id="elx"></span></h2><div class="elixir"><div id="elxbar"></div></div></div>
  <div class="panel"><h2>Session stats</h2><div class="big" style="margin-top:0">
   <div class="metric"><b id="s_n">0</b><span>cards played</span></div>
   <div class="metric"><b id="s_med">-</b><span>median reaction</span></div>
   <div class="metric"><b id="s_early">0</b><span>fired before you finished speaking</span></div>
   <div class="metric"><b id="s_ok">-</b><span>success rate</span></div></div></div>
  <div class="panel"><h2>Actions</h2><ul id="jobs" class="jobs"></ul></div>
  <div class="panel"><h2>Log</h2><div id="log" class="log"></div></div>
 </section>
</main>
<script>
const $=id=>document.getElementById(id);
if(new URLSearchParams(location.search).has('transparent'))document.body.classList.add('transparent');
const jobs={},final={};
function stats(){const v=Object.values(final);const done=v.filter(j=>j.status==='done');
  $('s_n').textContent=done.length;$('s_early').textContent=done.filter(j=>j.early).length;
  $('s_ok').textContent=v.length?Math.round(100*done.length/v.length)+'%':'-';
  const r=done.filter(j=>j.latency).map(j=>j.latency.reaction_ms).sort((a,b)=>a-b);
  $('s_med').textContent=r.length?r[Math.floor(r.length/2)]+' ms':'-'}
function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function renderJob(j){
  let li=jobs[j.id];
  if(!li){li=document.createElement('li');jobs[j.id]=li;$('jobs').prepend(li)}
  const lat=j.latency?` | ${j.latency.reaction_ms} ms`:'';
  const ahead=j.ahead_ms?` | landed ${j.ahead_ms} ms before speech finished`:'';
  if(['done','failed','cancelled','unconfirmed'].includes(j.status))final[j.id]=j;stats();
  li.innerHTML=`<div><div>${j.early?'<span class="early">&#9889; early</span>':''}${esc(j.desc)}</div><div class="detail">${esc(j.detail||'')}${lat}${ahead}</div></div><span class="st ${esc(j.status)}">${esc(j.status)}</span>`;
  if(j.latency){$('react').textContent=j.latency.reaction_ms+' ms';$('asr').textContent=j.early?'early':(j.latency.asr_ms?j.latency.asr_ms+' ms':'typed');$('decide').textContent=(j.latency.decide_ms+j.latency.tap_ms).toFixed(0)+' ms'}
}
function connect(){
  const es=new EventSource('/events');
  es.onopen=()=>{$('conn').textContent='live';$('conn').className='pill live'};
  es.onerror=()=>{$('conn').textContent='reconnecting';$('conn').className='pill'};
  es.onmessage=e=>{const m=JSON.parse(e.data);
    if(m.type==='state'){
      $('fps').textContent=m.fps+' fps / '+m.capture_ms+' ms capture';
      $('hand').innerHTML=m.hand.map((s,i)=>`<div class="slot ${s.card?'':'unk'}"><small>slot ${i+1}</small>${esc(s.card||'unknown')}<small>${s.score}</small></div>`).join('');
      $('elx').textContent=m.elixir.toFixed(1);$('elxbar').style.width=(m.elixir*10)+'%';
    }else if(m.type==='heard'){$('heard').textContent='"'+m.text+'"';$('partial').textContent=m.commands.join('  |  ');}
    else if(m.type==='partial'){$('partial').textContent=m.text+' ...'}
    else if(m.type==='advice'){$('adv').textContent=m.card?m.card+' \u2192 '+m.where:'No threat, save elixir';
      $('advwhy').innerHTML=m.card?esc(m.reason)+(m.affordable?' <span class="go">say "confirm"</span>':' (waiting for elixir)'):'Say "suggest" any time, then "confirm" to play it';
      $('advice').classList.toggle('flash',!!m.highlight)}
    else if(m.type==='deck'){$('deckPanel').style.display='block';
      $('deck').innerHTML=`<b>${m.deck.map(esc).join(', ')}</b><div class="detail">average elixir ${m.old_avg} \u2192 ${m.avg} | from ${m.battles} battles<br>${m.reasons.map(esc).join('<br>')}</div>`}
    else if(m.type==='job'){renderJob(m)}
    else if(m.type==='zone'){$('zone').textContent=`zone: ${m.zone} → tile ${m.tile[0]},${m.tile[1]}${m.card?' ('+m.card+')':''}`}
    else if(m.type==='log'){const l=$('log');l.textContent=(m.msg+'\n'+l.textContent).slice(0,4000)}
    else if(m.type==='hello'){$('backend').textContent=m.backend}
    else if(m.type==='paused'){$('pausedPill').style.display=m.paused?'inline-block':'none'}
  };
}
connect();
setInterval(()=>{const i=new Image();i.onload=()=>{$('screen').src=i.src};i.src='/frame.jpg?'+Date.now()},150);
$('f').onsubmit=e=>{e.preventDefault();const t=$('cmd').value.trim();if(!t)return;
  fetch('/say',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:t})});$('cmd').value=''};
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
        if urlparse(self.path).path != "/say":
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

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        bus = self.controller.bus
        q = bus.subscribe()
        try:
            hello = {"type": "hello", "backend": self.controller.device.name}
            self.wfile.write(f"data: {json.dumps(hello)}\n\n".encode())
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
