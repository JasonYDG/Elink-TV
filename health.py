"""Bounded live HLS sampling. Only probe URLs from the filtered catalog. No media is stored."""
import concurrent.futures, datetime, http.client, ipaddress, json, re, socket, ssl, time
import os, random, shutil, subprocess, threading, hashlib, urllib.parse as url
from collections import Counter,defaultdict
from pathlib import Path
from refresh import HERE,IDS,load_old,SH,SAT,diversified,blocked,community_routes
import urllib.request

CTX=ssl.create_default_context()
# Separate budgets for the GitHub runner and an optional low-concurrency home checker.
HTTP_SECONDS=3.5
CHECK_SECONDS=10
DECODE_SECONDS=15
FOCUS=dict(enumerate(SH,21))
MOVING='分片推进，两次解码画面有变化'

def route_key(n,u):
    return hashlib.sha256(f'{n}\t{u}'.encode()).hexdigest()[:24]

def roll(old,hit):
    # Six scheduled observations. Age failures out without suppressing domestic-only routes.
    return ((old if type(old) is int and 0<=old<=63 else 0)*2+int(hit))&63

class ProbeError(ValueError):
    """A fixed diagnostic label only. Do not publish server text, request URLs or credentials."""

class UnsafeStream(ProbeError):
    def __init__(self):super().__init__('非节目线路已隔离')

class MissingAudio(UnsafeStream):
    """Both independent samples for channel 25 lacked usable audio."""

def audio_level(body):
    # Measure the already downloaded TS sample. No device audio, playback or disk output.
    try:
        p=subprocess.run(['ffmpeg','-nostdin','-v','info','-protocol_whitelist','pipe','-threads','1',
                '-f','mpegts','-i','pipe:0','-map','0:a:0','-vn','-t','1.2','-af','volumedetect',
                '-f','null','-'],input=body,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=6,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        peaks=re.findall(rb'max_volume:\s*(-?[\d.]+) dB',p.stderr)
        samples=re.findall(rb'n_samples:\s*(\d+)',p.stderr)
        if p.returncode or not peaks or not samples or int(samples[-1])<4096:return None
        return float(peaks[-1])>-72
    except (ValueError,OSError,subprocess.TimeoutExpired):return None

def reason(exc):
    if isinstance(exc,ProbeError):return str(exc)
    if isinstance(exc,socket.gaierror):return '域名未解析'
    if isinstance(exc,TimeoutError):return '请求超时'
    if isinstance(exc,ssl.SSLError):return 'TLS 连接失败'
    if isinstance(exc,ConnectionRefusedError):return '连接被拒'
    if isinstance(exc,OSError) and exc.errno in (101,113,10051,10065):return '检测网络无路由'
    if isinstance(exc,OSError):return '网络连接失败'
    return '未通过格式或安全检查'

PORTS={80,81,82,443,808,898,1808,4430,4433,6060,6610,8000,8009,8014,8080,8081,8082,
       8085,8088,8181,8278,8480,8888,9081,9090,9898,9901,10080,18890}
MEDIA=re.compile(r'\.(?:ts|m4s|m4v|mp4|m3u8|aac|mpegts|m2ts|segment|jpg|jpeg|png)$',re.I)
def fetch(uri,limit,deadline,video=False):
    for _ in range(4):
        if len(uri)>4096 or re.search(r'[\x00-\x20\\\x7F]',uri): raise ValueError()
        if blocked(uri):raise UnsafeStream()
        p=url.urlsplit(uri)
        if p.scheme not in ('http','https') or not p.hostname or p.username is not None:raise ValueError()
        host=p.hostname
        port=p.port or (443 if p.scheme=='https' else 80)
        if port not in PORTS:raise ValueError()
        if video and not MEDIA.search(p.path):raise ValueError()
        if not video and not p.path.lower().endswith('.m3u8'):raise ValueError()
        addrs=socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)
        for addr in addrs:
            ip=ipaddress.ip_address(addr[4][0])
            if not ip.is_global or ip.is_multicast or (ip.version==6 and ip not in ipaddress.ip_network('2000::/3')):raise ValueError()
        addr=next((a for a in addrs if a[0]==socket.AF_INET),addrs[0])
        budget=min(deadline-time.monotonic(),HTTP_SECONDS)
        if budget<0.1:raise TimeoutError()
        con=http.client.HTTPConnection(host,port,timeout=budget)
        try:
            con.sock=socket.socket(*addr[:3])
            con.sock.settimeout(budget)
            con.sock.connect(addr[4])
            if p.scheme=='https':con.sock=CTX.wrap_socket(con.sock,server_hostname=host)
            con.request('GET',url.urlunsplit(('','',p.path or '/',p.query,'')),headers={'User-Agent':'ELINK-TV/1.1 HLS health','Connection':'close'})
            res=con.getresponse()
            if res.status in (301,302,303,307,308):
                uri=url.urljoin(uri,res.getheader('Location',''));continue
            if res.status not in (200,206):raise ProbeError(f'HTTP {int(res.status)}')
            buf=bytearray()
            while len(buf)<limit:
                if time.monotonic()>deadline:raise TimeoutError()
                block=res.read1(min(16384,limit-len(buf)))
                if not block:break
                buf+=block
            return uri,bytes(buf)
        finally:con.close()
    raise ValueError()

