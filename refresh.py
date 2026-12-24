"""Build a small TV directory from a fixed list of text playlists. No stream or media requests."""
import argparse, concurrent.futures, datetime, ipaddress, json, re, time, urllib.parse, urllib.request
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROVIDERS = json.loads((HERE/'providers.json').read_text('utf-8'))
SH = '东方卫视 新闻综合 都市频道 第一财经 五星体育 东方影视 纪实人文 上海教育 哈哈炫动 上海外语 七彩戏剧 东方购物 东方财经'.split()
SAT = '江苏 浙江 北京 湖南 安徽 山东 广东 深圳 四川 重庆 天津 湖北 河南 江西 东南 辽宁 黑龙江 吉林 河北 广西 云南 贵州 海南 山西 陕西 内蒙古 新疆 宁夏 甘肃 青海 西藏'.split()
NAMES = {n+'卫视':i+41 for i,n in enumerate(SAT)}
NAMES.update({n:i+21 for i,n in enumerate(SH)})
NAMES.update({'上海'+n:i+21 for i,n in enumerate(SH)})
NAMES.update({'上海卫视':21,'上海新闻':22,'上海都市':23,'上视新闻':22,'上视新闻综合':22,'上视都市':23,
              '上海电视台新闻综合':22,'上海电视台都市':23,'上海电视剧':26,'上海纪实':27,
              '上海教育电视台':28,'上海ICS':30,'上海ICS外语':30,'ICS外语':30,'炫动卡通':29,'福建东南卫视':55,
              '上海新闻综合频道':22,'上视新闻综合频道':22,'上海电视台新闻综合频道':22,
              '上海电视台都市频道':23,'上视都市频道':23,'上海都市频道':23,
              '上海五星体育频道':25,'上海纪实人文频道':27,'上海外语频道':30,'上海外语ICS':30})
IDS = list(range(1,34))+list(range(41,72))
def channel(s,group,url):
    s=re.sub(r'^(?:华为(?:576|720|1080比较卡)?|江苏移动)-','',s)
    t=re.sub(r'[\s_·－-]+','',s.upper().replace('＋','+'))
    if re.search('4K|8K|2160P|HEVC|HDR|广播|轮播|回看|解说|购物精选',t): return
    tv = re.match(r'^(?:CCTV|央视|中央)0?(1[0-7]|[1-9])(?![0-9])(.*)$',t)
    if tv:
        i,tail=int(tv[1]),tv[2]
        if i==4 and 'cctvamerica_' in url.lower():return 20
        if i==4 and 'cctveurope_' in url.lower():return 19
        if i==4 and re.search(r'欧洲|EUROPE',tail):return 19
        if i==4 and re.search(r'美洲|AMERICA',tail):return 20
        if i==5 and re.search(r'^(\+|P|加)|赛事',tail):return 18
        if i==5 and re.search(r'cctv-?5(?:p|\+)',url,re.I):return
        if i!=4 and re.search('欧洲|美洲',tail):return
        return i
    if t.startswith('「上海」'): t='上海'+t[4:]
    t=t.replace('SITV','').split('「')[0]
    t=re.sub(r'(?:576|720|1080)P?$','',t)
    t=re.sub(r'(?:\d{1,2}M(?:BPS)?|IPV[46])$','',t)
    if t=='上海教育台':return 28
    if 'yunxya.com' in url:return
    t=re.split(r'[\(\[（【]',t)[0]
    t=re.sub(r'(?:高清|蓝光|HD|超清|标清|SD|FHD|[0-9]+FPS)+$','',t)
    if t in ('新闻综合','都市','都市频道','新闻综合频道'):
        host=urllib.parse.urlsplit(url).hostname or ''
        implied=re.search('shxw(?:zh|hd)|/bestvxwzh|shang-hai-xin-wen-zong-he',url,re.I) if t.startswith('新闻') else re.search('shdspd|shylhd|/bestvdspd|shang-hai-du-shi',url,re.I)
        local=host.endswith(('.sh.chinamobile.com','.kksmg.com','.bestvcdn.com.cn'))
        if '上海' in group or implied or local: return 22 if t.startswith('新闻') else 23
        return
    return NAMES.get(t) or NAMES.get(re.sub(r'频道$','',t))
def blocked(u):
    try:
        p=urllib.parse.urlsplit(u)
        h=(p.hostname or '').rstrip('.').lower()
        return (h in ('173.208.212.130','173.208.234.146','yunxya.com') or h.endswith('.yunxya.com')
                or (h=='69.30.245.50' and '/live/shxwhd.' in urllib.parse.unquote(p.path).lower())
                or bool(re.search(r'/(?:yss|ads?|advert(?:isement)?|guanggao|promo|placeholder|slate)(?:[/._-]|$)',
                                  urllib.parse.unquote(p.path),re.I)))
    except ValueError:return True

