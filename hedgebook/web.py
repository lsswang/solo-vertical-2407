"""本地只读看板：http://127.0.0.1:8765

纯标准库 http.server；展示计算闸门、席位、按修订号归档的对照表、回单与异步作业。
所有数据直接读工作区落盘产物，不触发任何计算或委托。
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from .archive import Store, load_json
from .domain import dumps

PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>hedgebook · 行情研究簿 / 纸面套保席</title>
<style>
:root{--bg:#0f1420;--panel:#171e2e;--ink:#e6ebf5;--dim:#9aa7c2;--accent:#5db4ff;--good:#3ecf8e;--bad:#ff6b6b;--warn:#ffc857;--line:#26304a}
*{box-sizing:border-box} body{margin:0;font:14px/1.55 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--ink)}
header{padding:18px 26px;border-bottom:1px solid var(--line);display:flex;align-items:baseline;gap:14px;flex-wrap:wrap}
h1{font-size:19px;margin:0} .tag{color:var(--dim);font-size:12px}
.gate{padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700}
.gate.on{background:rgba(62,207,142,.15);color:var(--good)} .gate.off{background:rgba(255,107,107,.15);color:var(--bad)}
main{display:grid;grid-template-columns:1fr 1fr;gap:16px;padding:18px 26px;max-width:1500px;margin:0 auto}
section{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;min-width:0}
section.wide{grid-column:1/-1}
h2{font-size:15px;margin:0 0 10px;color:var(--accent)}
table{width:100%;border-collapse:collapse;font-size:12.5px} th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-weight:600;cursor:default} tr.clickable{cursor:pointer} tr.clickable:hover{background:#1d2740}
.pill{padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;white-space:nowrap}
.FILLED{background:rgba(62,207,142,.16);color:var(--good)} .NO_FILL,.NO_RULER{background:rgba(255,200,87,.16);color:var(--warn)}
.WAITING_CALC,.waiting_gate,.queued{background:rgba(255,200,87,.16);color:var(--warn)}
.done,.ISSUED{background:rgba(93,180,255,.16);color:var(--accent)} .failed{background:rgba(255,107,107,.16);color:var(--bad)}
button{background:#223052;color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:5px 12px;cursor:pointer;font-size:12px}
button:hover{border-color:var(--accent)}
pre{background:#0c111d;border:1px solid var(--line);border-radius:8px;padding:10px;overflow:auto;max-height:520px;font-size:12px}
.muted{color:var(--dim)} .right{text-align:right}
a{color:var(--accent)}
</style></head><body>
<header>
  <h1>📓 hedgebook 本地异步行情研究簿 · 纸面套保席</h1>
  <span class="tag" id="root"></span>
  <span id="gate" class="gate"></span>
  <span style="flex:1"></span>
  <button onclick="load()">刷新</button>
  <span class="tag" id="clock"></span>
</header>
<main>
  <section><h2>🧾 回单台账（不可变，点击查看逐项）</h2><div id="receipts"></div></section>
  <section><h2>📚 按修订号归档的对照表（桌面交接）</h2><div id="tables"></div></section>
  <section><h2>⚙️ 席位与持仓 / 簿档余量</h2><div id="seats"></div></section>
  <section><h2>🔄 异步研究作业</h2><div id="jobs"></div></section>
  <section class="wide"><h2 id="detail-title">🔍 详情</h2><pre id="detail">点击左侧回单或对照表查看可追溯明细…</pre></section>
  <section class="wide"><h2>📜 最近事件</h2><pre id="events" style="max-height:260px"></pre></section>
</main>
<script>
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function pill(v){return `<span class="pill ${esc(v)}">${esc(v)}</span>`}
async function get(u){const r=await fetch(u);return r.json()}
async function load(){
  const o=await get('/api/overview');
  document.getElementById('root').textContent='工作区 '+o.root;
  const g=document.getElementById('gate');
  g.className='gate '+(o.gate.calculation_enabled?'on':'off');
  g.textContent='研究计算职能：'+(o.gate.calculation_enabled?'开启':'暂停');
  document.getElementById('clock').textContent=new Date().toLocaleString();
  document.getElementById('receipts').innerHTML='<table><tr><th>回单</th><th>席位</th><th>状态</th><th>方向</th><th>成交</th><th>净卖后</th><th>引用</th><th>成交额</th></tr>'+
    o.receipts.map(r=>`<tr class="clickable" onclick="showReceipt('${r.receipt_id}')">
      <td>${esc(r.receipt_id)}</td><td>${esc(r.seat_id)}</td><td>${pill(r.status)}</td><td>${esc(r.side)}</td>
      <td class="right">${r.filled_lots}</td><td class="right">${r.net_sold_after}</td>
      <td class="muted">${esc(r.day_id)} R${r.revision}</td><td class="right">${r.amount}</td></tr>`).join('')+'</table>';
  document.getElementById('tables').innerHTML='<table><tr><th>交易日</th><th>修订</th><th>C 共同量</th><th>S 平方和</th><th></th></tr>'+
    o.tables.map(t=>`<tr class="clickable" onclick="showTable('${encodeURIComponent(t.day_id)}',${t.revision})">
      <td>${esc(t.day_id)}<div class="muted">${esc(t.day_name)}</div></td><td>R${t.revision}</td>
      <td class="right">${t.co_movement}</td><td class="right">${t.y_ss}</td>
      <td><button>查看</button></td></tr>`).join('')+'</table>';
  document.getElementById('seats').innerHTML=o.seats.map(s=>`<table style="margin-bottom:10px">
    <tr><th>${esc(s.seat_id)}</th><td>${esc(s.name||'')}</td><td class="muted">X暴露 E=${s.x_exposure}</td>
    <td>净卖 <b>${s.net_sold}</b> 限[${s.limits.min_net_sold}, ${s.limits.max_net_sold}]</td></tr>
    <tr><td colspan="5" class="muted">买Y吃卖( bids ): ${s.book.bids.map(l=>`${l.price}×${l.size}`).join(' / ')||'—'}</td></tr>
    <tr><td colspan="5" class="muted">卖Y吃买( asks ): ${s.book.asks.map(l=>`${l.price}×${l.size}`).join(' / ')||'—'}</td></tr>
    </table>`).join('');
  document.getElementById('jobs').innerHTML='<table><tr><th>作业</th><th>日</th><th>修订</th><th>状态</th><th>C/S</th></tr>'+
    o.jobs.map(j=>`<tr><td>${esc(j.job_id)}</td><td>${esc(j.day_id)}</td><td>R${j.revision}</td>
      <td>${pill(j.status)}</td><td class="muted">${j.co_movement??'-'} / ${j.y_ss??'-'}</td></tr>`).join('')+'</table>';
  const ev=await get('/api/events?n=40');
  document.getElementById('events').textContent=ev.map(e=>`${e.ts}  ${e.kind}  ${JSON.stringify(Object.fromEntries(Object.entries(e).filter(([k])=>!['ts','seq','kind'].includes(k))))}`).join('\\n');
}
async function showReceipt(id){
  const r=await get('/api/receipt/'+id);
  document.getElementById('detail-title').textContent=`回单 ${id} · ${r.status} ${r.side} 成交 ${r.filled_lots} 手`;
  document.getElementById('detail').textContent=JSON.stringify(r,null,2);
}
async function showTable(day,rev){
  const t=await get(`/api/table/${day}/${rev}`);
  document.getElementById('detail-title').textContent=`对照表 ${t.day_id} R${t.revision} · C=${t.co_movement} S=${t.y_ss}`;
  let md=`# ${t.day_name} R${t.revision}\\nC=${t.co_movement}  S=${t.y_ss}\\n\\n## 重叠乘积逐项\\n`;
  for(const x of t.overlap_terms){md+=`${x.term_id}: ${x.x_segment_id} ${x.x_interval} × ${x.y_segment_id} ${x.y_interval} | 重叠${x.overlap_interval} len=${x.overlap_length} | ΔX=${x.x_signed_delta} ΔY=${x.y_signed_delta} 积=${x.product}\\n`;}
  md+='\\n## Y 平方项\\n';
  for(const q of t.y_square_items){md+=`${q.square_id}: ${q.y_segment_id} ${q.interval} ΔY=${q.y_signed_delta} 平方=${q.square}\\n`;}
  document.getElementById('detail').textContent=md;
}
load(); setInterval(load, 5000);
</script></body></html>"""


