"""Free football fixture data, news discovery and statistical baseline."""
import json, os, re, threading, time, urllib.request, urllib.error, unicodedata, math
from datetime import datetime, date, timedelta, timezone
from urllib.parse import urlparse, parse_qs, urlencode, urlsplit, urlunsplit, parse_qsl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo
ROOT=Path(__file__).parent
BERLIN=ZoneInfo('Europe/Berlin')
LEAGUES={'BL1':'1. Bundesliga','BL2':'2. Bundesliga','PL':'Premier League','PD':'La Liga','SA':'Serie A','FL1':'Ligue 1','DED':'Eredivisie','PPL':'Primeira Liga','CL':'Champions League'}
LOCK=threading.Lock()
CACHE={}; NEWS_CACHE={}; LAST=0.
def provider_json(url,headers=None):
    with LOCK:
        c=CACHE.get(url)
        if c and time.monotonic()-c[0]<300: return c[1]
    req=urllib.request.Request(url,headers={'Accept':'application/json','User-Agent':'DeepScoutFree/3.0',**(headers or {})})
    with urllib.request.urlopen(req,timeout=18) as r: data=json.loads(r.read(12_000_000))
    with LOCK:
        if len(CACHE)>=80: CACHE.clear()
        CACHE[url]=(time.monotonic(),data)
    return data
def local_kickoff(v):
    try:
        dt=datetime.fromisoformat(v.replace('Z','+00:00'))
        if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BERLIN)
    except (ValueError,TypeError,AttributeError): return None
def fixtures(day,league):
    selected=date.fromisoformat(day)
    if not 1900<=selected.year<=2099 or league not in LEAGUES: raise ValueError('Ungültiges Datum oder Liga.')
    season=selected.year if selected.month>=7 else selected.year-1
    matches=[]; teams=set(); notes=[]
    if league in ('BL1','BL2'):
        url=f'https://api.openligadb.de/getmatchdata/{league.lower()}/{season}'
        data=provider_json(url)
        if not isinstance(data,list) or not data: raise ValueError('Keine Spielplandaten für diese Saison verfügbar.')
        for m in data:
            h=(m.get('team1') or {}).get('teamName'); a=(m.get('team2') or {}).get('teamName')
            if not h or not a: continue
            teams.update((h,a))
            dt=local_kickoff(m.get('matchDateTimeUTC'))
            if dt and dt.date()==selected:
                matches.append({'id':str(m.get('matchID')),'home':h,'away':a,'kickoff':dt.isoformat(),'status':'Beendet' if m.get('matchIsFinished') else 'Laut Spielplan'})
        source='OpenLigaDB'; source_url=url
        notes.append('Community-Spielplan; Anstoßzeiten können sich ändern.')
    else:
        token=os.getenv('FOOTBALL_DATA_TOKEN')
        if not token: raise ValueError('Diese Liga ist noch nicht verbunden. Bundesliga und 2. Bundesliga sind ohne Schlüssel verfügbar.')
        base='https://api.football-data.org/v4/competitions/'+league
        headers={'X-Auth-Token':token}
        data=provider_json(base+'/matches?'+urlencode({'dateFrom':(selected-timedelta(days=1)).isoformat(),'dateTo':(selected+timedelta(days=2)).isoformat()}),headers)
        for m in data.get('matches',[]):
            h=(m.get('homeTeam') or {}).get('name'); a=(m.get('awayTeam') or {}).get('name')
            dt=local_kickoff(m.get('utcDate'))
            if h and a and dt and dt.date()==selected:
                teams.update((h,a)); matches.append({'id':str(m.get('id')),'home':h,'away':a,'kickoff':dt.isoformat(),'status':m.get('status','Unbekannt')})
        try:
            teams.update(t['name'] for t in provider_json(base+'/teams?'+urlencode({'season':season}),headers).get('teams',[]) if t.get('name'))
        except (ValueError,OSError): notes.append('Vollständige Vereinsliste nicht verfügbar.')
        source='football-data.org'; source_url='https://www.football-data.org/'
    return {'date':day,'league':league,'leagueName':LEAGUES[league],'matches':sorted(matches,key=lambda m:m['kickoff']),'teams':sorted(teams,key=str.casefold),'source':source,'sourceUrl':source_url,'notes':notes,'fetchedAt':datetime.now(timezone.utc).isoformat()}
