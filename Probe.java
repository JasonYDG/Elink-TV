// SPDX-License-Identifier: Apache-2.0
// Standalone open-source Media3 dependency test, synthetic media only.
package media.smoke;
import android.app.Activity;
import android.content.Context;
import android.os.*;
import android.view.*;
import android.util.Log;
import java.nio.*;
import java.util.*;
import androidx.media3.common.*;
import androidx.media3.common.audio.AudioProcessor;
import androidx.media3.datasource.DefaultHttpDataSource;
import androidx.media3.exoplayer.*;
import androidx.media3.exoplayer.analytics.AnalyticsListener;
import androidx.media3.exoplayer.audio.*;
import androidx.media3.exoplayer.hls.HlsMediaSource;
import androidx.media3.decoder.ffmpeg.FfmpegLibrary;
public class Probe extends Activity implements SurfaceHolder.Callback,Player.Listener,AnalyticsListener,TeeAudioProcessor.AudioBufferSink {
  ExoPlayer player;
  String codec;
  volatile int samples,peak;
  boolean sink,first,ff;
  public void onCreate(Bundle state){
    super.onCreate(state);
    codec=getIntent().getStringExtra("codec");
    SurfaceView view=new SurfaceView(this);
    view.getHolder().addCallback(this);
    setContentView(view);
  }
  public void surfaceDestroyed(SurfaceHolder h){if(player!=null){player.release();player=null;}}
  public void surfaceChanged(SurfaceHolder h,int f,int w,int v){}
  public void surfaceCreated(SurfaceHolder h){
    Log.i("AVTest","lib path "+getApplicationInfo().nativeLibraryDir+" "+Arrays.toString(new java.io.File(getApplicationInfo().nativeLibraryDir).list()));
    Log.i("AVTest","ffmpeg: "+FfmpegLibrary.getVersion());
    if(!FfmpegLibrary.supportsFormat(MimeTypes.AUDIO_MPEG_L2))throw new AssertionError("mp2");
    DefaultRenderersFactory factory=new DefaultRenderersFactory(this){
      protected void buildImageRenderers(ArrayList<Renderer> out){}
      protected AudioSink buildAudioSink(Context app,boolean f,boolean p){
        return new DefaultAudioSink.Builder(app).setEnableFloatOutput(false)
          .setAudioProcessors(new AudioProcessor[]{new TeeAudioProcessor(Probe.this)}).build();
      }
    };
    factory.setExtensionRendererMode(DefaultRenderersFactory.EXTENSION_RENDERER_MODE_PREFER);
    factory.setEnableDecoderFallback(true);
    player=new ExoPlayer.Builder(this,factory,new HlsMediaSource.Factory(new DefaultHttpDataSource.Factory()))
      .setUsePlatformDiagnostics(false).build();
    player.setVideoSurface(h.getSurface());
    player.addListener(this); player.addAnalyticsListener(this);
    player.setMediaItem(MediaItem.fromUri("http://127.0.0.1:9123/"+codec+"/index.m3u8"));
    player.prepare();
    if(codec.equals("live"))new Handler(getMainLooper()).postDelayed(()->{
        DecoderCounters count=player.getVideoDecoderCounters();
        int n=count==null?0:count.renderedOutputBufferCount;
        boolean passed=n>=850&&samples>3200000&&first&&peak>300&&sink&&ff&&player.isPlaying();
        Log.i("AVTest",(passed?"PASS ":"FAIL ")+"live frames="+n+" samples="+samples+" peak="+peak+" advance="+sink+" ffmpeg="+ff);
      },44000);
  }
  public void flush(int rate,int channels,int enc){Log.i("AVTest","PCM "+rate+"Hz channels="+channels+" encoding="+enc);}
  public void handleBuffer(ByteBuffer bytes){
    ByteBuffer b=bytes.duplicate().order(ByteOrder.LITTLE_ENDIAN);
    int max=0,n=b.remaining()/2;
    while(b.remaining()>=2)max=Math.max(max,Math.abs((int)b.getShort()));
    peak=Math.max(peak,max);samples+=n;
  }
  public void onAudioDecoderInitialized(AnalyticsListener.EventTime time,String decoderName,long at,long duration){
    Log.i("AVTest","decoder="+decoderName);ff=decoderName.toLowerCase(Locale.US).startsWith("ffmpeg");
  }
  public void onAudioPositionAdvancing(AnalyticsListener.EventTime e,long ms){sink=true;}
  public void onRenderedFirstFrame(){first=true;}
  public void onPlayerError(PlaybackException e){Log.e("AVTest","FAIL "+codec,e);}
  public void onPlaybackStateChanged(int state){
    if(state==Player.STATE_READY&&!player.getPlayWhenReady()){
      if(!player.getCurrentTracks().isTypeSelected(C.TRACK_TYPE_VIDEO))throw new AssertionError("no video");
      player.play();
    }
    if(state!=Player.STATE_ENDED)return;
    DecoderCounters c=player.getVideoDecoderCounters();
    int frames=c==null?0:c.renderedOutputBufferCount;
    boolean pass=first&&sink&&frames>110&&samples>200000&&peak>300&&ff!=codec.equals("aac");
    Log.i("AVTest",(pass?"PASS ":"FAIL ")+codec+" frames="+frames+" samples="+samples+" peak="+peak+" advance="+sink+" ffmpeg="+ff);
  }
}