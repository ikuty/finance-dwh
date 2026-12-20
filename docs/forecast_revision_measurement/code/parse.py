"""配当予想の表から、修正後の年間配当(合計)を読む。座標ベース。
検算: 合計 = 四半期末〜期末の和(今回の行に無い分は当期実績の行で補う)。合わなければ不明。"""
import re,unicodedata,pymupdf,glob,os,json,sys,collections
from concurrent.futures import ProcessPoolExecutor
pymupdf.TOOLS.mupdf_display_errors(False)
N=lambda s:unicodedata.normalize('NFKC',s)
DASH='-－―ー─—‐‑‒–−ｰ━'
KON=re.compile(r'今回(の)?配当額|(今回|今期)(の)?(修正|発表|公表|見直し|変更)?(後)?(の)?(配当)?(予想|見込|発表|公表|修正)|^修正後|^\(?修正予想|今回修正|今回予想|修正後予想')
ZEN=re.compile(r'前回(の)?(発表|公表|修正|配当|予想)|^修正前|従来予想|^前回')
JIS=re.compile(r'当期(の)?実績|当期\(.*\)実績|今期実績')
PRI=re.compile(r'前期(の)?(配当)?(実績|\()|前年(度|期)?実績|前期実績|前事業年度|前連結')
TOT=re.compile(r'年間合計|合計|年間配当(?=$)|年間(?!配当|の)')
KON2=re.compile(r'^(本日時点の|今期|当期)?(配当)?予想(?!.*前回)|^修正予想')
UNIT=re.compile(r'^[()円銭]+$')
BIZ=re.compile('売上|営業利益|経常利益|純利益|百万円|経常収益|営業収益')
QH=[('q1',re.compile(r'第(1|一)四半期末?')),('q2',re.compile(r'第(2|二)四半期末?|中間期末?|中間配当金?|中間')),('q3',re.compile(r'第(3|三)四半期末?')),('q4',re.compile(r'(?<!半)(?<!会計期間)期末(配当金?)?'))]

def lines_of(page):
    """[(y0,y1,[(ch,x0,x1)])] 全角は半角にして、行ごとにまとめる"""
    cs=[]
    for b in page.get_text('rawdict',flags=pymupdf.TEXT_PRESERVE_LIGATURES)['blocks']:
        for l in b.get('lines',[]):
            for s in l['spans']:
                for c in s['chars']:
                    t=N(c['c'])
                    t=''.join(q for q in t if unicodedata.category(q) not in('Cf','Cc','Co'))
                    if not t.strip(): continue
                    x0,y0,x1,y1=c['bbox']; w=(x1-x0)/len(t)
                    for i,ch in enumerate(t): cs.append((ch,x0+i*w,x0+(i+1)*w,y0,y1))
    cs.sort(key=lambda c:((c[3]+c[4])/2,c[1]))
    out=[]
    for c in cs:
        m=(c[3]+c[4])/2
        if out and abs(m-out[-1]['m'])<max(2.5,0.35*(c[4]-c[3])):
            o=out[-1]; o['c'].append(c); o['m']=(o['m']*(len(o['c'])-1)+m)/len(o['c'])
        else: out.append(dict(m=m,c=[c]))
    for o in out:
        o['c'].sort(key=lambda c:c[1]);
        d=[]
        for c in o['c']:   # 重ね打ち(太字)を除く
            if d and c[0]==d[-1][0] and abs(c[1]-d[-1][1])<1.0: continue
            d.append(c)
        o['c']=d; o['s']=''.join(c[0] for c in d)
        o['h']=max(c[4]-c[3] for c in d)
    return out

def cell_text(chars):
    """列に入った文字を、すき間で区切って文字列に"""
    r='';p=None
    for c in chars:
        if p is not None and c[1]-p>0.45*(c[4]-c[3]): r+=' '
        r+=c[0];p=c[2]
    return r

def value(t):
    """-> (種類, 値)  num / dash / tbd / empty / bad"""
    t=t.strip()
    if not t: return 'empty',None
    if '未定' in re.sub(r'\s','',t): return 'tbd',None
    c=re.sub(r'\s','',t)
    if all(ch in DASH for ch in c): return 'dash',None
    if re.search('[~〜～]',c): return 'bad',c
    t=re.sub(r'\((注|※|\*)\d*\)|[※*]\d*(?![\d.,])|^[※*]|\[注\d*\]','',t).strip(); c2=re.sub(r'\s','',t)
    if c2 and all(ch in DASH for ch in c2): return 'dash',None
    m=re.fullmatch(r'\(?(\d[\d,]*)円(?:(\d{1,2})銭)?\)?',c2)
    if m:
        s=m.group(2) or '0'
        return 'num',round(int(m.group(1).replace(',',''))+int(s)/100,2)
    m=re.fullmatch(r'(\d[\d,]*\.\d+)円?',c2)
    if m: return 'num',float(m.group(1).replace(',',''))
    m=re.fullmatch(r'(\d[\d,]*)\s+(\d\d)',t)
    if m: return 'num',round(int(m.group(1).replace(',',''))+int(m.group(2))/100,2)
    m=re.fullmatch(r'\d{1,3}',c2)
    if m: return 'num',float(c2)
    return 'bad',c

