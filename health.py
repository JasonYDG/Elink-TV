"""Bounded live HLS sampling. Only probe URLs from the filtered catalog. No media is stored."""
import concurrent.futures, datetime, http.client, ipaddress, json, re, socket, ssl, time
import os, random, shutil, subprocess, threading, hashlib, urllib.parse as url
from collections import Counter,defaultdict
from pathlib import Path
from refresh import HERE,IDS,load_old,SH,SAT,diversified,blocked,community_routes
import urllib.request,sys
import station_marks,program_check as program

CTX=ssl.create_default_context()
# Separate budgets for the GitHub runner and an optional low-concurrency home checker.
HTTP_SECONDS=3.5
CHECK_SECONDS=10
DECODE_SECONDS=15
FOCUS=dict(enumerate(SH,21))
FOCUS[27]="新纪实"
MOVING='分片推进，两次解码画面有变化'
LOCAL_CORNER=None # Optional local-only logo review for channels without calibrated references.
LOCAL_MARK=station_marks.check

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

class NoStation(UnsafeStream):
    """No matching station on either sample. A break is not proof of an ad loop."""

class AdWindow(ProbeError):
    def __init__(self):super().__init__('清单含插播，稍后复核')

class AdOnly(AdWindow):
    LABEL = '整份清单标为广告，等待跨时段复核'
    def __init__(self):ProbeError.__init__(self, self.LABEL)

