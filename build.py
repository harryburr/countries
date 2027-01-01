#!/usr/bin/env python3
"""Build the countries site from Notion, or from CSV exports:
python build.py --csv countries.csv trips.csv"""
import argparse, csv, json, os, re, shutil, time, urllib.request, urllib.error
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

OUT = Path("dist")
CODES = json.loads(Path("codes.json").read_text(encoding="utf-8"))  # name: [alpha-2, numeric]
LABEL = {"Lived": "Lived", "Visited": "Visited", "Planned": "Booked", "Unvisited": "Not yet visited"}
CLASS = {"Lived": "LIVED", "Visited": "PLAT", "Planned": "CALL", "Unvisited": "NONE"}
INDEX = ""
TICKS = {"Overnight?": "Stayed overnight", "McDonald's?": "Visited a McDonald’s"}
COUNTRY_MAP = """<svg id="local" viewBox="0 0 640 360" role="img" aria-label="Map showing where the country is"></svg>
<script src="https://cdnjs.cloudflare.com/ajax/libs/d3/7.9.0/d3.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/topojson-client@3.1.0/dist/topojson-client.min.js"></script>
<script>
d3.json('https://cdn.jsdelivr.net/npm/world-atlas@2.0.2/countries-50m.json').then(w=>{
 const all=topojson.feature(w,w.objects.countries).features, me=all.find(x=>x.id==ID);
 if(!me){local.remove();return}
 const parts=me.geometry.type=='MultiPolygon'?me.geometry.coordinates.map(c=>({type:'Polygon',coordinates:c})):[me.geometry];
 const main=parts.sort((a,b)=>d3.geoArea(b)-d3.geoArea(a))[0], mid=d3.geoCentroid(main);
 const pr=d3.geoMercator().rotate([-mid[0],0]).fitExtent([[120,70],[520,290]],main);
 if(pr.scale()>9000) pr.scale(9000).center([0,mid[1]]).translate([320,180]);
 const path=d3.geoPath(pr), svg=d3.select('#local');
 svg.selectAll('path').data(all).join('path').attr('d',path).attr('fill',x=>x===me?FILL:'#d5dde5').attr('stroke','#fff');
 if(path.area(me)<60) svg.append('circle').attr('transform',`translate(${pr(mid)})`).attr('r',7).attr('fill',FILL).attr('stroke','#14293F');
}).catch(()=>local.remove());
</script>"""
COLOURS = {"Lived": "#7DB4E6", "Visited": "#5CBF83", "Planned": "#F29A38", "Unvisited": "#E97C7C"}

# Map territories (numeric code) that take their sovereign state's colour
TERRITORIES = {"dk": "304 234", "us": "630 316 850 580 016", "cn": "344 446", "nl": "533 531 534", "fi": "248",
               "gb": "238 060 136 092 796 660 500 654 612 086 239 833 832 831 292",
               "fr": "258 540 666 876 652 663 260", "au": "574 334", "nz": "184 570"}

def statistics_page(cs, now):
    years = [(int(c["year"]), c["status"]) for c in cs if c["year"] and c["status"] != "Unvisited"]
    first, last = min(y for y, _ in years), max(y for y, _ in years)
    rows = [(y, sum(1 for a, t in years if a <= y and t != "Planned"), sum(1 for a, t in years if a <= y and t == "Planned"))
            for y in range(first, last + 1)]
    top = max(v + b for _, v, b in rows); step = 900 / len(rows); bars = ""
    for i, (y, v, b) in enumerate(rows):
        x, w, hv, hb = 30 + i * step, step * .7, 300 * v / top, 300 * b / top
        bars += (f'<g><title>{y}: {v} visited' + (f', {b} booked' if b else '') + '</title>'
                 f'<rect x="{x:.1f}" y="{330 - hv:.1f}" width="{w:.1f}" height="{hv:.1f}" fill="{COLOURS["Visited"]}"/>'
                 f'<rect x="{x:.1f}" y="{330 - hv - hb:.1f}" width="{w:.1f}" height="{hb:.1f}" fill="{COLOURS["Planned"]}"/>'
                 f'<text x="{x + w / 2:.1f}" y="{322 - hv - hb:.1f}">{v + b}</text><text x="{x + w / 2:.1f}" y="352">’{str(y)[2:]}</text></g>')
    ranked = sorted((c for c in cs if c["trips"] and c["status"] != "Lived"), key=lambda c: (-len(c["trips"]), c["name"]))
    most = len(ranked[0]["trips"]) if ranked else 1
    ranks = "".join(f'<li><a href="../{c["slug"]}/{INDEX}">{flag(c)}{escape(c["name"])}</a>'
                    f'<span class="track"><i style="width:{100 * len(c["trips"]) / most:.0f}%"></i></span><b>{len(c["trips"])}</b></li>' for c in ranked)
    page("statistics/index.html", "Statistics", f"""<h1>Statistics</h1>
<h2>Countries over time</h2><p>The running total of countries by the year first visited, including those already booked.</p>
<svg class="chart" viewBox="0 0 960 370" role="img" aria-label="Running total of countries by year">{bars}</svg>
<p class="key"><span class="PLAT">Visited</span><span class="CALL">Booked</span></p>
<h2>Visit rankings</h2><p>Number of visits to each country, not counting where I have lived.</p><ol class="ranks">{ranks}</ol>""", now)