def span(line,m): return line['c'][m.start()][1],line['c'][m.end()-1][2]

def header(lines,i):
    """i行目が表の見出し(期末と合計)か。列名->中心x"""
    s=lines[i]['s']
    if len(s)>90: return None
    cols={}
    mt=[m for m in TOT.finditer(s)]
    if not mt and re.search('(第2四半期末|中間).*期末通期$',s): mt=list(re.finditer('通期',s))
    if not mt: return None
    cols['total']=span(lines[i],mt[-1])
    for j in (i,i-1,i+1,i-2,i+2):
        if not 0<=j<len(lines) or abs(lines[j]['m']-lines[i]['m'])>26: continue
        if j!=i and (KON.search(lines[j]['s']) or ZEN.search(lines[j]['s'])): continue
        hs=lines[j]['s']
        # 「中間期末|期末」と「中間|期末」の区別: 後ろに別の「期末」が無ければ後者
        joined='中間期末' in hs and not re.search('期末',hs.split('中間期末',1)[1]) and j==i
        for k,rx in QH:
            if k=='q2' and joined: rx=re.compile('中間')
            for m in rx.finditer(hs):
                if k=='q4' and not joined and hs[max(0,m.start()-2):m.start()]=='中間': continue
                if k not in cols: cols[k]=span(lines[j],m)
    # 四半期末が2段(第2 / 四半期末)に割れている場合
    if 'q4' not in cols: return None
    c={k:(a+b)/2 for k,(a,b) in cols.items()}
    o=sorted(c,key=c.get)
    if o!=[k for k in ('q1','q2','q3','q4','total') if k in c]: return None
    return c