def audio_level(body,evidence=None,seconds=1.2):
    # Measure the already downloaded TS sample. No device audio, playback or disk output.
    try:
        p=subprocess.run(['ffmpeg','-nostdin','-v','info','-protocol_whitelist','pipe','-threads','1',
                '-f','mpegts','-i','pipe:0','-map','0:a:0','-map','0:a:1?','-map','0:a:2?','-map','0:a:3?',
                '-vn','-t',str(seconds),'-af','volumedetect',
                '-f','null','-'],input=body,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=6,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if evidence is not None:
            # Report only aggregate codec families, never server text or stream identifiers.
            head=p.stderr.split(b'Stream mapping:',1)[0]
            names=re.findall(rb'Audio: (aac_latm|aac|mp2|mp3|ac3|eac3|opus|mp1|dts)\b',head)
            evidence['formats']=sorted({k.decode('ascii') for k in names})
        # Match each level with the count from that same decoder. The first
        # elementary stream can be silent while the second carries commentary.
        counts=dict(re.findall(rb'\[([^\]\n]*volumedetect[^\]\n]*)\] n_samples:\s*(\d+)',p.stderr))
        peaks=re.findall(rb'\[([^\]\n]*volumedetect[^\]\n]*)\] max_volume:\s*(-?[\d.]+) dB',p.stderr)
        levels=[float(v) for k,v in peaks if int(counts.get(k,0))>=4096]
        if evidence and evidence.get('local_check'):
            means={k:float(v) for k,v in re.findall(rb'\[([^\]\n]*volumedetect[^\]\n]*)\] mean_volume:\s*(-?[\d.]+) dB',p.stderr)}
            # A very low noise floor or a single click is not a usable commentary track.
            verified=[float(v)>-50 and means.get(k,-100)>=-56 for k,v in peaks if int(counts.get(k,0))>=4096]
            return any(verified) if verified else None
        return any(v>-70 for v in levels) if levels else None
    except (ValueError,OSError,subprocess.TimeoutExpired):return None

# The same relative edge mask and horizontal label test as the Android app.
# A moving advertising loop alone is not evidence for station 22.
_NEWS=(
    0x000000,0x00c000,0x00f800,0x00fc00,0x00de00,0x78ce08,0x7ec738,
    0x7f4778,0x678378,0x618358,0x61c318,0x61c318,0x60c318,0x60c318,
    0x60c318,0x60c318,0x60c718,0x70c718,0x38ce38,0x1cdc38,0x1ff870,
    0x07f0e0,0x01c1e0,0x00c7c0,0x00ff00,0x00fc00,0x000000,0x000000)

def _edges(scale):
    def point(x,y):return (x*scale+50)//100+112*((y*scale+50)//100)
    for y,row in enumerate(_NEWS):
        for x in range(24):
            for i,j in ((x+2,y),(x,y+2)):
                if i>=24 or j>=len(_NEWS):continue
                if ((row>>x)^(_NEWS[j]>>i))&1:
                    a,b=point(x,y),point(i,j)
                    yield (a,b) if (row>>x)&1 else (b,a)

_GRIDS=[(scale,list(_edges(scale))) for scale in (100,95,105,90,110,85,115)]
def station_corner(data):
    if len(data)!=112*60:return None
    for scale,edges in _GRIDS:
        for y in range(7,23):
            for x in range(14,34):
                base=y*112+x
                total=0
                for i,j in edges:
                    d=data[base+i]-data[base+j]
                    total+=40 if d>40 else -40 if d< -40 else d
                if total<58*40*len(edges)/100:continue
                if total>=68*40*len(edges)/100:return True
                a,b,c,d=(112*((k*scale+50)//100) for k in (15,28,19,24))
                cols=(base+(k*scale+50)//100 for k in range(25,60))
                if sum(max(-45,min(45,(data[i+c]+data[i+d]-data[i+a]-data[i+b])/2)) for i in cols)>=35*9:return True
    return False

def sports_corner(light):
    """Read the same vetted sports contrast pairs used by the Android player."""
    import struct
    if len(light)!=112*60:return None
    try:
        data=(Path(__file__).resolve().parents[1]/'app/src/main/assets/stations.bin').read_bytes()
        if data[:4]!=b'EMK1':return None
        i=4
        while data[i]:
            station,calibrated,count=data[i:i+3]
            i+=3
            if station==25 and calibrated and count>=15:
                pairs=struct.unpack_from('>'+str(2*count)+'H',data,i)
                for scale in (100,95,105,90,110,85,115):
                    indices=[(p%112*scale+50)//100+112*((p//112*scale+50)//100) for p in pairs]
                    steps=list(zip(indices[::2],indices[1::2]))
                    for y in range(-6,7):
                        for x in range(-6,7):
                            k=112*y+x
                            score=sum(min(40,max(-40,light[k+a]-light[k+b])) for a,b in steps)
                            if 100*score>=47*40*count:return True
                return False
            i+=count*4
    except (OSError,ValueError,IndexError,struct.error):pass
    return None

def news_mark(body,channel=22):
    try:
        p=subprocess.run(['ffmpeg','-nostdin','-v','error','-protocol_whitelist','pipe','-threads','1',
                '-f','mpegts','-i','pipe:0','-an','-frames:v','1','-vf','scale=416:234,crop=112:60:0:0',
                '-pix_fmt','gray','-f','rawvideo','pipe:1'],input=body,stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,timeout=6,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if p.returncode==0:return sports_corner(p.stdout) if channel==25 else station_corner(p.stdout)
    except (ValueError,OSError,subprocess.TimeoutExpired):return None

def reason(exc):
    if isinstance(exc,ProbeError):return str(exc)
    if isinstance(exc,PermissionError) or getattr(exc,'errno',None) in (13,10013):return '网络权限或环境限制'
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
def media_port(p):
    port=p.port or (443 if p.scheme=='https' else 80)
    if port in PORTS:return True
    # Additional public HLS sources. Do not widen the general redirect port list.
    if port==9090:return p.hostname=='ahbczp.live.ahct.lv1.vcache.cn' and p.path.startswith('/live/program/live/')
    if port==35455:
        return p.hostname in {'itv.nctv.top','xiaoya.crccxw.top','111.22.153.159'} and p.path.startswith('/itv/')
    return False

def fetch(uri,limit,deadline,video=False,complete=False):
    for _ in range(4):
        if len(uri)>4096 or re.search(r'[\x00-\x20\\\x7F]',uri): raise ValueError()
        if blocked(uri):raise UnsafeStream()
        p=url.urlsplit(uri)
        if p.scheme not in ('http','https') or not p.hostname or p.username is not None:raise ValueError()
        host=p.hostname
        port=p.port or (443 if p.scheme=='https' else 80)
        if not media_port(p):raise ProbeError('端口不在允许范围')
        if video and not MEDIA.search(p.path):raise ProbeError('不支持的分片地址')
        if not video and not p.path.lower().endswith('.m3u8'):raise ProbeError('跳转目标不是直播清单')
        addrs=socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)
        for addr in addrs:
            ip=ipaddress.ip_address(addr[4][0])
            if not ip.is_global or ip.is_multicast or (ip.version==6 and ip not in ipaddress.ip_network('2000::/3')):raise ProbeError('解析到非公网地址')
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
                try:
                    if time.monotonic()>deadline:raise TimeoutError()
                    block=res.read1(min(16384,limit-len(buf)))
                except TimeoutError:
                    # Only a decode probe can use an incomplete sample. Neither an
                    # incomplete playlist nor response headers establish playback.
                    if not complete and video and limit>=851968 and len(buf)>=192*1024:break
                    raise
                if not block:break
                buf+=block
            if complete and (res.status!=200 or len(buf)>=limit or res.length not in (None,0)):
                raise ProbeError('分片不完整或超过容量上限')
            return uri,bytes(buf)
        finally:con.close()
    raise ValueError()

def media_playlist(link,decode,evidence,end):
    if blocked(link):raise UnsafeStream()
    for _ in range(3):
        here,raw=fetch(link,200000,end)
        if len(raw)>=200000:raise ProbeError('清单超出容量限制')
        s=raw.decode('utf-8-sig','replace').strip()
        if not s.startswith('#EXTM3U'):raise ProbeError('未收到播放清单')
        if '#EXT-X-ENDLIST' in s or '#EXT-X-PLAYLIST-TYPE:VOD' in s:raise ProbeError('非持续直播')
        if '#EXT-X-BYTERANGE' in s or '#EXT-X-I-FRAMES-ONLY' in s:raise ProbeError('播放器不支持该清单')
        if '#EXT-X-SESSION-KEY:' in s or re.search(r'(?m)^#EXT-X-KEY:(?!METHOD=NONE\s*$)',s):raise ProbeError('加密清单已跳过')
        rows=[x.strip() for x in s.splitlines() if x.strip()]
        # Programme timestamps, discontinuities etc. can occur between EXTINF and its URI.
        chunks=[];pending=False;ad_titles=0
        for row in rows:
            if row.startswith('#EXTINF:'):
                pending=True
                title=row.partition(',')[2].strip()
            elif pending and not row.startswith('#'):
                if re.fullmatch(r'广告(?:轮播)?|preroll|advertisement|commercial|ad',title,re.I):
                    ad_titles+=1
                chunks.append(url.urljoin(here,row));pending=False
        blocked_count=sum(blocked(x) for x in chunks)
        if blocked_count:
            if blocked_count==len(chunks):raise UnsafeStream()
            raise AdWindow()
        if chunks:break
        variant=[(abs(int((re.search(r'BANDWIDTH=(\d+)',rows[j-1]) or [0,'0'])[1])-2400000),url.urljoin(here,row))
                 for j,row in enumerate(rows) if not row.startswith('#') and j>0 and rows[j-1].startswith('#EXT-X-STREAM-INF:') and not re.search('hvc1|hev1|2160|av01',rows[j-1],re.I)]
        if not variant:raise ProbeError('无兼容分片')
        link=min(variant)[1]
    if not chunks:raise ProbeError('无兼容分片')
    index=max(0,len(chunks)-2)
    sport=decode and evidence is not None and evidence.get('channel')==25
    news=decode and evidence is not None and evidence.get('channel')==22
    strict=decode and evidence is not None and evidence.get('local_check')
    if news or sport or strict:
        # A broadcast may contain an ordinary commercial break. Withhold this sample,
        # without learning a permanent block against the entire channel.
        if re.search(r'(?im)^#EXT-X-(?:CUE-OUT|SPLICEPOINT-SCTE35|DATERANGE:.*(?:SCTE35-OUT|CLASS="[^"]*(?:interstitial|advert)))',s):raise AdWindow()
        if ad_titles==len(chunks) and len(chunks)>=2:raise AdOnly()
        if ad_titles:raise AdWindow()
        if any(mismatched(evidence['channel'],url.urlsplit(x).path) for x in [here]+chunks):raise UnsafeStream()
    return chunks,s

def measure(link,decode=False,evidence=None):
    t=time.monotonic();end=t+(DECODE_SECONDS if decode else CHECK_SECONDS)
    chunks,s=media_playlist(link,decode,evidence,end)
    index=max(0,len(chunks)-2)
    sport=decode and evidence is not None and evidence.get('channel')==25
    news=decode and evidence is not None and evidence.get('channel')==22
    strict=decode and evidence is not None and evidence.get('local_check')
    # Match the player's retry of an expired or undecodable next-to-last TS.
    # A wrong station or known ad must never trigger a fallback on the same URL.
    retry=(news or sport or strict) and index+1<len(chunks) and chunks[index]!=chunks[index+1]
    for attempt in range(2 if retry else 1):
        size=(1458176 if sport or attempt else 851968) if decode else 49152
        try:
            sample=_sample(chunks,index+attempt,size,decode,evidence,s,news,sport,t,end)
            if sample or not retry or attempt:return sample
        except UnsafeStream:raise
        except (ProbeError,OSError,subprocess.TimeoutExpired):
            if not retry or attempt or time.monotonic()>=end:raise
        if time.monotonic()>=end:return False
    return False

def _sample(chunks,index,size,decode,evidence,s,news,sport,t,end):
    resolved,body=fetch(chunks[index],size,end,True)
    if blocked(resolved) or (decode and evidence and (news or sport or evidence.get('local_check')) and
                             mismatched(evidence['channel'],url.urlsplit(resolved).path)):raise UnsafeStream()
    now=time.monotonic()
    if len(body)<1504:raise ProbeError('分片过短')
    ts=any(body[i:i+1128:188]==b'G'*6 for i in range(min(len(body)-1128,4096)))
    if not ts and not (body[4:8] in (b'styp',b'moof',b'sidx',b'emsg') and b'moof' in body):raise ProbeError('分片不是有效视频')
    if decode:
        if not ts:return False
        proc=subprocess.run(['ffmpeg','-nostdin','-loglevel','error','-protocol_whitelist','pipe',
            '-threads','1','-f','mpegts','-i','pipe:0','-an','-frames:v','1','-f','framemd5','pipe:1'],
            input=body,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=6,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        frame=re.search(rb'^0,\s+.*?,\s*([0-9a-fA-F]{32})\s*$',proc.stdout,re.M)
        if frame and evidence is not None:
            seq=re.search(r'(?m)^#EXT-X-MEDIA-SEQUENCE:\s*(\d{1,15})\s*$',s)
            if sport:
                evidence['mark']=news_mark(body,25)
                evidence['sound']=audio_level(body,evidence)
            if news:evidence['mark']=news_mark(body)
            if evidence.get('local_check'):
                evidence['scenes']=program.scenes(body)
                if LOCAL_MARK is not None:
                    matched=LOCAL_MARK(evidence.get('channel'),body)
                    if matched=='wrong':raise UnsafeStream()
                    if matched is True or not (news or sport):evidence['mark']=matched
                if LOCAL_CORNER and evidence.get('channel') in (13,21,27,33):
                    evidence['corner']=LOCAL_CORNER(body)
                if not sport:evidence['sound']=audio_level(body,evidence)
            evidence.update(sequence=int(seq[1])+index if seq else None,
                            segment=url.urlsplit(chunks[index]).path,frame=frame[1],
                            endpoint=url.urlsplit(resolved).hostname,elapsed=max(1,int((now-t)*1000)))
        return bool(frame)
    return int((now-t)*1000)+1,int(8*len(body)/max(0.001,now-t)/1000)

def follow_up(u,first):
    """Require a second decoded frame and a new media segment. Query strings may rotate on their own."""
    later={'channel':first.get('channel'),'local_check':first.get('local_check',False)}
    try:
        if not measure(u,True,later):return '第二次未解出画面'
    except UnsafeStream:raise
    except AdWindow as exc:return reason(exc)
    except Exception:return '第二次取流失败'
    if mismatched(first.get('channel'),later.get('segment','')):raise UnsafeStream()
    if first.get('local_check'):
        # In-memory evidence for detecting cross-station relays and short loops.
        # Keep the first sample unchanged for the retry and the audio pairing test.
        if later.get('corner'):first['last_corner']=later['corner']
        first['later_frames']=first.get('later_frames',())+((later.get('frame'),later.get('mark')),)
    a,b=first.get('sequence'),later.get('sequence')
    advanced=b>a if a is not None and b is not None else first.get('segment')!=later.get('segment')
    if not advanced:return program.STALLED
    if first.get('local_check'):
        issue=program.compare(first.get('scenes',()),later.get('scenes',()))
        if issue:return issue
    if first.get('local_check') and first.get('channel') in IDS:
        if first.get('mark') is False and later.get('mark') is False:raise NoStation()
        if later.get('mark') is not True:
            first.update(mark=later.get('mark'),sound=None,picture_only=False,formats=[])
            return '最新分片未确认本台台标'
        if first.get('frame')==later.get('frame'):return program.SAME
        # Evaluate each pair before updating the diagnostic. Never credit an unmarked
        # advert with sound that belongs to the marked, silent sports programme.
        audible=[p for p in (first,later) if p.get('mark') is True and p.get('sound') is True]
        first['formats']=sorted({fmt for p in audible or [later] for fmt in p.get('formats',[])})
        first['mark']=True
        first['sound']=bool(audible)
        first['picture_only']=not audible and first['channel']==25
        if first['picture_only']:return '台标通过 · 无声画面备选'
        return MOVING if audible else '未确认有效声音'
    if first.get('channel')==22 and 'mark' in first:
        if True not in (first['mark'],later.get('mark')):
            if first['mark'] is False and later.get('mark') is False:raise UnsafeStream()
            return '未确认新闻综合台标'
    if first.get('channel')==25 and 'sound' in first:
        if True not in (first.get('sound'),later.get('sound')):raise MissingAudio()
        if 'mark' in first or 'mark' in later:
            if not any(p.get('mark') is True and p.get('sound') is True for p in (first,later)):
                if all(p.get('mark') is False for p in (first,later)):raise UnsafeStream()
                return '同一分片未确认五星体育台标与声音'
    if first.get('local_check') and first.get('channel') not in (22,25):
        if first.get('mark') is False and later.get('mark') is False:raise UnsafeStream()
        if True not in (first.get('sound'),later.get('sound')):return '未确认有效声音'
    if first.get('frame')==later.get('frame'):return '分片推进，抽样画面相同'
    if first.get('local_check'):
        # Retain validated second-sample evidence for local diagnostics only.
        if later.get('mark') is True:first['mark']=True
        if later.get('sound') is True:first['sound']=True
        first['formats']=sorted(set(first.get('formats',[]))|set(later.get('formats',[])))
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
    names.update(FOCUS)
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
    lines+=['全部 64 个频道均按分片推进、画面主体变化、台标和声音复测。单帧解码或只有滚动字幕变化不会标为通过。新线路须额外连续解码至少 60 秒。每台最多下发 36 条。','']
    stats=data.get('local_feedback',{})
    lines+=[f"本轮采用 {stats.get('routes',0)} 条本地匿名检测结果，{stats.get('moving',0)} 条通过节目复测。已隔离 {data.get('excluded',0)} 条异常线路。",'']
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
            passed=data.get('verified_per_channel',{}).get(str(n),0)
            state=f'复测通过 {passed} 条' if passed else '解出画面，节目待核' if n in good else '仅收到分片' if count else '本轮未确认'
            stamp=data.get('last_decoded_utc',{}).get(str(n))
            last=datetime.datetime.fromisoformat(stamp).astimezone(zone).strftime('%m-%d %H:%M') if stamp else '暂无记录'
            lines.append(f'| {n} | {names[n]} | {count} / {counts[n]} | {state} | {last} |')
        lines.append('')
    return '\n'.join(lines)

OBS_URL='https://raw.githubusercontent.com/JasonYDG/Elink-TV/local-health/observations.json'
RECHECK=set(IDS)
DEEP={13,21,22,25}
RETRY={program.SAME,program.STALLED,program.FROZEN,program.LOOP,program.UNKNOWN}

class Feedback(dict):
    """Old consumers read only the verification verdict."""
    def __init__(self,rows,scores):
        super().__init__(rows)
        self.scores={k:v for k,v in scores.items() if self.get(k,0)>=2 and type(v)==int and 1<=v<=100}

def observations(raw,pairs,now):
    """Accept fresh results for existing route IDs only. A report can never supply a URL."""
    if len(raw)>90000:return {}
    try:
        d=json.loads(raw)
        if type(d)!=dict or type(d.get('schema'))!=int or d.get('schema') not in (1,2,3,4) or type(d.get('hour'))!=int:return {}
        if not 0<=int(now//3600)-d['hour']<6:return {}
        rows=d.get('routes')
        if type(rows)!=dict or len(rows)>1900:return {}
        allowed={route_key(n,u):n for n,u in pairs}
        # Legacy reports lacked the full programme check. Retain exclusions and scheduling hints only.
        scores=d.get('scores',{}) if d['schema']==4 else {}
        if type(scores)!=dict or len(scores)>len(rows):return {}
        return Feedback({k:(min(v,1) if d['schema']<3 else v) for k,v in rows.items()
                if k in allowed and type(v)==int and -1<=v<=3},scores)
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
    c=re.search(r'/(?:g_)?cctv[-_]?0?(\d{1,3})(?!\d)',path)
    local=isinstance(n,int) and 21<=n<=33
    if c and n in RECHECK:
        digits,tail=c[1],path[c.end():]
        # The trailing 8m in CCTV38m specifies bitrate, not a station number.
        if len(digits)>1 and digits[-1] in '2468' and tail.startswith('m'):
            digits=digits[:-1]
        station=int(digits)
        if station==5 and re.match(r'(?:p(?:lus|ul)?|\+)(?=hd|md|sd|\d|[/_.-]|$)',tail):station=18
        if station==4 and n in (19,20):return False
        if 1<=station<=20:return station!=n
    if n in RECHECK:
        for i,key in enumerate(SAT,41):
            if i!=n and '/'+key+'卫视' in path:return True
    # Public lists attach Shanghai, Linyi and Qingchuan labels to these IDs.
    if n==22 and re.search(r'/nmip-media/channellive/channel(?:111841|100933)/',path):return True
    if n in (23,25) and re.search(r'/live/[^/]+/segment[_-]',path):
        key='shyl|ylpd|shdspd|shds|dspd' if n==23 else 'wxty|shsports|shwxty|ssty'
        return not re.search(r'/(?:'+key+r')(?:hd|md|sd)?(?:8m)?[/_.-]',path)
    if n==22 and re.search(r'/live/[^/]+/segment[_-]',path):
        return not re.search(r'/(?:shxw(?:zh)?|(?:bestv)?xwzh)(?:hd|md|sd)?(?:8m)?[/_.-]',path)
    if local or n in RECHECK:
        for i,key in ((21,'dfws|dragontv|dongfangweishi'),(22,'shxw|shxwzh|xwzh'),(23,'shyl|ylpd|shdspd'),
                      (24,'dycj|shdycj|yicai|diyicaijing|第一财经'),(25,'wxty|shsports|shwxty|五星体育'),(27,'shjsrw|jsrw|docuchina|xinjishi|shxjs|jspd|新纪实|纪实人文'),(33,'dfcj|shdfcj|dfcjpd|dongfangcaijing|东方财经')):
            if re.search(r'/(?:'+key+r')(?:hd|md|sd)?(?:8m)?(?:[/_.-]|$)',path) and i!=n:return True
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
        # Only verified programmes get a smoothness rank. A timeout on the cloud
        # must not cancel a recent successful local playback measurement.
        score=getattr(local,'scores',{}).get(route_key(n,u),0) if evidence in (2,3) else 0
        by[n].append(((-int(decoded),not (int(ms) or int(decoded) or evidence==1),-score,-int(evidence or 0),
                       -wins,evidence==0,int(fail),int(ms) or 60000,-int(speed)),u,row))
    for n in sorted(by):
        ordered=sorted(by[n],key=lambda item:item[0])
        if backends:
            # Prefer a different media server among equally verified candidates.
            names=set();rank={}
            for k,u,_ in ordered:
                family=backends.get(u)
                rank[u]=bool(family and family in names)
                if family:names.add(family)
            ordered.sort(key=lambda item:(item[0][:5],rank[item[1]]))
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
    prior={};listed=set()
    if path.exists():
        for row in path.read_text('utf-8').splitlines():
            bits=row.split('\t')
            if len(bits)==6 and bits[0].isdigit() and bits[4].isdigit():
                prior[bits[1]]=min(49,int(bits[4]))
                listed.add((int(bits[0]),bits[1]))
    try: previous=json.loads((HERE/'health.json').read_text('utf-8'))
    except (OSError,ValueError):previous={}
    old=previous.get('shanghai_history',{})
    misses=previous.get('shanghai_misses',{})
    local=read_local(listed.intersection(pairs))
    rejected=set();failures={};proofs={}
    results={};frames=set();locks={url.urlsplit(u).hostname:threading.Semaphore(2) for n,u in pairs}
    def probe(item):
        n,u=item
        try:
            with locks[url.urlsplit(u).hostname]:
                if mismatched(n,url.urlsplit(u).path):raise UnsafeStream()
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
        regular=[u for u in ordered if u not in trial_urls and (not listed or (n,u) in listed)]
        new=[u for u in ordered if u not in regular]
        # A fast relay must not crowd out unseen alternatives from the verification budget.
        cap=6 if n in DEEP else 4 if n in FOCUS and n not in (27,33) else 3
        # Always test the best established route. Rotate the tail so that the same
        # fast failures cannot hide an available alternate provider indefinitely.
        def sample(items,limit):
            if len(items)<=limit:return items
            head=items[:1]
            tail=items[1:]
            step=limit-1
            start=(turn*step)%len(tail)
            return head+(tail[start:]+tail[:start])[:step]
        for u in sample(regular,cap)+sample(new,3):
            try:
                with locks[url.urlsplit(u).hostname]:
                    first={'channel':n,'local_check':True}
                    decoded=measure(u,True,first)
                    if mismatched(n,first.get('segment','')):raise UnsafeStream()
                    if decoded:
                        frames.add(u)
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
            try:
                first=proofs[pair][0]
                out=follow_up(u,first)
                if out in RETRY:
                    # A brief title card or an unusually long segment should get another chance.
                    time.sleep(5)
                    again=follow_up(u,first)
                    if again in RETRY-{program.UNKNOWN} and out!=program.UNKNOWN:
                        rejected.add(u)
                    out=again
                return pair,out
            except NoStation:
                return pair,'连续两段未确认本台台标'
            except MissingAudio:
                rejected.add(u);return pair,'两次未检出有效音频'
            except UnsafeStream:
                rejected.add(u);return pair,'非节目线路已隔离'
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        checks=dict(pool.map(repeat,proofs))
    rejected.update(shared_feeds(proofs))
    # Old clients consult both exported tables. New entries must pass a bounded
    # continuous run before appearing in either table, including provider imports.
    additions=[p for p,v in checks.items() if v==MOVING and p[1] not in rejected and
               (p[1] in trial_urls or (listed and p not in listed))]
    additions.sort(key=lambda p:(p[0] not in DEEP,route_key(*p)))
    selected=set()
    for bucket in ([p for p in additions if p[0] in DEEP],[p for p in additions if p[0] not in DEEP]):
        if bucket:
            offset=(turn*3)%len(bucket)
            selected.update((bucket[offset:]+bucket[:offset])[:3])
    def validate(pair):
        with locks[url.urlsplit(pair[1]).hostname]:
            try:return program.continuous(sys.modules[__name__],pair)[0]
            except UnsafeStream:return '连续复核遇到广告或频道路径冲突'
            except Exception as exc:return reason(exc)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        verified_runs={p:pool.submit(validate,p) for p in selected}
        for pair in additions:
            issue=verified_runs[pair].result() if pair in selected else '等待连续播放复核'
            if issue:
                checks[pair]=issue
                rejected.add(pair[1])
    rejected.update(u for n,u in pairs if local.get(route_key(n,u))==-1)
    for u in rejected:
        results.pop(u,None);frames.discard(u)
    for pair in checks:
        if pair[1] in rejected and checks[pair]!='两次未检出有效音频':checks[pair]='非节目线路已隔离'
    # A detected freeze must override a cached positive vote. A remote timeout alone must not.
    for (n,u),result in checks.items():
        if result!=MOVING and local.get(route_key(n,u),0)>0 and result in RETRY:
            local.pop(route_key(n,u))
    moving={u for (n,u),result in checks.items() if result==MOVING and u not in rejected}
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
    formats=Counter(fmt for (n,u),(proof,_) in proofs.items() if n==25 and u in moving
                    for fmt in proof.get('formats',()))
    focus['25']['audio_formats']=dict(formats)
    focus['22']['marked']=sum(1 for (n,u),v in checks.items() if n==22 and v==MOVING and u not in rejected)
    rows=[];video=[];ok=Counter()
    for n,u in pairs:
        if u in rejected:continue
        # A new URL must pass programme checks even when a built-in playlist supplies it.
        if u not in confirmed and (u in trial_urls or (listed and (n,u) not in listed)):continue
        ms,kbps=results.get(u,(0,0))
        if ms:ok[n]+=1
        if u in frames:video.append(n)
        fail=min(50,1+misses.get(route_key(n,u),prior.get(u,0))) if not ms else 0
        # Existing clients boost any positive speed. Give inconclusive video a
        # neutral reserve slot, with no artificial speed or positive vote.
        if u not in confirmed:ms,kbps=0,0
        # Preserve the six-field format. No station can qualify on a single frame.
        verified=u in moving
        rows.append(f'{n}\t{u}\t{ms}\t{kbps}\t{fail}\t{int(verified)}\n')
    turn=int(time.time()//7200)
    backends={u:(p.get('endpoint'),p['segment'].rpartition('/')[0]) for (_,u),(p,_) in proofs.items() if p.get('endpoint') and p.get('segment')}
    sent=list(publish(rows,window,turn,local,backends))
    if listed and not confirmed:raise SystemExit('No verified programmes. Keep previous directory.')
    if not results or len(sent)<200 or {int(l.partition('\t')[0]) for l in sent}!=set(IDS):raise SystemExit('Incomplete healthy catalog')
    counts=Counter(int(line.partition('\t')[0]) for line in sent)
    for n in FOCUS:focus[str(n)]['sent']=counts[n]
    when=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    summary={'focus':focus,'checked_utc':when,'candidates':len(sent),'checked_routes':len(pairs),'sampled_routes':len(results),'sampled_channels':len(ok),
      'decoder_available':decoder,'decoded_channels':sorted(set(video)),'per_channel_samples':dict(ok),'unconfirmed_channels':[n for n in IDS if not ok[n]]}
    summary['local_feedback']={'routes':len(local),'moving':sum(v>=2 for v in local.values()),'scored':sum(k in local for k in getattr(local,'scores',{}))}
    summary['excluded']=len(rejected)
    summary['continuous_additions']={'tested':len(selected),'passed':sum(p[1] in moving for p in selected)}
    summary['verified_per_channel']=dict(Counter(line.split('\t',1)[0] for line in sent if line.endswith('\t1\n')))
    summary['programme_checks']={'channels':len({n for n,u in checks}),'routes':len(checks),'passed':len(moving)}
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