def measure(link,decode=False,evidence=None):
    t=time.monotonic();end=t+(DECODE_SECONDS if decode else CHECK_SECONDS)
    if blocked(link):raise UnsafeStream()
    for _ in range(3):
        here,raw=fetch(link,200000,end)
        s=raw.decode('utf-8-sig','replace').strip()
        if not s.startswith('#EXTM3U'):raise ProbeError('未收到播放清单')
        if '#EXT-X-ENDLIST' in s:raise ProbeError('直播清单已结束')
        if re.search(r'#EXT-X-KEY:(?!METHOD=NONE)',s):raise ProbeError('加密清单已跳过')
        rows=[x.strip() for x in s.splitlines() if x.strip()]
        chunks=[url.urljoin(here,row) for j,row in enumerate(rows) if not row.startswith('#') and j>0 and rows[j-1].startswith('#EXTINF:')]
        if any(blocked(x) for x in chunks):raise UnsafeStream()
        if chunks:break
        variant=[(abs(int((re.search(r'BANDWIDTH=(\d+)',rows[j-1]) or [0,'0'])[1])-2400000),url.urljoin(here,row))
                 for j,row in enumerate(rows) if not row.startswith('#') and j>0 and rows[j-1].startswith('#EXT-X-STREAM-INF:') and not re.search('hvc1|hev1|2160|av01',rows[j-1],re.I)]
        if not variant:raise ProbeError('无兼容分片')
        link=min(variant)[1]
    if not chunks:raise ProbeError('无兼容分片')
    index=max(0,len(chunks)-2)
    sport=decode and evidence is not None and evidence.get('channel')==25
    resolved,body=fetch(chunks[index],(1458176 if sport else 851968) if decode else 49152,end,True)
    if blocked(resolved):raise UnsafeStream()
    now=time.monotonic()
    if len(body)<1504:raise ProbeError('分片过短')
    ts=any(body[i:i+1128:188]==b'G'*6 for i in range(min(len(body)-1128,4096)))
    if not ts and not (body[4:8] in (b'styp',b'moof',b'sidx',b'emsg') and b'moof' in body):raise ValueError()
    if decode:
        if not ts:return False
        proc=subprocess.run(['ffmpeg','-nostdin','-loglevel','error','-protocol_whitelist','pipe',
            '-threads','1','-f','mpegts','-i','pipe:0','-an','-frames:v','1','-f','framemd5','pipe:1'],
            input=body,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=6,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        frame=re.search(rb'^0,\s+.*?,\s*([0-9a-fA-F]{32})\s*$',proc.stdout,re.M)
        if frame and evidence is not None:
            seq=re.search(r'(?m)^#EXT-X-MEDIA-SEQUENCE:\s*(\d{1,15})\s*$',s)
            if sport:evidence['sound']=audio_level(body)
            evidence.update(sequence=int(seq[1])+index if seq else None,
                            segment=url.urlsplit(chunks[index]).path,frame=frame[1],
                            endpoint=url.urlsplit(resolved).hostname,elapsed=max(1,int((now-t)*1000)))
        return bool(frame)
    return int((now-t)*1000)+1,int(8*len(body)/max(0.001,now-t)/1000)

def follow_up(u,first):
    """Require a second decoded frame and a new media segment. Query strings may rotate on their own."""
    later={'channel':first.get('channel')}
    try:
        if not measure(u,True,later):return '第二次未解出画面'
    except UnsafeStream:raise
    except Exception:return '第二次取流失败'
    if mismatched(first.get('channel'),later.get('segment','')):raise UnsafeStream()
    a,b=first.get('sequence'),later.get('sequence')
    advanced=b>a if a is not None and b is not None else first.get('segment')!=later.get('segment')
    if not advanced:return '两次解码成功，未确认分片推进'
    if first.get('channel')==25 and 'sound' in first:
        if True not in (first.get('sound'),later.get('sound')):raise MissingAudio()
    if first.get('frame')==later.get('frame'):return '分片推进，抽样画面相同'
    return MOVING

def history(old, when, ok, video):
    """Keep positive evidence separately. Missing cloud samples never imply a broadcaster outage."""
    def carried(key, previous, present):
        found={}
        for n in IDS:
            prior=old.get(key,{}).get(str(n)) or (old.get('checked_utc') if n in previous else None)
            if n in present:found[str(n)]=when
            elif prior:
                try:datetime.datetime.fromisoformat(prior)
                except (ValueError,TypeError):continue
                found[str(n)]=prior
        return found
    return {'last_decoded_utc':carried('last_decoded_utc',old.get('decoded_channels',[]),set(video)),
            'last_media_utc':carried('last_media_utc',{int(k) for k,v in old.get('per_channel_samples',{}).items() if v},set(ok))}

def report(data, pairs):
    zone=datetime.timezone(datetime.timedelta(hours=8))
    when=datetime.datetime.fromisoformat(data['checked_utc']).astimezone(zone)
    responses={int(n):count for n,count in data['per_channel_samples'].items()}
    good=set(data['decoded_channels'])
    counts=Counter(n for n,_ in pairs)
    names={n:f"CCTV-{n}" for n in range(1,18)}
    names.update({4:'CCTV-4 亚洲',18:'CCTV-5+ 体育赛事',19:'CCTV-4 欧洲',20:'CCTV-4 美洲'})
    names.update({n+21:title for n,title in enumerate(SH)})
    names.update({n+41:title+'卫视' for n,title in enumerate(SAT)})
    lines=['# ELINK 电视 · 逐台检测','',f"北京时间 {when:%Y-%m-%d %H:%M}　·　每 2 小时自动检查",'',
        f"在 {len(pairs)} 条候选线路中，{data['sampled_routes']} 条返回了媒体分片。"
        f"共检查 {len(IDS)} 个频道，{len(responses)} 个收到分片，{len(good)} 个解出了画面。",'']
    if not data.get('decoder_available',True):
        lines+=['本轮解码器不可用，已保留分片检测结果。','']
    if data.get('feeds'):
        src=data['feeds']
        lines += [f"从 {src['repositories']} 个 GitHub 项目读取 {src['inputs']} 份列表，"
                  f"{src['parsed_repositories']} 个项目的 {src['parsed']} 份列表提供了候选线路。"
                  f"本轮向客户端下发 {data['candidates']} 条。",'']
    if data.get('discovery'):
        d=data['discovery']
        lines+=[f"补充搜索跟踪 {d['lists']} 份社区列表，交叉核对后新增 {d['trial']} 条候选，{d['moving']} 条通过画面复测。",'']
    lines+=['新闻综合、都市频道、第一财经、五星体育每台最多复测 10 条常规线路，其他上海台最多 6 条。五星体育同时检测音频。新发现的社区线路另留 3 个复测名额。每台最多下发 36 条。','']
    stats=data.get('local_feedback',{})
    lines+=[f"本轮采用 {stats.get('routes',0)} 条本地匿名检测结果，{stats.get('moving',0)} 条通过两次画面复测。已隔离 {data.get('excluded',0)} 条异常线路。央视 2、3、4 也会复测画面。",'']
    if data.get('focus'):
        lines+=['## 上海重点复测','',
                '间隔至少 12 秒再次解码。分片推进且画面变化的线路优先，按近 6 轮表现排序。静止画面也可能是正常节目，云端未通过不代表停播。','']
        for n,label in FOCUS.items():
            item=data['focus'].get(str(n))
            if not item:continue
            errors='、'.join(f'{k} {v} 条' for k,v in item['failures'].items())
            lines.append(f"- {label}　检测 {counts[n]} 条 · 云端复测通过 {item.get('moving',0)} 条 · 本地复测通过 {item.get('local_moving',0)} 条 · 下发 {item['sent']} 条 · {item['result']}。"+(f"未收到分片的线路中，{errors}。" if errors else ''))
        lines.append('')
    for title,group in [('央视',[1,2,3,4,5,18,*range(6,18),19,20]),('上海',range(21,34)),('卫视',range(41,72))]:
        lines+=[f'## {title}　·　{len(good.intersection(group))}/{len(group)} 已解出画面','',
                '| 台号 | 频道 | 收到分片 / 候选线路 | 本轮结果 | 最近解出画面（北京时间） |','| ---: | --- | ---: | --- | --- |']
        for n in group:
            count=responses.get(n,0)
            state='已解出画面' if n in good else '仅收到分片' if count else '本轮未确认'
            stamp=data.get('last_decoded_utc',{}).get(str(n))
            last=datetime.datetime.fromisoformat(stamp).astimezone(zone).strftime('%m-%d %H:%M') if stamp else '暂无记录'
            lines.append(f'| {n} | {names[n]} | {count} / {counts[n]} | {state} | {last} |')
        lines.append('')
    return '\n'.join(lines)

OBS_URL='https://raw.githubusercontent.com/JasonYDG/Elink-TV/local-health/observations.json'
RECHECK=set(FOCUS)|{2,3,4}

def observations(raw,pairs,now):
    """Accept fresh results for existing route IDs only. A report can never supply a URL."""
    if len(raw)>90000:return {}
    try:
        d=json.loads(raw)
        if type(d)!=dict or type(d.get('schema'))!=int or d.get('schema') not in (1,2) or type(d.get('hour'))!=int:return {}
        if not 0<=int(now//3600)-d['hour']<6:return {}
        rows=d.get('routes')
        if type(rows)!=dict or len(rows)>1900:return {}
        allowed={route_key(n,u):n for n,u in pairs}
        # Older home monitors checked only video. Never label those as audio-confirmed on 25.
        return {k:(min(v,1) if d['schema']==1 and allowed[k]==25 else v) for k,v in rows.items()
                if k in allowed and type(v)==int and -1<=v<=3}
    except (ValueError,RecursionError):return {}

def read_local(pairs):
    if os.environ.get('GITHUB_ACTIONS')!='true':return {}
    try:
        with urllib.request.urlopen(OBS_URL,timeout=7) as f:
            return observations(f.read(90001),pairs,time.time())
    except OSError:return {}

def mismatched(n,path):
    # Compare only explicit channel markers, never opaque segment numbers.
    path=url.unquote(path).lower()
    c=re.search(r'/(?:g_)?cctv[-_]?0?(\d{1,2})(?!\d)',path)
    if c and n in RECHECK:return int(c[1])!=n
    if n in RECHECK:
        for i,key in ((22,'shxw|xwzh'),(23,'shyl|ylpd|shdspd'),(24,'dycj'),(25,'wxty|shsports|shwxty|五星体育')):
            if re.search(r'/(?:'+key+r')(?:hd|md|sd|8m)?[/_.-]',path):return i!=n
    return False

def shared_feeds(proofs):
    targets=defaultdict(set)
    for (n,u),(probe,_) in proofs.items():
        if not probe.get('endpoint') or not probe.get('segment') or not probe.get('frame'):continue
        key=(probe['endpoint'],probe['segment'],probe['frame'])
        targets[key].add((n,u))
    return {u for group in targets.values() if len({n for n,u in group})>1 for n,u in group}

def publish(rows,window,turn,local=None,backends=None):
    # Keep the six-column directory compatible with installed clients.
    by=defaultdict(list)
    for row in rows:
        n,u,ms,speed,fail,decoded=row.rstrip().split('\t')
        n=int(n)
        evidence=(local or {}).get(route_key(n,u))
        if evidence==-1 or blocked(u):continue
        wins=window.get(route_key(n,u),0).bit_count()
        # A local double decode can confirm a geo-limited route without
        # pretending that the GitHub machine measured a speed for it.
        if evidence in (2,3):
            decoded='1';fail='0'
            row=f'{n}\t{u}\t{ms}\t{speed}\t0\t1\n'
        by[n].append(((-int(decoded),not (int(ms) or int(decoded) or evidence==1),-int(evidence or 0),
                       -wins,evidence==0,int(fail),int(ms),-int(speed)),u,row))
    for n in sorted(by):
        ordered=sorted(by[n],key=lambda item:item[0])
        if backends:
            # Prefer a different media server among equally verified candidates.
            names=set();rank={}
            for k,u,_ in ordered:
                family=backends.get(u)
                rank[u]=bool(family and family in names)
                if family:names.add(family)
            ordered.sort(key=lambda item:(item[0][:2],rank[item[1]]))
        if len(ordered)>36:
            working=[u for k,u,_ in ordered if not k[1]][:36]
            reserve=[u for k,u,_ in ordered if k[1]]
            keep=set(working+diversified(reserve,36-len(working),turn))
            ordered=[item for item in ordered if item[1] in keep]
        for _,_,row in ordered:yield row

def main():
    pairs=load_old(HERE/'channels.tsv')
    if len(pairs)<200 or len(pairs)>1900:raise SystemExit('Catalog outside expected size')
    path=HERE/'health.tsv'
    status_path=HERE/'status.json'
    try:status=json.loads(status_path.read_text('utf8'))
    except (OSError,ValueError):status={}
    turn=int(time.time()//7200)
    trial=community_routes(status.get('community',[]),pairs,turn)[:1900-len(pairs)]
    trial_urls={u for n,u in trial}
    pairs+=trial
    prior={}
    if path.exists():
        for row in path.read_text('utf-8').splitlines():
            bits=row.split('\t')
            if len(bits)==6 and bits[4].isdigit():prior[bits[1]]=min(49,int(bits[4]))
    try: previous=json.loads((HERE/'health.json').read_text('utf-8'))
    except (OSError,ValueError):previous={}
    old=previous.get('shanghai_history',{})
    misses=previous.get('shanghai_misses',{})
    local=read_local(pairs)
    rejected=set();failures={};proofs={}
    results={};frames=set();locks={url.urlsplit(u).hostname:threading.Semaphore(2) for n,u in pairs}
    def probe(item):
        n,u=item
        try:
            with locks[url.urlsplit(u).hostname]:
                results[u]=measure(u)
        except Exception as exc:
            if isinstance(exc,UnsafeStream):rejected.add(u)
            if n in FOCUS:failures[n,u]=reason(exc)
    shuffled=pairs[:];random.Random(103).shuffle(shuffled)
    with concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
        list(pool.map(probe,shuffled))
    if not results:raise SystemExit('No media samples. Keep previous report.')
    def verify(n):
        ok=sorted((-(roll(old.get(route_key(n,u)),False)).bit_count(),results[u][0],u)
                  for k,u in pairs if k==n and u in results)
        # Test different providers first. A single fast but frozen feed must not hide a backup.
        hosts=set();primary=[];extra=[]
        for _,_,u in ok:
            host=url.urlsplit(u).hostname
            (extra if host in hosts else primary).append(u)
            hosts.add(host)
        ordered=primary+extra
        regular=[u for u in ordered if u not in trial_urls]
        new=[u for u in ordered if u in trial_urls]
        # A fast relay must not crowd out unseen alternatives from the verification budget.
        cap=10 if n in (22,23,24,25) else 6 if n in RECHECK else 3
        for u in regular[:cap]+new[:3]:
            try:
                with locks[url.urlsplit(u).hostname]:
                    first={'channel':n}
                    decoded=measure(u,True,first) if n in RECHECK else measure(u,True)
                    if mismatched(n,first.get('segment','')):raise UnsafeStream()
                    if decoded:
                        frames.add(u)
                        if n not in RECHECK:break
                        proofs[n,u]=(first,time.monotonic())
            except UnsafeStream:rejected.add(u)
            except Exception:pass
    decoder=bool(shutil.which('ffmpeg'))
    if decoder:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(verify,IDS))
    if proofs:time.sleep(max(0,12+max(p[1] for p in proofs.values())-time.monotonic()))
    def repeat(pair):
        _,u=pair
        with locks[url.urlsplit(u).hostname]:
            try:return pair,follow_up(u,proofs[pair][0])
            except MissingAudio:
                rejected.add(u);return pair,'两次未检出有效音频'
            except UnsafeStream:
                rejected.add(u);return pair,'非节目线路已隔离'
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        checks=dict(pool.map(repeat,proofs))
    rejected.update(shared_feeds(proofs))
    rejected.update(u for n,u in pairs if local.get(route_key(n,u))==-1)
    for u in rejected:
        results.pop(u,None);frames.discard(u)
    for pair in checks:
        if pair[1] in rejected and checks[pair]!='两次未检出有效音频':checks[pair]='非节目线路已隔离'
    moving={u for (n,u),result in checks.items() if result==MOVING}
    confirmed=moving|{u for n,u in pairs if local.get(route_key(n,u),0)>=2 and u not in rejected}
    window={route_key(n,u):roll(old.get(route_key(n,u)),u in confirmed)
            for n,u in pairs if n in FOCUS}
    focus={}
    for n in FOCUS:
        findings=[v for (k,_),v in checks.items() if k==n]
        if findings:result=MOVING if MOVING in findings else '、'.join(sorted(set(findings)))
        elif not any(k==n and u in results for k,u in pairs):result='未取得分片'
        elif not decoder:result='收到分片，解码器不可用'
        else:result='收到分片，未解出画面'
        counts=Counter(v for (k,_),v in failures.items() if k==n)
        local_ok=sum(local.get(route_key(k,u),0)>=2 for k,u in pairs if k==n and u not in rejected)
        if local_ok and MOVING not in findings:result='本地画面复测通过，云端'+result
        focus[str(n)]={'result':result,'moving':findings.count(MOVING),'local_moving':local_ok,'rechecked':len(findings),'failures':dict(sorted(counts.items()))}
    rows=[];video=[];ok=Counter()
    for n,u in pairs:
        if u in rejected or (u in trial_urls and u not in confirmed):continue
        ms,kbps=results.get(u,(0,0))
        if ms:ok[n]+=1
        if u in frames:video.append(n)
        # Preserve the six-field format. Shanghai gets a positive flag only after the retest.
        verified=u in (moving if n in RECHECK else frames)
        fail=min(50,1+misses.get(route_key(n,u),prior.get(u,0))) if not ms else 0
        rows.append(f'{n}\t{u}\t{ms}\t{kbps}\t{fail}\t{int(verified)}\n')
    turn=int(time.time()//7200)
    backends={u:(p.get('endpoint'),p['segment'].rpartition('/')[0]) for (_,u),(p,_) in proofs.items() if p.get('endpoint') and p.get('segment')}
    sent=list(publish(rows,window,turn,local,backends))
    if not results or len(sent)<200 or {int(l.partition('\t')[0]) for l in sent}!=set(IDS):raise SystemExit('Incomplete healthy catalog')
    counts=Counter(int(line.partition('\t')[0]) for line in sent)
    for n in FOCUS:focus[str(n)]['sent']=counts[n]
    when=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    summary={'focus':focus,'checked_utc':when,'candidates':len(sent),'checked_routes':len(pairs),'sampled_routes':len(results),'sampled_channels':len(ok),
      'decoder_available':decoder,'decoded_channels':sorted(set(video)),'per_channel_samples':dict(ok),'unconfirmed_channels':[n for n in IDS if not ok[n]]}
    summary['local_feedback']={'routes':len(local),'moving':sum(v>=2 for v in local.values())}
    summary['excluded']=len(rejected)
    summary['discovery']={'lists':len(status.get('community',[])),'trial':len(trial),'moving':len(trial_urls & confirmed)}
    if 'parsed_repositories' in status:
        summary['feeds']={k:status[k] for k in ('repositories','inputs','parsed','parsed_repositories')}
    if status:
        # Keep unsent, filtered Shanghai candidates for home-network testing. The TV
        # continues to consume only the short channels.tsv and health.tsv lists.
        published={row.split('\t')[1] for row in sent}
        status['reserves']=[[n,u] for n,u in pairs if n in FOCUS and u not in published
                            and u not in rejected and u not in trial_urls][:900]
        status.update(candidates=len(sent),per_channel=dict(counts),checked_routes=len(pairs),
                      checked_per_channel=dict(Counter(n for n,u in pairs)))
        status_path.write_bytes((json.dumps(status,indent=2)+'\n').encode('utf8'))
    summary['shanghai_history']={k:v for k,v in window.items() if v}
    summary['shanghai_misses']={route_key(int(n),u):int(f) for n,u,_,_,f,_ in
        (line.rstrip().split('\t') for line in rows) if int(n) in FOCUS and int(f)}
    summary.update(history(previous,when,ok,video))
    print(json.dumps({k:v for k,v in summary.items() if not k.startswith('shanghai_')}))
    (HERE/'REPORT.md').write_bytes(report(summary,pairs).encode('utf-8'))
    path.write_bytes(''.join(sent).encode('utf-8'))
    (HERE/'channels.tsv').write_bytes(''.join('\t'.join(row.split('\t')[:2])+'\n' for row in sent).encode('utf8'))
    (HERE/'health.json').write_bytes((json.dumps(summary,indent=2)+'\n').encode('utf-8'))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as out:
            out.write(f"## ELINK TV\n\n{len(results)} / {len(pairs)} routes returned media. {len(ok)} / {len(IDS)} channels returned media. {len(set(video))} channels decoded a video frame.\n\nNo result outside China does not imply failure in China.\n")
if __name__=='__main__':main()
