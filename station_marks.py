"""Use the existing immutable Android station reference library for local checks."""
from pathlib import Path
import subprocess,struct,json
W=112
SCALES=(100,95,105,90,110,85,115)
def library():
    p=Path(__file__).resolve().parents[1]/'app/src/main/assets/stations.bin'
    if not p.is_file():p=Path(__file__).with_name('stations.bin')
    try:
        b=p.read_bytes()
        if b[:4]!=b'EMK1':return {},{}
        pos=4;out={};generic={}
        while pos<len(b):
            n=b[pos];pos+=1
            if not n:break
            group,count=b[pos:pos+2];pos+=2
            offsets=struct.unpack_from('>'+str(count*2)+'H',b,pos);pos+=count*4
            if group not in (0,1) or not 15<=count<=128:continue
            (out if group else generic)[n]=[[(int((x%W*s+50)//100)+W*((x//W*s+50)//100),
                      int((y%W*s+50)//100)+W*((y//W*s+50)//100))
                     for x,y in zip(offsets[::2],offsets[1::2])] for s in SCALES]
        return out,generic
    except (OSError,ValueError,struct.error,IndexError):return {},{}
MARKS,GENERIC=library()
# Reviewed edge pairs only. 0 is the unrelated SXBC news ident seen on a relay.
# 121 supplements the Dragon TV star silhouette on bright scenes.
# For CCTV-13, weight the number and the Chinese subtitle above the common CCTV letters.
for key,pairs in json.loads(Path(__file__).with_name('station_edges.json').read_text('ascii')).items():
    MARKS[int(key)]=[[(round(a%W*s/100)+W*round(a//W*s/100),round(b%W*s/100)+W*round(b//W*s/100))
                       for a,b in pairs] for s in SCALES]


def score(n,light,onair=True,cap=40):
    source=MARKS if onair else GENERIC
    if len(light)!=W*60 or n not in source:return 0
    best=0;span=6 if onair else 8
    for points in source[n]:
        coords=[k for pair in points for k in pair]
        left,right=min(k%W for k in coords),max(k%W for k in coords)
        low,high=min(coords)//W,max(coords)//W
        for dy in range(max(-span,-low),min(span,59-high)+1):
            for dx in range(max(-span,-left),min(span,W-1-right)+1):
                base=dy*W+dx
                total=0
                for a,b in points:
                    d=light[base+a]-light[base+b]
                    total+=cap if d>cap else -cap if d< -cap else d
                if not onair:total=abs(total)
                best=max(best,total*100//(cap*len(points)))
        if best>=95:break
    return best

def identify(n,light):
    if len(light)!=W*60 or n not in GENERIC:return None
    if n==21 and score(121,light)>=72:return True
    if n in (13,33) and score(n,light,True,16)>=68:return True
    own=score(n,light)
    if own>=(62 if n in (22,23) else 47 if n==25 else 55):return True
    if n in (22,25):return False
    if n in (13,33):return False if own<20 and max(light)-min(light)>=80 else None
    if not 21<=n<=33:
        guide=score(n,light,False)
        if guide<55:return None
        # Sibling CCTV stations often differ only in the digits and subtitle.
        if n<=20 and any(score(i,light,False)+6>=guide for i in range(1,21) if i!=n):return None
        return True
    if n in (24,28) and score(n,light,True,10)>=(70 if n==28 else 58):return True
    # A calibrated corner with good contrast and almost no matching edges is
    # evidence of a missing logo. Marginal and blank samples stay inconclusive.
    # The local guard needs three separate negative rounds before isolation.
    if n in MARKS:return False if own<25 and max(light)-min(light)>=64 else None
    guide=score(n,light,False)
    if guide<55:return None
    for other in range(21,34):
        if other==n:continue
        if score(other,light)>=(47 if other==25 else 55):return False
        if other not in MARKS and score(other,light,False)+6>=guide:return None
    return True

def classify(n,light):
    if len(light)!=W*60:return None
    if score(0,light)>=72:return 'wrong'
    # Calibrated, visually reviewed, high-confidence positives can also veto a
    # misleading guide match. An absent or obscured logo alone is inconclusive.
    if n!=21 and score(121,light)>=86:return 'wrong'
    if n!=13 and score(13,light,True,16)>=84:return 'wrong'
    if n!=33 and score(33,light)>=85:return 'wrong'
    own=identify(n,light)
    if own is not True or n not in MARKS:
        for other in (21,22,23,24,25,28,29):
            if other!=n and score(other,light)>=90:return 'wrong'
    return own

def check(n,part):
    if n not in MARKS and n not in GENERIC:return None
    try:
        p=subprocess.run(['ffmpeg','-nostdin','-v','error','-protocol_whitelist','pipe','-threads','1',
                  '-f','mpegts','-i','pipe:0','-an','-frames:v','1','-vf','scale=416:234,crop=112:60:0:0',
                  '-pix_fmt','gray','-f','rawvideo','pipe:1'],input=part,stdout=subprocess.PIPE,
                  stderr=subprocess.DEVNULL,timeout=6,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if p.returncode!=0 or len(p.stdout)!=W*60:return None
        return classify(n,p.stdout)
    except (ValueError,OSError,subprocess.TimeoutExpired,IndexError):pass
    return None
