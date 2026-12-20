import pymupdf,glob,os,json,pickle
pymupdf.TOOLS.mupdf_display_errors(False)
from concurrent.futures import ProcessPoolExecutor
def f(p):
    try:
        d=pymupdf.open(p); pages=[]
        for pg in d:
            pages.append(dict(w=pg.rect.width,h=pg.rect.height,rot=pg.rotation,text=pg.get_text('text',sort=True),words=[w[:5] for w in pg.get_text('words')],imgs=len(pg.get_images())))
        return os.path.basename(p)[:-4],pages
    except Exception as e: return os.path.basename(p)[:-4],repr(e)
if __name__=='__main__':
    with ProcessPoolExecutor() as ex: r=dict(ex.map(f,sorted(glob.glob('data/pdf/*.pdf')),chunksize=20))
    pickle.dump(r,open('data/text.pkl','wb'))
    import re,unicodedata,collections
    c=collections.Counter()
    for k,v in r.items():
        if isinstance(v,str): c['err']+=1; print(k,v); continue
        t=unicodedata.normalize('NFKC',''.join(p['text'] for p in v)); s=re.sub(r'\s','',t)
        c['all']+=1; c['notext']+=len(s)<100
        c['haitou']+='配当' in s; c['haitou_rev']+='配当予想' in s
        c['tbl']+=bool(re.search('年間配当|1株当たり配当|1株あたり配当|1株当たりの配当',s))
        c['rev_in_title?']+='配当' in s[:400]
    print(c)
