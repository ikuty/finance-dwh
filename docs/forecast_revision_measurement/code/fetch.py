"""Mac miniから読み取りのみで取得。SQLは標準入力、結果はCSV。"""
import subprocess,csv,io,base64,os,sys,json,time,datetime
csv.field_size_limit(1<<30)
B='/srv/lake-ro/lake/ir-disclosure-dl/raw/2026'
def safe():
    t=datetime.datetime.now()
    m=t.hour*60+t.minute
    if 225<=m<375: sys.exit('読まない時間帯')
    s=json.loads(subprocess.run(['ssh','macmini-ro','status'],capture_output=True,text=True).stdout)
    if not s['safe_to_read']: sys.exit(f"busy {s['busy_reasons']}")
def sql(q):
    r=subprocess.run(['ssh','macmini-ro','sql'],input=q,capture_output=True,text=True)
    if 'truncated' in r.stdout[:100] or 'truncated' in r.stdout[-200:]: raise Exception('truncated')
    if not r.stdout.strip() or 'Exception' in r.stdout[:60]: raise Exception(r.stdout[:300]+r.stderr[-800:])
    return list(csv.DictReader(io.StringIO(r.stdout)))
if __name__=='__main__':
    safe()
    rows=[]
    for a,b in (('2026-01-01','2026-10-31'),('2026-11-01','2026-11-30'),('2026-12-01','2026-12-31')):
        rows+=sql(f"select edinet_code,sec_code,company_name,tdnet_event_date::varchar d,tdnet_kj_time::varchar t,tdnet_title,jpx_title,ixbrl_url,filename from read_json('{B}/*/*/*/*.json', filename=true, union_by_name=true) where disclosure_kind='forecast_revision' and tdnet_event_date between '{a}' and '{b}' order by filename")
    print(len(rows), sum(bool(r['ixbrl_url']) for r in rows))
    json.dump(rows,open('data/meta.json','w'),ensure_ascii=False)
    todo=[r['filename'][:-5]+'.pdf' for r in rows]
    todo=[p for p in todo if not os.path.exists('data/pdf/'+os.path.basename(p))]
    miss=[]
    for i in range(0,len(todo),15):
        if i%150==0: safe()
        c=todo[i:i+15]
        got=sql("select filename, base64(content) b from read_blob(["+','.join(f"'{p}'" for p in c)+"])")
        for g in got:
            d=base64.b64decode(g['b'])
            with open('data/pdf/'+os.path.basename(g['filename']),'wb') as f: f.write(d)
        time.sleep(0.2)
    n=os.listdir('data/pdf'); print('pdf',len(n),'zero',sum(os.path.getsize('data/pdf/'+x)==0 for x in n))
