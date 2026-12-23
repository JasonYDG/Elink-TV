"""Bounded live HLS sampling. Only probe URLs from the filtered catalog. No media is stored."""
import concurrent.futures, datetime, http.client, ipaddress, json, re, socket, ssl, time
import os, random, shutil, subprocess, threading, urllib.parse as url
from collections import Counter,defaultdict
from pathlib import Path
from refresh import HERE,IDS,load_old,SH,SAT

CTX=ssl.create_default_context()
PORTS={80,81,82,443,808,898,1808,4430,4433,6060,6610,8000,8009,8014,8080,8081,8082,
       8085,8088,8181,8278,8480,8888,9081,9090,9898,9901,10080,18890}
MEDIA=re.compile(r'\.(?:ts|m4s|m4v|mp4|m3u8|aac|mpegts|m2ts|segment|jpg|jpeg|png)$',re.I)
def fetch(uri,limit,deadline,video=False):
    for _ in range(4):
        if len(uri)>4096 or re.search(r'[\x00-\x20\\\x7F]',uri): raise ValueError()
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
        budget=min(deadline-time.monotonic(),3.5)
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
            if res.status not in (200,206):raise ValueError()
            buf=bytearray()
            while len(buf)<limit:
                if time.monotonic()>deadline:raise TimeoutError()
                block=res.read1(min(16384,limit-len(buf)))
                if not block:break
                buf+=block
            return uri,bytes(buf)
        finally:con.close()
    raise ValueError()

def measure(link,decode=False):
    t=time.monotonic();end=t+9
    for _ in range(3):
        here,raw=fetch(link,200000,end)
        s=raw.decode('utf-8-sig','replace').strip()
        if not s.startswith('#EXTM3U') or '#EXT-X-ENDLIST' in s or re.search(r'#EXT-X-KEY:(?!METHOD=NONE)',s):raise ValueError()
        rows=[x.strip() for x in s.splitlines() if x.strip()]
        chunks=[url.urljoin(here,row) for j,row in enumerate(rows) if not row.startswith('#') and j>0 and rows[j-1].startswith('#EXTINF:')]
        if chunks:break
        variant=[(abs(int((re.search(r'BANDWIDTH=(\d+)',rows[j-1]) or [0,'0'])[1])-2400000),url.urljoin(here,row))
                 for j,row in enumerate(rows) if not row.startswith('#') and j>0 and rows[j-1].startswith('#EXT-X-STREAM-INF:') and not re.search('hvc1|hev1|2160|av01',rows[j-1],re.I)]
        if not variant:raise ValueError()
        link=min(variant)[1]
    if not chunks:raise ValueError()
    t1=time.monotonic()
    _,body=fetch(chunks[max(0,len(chunks)-2)],524288 if decode else 49152,end,True)
    now=time.monotonic()
    if len(body)<1504:raise ValueError()
    ts=any(body[i:i+1128:188]==b'G'*6 for i in range(min(len(body)-1128,4096)))
    if not ts and not (body[4:8] in (b'styp',b'moof',b'sidx',b'emsg') and b'moof' in body):raise ValueError()
    if decode:
        if not ts:return False
        proc=subprocess.run(['ffmpeg','-nostdin','-loglevel','error','-protocol_whitelist','pipe',
            '-threads','1','-f','mpegts','-i','pipe:0','-an','-frames:v','1','-f','framemd5','pipe:1'],
            input=body,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=6)
        return bool(re.search(rb'^0,\s+',proc.stdout,re.M))
    return int((now-t)*1000)+1,int(8*len(body)/max(0.001,now-t)/1000)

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
    lines=['# ELINK 电视 · 逐台检测','',f"北京时间 {when:%Y-%m-%d %H:%M}　·　每 4 小时自动检查",'',
        f"在 {len(pairs)} 条候选线路中，{data['sampled_routes']} 条返回了媒体分片。"
        f"共检查 {len(IDS)} 个频道，{len(responses)} 个收到分片，{len(good)} 个解出了画面。",'']
    if not data.get('decoder_available',True):
        lines+=['本轮解码器不可用，已保留分片检测结果。','']
    lines+=['云端每台最多抽测三条有响应的线路。抽测一帧只能说明当时收到可解码的视频，节目内容和持续播放情况以设备为准。国内专网或 IPv6 线路可能只在本地可用，设备会重新测速。','']
    for title,group in [('央视',[1,2,3,4,5,18,*range(6,18),19,20]),('上海',range(21,34)),('卫视',range(41,72))]:
        lines+=[f'## {title}　·　{len(good.intersection(group))}/{len(group)} 已解出画面','',
                '| 台号 | 频道 | 收到分片 / 候选线路 | 本轮结果 |','| ---: | --- | ---: | --- |']
        for n in group:
            count=responses.get(n,0)
            state='已解出画面' if n in good else '仅收到分片' if count else '本轮未确认'
            lines.append(f'| {n} | {names[n]} | {count} / {counts[n]} | {state} |')
        lines.append('')
    return '\n'.join(lines)

def main():
    pairs=load_old(HERE/'channels.tsv')
    if len(pairs)<200 or len(pairs)>1600:raise SystemExit('Catalog outside expected size')
    path=HERE/'health.tsv'
    prior={}
    if path.exists():
        for row in path.read_text('utf-8').splitlines():
            bits=row.split('\t')
            if len(bits)==6 and bits[4].isdigit():prior[bits[1]]=min(49,int(bits[4]))
    results={};frames=set();locks={url.urlsplit(u).hostname:threading.Semaphore(2) for n,u in pairs}
    def probe(item):
        n,u=item
        try:
            with locks[url.urlsplit(u).hostname]:
                results[u]=measure(u)
        except Exception:pass
    shuffled=pairs[:];random.Random(103).shuffle(shuffled)
    with concurrent.futures.ThreadPoolExecutor(max_workers=14) as pool:
        list(pool.map(probe,shuffled))
    if not results and prior:raise SystemExit('No media samples. Keep previous report.')
    def verify(n):
        ok=sorted((results[u][0],u) for k,u in pairs if k==n and u in results)
        for _,u in ok[:3]:
            try:
                with locks[url.urlsplit(u).hostname]:
                    if measure(u,True):frames.add(u);break
            except Exception:pass
    decoder=bool(shutil.which('ffmpeg'))
    if decoder:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(verify,IDS))
    rows=[];video=[];ok=Counter()
    for n,u in pairs:
        ms,kbps=results.get(u,(0,0))
        if ms:ok[n]+=1
        if u in frames:video.append(n)
        rows.append(f'{n}\t{u}\t{ms}\t{kbps}\t{0 if ms else 1+prior.get(u,0)}\t{int(u in frames)}\n')
    when=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    summary={'checked_utc':when,'candidates':len(pairs),'sampled_routes':len(results),'sampled_channels':len(ok),
      'decoder_available':decoder,'decoded_channels':sorted(set(video)),'per_channel_samples':dict(ok),'unconfirmed_channels':[n for n in IDS if not ok[n]]}
    print(json.dumps(summary))
    (HERE/'REPORT.md').write_bytes(report(summary,pairs).encode('utf-8'))
    path.write_bytes(''.join(rows).encode('utf-8'))
    (HERE/'health.json').write_bytes((json.dumps(summary,indent=2)+'\n').encode('utf-8'))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as out:
            out.write(f"## ELINK TV\n\n{len(results)} / {len(pairs)} routes returned media. {len(ok)} / {len(IDS)} channels returned media. {len(set(video))} channels decoded a video frame.\n\nNo result outside China does not imply failure in China.\n")
if __name__=='__main__':main()