def clean(u):
    if blocked(u):return False
    # Installed TV clients reject audio-only paths, including /radio_tv.m3u8.
    if re.search(r'/(?:radio|audio)|yunxya\.com/|://localhost',u,re.I):return False
    if len(u)>420 or not re.fullmatch(r'https?://[a-zA-Z0-9.:\[\]-]+/[\w./~+-]+\.m3u8(?:\?(?:id=[a-z0-9_-]{1,34}|contentid=[0-9]{5,24}|love=freedom))?',u,re.I|re.ASCII):return False
    if re.search(r'/(?:vod|radio|audio|rtp|udp|tsfile|newlive|play|so/tool)/|\.kwimgs|\.cnr\.cn|\.xmcdn|\.huya|\.php|/zqpd|/163189|/cctv[48]k|[a-z0-9]{48,}',u,re.I):return False
    try:
        r=urllib.parse.urlsplit(u)
        if r.port is not None and (r.port<80 or r.port in (110,143,445,3389)):return False
        h=r.hostname
        if h.endswith(('.local','.localhost','.lan','.internal','.home','.invalid')):return False
        if ':' in h:
            ip=ipaddress.ip_address(h)
            return ip.version==6 and ip.is_global and ip in ipaddress.ip_network('2000::/3')
        if re.fullmatch('[0-9.]+',h):
            addr=ipaddress.ip_address(h)
            return addr.is_global and not addr.is_multicast
        return bool(re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,24}',h))
    except (ValueError,TypeError,AttributeError):return False
def canonical(u):
    p=urllib.parse.urlsplit(u)
    host=p.hostname
    if ':' in host:host='['+ipaddress.ip_address(host).compressed+']'
    if p.port and p.port!={'http':80,'https':443}[p.scheme]:host+=':'+str(p.port)
    return p._replace(netloc=host).geturl()

def parse(text,local=False,strict=False):
    title,group,default='','','上海' if local else ''
    result=set()
    for raw in text.splitlines():
        line=raw.strip().lstrip('\ufeff')
        if not line or len(line)>4096:continue
        if line.startswith('#EXTINF:'):
            title=line.rpartition(',')[2].strip()
            group='上海' if re.search(r'group-title="[^"]*上海',line) or local else ''
            continue
        if line.startswith('#'):
            if line.startswith(('#DISABLED','#EXT-X-')):title=''
            continue
        if not title:
            title,sep,line=line.partition(',')
            group=default
            if not sep or line.startswith('#genre#'):
                if sep:default=title
                title=''
                continue
        for u in line.split('#')[:8]:
            u=u.split('$')[0].strip()
            if not clean(u):continue
            u=canonical(u)
            n=channel(title,'' if strict else group,u)
            if n in (22,23) and re.search(r'/(?:ipv6-)?(?:xin-wen-zong-he|du-shi)(?:-|\.m3u8)',u,re.I):continue
            if n in IDS: result.add((n,u))
        title=''
    return sorted(result)
def read_source(i,folder):
    repo,ref,path,*scope=PROVIDERS[i]
    try:
        if folder:raw=(folder/(str(i)+'.m3u')).read_bytes()
        else:
            path=urllib.parse.quote(path,safe='/')
            url=f'https://raw.githubusercontent.com/{repo}/{ref}/{path}'
            req=urllib.request.Request(url,headers={'User-Agent':'TVDirectory/1.1','Accept-Encoding':'identity'})
            with urllib.request.urlopen(req,timeout=14) as resp:
                raw=resp.read(3500001)
        if len(raw)>3500000:return []
        rows=parse(raw.decode('utf-8-sig','replace'),scope==['sh-local'],scope==['sh'])
        if scope:
            return [(n,u) for n,u in rows if 21<=n<=33]
        return rows
    except Exception as e:
        print('Unavailable',repo,type(e).__name__)
        return []
def load_old(file):
    if not file.is_file():return []
    out=[]
    for row in file.read_text('utf-8').splitlines():
        key,_,u=row.partition('\t')
        if key.isdigit() and int(key) in IDS and clean(u):out.append((int(key),u))
    return out
def recent_shanghai(path):
    """Keep tested backups during brief upstream omissions, never keep indefinite stale URLs."""
    if not path.is_file():return set()
    keep=set()
    for row in path.read_text('utf8').splitlines():
        f=row.split('\t')
        if len(f)==6 and f[0].isdigit() and 21<=int(f[0])<=33 and f[2].isdigit() and int(f[2])>0:
            keep.add((int(f[0]),f[1]))
    return keep