def read_page(page):
    L=lines_of(page); res=[]
    hl=[]   # 横罫線
    for d in page.get_drawings():
        r=d['rect']
        for it in d['items']:
            if it[0]=='l' and abs(it[1].y-it[2].y)<1.5: hl.append((it[1].y,min(it[1].x,it[2].x),max(it[1].x,it[2].x)))
            elif it[0]=='re':
                q=it[1];
                if q.height<2.5: hl.append((q.y0,q.x0,q.x1))
                elif q.width>20: hl+= [(q.y0,q.x0,q.x1),(q.y1,q.x0,q.x1)]
    vl=[]
    for d in page.get_drawings():
        for it in d['items']:
            if it[0]=='l' and abs(it[1].x-it[2].x)<1.5: vl.append((it[1].x,min(it[1].y,it[2].y),max(it[1].y,it[2].y)))
            elif it[0]=='re':
                q=it[1]
                if q.width<2.5: vl.append((q.x0,q.y0,q.y1))
                elif q.height>8: vl+=[(q.x0,q.y0,q.y1),(q.x1,q.y0,q.y1)]
    used=-1
    for i in range(len(L)):
        if i<=used: continue
        c=header(L,i)
        if not c: continue
        # 見出しより下で、今回の行を探す
        rows={};order=[]
        firstcol=min(v for k,v in c.items())
        names=sorted(c,key=c.get)
        gaps=[c[b]-c[a] for a,b in zip(names,names[1:])]
        left=firstcol-(min(gaps)/2 if gaps else 40)
        for j in range(i+1,min(len(L),i+34)):
            lab=''.join(ch[0] for ch in L[j]['c'] if (ch[1]+ch[2])/2<left)
            lab=re.sub(r'^\(?ご?参考\)?','',lab)
            full=L[j]['s']
            if len(full)>40 and not re.search(r'\d円|\d\.\d',full): break
            lab=re.sub(r'^\(?ご?参考\)?','',re.split(r'[\d'+re.escape(DASH)+']',re.sub(r'\(?(20\d\d|令和\d+)年.*?(\)|期)','',full))[0])[:16] or lab
            k=None
            if re.search('。|踏まえ|ます|より',full): continue
            if KON.search(lab) and not ZEN.search(lab): k='kon'
            elif JIS.search(lab): k='jis'
            elif PRI.search(lab): k='pri'
            elif ZEN.search(lab): k='zen'
            elif KON2.search(lab): k='kon2'
            if k:
                if k in rows: break
                rows[k]=j;order.append((k,j))
        if 'kon' not in rows and 'kon2' in rows: rows['kon']=rows['kon2']
        elif 'kon2' in rows and rows['kon2']<rows['kon']: pass
        kon2='kon2' in rows and rows['kon']==rows['kon2']
        rows.pop('kon2',None)
        if 'kon' not in rows: continue
        used=max(rows.values())
        ctx=''.join(l['s'] for l in L[max(0,i-8):used+1])
        near=''.join(l['s'] for l in L[max(0,i-2):rows['kon']+1] if len(l['s'])<45 and not re.match(r'[\d(●■]+[.)]?.*(配当|修正)',l['s'])).replace('配当金総額百万円','')
        if '配当' not in ctx and '配当' not in page.get_text(): continue
        if BIZ.search(near): continue
        # 縦罫線で列の境目を決める。無ければ中点
        ytop=L[i]['m']; ybot=L[rows['kon']]['m']
        def bound(a,b):
            xs=[x for x,y0,y1 in vl if a+3<x<b-3 and y0-3<=ybot<=y1+3]
            mid=(a+b)/2
            return min(xs,key=lambda x:abs(x-mid)) if xs else mid
        bs=[bound(c[a],c[b]) for a,b in zip(names,names[1:])]
        fxs=[x for x,y0,y1 in vl if x<c[names[0]]-3 and y0-3<=ybot<=y1+3]
        lo=max(fxs) if fxs else left
        rxs=[x for x,y0,y1 in vl if x>c['total']+3 and y0-3<=ybot<=y1+3]
        hi=min(rxs) if rxs else page.rect.width
        edges=[lo]+bs+[hi]
        labs=sorted(rows.items(),key=lambda t:t[1])
        def band(k):
            y=L[rows[k]]['m']
            up=[h for h,x0,x1 in hl if x0<=c['total']<=x1 and h<y-1]; dn=[h for h,x0,x1 in hl if x0<=c['total']<=x1 and h>y+1]
            ys=[L[v]['m'] for q,v in labs]; p=[v for v in ys if v<y]; n=[v for v in ys if v>y]
            a=(max(p)+y)/2 if p else y-12; b=(min(n)+y)/2 if n else y+14
            ruled=False
            if up and dn and 8<min(dn)-max(up)<90:
                a,b=max(up),min(dn); ruled=True
            return a,b,ruled
        out={}
        def midband(k):
            y=L[rows[k]]['m'];ys=[L[v]['m'] for q,v in labs];p=[v for v in ys if v<y];n=[v for v in ys if v>y]
            return (max(p)+y)/2 if p else y-12,(min(n)+y)/2 if n else y+14
        for k in ('kon','jis','zen','pri'):
            if k not in rows: continue
            a,b,ru=band(k); r={}
            for q,(x0,x1) in zip(names,zip(edges,edges[1:])):
                ls=[]
                for l in L:
                    if not a<l['m']<b: continue
                    ch=[z for z in l['c'] if x0<=(z[1]+z[2])/2<x1]
                    if ch and not UNIT.match(''.join(z[0] for z in ch)): ls.append((l['m'],cell_text(ch)))
                y=L[rows[k]]['m']; ls.sort(key=lambda t:abs(t[0]-y))
                good=[value(t) for _,t in ls]
                br=lambda t:re.search(r'[()\[\]【】<>〔〕]|普通|記念|特別|周年|うち|内訳',t)
                main=[g for (m,t),g in zip(ls,good) if g[0] in('num','tbd','dash') and not br(t)]
                if not main and len(ls)==1 and good[0][0]!='bad': main=good
                if len(main)==1 and all(g is main[0] or br(t) for (m,t),g in zip(ls,good)): r[q]=(main[0],[t for _,t in ls])
                elif ls: r[q]=((good[0] if len(main)==0 else ('bad','複数')),[t for _,t in ls])
                else:
                    r[q]=(('empty',None),[])
                    if k=='jis' and ru:     # 斜線などで罫線の帯を誤ったとき、実績の空欄だけ中点の帯で見直す(検算用)
                        a2,b2=midband(k)
                        zs=[cell_text([z for z in l['c'] if x0<=(z[1]+z[2])/2<x1]) for l in L if a2<l['m']<b2]
                        vs=[value(z) for z in zs if z and not UNIT.match(z.replace(' ',''))]
                        if len(vs)==1 and vs[0][0]=='num': r[q]=(vs[0],zs)
            out[k]=r
        res.append(dict(cols=names,rows=out,ctx=ctx,y=ytop,kon2=kon2,ruled=band('kon')[2]))
    return res