def call(path, body=None):
    req = urllib.request.Request("https://api.notion.com/v1/" + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + os.environ["NOTION_TOKEN"],
                 "Notion-Version": "2025-09-03", "Content-Type": "application/json"})
    for attempt in range(6):
        time.sleep(0.35)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 5:
                raise SystemExit(f"Notion {e.code}: {e.read().decode()}")
            time.sleep(2 ** attempt)

def query(env, name):
    found = call("databases/" + os.environ[env])["data_sources"]
    source = next((d["id"] for d in found if d["name"].strip() == name), found[0]["id"])
    body = {"page_size": 100}
    while True:
        res = call(f"data_sources/{source}/query", body)
        yield from res["results"]
        if not res["has_more"]: return
        body["start_cursor"] = res["next_cursor"]

def value(p):
    if not p: return ""
    t = p["type"]; v = p[t]
    if v is None: return ""
    if t in ("title", "rich_text"): return "".join(x["plain_text"] for x in v)
    if t in ("select", "status"): return v["name"]
    if t == "multi_select": return ", ".join(x["name"] for x in v)
    if t == "date": return v["start"]
    if t in ("formula", "rollup"): return value(v)
    if t == "array": return ", ".join(str(value(x)) for x in v)
    return str(v)

def relation_ids(page, prop):
    p = page["properties"][prop]
    if not p.get("has_more"): return [x["id"] for x in p["relation"]]
    ids, cursor = [], ""
    while True:
        res = call(f"pages/{page['id']}/properties/{p['id']}?page_size=100" + cursor)
        ids += [x["relation"]["id"] for x in res["results"]]
        if not res["has_more"]: return ids
        cursor = "&start_cursor=" + res["next_cursor"]

def when(s):
    for fmt in ("%Y-%m-%d", "%d %B %Y"):
        try: return datetime.strptime(s.split("→")[0].strip()[:10] if fmt == "%Y-%m-%d" else s.split("→")[0].strip(), fmt)
        except ValueError: pass

def load_notion():
    trips = {}
    for p in query("NOTION_TRIPS_ID", "Trip Planning"):
        x = p["properties"]
        trips[p["id"]] = dict(name=value(x["Trip Name"]), status=value(x["Status"]), date=when(value(x["Date"])))
    countries = []
    for p in query("NOTION_COUNTRIES_ID", "Countries"):
        x = p["properties"]
        countries.append(({k: value(x[k]) for k in ("Country name", "Continent", "Status", "Year first visited")}
                          | {k: value(x.get(k)) for k in [*TICKS, "Lived?"]},
                          relation_ids(p, "Trips country visited/to be visited on")))
    return countries, trips

def load_csv(country_file, trip_file):
    csv.field_size_limit(10**9)
    read = lambda f: list(csv.DictReader(open(f, encoding="utf-8-sig")))
    trips, rank = {}, {"Completed": 3, "Scheduled": 2, "Cancelled": 1}
    for t in read(trip_file):  # CSV has no IDs, so match trips by name
        name = t["Trip Name"].strip()
        if name not in trips or rank.get(t["Status"], 0) > rank.get(trips[name]["status"], 0):
            trips[name] = dict(name=name, status=t["Status"], date=when(t["Date"]))
    return [(c, re.findall(r"(?:^|, )(.*?) \(https://[^)]*\)", c["Trips country visited/to be visited on"]))
            for c in read(country_file)], trips