def family(u):
    host=urllib.parse.urlsplit(u).hostname
    try:
        addr=ipaddress.ip_address(host)
        return str(ipaddress.ip_network((addr,24 if addr.version==4 else 48),strict=False))
    except ValueError:return host

def diversified(urls,limit,turn):
    groups=set();first=[];other=[]
    for u in urls:
        key=family(u)
        (other if key in groups else first).append(u)
        groups.add(key)
    ordered=first+other
    if len(ordered)<=limit:return ordered
    # Keep high-confidence routes, rotate the remaining slots over consecutive 2 h runs.
    stable=limit*2//3
    pool=ordered[stable:];start=turn*(limit-stable)%len(pool)
    return ordered[:stable]+(pool[start:]+pool[:start])[:limit-stable]

def merge(sources,old,good=(),turn=None):
    if turn is None:turn=int(time.time()//7200)
    votes=defaultdict(set)
    seen=defaultdict(set)
    for idx,items in enumerate(sources):
        for n,u in items:
            if blocked(u):continue
            seen[u].add(n)
            votes[(n,u)].add(PROVIDERS[idx][0].split('/')[0])
    by=defaultdict(list)
    for (n,u),owners in votes.items():
        if len(seen[u])!=1:continue
        host=urllib.parse.urlsplit(u).hostname
        trusted=any(host.endswith('.'+d) for d in ('bestv.cn','bestvcdn.com.cn','kksmg.com','sh.chinamobile.com','cztv.com','hebtv.com','voc.com.cn','smg.cn','cctv.com','yicai.com','setv.sh.cn'))
        score=len(owners)*3+int(u.startswith('https:'))+int(trusted)*8-int('[' in u)*2-int('/PLTV/' in u)*2
        # Explicit local channel paths merit a probe even when only one feed has them.
        if (n==22 and '/live/shxwhd.' in u or n==23 and '/live/shylhd.' in u
            or n==24 and '/live/dycjhd.' in u):score+=30
        by[n].append((-score,u))
    fallback=defaultdict(list)
    for n,u in old:
        u=canonical(u)
        if clean(u) and not (n==19 and 'cctvamerica' in u or n==20 and 'cctveurope' in u) and len(seen.get(u,[]))<=1 and (not seen.get(u) or n in seen[u]):fallback[n].append(u)
    rows=[]
    for n in IDS:
        retained=[u for u in fallback[n] if (n,u) in good][:6]
        urls=list(dict.fromkeys(retained+[u for _,u in sorted(by[n])]+fallback[n][:max(0,10-len(by[n]))]))
        if 21<=n<=33:
            limit=112 if n in (22,23) else 66
            chosen=retained+diversified([u for u in urls if u not in retained],limit-len(retained),turn)
        else:chosen=diversified(urls,26 if n<=20 else 12,0)
        rows.extend((n,u) for u in chosen)
    return rows
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--samples',type=Path)
    ap.add_argument('--previous',type=Path)
    ap.add_argument('--out',type=Path,default=HERE)
    args=ap.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    target=args.out/'channels.tsv'
    previous=load_old(args.previous or target)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results=list(pool.map(lambda i:read_source(i,args.samples),range(len(PROVIDERS))))
    available=sum(bool(r) for r in results)
    output=merge(results,previous,recent_shanghai(args.out/'health.tsv'))
    fresh=len(set(n for r in results for n,u in r))
    counts={n:sum(k==n for k,u in output) for n in IDS}
    print('Parsed', [len(r) for r in results])
    print('Channels',counts,'Routes',len(output),'Feeds',available)
    if available<6 or fresh<42 or len(output)<max(240,len(previous)*0.65) or not all(counts.values()):
        if not args.previous and not args.samples and 240<=len(previous)<=1600 and set(n for n,u in previous)==set(IDS):
            print('::warning::Incomplete source refresh. Checking the last complete directory instead.')
            return
        raise SystemExit('Incomplete refresh. No complete directory to check.')
    payload=''.join(f'{n}\t{u}\n' for n,u in output)
    status={'schema':1,'updated_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
        'inputs':len(PROVIDERS),'parsed':available,'channels':len(counts),'candidates':len(output),'per_channel':counts,
        'repositories':len({p[0] for p in PROVIDERS}),
        'parsed_repositories':len({p[0] for p,items in zip(PROVIDERS,results) if items}),
        'shanghai_unique':len({(n,u) for items in results for n,u in items if 21<=n<=33})}
    target.write_bytes(payload.encode('utf-8'))
    (args.out/'status.json').write_bytes((json.dumps(status,indent=2)+'\n').encode('utf-8'))
if __name__=='__main__':main()