def build_handler(store: Store):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # 安静
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(code, dumps(obj).encode("utf-8"))

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/" or path == "/index.html":
                    self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
                elif path == "/api/overview":
                    self._json({
                        "root": store.root,
                        "gate": store.gate(),
                        "receipts": [
                            {"receipt_id": r["receipt_id"], "seat_id": r["seat_id"], "status": r["status"],
                             "side": r["side"], "filled_lots": r["filled_lots"], "net_sold_after": r["net_sold_after"],
                             "day_id": r["research_ref"]["day_id"], "revision": r["research_ref"]["revision"],
                             "amount": r["total_traded_amount"], "created_at": r["created_at"]}
                            for r in store.list_receipts()
                        ],
                        "tables": store.list_tables(),
                        "seats": store.list_seats(),
                        "jobs": store.list_jobs(),
                    })
                elif path.startswith("/api/receipt/"):
                    rid = os.path.basename(path)
                    self._json(store.load_receipt(rid))
                elif path.startswith("/api/table/"):
                    parts = path.strip("/").split("/")  # api table <day> <rev>
                    day, rev = parts[2], int(parts[3])
                    tp = store.table_dir(day, rev) + "/table.json"
                    self._json(load_json(tp))
                elif path == "/api/events":
                    n = int(parse_qs(parsed.query).get("n", ["50"])[0])
                    self._json(store.read_events()[-n:])
                else:
                    self._send(404, b'{"error":"not found"}')
            except FileNotFoundError as exc:
                self._json({"error": str(exc)}, 404)
            except Exception as exc:  # 看板永不崩
                self._json({"error": repr(exc)}, 500)

    return Handler


def build_server(root: str, port: int = 8765) -> ThreadingHTTPServer:
    store = Store(root).init()
    return ThreadingHTTPServer(("127.0.0.1", port), build_handler(store))


def serve(root: str, port: int = 8765) -> None:
    httpd = build_server(root, port)
    print(f"hedgebook 看板已启动: http://127.0.0.1:{port}/  (工作区 {root})")
    print("Ctrl+C 停止。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    import sys
    serve(sys.argv[1] if len(sys.argv) > 1 else "/workspace/hedgebook_demo",
          int(sys.argv[2]) if len(sys.argv) > 2 else 8765)