def clean(countries, trips):
    out = []
    for c, ids in countries:
        name = c["Country name"].strip()
        if not name: continue
        code, num = CODES.get(name, ("", ""))
        status = c["Status"] if c["Status"] in LABEL else "Unvisited"
        year = re.search(r"\d{4}", c["Year first visited"] or "")
        done = {i for i in ids if i in trips and trips[i]["status"] == "Completed"}  # never publish future trips
        yes = lambda k: c.get(k) in ("True", "Yes")
        if yes("Lived?"): status = "Lived"
        out.append(dict(ticks={k: yes(k) for k in TICKS}, name=name, code=code, num=num, slug=code or re.sub(r"\W+", "-", name.lower()),
                        continent=c["Continent"], status=status, year=year[0] if year else "", trips=done))
    return sorted(out, key=lambda c: c["name"])

def flag(c): return f'<span class="fi fi-{c["code"]}" aria-hidden="true"></span>' if c["code"] else ""
def tag(c): return f'<span class="tag {CLASS[c["status"]]}">{LABEL[c["status"]]}</span>'
def times(n): return f"{n} visit" + ("" if n == 1 else "s")

def page(path, title, body, now):
    root = "../" * path.count("/")
    f = OUT / path; f.parent.mkdir(parents=True, exist_ok=True)
    head = "" if path == "index.html" else escape(title) + " | "
    f.write_text(f"""<!doctype html><html lang="en-GB"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{head}Harry Burr’s countries</title>
<link href="https://fonts.googleapis.com/css2?family=Figtree:wght@400;600&family=Space+Grotesk:wght@600&display=swap" rel="stylesheet">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/flag-icons/7.2.3/css/flag-icons.min.css">
<link rel="stylesheet" href="{root}style.css">
<header><a href="{root}{INDEX or './'}">Harry Burr’s countries</a><nav><a href="{root}calendar/{INDEX}">Calendar</a><a href="{root}statistics/{INDEX}">Statistics</a><a href="{root}faqs/{INDEX}">FAQs</a><a href="https://harryburr.com">My website</a></nav></header><main>{body}</main>
<footer>Last updated {now}</footer></html>""", encoding="utf-8")

def dropdown(i, label, options):
    items = "".join(f'<label><input type="radio" name="{i}" value="{v}"{"" if v else " checked"}><span>{t}</span></label>' for v, t in options)
    return f'<details class="drop" id="{i}"><summary>{options[0][1]}</summary><div role="radiogroup" aria-label="{label}">{items}</div></details>'

def calendar_page(cs, trips, now):
    months = {}
    for c in cs:
        if c["status"] == "Lived": continue
        for i in c["trips"]:
            t = trips[i]
            if t["date"]:
                m = months.setdefault(t["date"].strftime("%Y-%m"), {})
                m.setdefault(c["slug"], [c["name"], c["code"], c["continent"], []])[3].append(t["name"])
    data = json.dumps(months, ensure_ascii=False).replace("<", "\\u003c")
    continents = sorted({x for c in cs for x in c["continent"].split(", ") if x})
    body = f"""<h1>Calendar</h1>
<p>Choose a month to see the countries I visited. Trips are shown in the month they started.</p>
{dropdown("d", "Continent", [("", "All continents")] + [(x, x) for x in continents])}
<div class="month"><button data-y="-1" aria-label="Previous year">‹</button><h2 id="title" aria-live="polite"></h2><button data-y="1" aria-label="Next year">›</button></div>
<div class="cal year" id="cal"></div>
<h2 id="head"></h2><ul id="list"></ul>
<script>
const D={data}, INDEX="{INDEX}";
const $=id=>document.getElementById(id), pad=n=>String(n).padStart(2,'0');
const esc=s=>s.replace(/&/g,'&amp;').replace(/</g,'&lt;');
const name=(i,len)=>new Date(Date.UTC(2000,i,1)).toLocaleDateString('en-GB',{{month:len,timeZone:'UTC'}});
const on=key=>{{const v=d.querySelector(':checked').value;return Object.entries(D[key]||{{}}).filter(([u,x])=>!v||x[2].split(', ').includes(v))}};
const now=new Date();
let y=now.getFullYear(), sel=`${{y}}-${{pad(now.getMonth()+1)}}`;
function draw(){{
 $('title').textContent=y;
 let h='';
 for(let i=0;i<12;i++){{
  const k=`${{y}}-${{pad(i+1)}}`, n=on(k).length;
  h+=`<button data-k="${{k}}" class="${{n?'has':''}}" aria-pressed="${{k==sel}}" aria-label="${{name(i,'long')}}, ${{n}} countries">${{name(i,'short')}}${{n?`<small>${{n}}</small>`:''}}</button>`;
 }}
 $('cal').innerHTML=h;
 $('head').textContent=name(+sel.slice(5)-1,'long')+' '+sel.slice(0,4);
 $('list').innerHTML=on(sel).sort((a,b)=>a[1][0].localeCompare(b[1][0])).map(([u,[n,c,,t]])=>`<li><a href="../${{u}}/${{INDEX}}"><span class="fi fi-${{c}}"></span>${{esc(n)}}</a><small>${{esc(t.join(', '))}}</small></li>`).join('')||'<li>No countries in this month.</li>';
}}
$('cal').onclick=e=>{{const b=e.target.closest('button');if(b){{sel=b.dataset.k;draw()}}}};
document.querySelectorAll('[data-y]').forEach(b=>b.onclick=()=>{{
 y+=+b.dataset.y;
 sel=Object.keys(D).sort().find(k=>k.startsWith(y+'-')&&on(k).length)||y+'-01';draw()}});
d.onchange=()=>{{d.querySelector('summary').textContent=d.querySelector(':checked+span').textContent;draw()}};
d.onclick=e=>{{if(e.target.matches('input'))d.open=false}};
document.addEventListener('click',e=>{{if(!d.contains(e.target))d.open=false}});
draw();
</script>"""
    page("calendar/index.html", "Calendar", body, now)

