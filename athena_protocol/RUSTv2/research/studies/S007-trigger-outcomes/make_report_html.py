#!/usr/bin/env python3
"""Render REPORT.md to report.html (PROTOCOL stage 7). Stdlib only, no network."""
import html, json, re
from pathlib import Path
H = Path(__file__).resolve().parent
md = (H / "REPORT.md").read_text(encoding="utf-8")
res = json.loads((H / "results.json").read_text(encoding="utf-8"))

def inline(t):
    t = html.escape(t)
    t = re.sub(r'`([^`]+)`', r'<code>\1</code>', t)
    t = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', t)
    t = re.sub(r'(?<![*\w])\*([^*]+)\*(?!\*)', r'<em>\1</em>', t)
    return t

out, i, lines = [], 0, md.split("\n")
guard = -1
while i < len(lines):
    assert i > guard, f'renderer stalled at line {i}'
    guard = i
    ln = lines[i]
    if ln.startswith("```"):
        j = i + 1
        buf = []
        while j < len(lines) and not lines[j].startswith("```"):
            buf.append(html.escape(lines[j])); j += 1
        out.append("<pre><code>" + "\n".join(buf) + "</code></pre>"); i = j + 1; continue
    if ln.startswith("|") and i + 1 < len(lines) and re.match(r'^\|[\s:|-]+\|$', lines[i+1]):
        hdr = [c.strip() for c in ln.strip().strip("|").split("|")]
        j = i + 2; rows = []
        while j < len(lines) and lines[j].startswith("|"):
            rows.append([c.strip() for c in lines[j].strip().strip("|").split("|")]); j += 1
        t = ["<div class='tw'><table><thead><tr>"] + [f"<th>{inline(c)}</th>" for c in hdr] + ["</tr></thead><tbody>"]
        for r in rows:
            t.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>")
        t.append("</tbody></table></div>"); out.append("".join(t)); i = j; continue
    m = re.match(r'^(#{1,4})\s+(.*)', ln)
    if m:
        lv = len(m.group(1)); txt = m.group(2)
        cls = ""
        if txt.strip() in ("FAIL", "PASS", "KILL", "INCONCLUSIVE", "NOT MEASURABLE"):
            cls = f" class='verdict v-{txt.strip().split()[0].lower()}'"
        out.append(f"<h{lv}{cls}>{inline(txt)}</h{lv}>"); i += 1; continue
    if ln.startswith(">"):
        buf = []
        while i < len(lines) and lines[i].startswith(">"):
            buf.append(lines[i].lstrip("> ").rstrip()); i += 1
        out.append("<blockquote>" + inline(" ".join(buf)) + "</blockquote>"); continue
    if re.match(r'^\s*[-*]\s+', ln):
        buf = []
        while i < len(lines) and (re.match(r'^\s*[-*]\s+', lines[i]) or
                                  (lines[i].startswith("  ") and lines[i].strip() and buf)):
            if re.match(r'^\s*[-*]\s+', lines[i]):
                buf.append(re.sub(r'^\s*[-*]\s+', '', lines[i]).rstrip())
            else:
                buf[-1] += " " + lines[i].strip()
            i += 1
        out.append("<ul>" + "".join(f"<li>{inline(b)}</li>" for b in buf) + "</ul>"); continue
    if ln.strip() == "---":
        out.append("<hr>"); i += 1; continue
    if not ln.strip():
        i += 1; continue
    # paragraph. The first line is consumed unconditionally so the outer loop
    # can never stall on a line every branch declines (e.g. prose starting with
    # a bare "|", which is not a table row).
    buf = [lines[i].rstrip()]; i += 1
    while i < len(lines) and lines[i].strip() and not lines[i].startswith(("#", "|", ">", "```")) \
            and not re.match(r'^\s*[-*]\s+', lines[i]) and lines[i].strip() != "---":
        buf.append(lines[i].rstrip()); i += 1
    out.append("<p>" + inline(" ".join(buf)) + "</p>")

v = res.get("verdict", {})
cov = res.get("coverage", {})
banner = (f"<div class='banner'><span class='vb'>{html.escape(v.get('verdict','?'))}</span>"
          f"<span class='vr'>{html.escape(v.get('reason',''))}</span>"
          f"<span class='vm'>n={cov.get('to_TRIGGER_records')} raw &rarr; "
          f"{cov.get('dedup_symbol_date_pairs')} de-duplicated &rarr; "
          f"{v.get('n_dedup_uncensored')} uncensored &middot; panel "
          f"{cov.get('trading_first')} to {cov.get('trading_last')}, "
          f"{cov.get('panel_trading_days')} trading days</span></div>")