def judge(t):
    k=t['rows']['kon']; j=t['rows'].get('jis',{})
    ty,v=k['total'][0]
    if ty=='tbd': return 'tbd',None,'合計が未定'
    if ty=='dash': return 'unknown',None,'合計が「-」'
    if ty=='empty': return 'unknown',None,'合計が空欄'
    if ty=='bad': return 'unknown',None,'合計を解釈できない:'+str(v)
    s=0
    for q in t['cols']:
        if q=='total': continue
        a,b=k[q][0]
        if a in('empty','dash') and q in j and j[q][0][0] in('num','bad'): a,b=j[q][0]
        if a=='num': s+=b
        elif a in('bad','tbd'): return 'unknown',None,f'{q}を解釈できない:{b or a}'
    if abs(s-v)>0.011 and 'zen' in t['rows']:   # 中間などを前回の行にしか書かない表
        z=t['rows']['zen'];s2=0
        for q in t['cols']:
            if q=='total': continue
            a,b=k[q][0]
            if a in('empty','dash'): a,b=j[q][0] if q in j and j[q][0][0]=='num' else z[q][0] if a=='empty' else (a,b)
            if a=='num': s2+=b
        if abs(s2-v)<=0.011: s=s2
    if abs(s-v)>0.011: return 'unknown',None,f'検算が合わない 和{s:g} 合計{v:g}'
    return 'read',v,''

def fy(text,title,ctx_after,ev):
    """配当予想の対象の期 'YYYY-MM'。前期実績の(YYYY年M月期)+1年を第一に、無ければ題名、本文の順"""
    W=lambda s:[(int(y) if len(y)==4 else 2018+int(y),int(m)) for y,m in re.findall(r'(?:令和)?(20\d\d|(?<=令和)\d{1,2})年(\d{1,2})月期',s)]
    a=re.search(r'前期.{0,12}?((?:令和)?\d+年\d{1,2}月期)',ctx_after)
    e=int(ev[:4])*12+int(ev[5:7]); win=lambda x:e-3<=x[0]*12+x[1]<=e+12
    q=re.search(r'当期.{0,12}?((?:令和)?\d+年\d{1,2}月期)',ctx_after); q=[x for x in (W(q.group(1)) if q else []) if win(x)]
    p=q or [x for x in ([(y+1,m) for y,m in W(a.group(1))] if a else []) if win(x)]
    t=W(re.sub(r'\s','',N(title))); b=collections.Counter(x for x in W(text) if e-3<=x[0]*12+x[1]<=e+12).most_common(1)
    c=p or t or [x for x,_ in b]
    ok=(not p or not t or p[0] in t)
    return (f'{c[0][0]}-{c[0][1]:02d}' if c else None),('前期+1' if p else '題名' if t else '本文'),ok

def run(p):
    d=os.path.basename(p)[:-4]
    try: doc=pymupdf.open(p)
    except Exception as e: return d,dict(err=repr(e),tables=[])
    ts=[];full=''
    for n,pg in enumerate(doc):
        tx=N(pg.get_text()); full+=tx
        if '配当' not in re.sub(r'\s','',tx):
            if n==0 or '配当' not in re.sub(r'\s','',full): continue
        for t in read_page(pg):
            t['page']=n+1; t['h']=pg.rect.height; t['status'],t['value'],t['why']=judge(t); ts.append(t)
    s=re.sub(r'\s','',full)
    title=M[d]['jpx_title']
    for t in ts:
        k=s.find(t['ctx'][-30:]); t['fy'],t['fysrc'],t['fyok']=fy(s,title,t['ctx']+(s[k+30:k+110] if k>=0 else ''),M[d]['d'])
        if '子会社' in title and re.search('子会社[^譲渡]{0,20}の(業績|配当)予想',title) : t['status'],t['value'],t['why']='other',None,'子会社の予想'
        if t['kon2'] and '配当' not in title: t['status'],t['value'],t['why']='norev',None,'修正なしの予想の再掲'
    return d,dict(tables=ts,n=len(s),text=s)
M={x['filename'].split('/')[-1][:-5]:x for x in json.load(open('data/meta.json'))}
if __name__=='__main__':
    ps=sorted(glob.glob('data/pdf/*.pdf'))
    with ProcessPoolExecutor() as ex: r=dict(ex.map(run,ps,chunksize=10))
    json.dump(r,open('data/parsed.json','w'),ensure_ascii=False)
    M={x['filename'].split('/')[-1][:-5]:x for x in json.load(open('data/meta.json'))}
    c=collections.Counter()
    for d,v in r.items():
        div='配当' in M[d]['jpx_title']; st='+'.join(sorted(t['status'] for t in v['tables'])) or 'none'
        c[(div,st)]+=1
    for k,n in sorted(c.items(),key=str): print(k,n)
    print(collections.Counter(re.sub(r'[\d.:].*','',t['why']) for v in r.values() for t in v['tables']))
