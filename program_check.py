"""Small, in-memory samples of the programme area. Never compare just the logo or a ticker."""
import hashlib
import re
import subprocess
import time

W,H,FPS=72,30,3
SIZE=W*H
FROZEN='画面主体静止，未通过复测'
STALLED='两次解码成功，未确认分片推进'
LOOP='重复播出相同视频片段'
UNKNOWN='主体画面样本不足'
WRONG='画面台标与频道不符'
SAME='分片推进，抽样画面相同'

def scenes(data,seconds=3):
    """Crop inside the action-safe area, away from branding, clocks, and lower thirds."""
    try:
        p=subprocess.run(['ffmpeg','-nostdin','-v','error','-protocol_whitelist','pipe','-threads','1',
             '-f','mpegts','-i','pipe:0','-an','-vf',f'fps={FPS},scale=96:54:flags=area,crop={W}:{H}:12:10',
             '-pix_fmt','gray','-threads','1','-frames:v',str(int(FPS*seconds)),'-f','rawvideo','pipe:1'],
             input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10,
             creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if p.returncode or len(p.stdout)%SIZE:return ()
        return tuple(p.stdout[i:i+SIZE] for i in range(0,len(p.stdout),SIZE))
    except (OSError,subprocess.TimeoutExpired):return ()

def changed(a,b):
    # Suppress single-pixel noise, timestamp overlays and a small moving corner.
    count=tiles=0
    for i,(x,y) in enumerate(zip(a,b)):
        if abs(x-y)>=9:
            count+=1
            tiles|=1<<((i//(W*6))*6+(i%W)//12)
            if count>=24 and tiles.bit_count()>=3:return True
    return False

def signature(frames):
    return hashlib.sha256(b''.join(frames)).digest()[:16]

def compare(a,b):
    if not a or not b or len(a)+len(b)<4:return UNKNOWN
    if len(a)>=3 and a==b and any(changed(a[0],x) for x in a[1:]):return LOOP
    if not any(changed(a[0],x) for x in a[1:]+b):return FROZEN
    # Alternating posters cannot pass solely by changing one still per request.
    if not any(changed(s[0],x) for s in (a,b) for x in s[1:]):return UNKNOWN
    return None

def continuous(h,pair,seconds=60):
    """Follow consecutive, complete, live media segments. All downloads use the same safe HLS parser."""
    n,u=pair
    start=time.monotonic()
    end=start+seconds+35
    previous=None
    decoded=0
    seen=set()
    quiet=still=0
    audible=marks=count=0
    last_frame=None
    progress=start
    duration=6
    last_mark=-1
    while time.monotonic()<end:
        proof={'channel':n,'local_check':True}
        chunks,text=h.media_playlist(u,True,proof,end)
        match=re.search(r'(?m)^#EXT-X-MEDIA-SEQUENCE:\s*(\d{1,15})\s*$',text)
        lengths=re.findall(r'(?m)^#EXTINF:\s*([0-9]+(?:\.[0-9]+)?)\s*,',text)
        if not match or len(lengths)!=len(chunks):return '无法确认连续分片序号',decoded
        seq=int(match[1])
        pos=len(chunks)-1 if previous is None else previous+1-seq
        if pos<0:return '连续播放缺少中间分片',decoded
        if pos>=len(chunks):
            if time.monotonic()-progress>max(14,2*duration+4):return STALLED,decoded
            time.sleep(min(2,max(.5,duration/3)))
            continue
        duration=float(lengths[pos])
        if not .2<=duration<=15:return '分片时长超出复核范围',decoded
        link,body=h.fetch(chunks[pos],12*1024**2,end,True,complete=True)
        if h.mismatched(n,h.url.urlsplit(link).path):raise h.UnsafeStream()
        frames=scenes(body,17)
        if len(frames)<max(1,duration*FPS-2) or len(frames)>duration*FPS+3:
            return '分片实际解码时长不符',decoded
        digest=signature(frames)
        if len(frames)>=3 and digest in seen and any(changed(frames[0],x) for x in frames[1:]):
            return LOOP,decoded
        seen.add(digest)
        for frame in frames:
            if last_frame is None or changed(last_frame,frame):
                still=0
                last_frame=frame
            else:still+=1
            if still>=12*FPS:return FROZEN,decoded
        mark=h.LOCAL_MARK(n,body)
        if mark=='wrong':return WRONG,decoded
        if mark is not True and n in (22,25):mark=h.news_mark(body,n)
        if mark is True:
            marks+=1
            last_mark=count
        if h.audio_level(body,proof,duration+1):
            if mark is True:audible+=1
            quiet=0
        else:quiet+=duration
        if quiet>=12:return '连续播放未确认有效声音',decoded
        count+=1
        previous=seq+pos
        decoded+=min(duration,len(frames)/FPS)
        progress=time.monotonic()
        if progress-start>=seconds and decoded>=seconds and count>=3:
            if marks<2 or last_mark<count-2 or audible<2 or marks*2<count:
                return '连续播放台标与声音证据不足',decoded
            return None,decoded
    return '连续播放复核超时',decoded
