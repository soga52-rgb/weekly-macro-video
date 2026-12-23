"""Isolated on-demand comparison, reading only the daily site's verified reports."""
from pathlib import Path
from datetime import date,timedelta
import json,sys,os,re,math,asyncio,subprocess,base64,io,urllib.request,urllib.error
from concurrent.futures import ThreadPoolExecutor

def read(p):
    return Path(p).read_text(encoding='utf8')

def dump(v):
    return json.dumps(v,ensure_ascii=False)

def period():
    inp=json.loads(read('.github/weekly-preview.json')) if not os.getenv('START') else {'start':os.environ['START'],'end':os.environ['END']}
    a,b=[date.fromisoformat(inp[k]) for k in ('start','end')]
    if not 0<(b-a).days<=90 or max(a.weekday(),b.weekday())>=5:
        raise ValueError('Use weekday endpoints within 90 days')
    return a,b

def chart_history(start,series):
    # Use the closest archived observation for each prior day. A same-day
    # verified quote takes priority over historical points in later reports.
    prices={a['asset_key']:{} for a in series}
    units={a['asset_key']:a['unit'] for a in series}
    for offset in range(46):
        day=(start-timedelta(days=offset)).isoformat()
        path=Path('daily/data/v24b')/(day+'.json')
        if not path.is_file():
            continue
        bundle=json.loads(read(path))
        q=bundle['quotes']
        if q.get('status')!='complete' or q.get('date')!=day or bundle['date']!=day:
            continue
        for row in q['assets']:
            k=row['code'].replace('/','')
            if k not in prices or row['unit']!=units[k] or row['quote_date']!=day:
                continue
            for p in [*row.get('series',[]),dict(date=day,value=row['value'])]:
                d,v=p['date'],p['value']
                if d<=day and d<str(start) and date.fromisoformat(d).weekday()<5 and isinstance(v,(float,int)) and math.isfinite(v) and v>0:
                    prices[k][d]=v
    dates=sorted(set.intersection(*(set(p) for p in prices.values())))[-10:]
    return {k:[dict(date=d,value=p[d]) for d in dates] for k,p in prices.items()}

def prepare(a,b,tmp):
    days=[]
    quotes={}
    expected=['US10Y','DXY','USD/TWD','USD/JPY','USD/KRW','Gold','WTI','Brent']
    for i in range((b-a).days+1):
        d=a+timedelta(days=i)
        if d.weekday()>4:
            continue
        day=d.isoformat()
        bundle=json.loads(read('daily/data/v24b/'+day+'.json'))
        q=bundle['quotes']
        rows=q['assets']
        ai=bundle['ai']
        if not (day==bundle['date']==q['date']==ai['date']==bundle['payload']['daily_summary']['date'] and q['status']=='complete' and sorted(expected)==sorted(r['code'] for r in rows) and ai['source_quotes']==[[r['code'],r['quote_date'],r['value'],r.get('change')] for r in rows]):
            raise ValueError('Invalid report '+day)
        for r in rows:
            code=r['code']
            v=r['value']
            t=quotes.setdefault(code,dict(asset_key=code.replace('/',''),asset=r['name'],unit=r['unit'],points=[]))
            if r['quote_date']!=day or not math.isfinite(v) or v<=0 or t['unit']!=r['unit']:
                raise ValueError(day+' '+code)
            t['points'].append(dict(date=day,value=v))
        days.append(dict(date=day,note=ai['logic']['pricing_assessment']['one_sentence_takeaway']))
    window=dict(start_date=str(a),end_date=str(b))
    series=[quotes[k] for k in expected]
    data=dict(meta=dict(requested_analysis_window=window,data_status='complete',source='V2.4b'),series=series)
    (tmp/'weekly_market_series.json').write_text(dump(data))
    (tmp/'weekly_source_text.md').write_text(dump(days))
    return days,series

URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
def blocks(response, kind):
    return [c for s in response.get("steps", []) if s.get("type") == "model_output"
            for c in s.get("content", []) if c.get("type") == kind]

def interact(model, prompt, fmt):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY missing")
    req = urllib.request.Request(URL, method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": key,
                 "Api-Revision": "2026-05-20"},
        data=json.dumps({"model": model, "input": prompt,
                         "response_format": fmt}, ensure_ascii=False).encode("utf-8"))
    try:
        with urllib.request.urlopen(req, timeout=300) as res:
            data = json.load(res)
    except urllib.error.HTTPError as e:
        # Do not log request URL, key, or arbitrary response body.
        raise RuntimeError(f"{model}: HTTP {e.code}") from None
    if data.get("status") != "completed":
        raise RuntimeError(f"{model}: interaction did not complete")
    return data

