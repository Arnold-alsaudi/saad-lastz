"""Local dashboard: http://127.0.0.1:8765"""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import bot
import brain
import db

PORT = 8765

PAGE = r"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LastZ Bot</title>
<style>
  :root { --bg:#f6f7f9; --card:#fff; --line:#e4e7ec; --text:#1d2430; --muted:#6b7280; --accent:#2f6fed; --ok:#1f9d55; --warn:#d97706; --bad:#dc2626; }
  @media (prefers-color-scheme: dark) { :root { --bg:#14171c; --card:#1c2027; --line:#2b313b; --text:#e6e9ef; --muted:#9aa3b2; --accent:#5b8dff; } }
  * { box-sizing:border-box; }
  body { margin:0; font:15px/1.5 "Segoe UI", Tahoma, sans-serif; background:var(--bg); color:var(--text); }
  header { display:flex; align-items:center; gap:14px; padding:18px 28px; border-bottom:1px solid var(--line); background:var(--card); }
  header h1 { font-size:18px; margin:0; font-weight:600; }
  .pill { font-size:13px; padding:3px 10px; border-radius:999px; border:1px solid var(--line); color:var(--muted); }
  .pill.on { color:var(--ok); border-color:var(--ok); } .pill.err { color:var(--bad); border-color:var(--bad); } .pill.busy { color:var(--accent); border-color:var(--accent); }
  main { display:grid; grid-template-columns: 340px 1fr; gap:20px; padding:24px 28px; max-width:1280px; }
  @media (max-width: 900px) { main { grid-template-columns: 1fr; } }
  section { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:18px 20px; }
  section h2 { font-size:14px; margin:0 0 14px; color:var(--muted); font-weight:600; }
  .row { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:8px 0; border-top:1px solid var(--line); }
  .row:first-of-type { border-top:0; }
  label { cursor:pointer; }
  input[type=number] { width:80px; padding:5px 8px; border:1px solid var(--line); border-radius:6px; background:transparent; color:var(--text); font:inherit; }
  input[type=text] { flex:1; padding:7px 10px; border:1px solid var(--line); border-radius:6px; background:transparent; color:var(--text); font:inherit; }
  button { font:inherit; padding:8px 16px; border-radius:8px; border:1px solid var(--line); background:var(--card); color:var(--text); cursor:pointer; }
  button.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
  button.stop { background:var(--bad); border-color:var(--bad); color:#fff; }
  .big { width:100%; padding:11px; font-size:16px; margin-bottom:6px; }
  .muted { color:var(--muted); font-size:13px; }
  table { width:100%; border-collapse:collapse; font-size:14px; }
  th, td { text-align:right; padding:8px 6px; border-top:1px solid var(--line); vertical-align:top; }
  th { color:var(--muted); font-weight:600; border-top:0; }
  .reply { font-family: Consolas, monospace; font-size:13px; direction:ltr; text-align:left; unicode-bidi:isolate; }
  .search { display:flex; gap:8px; margin-top:12px; } .search input[type=text] { min-width:0; } .search input[type=number] { width:72px; }
  .s-done { color:var(--ok); } .s-failed, .s-notfound { color:var(--bad); } .s-searching, .s-queued { color:var(--accent); } .s-skipped { color:var(--warn); }
  pre { margin:0; max-height:260px; overflow:auto; font:12.5px/1.6 Consolas, monospace; direction:ltr; text-align:left; color:var(--muted); }
  .stack > section + section { margin-top:20px; }
  .stats { display:flex; gap:22px; } .stats b { display:block; font-size:20px; }
</style>
</head>
<body>
<header>
  <h1>LastZ Bot</h1>
  <span id="state" class="pill">…</span>
  <span id="capture" class="pill">…</span>
  <span id="detail" class="muted"></span>
</header>
<main>
  <div class="stack">
    <section>
      <button id="toggle" class="big">…</button>
      <div class="muted" id="toggleHint"></div>
    </section>
    <section>
      <h2>البوت بيسمع فين ومن مين</h2>
      <div class="row"><label><input type="checkbox" id="open_to_all"> يرد على أي حد يبعتله في الخاص</label></div>
      <div class="row"><span>محادثة واحدة بس (لو مقفول فوق)</span><input type="text" id="conversation" style="max-width:140px"></div>
      <div class="row"><span>مسموح لهم يبعتوا أوامر</span><input type="text" id="allowed" style="max-width:160px"></div>
      <div class="muted">افصل الأسماء بفاصلة. الحساب نفسه مسموح دايمًا.</div>
    </section>
    <section>
      <h2>الأوامر</h2>
      <div class="row"><span>علامة الأمر</span><input type="text" id="prefix" style="max-width:60px"></div>
      <div class="row"><span>أمر البيانات</span><input type="text" id="info_words" style="max-width:160px"></div>
      <div class="row"><span>أمر الموقع</span><input type="text" id="where_words" style="max-width:160px"></div>
      <div class="muted" id="cmdHint"></div>
    </section>
    <section>
      <h2>الإعدادات</h2>
      <div class="row"><span>سيرفرك (لو الأمر من غير رقم)</span><input type="number" id="home_server"></div>
      <div class="row"><span>السيرفرات المسموحة</span><span><input type="number" id="min_server"> لـ <input type="number" id="max_server"></span></div>
      <div class="row"><span>أقصى عدد طلبات في الدقيقة</span><input type="number" id="max_per_minute" min="1" max="20"></div>
      <div class="row"><span>أقصى عدد تحالفات يدوّر فيها</span><input type="number" id="max_alliances" min="1" max="40"></div>
      <div class="row"><label><input type="checkbox" id="reply_searching"> يكتب "Searching..." قبل النتيجة</label></div>
    </section>
    <section>
      <h2>اللاعبين المحفوظين</h2>
      <div class="stats"><div><b id="c_players">0</b><span class="muted">لاعب</span></div><div><b id="c_migrate">0</b><span class="muted">بقوة هجرة</span></div><div><b id="c_servers">0</b><span class="muted">سيرفر</span></div></div>
      <div class="search"><input type="text" id="q" placeholder="اسم لاعب…"><input type="number" id="qs" placeholder="سيرفر"><button id="find">بحث</button></div>
      <div id="found" class="muted"></div>
    </section>
  </div>
  <div class="stack">
    <section>
      <h2>آخر الطلبات</h2>
      <table><thead><tr><th>الوقت</th><th>الشات</th><th>مين</th><th>الأمر</th><th>الحالة</th><th>الرد</th></tr></thead><tbody id="reqs"></tbody></table>
    </section>
    <section>
      <h2>السجل</h2>
      <pre id="log"></pre>
    </section>
  </div>
</main>
<script>
const $ = s => document.querySelector(s);
const STATE_AR = { stopped:"متوقف", opening:"بيفتح المحادثة", watching:"شغال — بيراقب", searching:"بيدوّر", error:"وقف بسبب مشكلة" };
const STATUS_AR = { queued:"في الطابور", searching:"بيدوّر", done:"تم", "not found":"مش موجود", failed:"فشل", skipped:"اتجاهل" };
const CH_AR = { alliance:"التحالف", world:"السيرفر", private:"خاص" };
let settings = {};
async function api(path, body) {
  const r = await fetch(path, body ? { method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body) } : {});
  return r.json();
}
function esc(t) { return String(t ?? "").replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c])); }
async function refresh() {
  const d = await api("/api/state");
  settings = d.settings;
  const st = d.bot.state;
  $("#state").textContent = STATE_AR[st] || st;
  $("#state").className = "pill " + (st === "error" ? "err" : st === "searching" ? "busy" : settings.enabled ? "on" : "");
  $("#detail").textContent = d.bot.detail ? (st === "watching" ? "خاص " + d.bot.detail : d.bot.detail) : "";
  $("#capture").textContent = d.capture_alive ? "لقط الترافيك شغال" : "لقط الترافيك واقف";
  $("#capture").className = "pill " + (d.capture_alive ? "on" : "err");
  $("#toggle").textContent = settings.enabled ? "إيقاف البوت" : "تشغيل البوت";
  $("#toggle").className = "big " + (settings.enabled ? "stop" : "primary");
  $("#toggleHint").textContent = settings.enabled ? "متلمسش BlueStacks وهو شغال." : "لما يشتغل، مش هيرد على الأوامر القديمة اللي في الشات.";
  if (document.activeElement !== $("#conversation")) $("#conversation").value = settings.conversation;
  if (document.activeElement !== $("#allowed")) $("#allowed").value = settings.allowed_senders.join(", ");
  if (document.activeElement !== $("#prefix")) $("#prefix").value = settings.prefix;
  if (document.activeElement !== $("#info_words")) $("#info_words").value = settings.info_words.join(", ");
  if (document.activeElement !== $("#where_words")) $("#where_words").value = settings.where_words.join(", ");
  const p = settings.prefix || "!";
  $("#cmdHint").textContent = `مثال: ${p}${settings.info_words[0]||""} الاسم 404  ·  ${p}الاسم 404  ·  ${p}${settings.where_words[0]||""} الاسم 404`;
  for (const k of ["home_server","max_per_minute","max_alliances","min_server","max_server"]) if (document.activeElement !== $("#"+k)) $("#"+k).value = settings[k];
  $("#reply_searching").checked = settings.reply_searching;
  $("#open_to_all").checked = settings.open_to_all;
  $("#c_players").textContent = d.counts.players; $("#c_migrate").textContent = d.counts.with_migrate; $("#c_servers").textContent = d.counts.servers;
  $("#reqs").innerHTML = d.requests.map(r => `<tr><td>${new Date(r.ts*1000).toLocaleTimeString("ar-EG",{hour:"2-digit",minute:"2-digit"})}</td><td>${CH_AR[r.channel]||esc(r.channel)}</td><td>${esc(r.sender)}</td><td class="reply">${esc(r.command)}</td><td class="s-${(r.status||"").replace(" ","")}">${STATUS_AR[r.status]||esc(r.status)}</td><td class="reply">${esc(r.reply)}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">لسه مفيش طلبات.</td></tr>`;
  $("#log").textContent = d.bot.log.join("\n");
}
$("#toggle").onclick = async () => { await api("/api/settings", { enabled: !settings.enabled }); refresh(); };
$("#conversation").onchange = e => api("/api/settings", { conversation: e.target.value.trim() });
$("#allowed").onchange = e => api("/api/settings", { allowed_senders: e.target.value.split(",").map(x => x.trim()).filter(Boolean) });
$("#prefix").onchange = e => api("/api/settings", { prefix: e.target.value.trim() || "!" });
for (const k of ["info_words","where_words"])
  $("#"+k).onchange = e => api("/api/settings", { [k]: e.target.value.split(",").map(x => x.trim()).filter(Boolean) });
for (const k of ["home_server","max_per_minute","max_alliances","min_server","max_server"]) $("#"+k).onchange = e => api("/api/settings", { [k]: parseInt(e.target.value) || settings[k] });
$("#reply_searching").onchange = e => api("/api/settings", { reply_searching: e.target.checked });
$("#open_to_all").onchange = e => api("/api/settings", { open_to_all: e.target.checked });
$("#find").onclick = async () => {
  const d = await api(`/api/find?name=${encodeURIComponent($("#q").value)}&server=${$("#qs").value || ""}`);
  $("#found").innerHTML = d.length ? d.map(p => `<div class="reply" style="padding-top:6px">${esc(p.reply)}</div>`).join("") : "مش محفوظ — اطلبه من الشات والبوت هيجيبه.";
};
refresh(); setInterval(refresh, 2000);
</script>
</body>
</html>
"""

ALLOWED = {"enabled": bool, "conversation": str, "allowed_senders": list,
           "prefix": str, "info_words": list, "where_words": list, "open_to_all": bool,
           "max_per_minute": int, "max_alliances": int,
           "reply_searching": bool, "home_server": int, "min_server": int, "max_server": int}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if url.path == "/api/state":
            st = dict(bot.STATUS)
            st["log"] = list(st["log"])[:120]
            return self._send(200, json.dumps({
                "settings": db.get_settings(), "counts": db.counts(), "capture_alive": brain.capture_alive(),
                "bot": st, "requests": db.recent_requests(30)}, ensure_ascii=False))
        if url.path == "/api/find":
            q = parse_qs(url.query)
            name = (q.get("name") or [""])[0]
            server = int(q["server"][0]) if q.get("server") and q["server"][0].isdigit() else None
            rows = db.find_players(name, server)[:5]
            return self._send(200, json.dumps([{"reply": brain.reply_for(r)} for r in rows], ensure_ascii=False))
        self._send(404, "{}")

    def do_POST(self):
        if urlparse(self.path).path != "/api/settings":
            return self._send(404, "{}")
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        for k, v in body.items():
            if k in ALLOWED and isinstance(v, ALLOWED[k]):
                if k in ("allowed_senders", "info_words", "where_words"):
                    v = [str(x).strip() for x in v if str(x).strip()]
                db.set_setting(k, v)
        self._send(200, json.dumps(db.get_settings()))


def serve():
    # only this computer can open it
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