def clean_name(value):
    value=' '.join(str(value).split())
    if not 2<=len(value)<=90 or not all(c.isalnum() or c in " -.'’&()" for c in value): raise ValueError('Bitte gültige Mannschaftsnamen eingeben.')
    return value
def canonical(url):
    try:
        p=urlsplit(url)
        if p.scheme not in ('http','https') or not p.hostname or p.username or p.password: return None
        q=[(k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith('utm_') and k.lower() not in ('fbclid','gclid','ref','mc_cid','mc_eid')]
        return urlunsplit(('https',p.netloc.lower().removeprefix('www.'),p.path.rstrip('/') or '/',urlencode(sorted(q)),''))
    except ValueError: return None
def titlekey(title):
    return re.sub(r'[^\w]+',' ',unicodedata.normalize('NFKC',title).casefold()).strip()
def news(home,away,day,batch):
    global LAST
    home=clean_name(home); away=clean_name(away)
    if home.casefold()==away.casefold(): raise ValueError('Zwei unterschiedliche Mannschaften auswählen.')
    selected=date.fromisoformat(day); today=datetime.now(BERLIN).date()
    if selected<today-timedelta(days=88): raise ValueError('Kostenloser Nachrichtenindex: nur die letzten ca. drei Monate.')
    if selected>today+timedelta(days=90): raise ValueError('Zu weit in der Zukunft.')
    queries=[f'"{home}" "{away}"',f'"{home}" (injury OR squad OR lineup OR football)',f'"{away}" (injury OR squad OR lineup OR football)',f'"{home}" (coach OR tactics OR form OR football)',f'"{away}" (coach OR tactics OR form OR football)',f'"{home}" "{away}" (football OR soccer OR match OR championship)',f'"{home}" (Aufstellung OR Verletzung OR Trainer OR Fußball)',f'"{away}" (Aufstellung OR Verletzung OR Trainer OR Fußball)',f'"{home}" (statistics OR "expected goals" OR training OR rotation)',f'"{away}" (statistics OR "expected goals" OR training OR rotation)']
    if not 0<=batch<len(queries): raise ValueError('Ungültiger Suchdurchlauf.')
    end=min(datetime.now(timezone.utc),datetime.combine(selected,datetime.min.time(),BERLIN).astimezone(timezone.utc)) if selected<today else datetime.now(timezone.utc)
    start=max(end-timedelta(days=28),datetime.now(timezone.utc)-timedelta(days=89))
    if end<=start: raise ValueError('Keine Nachrichten im Zeitfenster.')
    key=(home.casefold(),away.casefold(),day,batch)
    with LOCK:
        c=NEWS_CACHE.get(key)
        if c and time.monotonic()-c[0]<1800: return c[1]
        if time.monotonic()-LAST<5.5: raise RuntimeError('Abruflimit des Nachrichtenindex. Bitte erneut versuchen.')
        LAST=time.monotonic()
    url='https://api.gdeltproject.org/api/v2/doc/doc?'+urlencode({'query':queries[batch],'mode':'artlist','format':'json','maxrecords':'250','sort':'hybridrel','startdatetime':start.strftime('%Y%m%d%H%M%S'),'enddatetime':end.strftime('%Y%m%d%H%M%S')})
    req=urllib.request.Request(url,headers={'Accept':'application/json','User-Agent':'DeepScoutFree/3.0'})
    try:
        with urllib.request.urlopen(req,timeout=7) as response: result=json.loads(response.read(3_000_000))
    except (OSError,ValueError) as err: raise RuntimeError('Nachrichtenindex momentan nicht erreichbar oder limitiert. Keine Quellen erfunden.') from err
    rows=[]; seen=set(); titles=set()
    for a in result.get('articles',[]) if isinstance(result,dict) else []:
        if not isinstance(a,dict): continue
        original=str(a.get('url','')); c=canonical(original); title=str(a.get('title',''))[:300]; t=titlekey(title)
        if not c or not t or c in seen or t in titles: continue
        seen.add(c); titles.add(t)
        rows.append({'url':original,'key':c,'title':title,'titleKey':t,'readableCandidate':allowed_article(original),'domain':str(a.get('domain',''))[:160],'seen':str(a.get('seendate',''))[:24]})
    data={'articles':rows,'query':queries[batch],'discovered':len(rows),'provider':'GDELT DOC 2.0','fullTextsRead':0,'fetchedAt':datetime.now(timezone.utc).isoformat()}
    with LOCK:
        if len(NEWS_CACHE)>=80: NEWS_CACHE.pop(next(iter(NEWS_CACHE)))
        NEWS_CACHE[key]=(time.monotonic(),data)
    return data
def baseline(home,away,day,league):
    home=clean_name(home); away=clean_name(away)
    if home.casefold()==away.casefold(): raise ValueError('Zwei unterschiedliche Mannschaften auswählen.')
    if league not in ('BL1','BL2'): raise ValueError('Historisches Tor-Modell nur für Bundesliga und 2. Bundesliga verfügbar.')
    selected=date.fromisoformat(day); cutoff=min(selected,datetime.now(BERLIN).date()); season=selected.year if selected.month>=7 else selected.year-1
    history=[]; seen=set(); sources=[]
    for sy in (season,season-1):
        url=f'https://api.openligadb.de/getmatchdata/{league.lower()}/{sy}'
        records=provider_json(url)
        if not isinstance(records,list) or not records: continue
        sources.append(url)
        for m in records:
            dt=local_kickoff(m.get('matchDateTimeUTC'))
            if not dt or dt.date()>=cutoff or not m.get('matchIsFinished'): continue
            mid=m.get('matchID')
            if mid in seen: continue
            result=next((x for x in (m.get('matchResults') or []) if x.get('resultTypeID')==2),None)
            if not result: continue
            hg=result.get('pointsTeam1'); ag=result.get('pointsTeam2')
            h=(m.get('team1') or {}).get('teamName',''); a=(m.get('team2') or {}).get('teamName','')
            if not isinstance(hg,int) or not isinstance(ag,int) or not (0<=hg<=30 and 0<=ag<=30) or not h or not a: continue
            seen.add(mid); history.append((dt,h.casefold(),a.casefold(),hg,ag))
    history.sort(reverse=True)

    def form(team,n):
        games=[r for r in history if team in (r[1],r[2])][:n]
        gf=ga=w=d=l=0; last=[]
        for dt,h,a,hg,ag in games:
            x,y=(hg,ag) if h==team else (ag,hg)
            gf+=x; ga+=y; w+=x>y; d+=x==y; l+=x<y
            last.append({'date':dt.date().isoformat(),'opponent':a if h==team else h,'home':h==team,'score':f'{x}:{y}','result':'S' if x>y else 'U' if x==y else 'N'})
        return {'n':len(games),'wins':w,'draws':d,'losses':l,'gf':gf,'ga':ga,'points':3*w+d,'last':last[:5]}
    forms={'home':{str(n):form(home.casefold(),n) for n in (5,10,20)},'away':{str(n):form(away.casefold(),n) for n in (5,10,20)}}
    hs=[r for r in history if r[1]==home.casefold()][:19]; aws=[r for r in history if r[2]==away.casefold()][:19]
    if len(history)<40 or len(hs)<6 or len(aws)<6: return {'probabilities':None,'reason':f'Zu wenige Daten: {len(history)} Ligaspiele, {len(hs)} Heimspiele, {len(aws)} Auswärtsspiele. Keine Prognose.','sample':[len(history),len(hs),len(aws)],'forms':forms,'sources':sources,'cutoff':cutoff.isoformat()}
    H=sum(x[3] for x in history)/len(history); A=sum(x[4] for x in history)/len(history)
    if H<=0 or A<=0: raise ValueError('Historische Torbasis unzureichend.')
    strength=lambda rows,col,avg:(sum(x[col] for x in rows)/avg+5)/(len(rows)+5)
    lh=H*strength(hs,3,H)*strength(aws,3,H); la=A*strength(aws,4,A)*strength(hs,4,A)
    p=lambda k,l: math.exp(-l)*l**k/math.factorial(k)
    scores=[(p(i,lh)*p(j,la),i,j) for i in range(31) for j in range(31)]; total=sum(x[0] for x in scores)
    result=[sum(v for v,i,j in scores if cmp(i,j))/total for cmp in (lambda i,j:i>j,lambda i,j:i==j,lambda i,j:i<j)]
    return {'probabilities':result,'forms':forms,'expectedGoals':[lh,la],'sample':[len(history),len(hs),len(aws)],'topScores':[{'home':i,'away':j,'p':v/total} for v,i,j in sorted(scores,reverse=True)[:5]],'sources':sources,'cutoff':cutoff.isoformat()}

# Restricted public article retrieval. No arbitrary URL proxy, no redirect following.
from html.parser import HTMLParser
from urllib.robotparser import RobotFileParser
from concurrent.futures import ThreadPoolExecutor
ARTICLE_HOSTS={'sportschau.de','kicker.de','sport1.de','zdf.de','bundesliga.com','dfb.de','fifa.com','uefa.com','bbc.com','bbc.co.uk','theguardian.com','espn.com','skysports.com','goal.com','transfermarkt.de','transfermarkt.com','allafrica.com','dw.com','reuters.com','apnews.com','independent.co.uk','sportingnews.com','football-espana.net','football-italia.net','as.com','marca.com','lequipe.fr','rte.ie','cbc.ca','abc.net.au','nos.nl','nu.nl','soccernews.nl','sportsnet.ca'}
ARTICLE_CACHE={}; ROBOTS_CACHE={}; READ_LIMIT=threading.BoundedSemaphore(4)
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
ARTICLE_OPENER=urllib.request.build_opener(NoRedirect())
AGENT='DeepScoutFree'
def allowed_article(url):
    try:
        p=urlsplit(url)
        return p.scheme=='https' and p.port in (None,443) and not p.username and not p.password and p.hostname is not None and p.hostname.removeprefix('www.') in ARTICLE_HOSTS and len(url)<1800
    except (ValueError,TypeError): return False
def article_get(url,limit):
    if not allowed_article(url): raise ValueError('Domain nicht freigegeben.')
    req=urllib.request.Request(url,headers={'User-Agent':AGENT+'/4.0','Accept':'text/html,text/plain;q=0.9','Accept-Encoding':'identity'})
    with ARTICLE_OPENER.open(req,timeout=6) as response:
        if response.headers.get('Content-Encoding','identity')!='identity': raise ValueError('Nicht unterstützte Kodierung.')
        return response.read(limit).decode(response.headers.get_content_charset() or 'utf-8',errors='replace')
def robots_ok(url):
    p=urlsplit(url); host=p.hostname; key=host
    with LOCK: cached=ROBOTS_CACHE.get(key)
    if cached and time.monotonic()-cached[0]<1800: return cached[1].can_fetch(AGENT,url) if cached[1] else False
    rp=RobotFileParser()
    try: rp.parse(article_get('https://'+host+'/robots.txt',180000).splitlines())
    except urllib.error.HTTPError as e:
        if e.code==404: rp.parse([])
        else: rp=None
    except (OSError,ValueError,LookupError): rp=None
    with LOCK: ROBOTS_CACHE[key]=(time.monotonic(),rp)
    return bool(rp and rp.can_fetch(AGENT,url))
class ArticleParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.scope=0; self.in_p=False; self.parts=[]; self.paragraphs=[]; self.skip=0
    def handle_starttag(self,tag,attrs):
        if tag in ('article','main'): self.scope+=1
        if tag in ('script','style','nav','footer','aside'): self.skip+=1
        if tag=='p' and self.scope and not self.skip: self.in_p=True; self.parts=[]
    def handle_data(self,data):
        if self.in_p and not self.skip: self.parts.append(data)
    def handle_endtag(self,tag):
        if tag=='p' and self.in_p:
            p=' '.join(''.join(self.parts).split()); self.in_p=False
            if len(p)>=90: self.paragraphs.append(p)
        if tag in ('article','main'): self.scope=max(0,self.scope-1)
        if tag in ('script','style','nav','footer','aside'): self.skip=max(0,self.skip-1)
TOPICS={'Kader / Ausfälle':('injur','verletz','sperre','suspend','absen','kader','squad','lineup','aufstellung'),'Form / Resultate':('form','siege','niederlag','wins','defeat',' unbeaten','results','ergebnis'),'Taktik / Trainer':('tactic','taktik','formation','pressing','trainer','coach'),'Belastung / Termine':('rest','fatigue','rotation','belastung','spielplan','fixture','travel'),'Statistik / xG':('expected goals','xg','statistik','statistics','shots','torsch')}
def article_evidence(url,home,away,day):
    home=clean_name(home); away=clean_name(away); date.fromisoformat(day)
    matchkey=(home.casefold(),away.casefold(),day)
    with LOCK:
        known=any(k[:3]==matchkey and time.monotonic()-v[0]<1800 and any(a['url']==url for a in v[1]['articles']) for k,v in NEWS_CACHE.items())
        c=ARTICLE_CACHE.get((matchkey,url))
    if not known: return {'status':'skipped','reason':'Nicht in aktuellen Suchtreffern.'}
    if not allowed_article(url): return {'status':'skipped','reason':'Domain nicht für automatischen Abruf freigegeben.'}
    if c and time.monotonic()-c[0]<1800: return c[1]
    if not READ_LIMIT.acquire(timeout=0): return {'status':'busy','reason':'Abruflimit erreicht.'}
    try:
        if not robots_ok(url): result={'status':'skipped','reason':'Robots-Regeln oder Erreichbarkeit verhindern Abruf.'}
        else:
            parser=ArticleParser(); parser.feed(article_get(url,800000))
            tokens=[w for n in (home,away) for w in re.findall(r'\w+',n.casefold()) if len(w)>=4 and w not in ('club','football','verein','nationalmannschaft','frauen','herren','united','city','real','borussia','sport')]
            paras=[p for p in parser.paragraphs if any(t in p.casefold() for t in tokens)]
            if not paras: result={'status':'skipped','reason':'Kein frei zugänglicher relevanter Artikelabsatz erkannt.'}
            else:
                combined=' '.join(paras).casefold()
                topics=[topic for topic,terms in TOPICS.items() if any(t in combined for t in terms)]
                evidence=max(paras,key=lambda p:sum(t in p.casefold() for terms in TOPICS.values() for t in terms))
                result={'status':'read','excerpt':' '.join(evidence.split()[:20])+(' …' if len(evidence.split())>20 else ''),'paragraphs':len(paras),'topics':topics,'reason':'Automatisch extrahierter Auszug; nicht KI-verifiziert.'}
    except (OSError,ValueError,LookupError): result={'status':'skipped','reason':'Artikel nicht direkt zugänglich (Timeout, Redirect oder Zugriffsbeschränkung).'}
    finally: READ_LIMIT.release()
    with LOCK:
        if len(ARTICLE_CACHE)>=500: ARTICLE_CACHE.pop(next(iter(ARTICLE_CACHE)))
        ARTICLE_CACHE[(matchkey,url)]=(time.monotonic(),result)
    return result


# Official editorial feeds as independent fallback; only headlines/links, not full articles.
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET
FEEDS={
    'football':'https://www.sportschau.de/fussball/index~rss2.xml',
    'bundesliga':'https://www.sportschau.de/fussball/bundesliga/index~rss2.xml',
    'bundesliga2':'https://www.sportschau.de/fussball/bundesliga2/index~rss2.xml',
    'national':'https://www.sportschau.de/fussball/nationalmannschaft/index~rss2.xml',
}
FEED_CACHE={}
def team_terms(name):
    key=titlekey(name)
    aliases={'hamburger sv':('hamburger sv','hsv','hamburg'),'fc schalke 04':('schalke 04','schalke','s04'),'borussia dortmund':('borussia dortmund','dortmund','bvb'),'fc bayern münchen':('bayern münchen','fc bayern','bayern munich'),'1 fc köln':('fc köln','1 fc köln','effzeh')}
    if key in aliases: return aliases[key]
    return (key,) if len(key)>1 else ()
def read_feed(name,url):
    with LOCK: cached=FEED_CACHE.get(name)
    if cached and time.monotonic()-cached[0]<300: return cached[1]
    req=urllib.request.Request(url,headers={'Accept':'application/rss+xml, application/xml, text/xml','User-Agent':'DeepScoutFree/5.0'})
    with urllib.request.urlopen(req,timeout=8) as response:
        raw=response.read(1_500_001)
    if len(raw)>1_500_000 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper(): raise ValueError('Feed nicht unterstützt.')
    root=ET.fromstring(raw); items=[]
    for item in root.findall('.//item'):
        title=(item.findtext('title') or '').strip(); link=(item.findtext('link') or '').strip(); pub=(item.findtext('pubDate') or '').strip()
        if not title or not link or not pub: continue
        try:
            timestamp=parsedate_to_datetime(pub)
            if timestamp.tzinfo is None: continue
        except (ValueError,TypeError): continue
        items.append((title,link,timestamp))
    with LOCK: FEED_CACHE[name]=(time.monotonic(),items)
    return items
def rss_news(home,away,day,kind='clubs'):
    home=clean_name(home); away=clean_name(away); selected=date.fromisoformat(day)
    today=datetime.now(BERLIN).date()
    cutoff=min(datetime.now(timezone.utc),datetime.combine(selected,datetime.min.time(),BERLIN).astimezone(timezone.utc)) if selected<today else datetime.now(timezone.utc)
    terms=team_terms(home)+team_terms(away)
    names=('football','national') if kind=='national' else ('football','bundesliga','bundesliga2')
    rows=[]; seen=set(); titles=set(); checked=[]; errors=[]
    def load(name):
        try:return name,read_feed(name,FEEDS[name]),None
        except (OSError,ValueError,ET.ParseError,LookupError):return name,[], 'Feed nicht erreichbar'
    with ThreadPoolExecutor(max_workers=3) as pool:
        for name,items,err in pool.map(load,names):
            if err: errors.append(name); continue
            checked.append(name)
            for title,link,stamp in items:
                if stamp>=cutoff or stamp<cutoff-timedelta(days=35): continue
                normalized=' '+titlekey(title)+' '
                if not any(' '+t+' ' in normalized for t in terms): continue
                key=canonical(link); tk=titlekey(title)
                if not key or key in seen or tk in titles: continue
                seen.add(key); titles.add(tk)
                rows.append({'url':link,'key':key,'title':title[:300],'titleKey':tk,'readableCandidate':allowed_article(link),'domain':'sportschau.de','seen':stamp.isoformat(),'provider':'Sportschau RSS'})
    data={'articles':rows,'query':'Sportschau RSS: Mannschaftsnamen im Titel','provider':'Sportschau RSS','checked':checked,'errors':errors,'discovered':len(rows)}
    with LOCK:
        NEWS_CACHE[(home.casefold(),away.casefold(),day,-1)]=(time.monotonic(),data)
    return data

class Handler(BaseHTTPRequestHandler):
    def respond(self,status,payload,content_type='application/json; charset=utf-8'):
        raw=payload if isinstance(payload,bytes) else json.dumps(payload,ensure_ascii=False).encode()
        self.send_response(status); self.send_header('Content-Type',content_type); self.send_header('Content-Length',str(len(raw))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Referrer-Policy','no-referrer'); self.send_header('X-Frame-Options','DENY'); self.end_headers()
        try: self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError): pass
    def do_HEAD(self):
        path=urlparse(self.path).path
        self.send_response(200 if path in ('/','/health') else 404)
        self.send_header('Content-Type','text/html; charset=utf-8' if path=='/' else 'application/json; charset=utf-8')
        self.end_headers()
    def do_GET(self):
        p=urlparse(self.path); q=parse_qs(p.query); get=lambda k,d='':q.get(k,[d])[0]
        if p.path=='/': return self.respond(200,(ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
        if p.path=='/health': return self.respond(200,{'ok':True,'paidAI':False,'researchVersion':5})
        try:
            if p.path=='/api/fixtures': return self.respond(200,fixtures(get('date'),get('league')))
            if p.path=='/api/baseline': return self.respond(200,baseline(get('home'),get('away'),get('date'),get('league')))
            if p.path=='/api/read': return self.respond(200,article_evidence(get('url'),get('home'),get('away'),get('date')))
            if p.path=='/api/rss': return self.respond(200,rss_news(get('home'),get('away'),get('date'),get('kind','clubs')))
            if p.path=='/api/news': return self.respond(200,news(get('home'),get('away'),get('date'),int(get('batch','0'))))
        except ValueError as err: return self.respond(400,{'error':str(err)})
        except RuntimeError as err: return self.respond(503,{'error':str(err)})
        except Exception: return self.respond(502,{'error':'Datenanbieter derzeit nicht erreichbar. Bitte erneut versuchen.'})
        return self.respond(404,{'error':'Nicht gefunden.'})
if __name__=='__main__':
    ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8765'))),Handler).serve_forever()
