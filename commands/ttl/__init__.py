import llm, json, urllib.request, re

API_URL="https://www.singularityclock.ai/api.json"
FEED_URL="https://www.singularityclock.ai/feed-clocks.json"
def fetch_json(url, timeout=15):
    req=urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0 (IRC ttl)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8","replace"))

class TtlTool(llm.Toolbox):
    name="TTL Singularity Clock"
    pattern=r"^!ttl$"
    trigger_on=["pubmsg","privmsg"]
    regexes=[r"\bttl\b", r"singularity clock"]
    def __init__(self, event=None, args=None):
        super().__init__()
        self.event=event; self.args=args
    def _onload(self):
        try:
            api=fetch_json(API_URL)
            try:
                feed=fetch_json(FEED_URL)
                item=(feed.get("items") or [{}])[0]
                feed_date=(item.get("date_published") or "")[:10]
                m=re.search(r"\(([0-9.]+).?\)", item.get("title",""))
                feed_ratio=m.group(1)+"x" if m else ""
            except Exception:
                feed_date=""; feed_ratio=""
        except Exception as e:
            print(f"ttl: fetch failed: {e}"); return
        ver=api.get("model_version","?")
        as_of=api.get("as_of","?")
        cl=api.get("clocks",{})
        agi=cl.get("agi",{}); sing=cl.get("singularity",{}); asi=cl.get("asi",{})
        ag=api.get("alignment_gauge",{})
        html=f"""<style>
body{{color:#1a1a1a;background:#f2f2f2;}}
h3{{text-align:center;}}
.sub{{text-align:center;}}
table{{width:100%;}}
th{{background:#222;color:#fff;}}
td{{padding:0 1ch;}}
</style>
<h3 style="figlet-font:none">Singularity Clock v{ver}</h3>
<p class="sub">as of {as_of} · Alignment: {ag.get('state','?')} deficit {ag.get('ratio','?')}x ({ag.get('position_pct','?')}%)</p>
<table border="1">
<tr><th>Event</th><th>Projected</th><th>80% likely range</th><th>sig</th></tr>
<tr><td><b>AGI</b></td><td>{agi.get('projected_date','?')}</td><td>{agi.get('ci_80_low','?')} to {agi.get('ci_80_high','?')}</td><td>{agi.get('n_signals','?')}</td></tr>
<tr><td><b>Singularity</b></td><td>{sing.get('projected_date','?')}</td><td>{sing.get('ci_80_low','?')} to {sing.get('ci_80_high','?')}</td><td>{sing.get('n_signals','?')}</td></tr>
<tr><td><b>ASI</b></td><td>{asi.get('projected_date','?')}</td><td>{asi.get('ci_80_low','?')} to {asi.get('ci_80_high','?')}</td><td>{asi.get('n_signals','?')}</td></tr>
</table>
<p class="sub">Feed {feed_date} {feed_ratio} · 80% range = likely window · sig = signals used</p>
"""
        try:
            from html2irc import html_to_irc
            print(html_to_irc(html, width=76))
        except Exception as e:
            print(f"AGI {agi.get('projected_date')} | Sing {sing.get('projected_date')} | ASI {asi.get('projected_date')} | Align {ag.get('state')} {ag.get('ratio')}x")
    def ttl_info(self)->str:
        """Get Singularity Clock dates. Args:"""
        try:
            api=fetch_json(API_URL)
            cl=api.get("clocks",{}); ag=api.get("alignment_gauge",{})
            return f"AGI {cl.get('agi',{}).get('projected_date')} ({cl.get('agi',{}).get('ci_80_low')} to {cl.get('agi',{}).get('ci_80_high')}), Singularity {cl.get('singularity',{}).get('projected_date')}, ASI {cl.get('asi',{}).get('projected_date')}, Alignment {ag.get('state')} {ag.get('ratio')}x as of {api.get('as_of')}"
        except Exception as e:
            return f"Error: {e}"
@llm.hookimpl
def register_tools(register):
    register(TtlTool().ttl_info, "ttl_info")
