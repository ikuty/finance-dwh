import json,sys,collections,datetime
sys.path.insert(0,'code'); import fetch,os
P='/srv/lake-ro/dwh/cleansed/ir_disclosure_kessan_tanshin.parquet'; B=fetch.B
if not os.path.exists('data/tan.json'):
    fetch.safe(); rows=[]
    cols='docid,edinet_code,sec_code,extraction_status,period_type,period_end::varchar period_end,forecast_period_end::varchar fpe,file_date::varchar file_date,dividend_cur_q1,dividend_cur_q2,dividend_cur_q3,dividend_cur_q4,dividend_cur_total,dividend_fcst_q1,dividend_fcst_q2,dividend_fcst_q3,dividend_fcst_q4,dividend_fcst_total'
    for k in range(0,8): rows+=fetch.sql(f"select {cols} from read_parquet('{P}') where file_date>='2026-08-24' and hash(docid)%8={k}")
    T=[]
    for m in ('08','09','10','11','12'):
        for k in range(0,6):
            q=f"select filename,tdnet_event_date::varchar d,tdnet_kj_time::varchar t,jpx_title from read_json('{B}/{m}/*/*/*.json',filename=true,union_by_name=true) where disclosure_kind='kessan_tanshin' and hash(filename)%6={k} order by 1"
            try: T+=fetch.sql(q)
            except Exception as e: print(m,k,e)
    json.dump([rows,T],open('data/tan.json','w'),ensure_ascii=False)
rows,T=json.load(open('data/tan.json'))
when={t['filename'].split('/')[-1][:-5]:(t['d'],t['t'],t['jpx_title']) for t in T}
R=json.load(open('data/parsed.json'));M={x['filename'].split('/')[-1][:-5]:x for x in json.load(open('data/meta.json'))}
print('tanshin',len(rows),'時刻あり',sum(r['docid'] in when for r in rows))
by=collections.defaultdict(list)
for r in rows:
    if r['extraction_status']=='ok' and r['docid'] in when: by[r['edinet_code']].append(r)
f=lambda x: None if x in('',None) else round(float(x),2)
recs=[]
for d,v in R.items():
    S=[t for t in v['tables'] if t['status']=='read']
    if not S or len({t['value'] for t in S})>1: continue
    recs.append(dict(d=d,e=M[d]['edinet_code'],name=M[d]['company_name'],at=(M[d]['d'],M[d]['t']),v=S[0]['value'],fy=S[0]['fy'],title=M[d]['jpx_title'],page=S[0]['page'],kon2=S[0]['kon2']))
REV=[dict(e=M[d]['edinet_code'],at=(M[d]['d'],M[d]['t'])) for d,v in R.items() if v['tables'] or '配当' in M[d]['jpx_title']]
res=[]
for x in recs:
    c=[]
    for r in by[x['e']]:
        w=when[r['docid']][:2]
        if w<x['at']: continue
        if any(y['e']==x['e'] and x['at']<y['at']<=w for y in REV): continue
        pe=(r['period_end'] or '')[:7]; fpe=(r['fpe'] or '')[:7]
        if not fpe and pe and r['period_type']!='annual':
            o={'q1':9,'q2_half':6,'q3':3}.get(r['period_type'],0);n=int(pe[:4])*12+int(pe[5:7])-1+o; fpe=f'{n//12}-{n%12+1:02d}'
        if r['period_type']=='annual' and pe==x['fy']: c.append((w,'実績',f(r['dividend_cur_total']),r))
        elif r['period_type']!='annual' and fpe==x['fy']: c.append((w,'予想',f(r['dividend_fcst_total']),r))
    c.sort(key=lambda z:z[0])
    if not c: res.append((x,'短信なし',None)); continue
    y=next((z for z in c if z[2] is not None),None)
    if not y: res.append((x,'短信の値なし',c[0])); continue
    k='同時' if y[0]==x['at'] else '同日' if y[0][0]==x['at'][0] else '後日'
    res.append((x,('一致' if abs(y[2]-x['v'])<0.011 else 'ずれ')+'/'+y[1]+'/'+k,y))
cnt=collections.Counter(r[1] for r in res)
for k,n in sorted(cnt.items()): print(k,n)
for x,k,y in res:
    if k.startswith('ずれ') or k=='短信の値なし': print(k,x['d'],x['name'],x['at'],x['fy'],'PDF',x['v'],'短信',y[2],y[0],y[3]['docid'],{q[9:]:y[3][q] for q in y[3] if q.startswith('dividend') and y[3][q]!=''})
json.dump([[x,k,y and [y[0],y[1],y[2],y[3]['docid']]] for x,k,y in res],open('data/cmp.json','w'),ensure_ascii=False)