def image_bytes(response):
    images = blocks(response,"image")
    if not images:
        raise RuntimeError("No generated image")
    raw = base64.b64decode(images[0]["data"],validate=True)
    with Image.open(io.BytesIO(raw)) as im:
        im.verify()
    with Image.open(io.BytesIO(raw)) as im:
        w,h = im.size
        if max(w,h)<1800 or max(w,h)>5000 or abs(w/h-4/3)>0.04:
            raise RuntimeError("Unexpected image resolution or aspect ratio")
        out = io.BytesIO()
        im.convert("RGB").save(out,format="PNG",optimize=True)
        return out.getvalue(),w,h

def media(out,brief):
    from PIL import Image
    import edge_tts
    from mutagen.mp3 import MP3
    def draw():
        style=read('daily/prompts/visual_market_note_v23.txt').replace('今日','本期').replace('市場資料日','比較期間')
        img=interact('gemini-nano-banana-3',style+'\n依期初與期末比較，標註起訖日期，不要混用單日變化。'+brief,
            {'type':'image','mime_type':'image/png','aspect_ratio':'4:3','image_size':'2K'})
        raw,_,_=image_bytes(img)
        (out/'map.png').write_bytes(raw)
    def voice():
        prompt='用臺灣繁體中文寫一段自然的單人總經導讀，約 700 到 850 個中文字。只輸出可直接朗讀的純文字，不要標題、條列或標記。依比較期間與行情講述起點、過程、期末、分歧和下一個驗證訊號。以首末值算變化，殖利率用基點。匯率報價下跌代表當地貨幣升值。區分假說與已知事實，不要投資建議。'+brief
        response=interact('gemini-4-hydrogen',prompt,{'type':'text','mime_type':'text/plain'})
        script=''.join(x['text'] for x in blocks(response,'text')).strip()
        if len(script)<200:
            raise ValueError('Incomplete narration')
        (out/'script.txt').write_text(script)
        audio=out/'guide.mp3'
        async def speak():
            with audio.open('wb') as f:
                for para in re.findall(r'.{1,240}(?:[。！？]|$)|.{1,240}',script.replace('\n',' ')):
                    for attempt in range(3):
                        try:
                            t=edge_tts.Communicate(para,'zh-TW-HsiaoChenNeural',rate='-8%',pitch='-5Hz')
                            buf=b''.join([p['data'] async for p in t.stream() if p['type']=='audio'])
                            if not buf: raise ValueError('No audio')
                            f.write(buf)
                            break
                        except Exception:
                            if attempt==2:raise
                            await asyncio.sleep(3)
        asyncio.run(speak())
        duration=MP3(audio).info.length
        if duration<45:raise ValueError('Incomplete audio')
        print('Voice seconds',duration)
    with ThreadPoolExecutor(2) as pool:
        jobs=[pool.submit(f) for f in (draw,voice)]
        for j in jobs:j.result()

if __name__=='__main__':
    from PIL import Image
    a,b=period()
    tmp=Path('work25').resolve()
    tmp.mkdir(exist_ok=True)
    out=Path('v25')/(str(a)+'_'+str(b))
    out.mkdir(parents=True,exist_ok=True)
    days,series=prepare(a,b,tmp)
    def run(name):
        subprocess.run([sys.executable,'scripts/'+name+'.py','--week-dir',str(tmp),'--start',str(a),'--end',str(b)],check=True)
    run('00_fetch_weekly_news_context')
    context=tmp/'weekly_news_context.json'
    items=json.loads(read(context)).get('top_news',[])
    news=[{k:str(n.get(k,'')) for k in ['title','source','url','published_at']} for n in items if str(a)<=str(n.get('published_at',''))[:10]<=str(b) and n.get('title')]
    context.write_text(dump(dict(top_news=news)))
    (tmp/'weekly_news_context.md').unlink(missing_ok=True)
    run('macro_v35_diagnosis')
    run('01_generate_weekly_forest_summary')
    result=json.loads(read(tmp/'weekly_forest_summary.json'))
    report=dict(start=str(a),end=str(b),days=days,series=series,news=news,summary=result['forest_summary'],variables=result['macro_variables'],diagnosis=result['weekly_v35_diagnosis'])
    (out/'report.json').write_text(dump(dict(report,chart_history=chart_history(a,series))))
    brief=dump({k:v for k,v in report.items() if k not in ['news','days']})
    media(out,brief)
    Path('v25/latest.json').write_text(dump(dict(start=str(a),end=str(b))))