def build(cs):
    shutil.rmtree(OUT, ignore_errors=True); OUT.mkdir(); shutil.copy("style.css", OUT)
    now = datetime.now(ZoneInfo("Europe/London")).strftime("%-d %B %Y at %H:%M")
    trips = build.trips
    total = Counter(c["status"] for c in cs)
    items = "".join(f'<li data-s="{c["status"]}" data-c="{escape(c["continent"])}" data-n="{escape(c["name"].lower())}">'
                    f'<a href="{c["slug"]}/{INDEX}">{flag(c)}{escape(c["name"])}</a>{tag(c)}</li>' for c in cs)
    continents = sorted({x for c in cs for x in c["continent"].split(", ") if x})
    shapes = {c["num"]: [c["name"], c["slug"], c["status"]] for c in cs if c["num"]}
    by_code = {c["code"]: c for c in cs}
    lands = {n: [by_code[k]["name"], by_code[k]["slug"], "Visited" if by_code[k]["status"] == "Lived" else by_code[k]["status"]]
             for k, nums in TERRITORIES.items() if k in by_code for n in nums.split()}
    shapes = lands | shapes
    home = f"""<h1>Countries</h1>
<p>Like most travel geeks, I am tracking all of the visits I make to countries. Select a country on the map or in the list to find out more.</p>
<svg id="world" viewBox="0 0 960 500" role="img" aria-label="World map of countries visited, booked and not yet visited"></svg>
<h2>All countries</h2>
<div class="split" aria-hidden="true">{"".join(f'<i class="{CLASS[k]}" style="width:{100 * total[k] / len(cs)}%"></i>' for k in LABEL)}</div>
<p><strong>{total["Visited"] + total["Lived"]}</strong> of {len(cs)} countries visited ({100 * (total["Visited"] + total["Lived"]) / len(cs):.2f}%), plus <strong>{total["Planned"]}</strong> booked</p>
<p class="key">{"".join(f'<span class="{CLASS[k]}">{v} {total[k]}</span>' for k, v in LABEL.items())}<span class="OTHER">On the map: not counted separately</span></p>
<input id="q" type="search" placeholder="Search countries" aria-label="Search countries">
{dropdown("d", "Continent", [("", "All continents")] + [(x, x) for x in continents])}
{dropdown("k", "Status", [("", "All statuses")] + list(LABEL.items()))}
<ul>{items}</ul>
<script src="https://cdnjs.cloudflare.com/ajax/libs/d3/7.9.0/d3.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/topojson-client@3.1.0/dist/topojson-client.min.js"></script>
<script>
const S={json.dumps(shapes).replace("<", "")}, C={json.dumps(COLOURS)};
const T=new Set({json.dumps(list(lands))});
const svg=d3.select('#world'), g=svg.append('g');
d3.json('https://cdn.jsdelivr.net/npm/world-atlas@2.0.2/countries-50m.json').then(w=>{{
 const f=topojson.feature(w,w.objects.countries).features.filter(x=>x.id!='010');
 const path=d3.geoPath(d3.geoNaturalEarth1().fitSize([960,500],{{type:'FeatureCollection',features:f}}));
 const add=sel=>sel.attr('fill',x=>S[x.id]?C[S[x.id][2]]:'#d5dde5').attr('stroke','#fff').style('cursor',x=>S[x.id]?'pointer':null)
  .on('click',(e,x)=>{{if(S[x.id])location.href=S[x.id][1]+'/{INDEX}'}}).append('title').text(x=>!S[x.id]?x.properties.name:T.has(x.id)?`${{x.properties.name}} (${{S[x.id][0]}})`:S[x.id][0]);
 add(g.selectAll('path').data(f).join('path').attr('d',path).attr('stroke-width',.4).attr('vector-effect','non-scaling-stroke'));
 const small=f.filter(x=>S[x.id]&&S[x.id][2]!='Unvisited'&&path.area(x)<8);
 add(g.selectAll('circle').data(small).join('circle').attr('transform',x=>`translate(${{path.centroid(x)}})`).attr('r',3));
 svg.call(d3.zoom().scaleExtent([1,40]).translateExtent([[0,0],[960,500]]).on('zoom',e=>{{
  g.attr('transform',e.transform);g.selectAll('circle').attr('r',3/Math.sqrt(e.transform.k))}}));
}}).catch(()=>svg.append('text').attr('x',480).attr('y',250).attr('text-anchor','middle').text('The map could not load.'));
const val=e=>e.querySelector(':checked').value;
const go=()=>document.querySelectorAll('li').forEach(l=>l.hidden=!l.dataset.n.includes(q.value.toLowerCase())
 ||(val(d)&&!l.dataset.c.split(', ').includes(val(d)))||(val(k)&&l.dataset.s!=val(k)));
q.oninput=go;
for(const e of [d,k]){{
 e.onchange=()=>{{e.querySelector('summary').textContent=e.querySelector(':checked+span').textContent;go()}};
 e.onclick=ev=>{{if(ev.target.matches('input'))e.open=false}};
 document.addEventListener('click',ev=>{{if(!e.contains(ev.target))e.open=false}});
}}
</script>"""
    page("index.html", "Countries", home, now)
    for c in cs:
        lived = c["status"] == "Lived"
        facts = [("Continent", c["continent"])]
        if not lived:
            facts += [("First visit" if c["status"] == "Visited" else "Booked for", c["year"]), ("Visits", len(c["trips"]) or "")]
            if c["status"] == "Visited":
                facts += [(v, "Yes" if c["ticks"][k] else "Not yet") for k, v in TICKS.items()]
        body = (f'<p><a href="../{INDEX or "./"}">All countries</a></p><div class="station"><h1>{flag(c)}{escape(c["name"])}</h1>{tag(c)}</div>'
                + ("<p>This is home: I have lived here.</p>" if lived else "") + '<dl class="facts">'
                + "".join(f"<div><dt>{k}</dt><dd>{escape(str(v))}</dd></div>" for k, v in facts if v) + "</dl>")
        if c["num"]:
            body += f'<script>const ID="{c["num"]}",FILL="{COLOURS[c["status"]]}";</script>' + COUNTRY_MAP
        done = sorted(c["trips"], key=lambda i: (trips[i]["date"] or datetime.max, trips[i]["name"]))
        if done and not lived:
            rows = ""
            for i in done:
                t = trips[i]
                others = "".join(f"<span>{flag(o)}{escape(o['name'])}</span>" for o in cs if o is not c and i in o["trips"])
                rows += (f'<div class="trip" tabindex="0"><dt>{escape(t["name"])}</dt><dd>{t["date"].strftime("%B %Y") if t["date"] else ""}</dd>'
                         f'<div class="pop">{"<b>Also visited</b>" + others if others else "No other countries on this trip"}</div></div>')
            body += f"<h2>Past trips</h2><p>Hover over or tap a trip to see where else I went.</p><dl class='facts'>{rows}</dl>"
        page(f'{c["slug"]}/index.html', c["name"], body, now)
    calendar_page(cs, trips, now)
    statistics_page(cs, now)
    faqs = json.loads(Path("faqs.json").read_text(encoding="utf-8"))
    page("faqs/index.html", "Frequently asked questions", '<h1>Frequently asked questions</h1><div class="faq">'
         + "".join(f"<details><summary>{escape(q)}</summary><p>{escape(a)}</p></details>" for q, a in faqs) + "</div>", now)
    print(dict(total), "no flag:", [c["name"] for c in cs if not c["code"]])

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--csv", nargs=2); a = ap.parse_args()
    countries, trips = load_csv(*a.csv) if a.csv else load_notion()
    INDEX = "index.html" if a.csv else ""
    cs = clean(countries, trips)
    if len(cs) < 190 or not any(c["trips"] for c in cs):
        raise SystemExit("Data looks incomplete, so the live site has been left as it is.")
    build.trips = trips
    build(cs)