CSS = """
:root{--bg:#fbfaf8;--fg:#1a1a1a;--mut:#5c5c5c;--line:#e0ddd6;--card:#fff;--acc:#8a4b2a;
--warn:#b3261e;--code:#f4f2ee}
@media(prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#16150f;--fg:#eceae4;
--mut:#a3a097;--line:#33312a;--card:#1e1d16;--acc:#d99a6c;--warn:#f2b8b5;--code:#242219}}
:root[data-theme=dark]{--bg:#16150f;--fg:#eceae4;--mut:#a3a097;--line:#33312a;--card:#1e1d16;
--acc:#d99a6c;--warn:#f2b8b5;--code:#242219}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--fg);font:16px/1.65 -apple-system,BlinkMacSystemFont,
"Segoe UI",Roboto,Helvetica,Arial,sans-serif;margin:0;padding:0}
.wrap{max-width:56rem;margin:0 auto;padding:2.5rem 1.25rem 5rem}
h1{font-size:1.9rem;line-height:1.2;margin:0 0 .4rem;letter-spacing:-.02em}
h2{font-size:1.3rem;margin:2.6rem 0 .8rem;padding-bottom:.35rem;border-bottom:1px solid var(--line)}
h3{font-size:1.05rem;margin:1.8rem 0 .5rem;color:var(--acc)}
h4{font-size:.95rem;margin:1.2rem 0 .4rem}
p{margin:.75rem 0}
.verdict{display:none}
.banner{background:var(--card);border:1px solid var(--line);border-left:5px solid var(--warn);
border-radius:8px;padding:1rem 1.15rem;margin:1.2rem 0 2rem;display:flex;flex-direction:column;gap:.4rem}
.vb{font-size:1.5rem;font-weight:700;letter-spacing:.06em;color:var(--warn)}
.vr{font-size:.95rem}
.vm{font-size:.82rem;color:var(--mut);font-variant-numeric:tabular-nums}
code{background:var(--code);padding:.1em .35em;border-radius:4px;font-size:.87em;
font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
pre{background:var(--code);border:1px solid var(--line);border-radius:8px;padding:.9rem 1rem;
overflow-x:auto}
pre code{background:none;padding:0;font-size:.84em;line-height:1.5}
.tw{overflow-x:auto;margin:1rem 0;border:1px solid var(--line);border-radius:8px;background:var(--card)}
table{border-collapse:collapse;width:100%;font-size:.88rem;font-variant-numeric:tabular-nums}
th,td{padding:.5rem .7rem;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
th{background:var(--code);font-weight:600;font-size:.8rem;letter-spacing:.02em}
tbody tr:last-child td{border-bottom:none}
blockquote{margin:1.1rem 0;padding:.7rem 1rem;background:var(--card);border-left:4px solid var(--acc);
border-radius:0 6px 6px 0;color:var(--fg)}
blockquote strong{color:var(--acc)}
ul{margin:.7rem 0;padding-left:1.3rem}
li{margin:.35rem 0}
hr{border:none;border-top:1px solid var(--line);margin:2.2rem 0}
strong{font-weight:640}
.foot{margin-top:3rem;padding-top:1rem;border-top:1px solid var(--line);
font-size:.8rem;color:var(--mut)}
"""
body = "\n".join(out)
body = body.replace("<h1>S007", banner + "<h1>S007", 1) if "<h1>S007" in body else banner + body
# move banner after h1
body = re.sub(r"(<div class='banner'>.*?</div>)(<h1>.*?</h1>)", r"\2\1", body, flags=re.S)

doc = (f"<title>S007 Trigger Outcomes</title><style>{CSS}</style>"
       f"<div class='wrap'>{body}"
       f"<div class='foot'>Generated from REPORT.md and results.json &middot; "
       f"study run {html.escape(res.get('generated_utc',''))} &middot; "
       f"seed {res.get('seed')} &middot; {res.get('bootstrap_draws')} bootstrap draws. "
       f"Reproduce: <code>python3 analyze.py</code></div></div>")
(H / "report.html").write_text(doc, encoding="utf-8")
print("wrote report.html", len(doc), "bytes")
