#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
root=$PWD
mkdir -p scratch
cd scratch
(cd ../outputs && sha256sum -c parts.sha256)
cat ../outputs/dependency.zip.?? > deps.zip
unzip -q deps.zip
sha256sum -c ../outputs/SHA256SUMS
sdk="$ANDROID_HOME"
export PATH="$sdk/platform-tools:$sdk/cmdline-tools/latest/bin:$sdk/emulator:$PATH"
image="system-images;android-30;default;x86_64"
sdkmanager "$image" "platforms;android-36" "build-tools;35.0.0" >/dev/null
export ANDROID_USER_HOME="$HOME/.android"
export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
mkdir -p "$ANDROID_AVD_HOME"
echo no | avdmanager create avd --name audio -k "$image" --force
avdmanager list avd
find "$HOME/.android" "$HOME/.config" -name 'audio.ini' -print
emulator -list-avds
emulator -avd audio -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect -memory 2048 >emu.log 2>&1 &
emulator_pid=$!
trap 'kill "$emulator_pid" || true' EXIT
tools="$sdk/build-tools/35.0.0"
api="$sdk/platforms/android-36/android.jar"
sudo apt-get update -qq
sudo apt-get install -qq -y ffmpeg >apt.log
for mod in common container database decoder datasource exoplayer exoplayer-hls extractor; do
  curl --retry 3 -fsSL "https://dl.google.com/android/maven2/androidx/media3/media3-$mod/1.4.1/media3-$mod-1.4.1.aar" -o "$mod.aar"
  unzip -p "$mod.aar" classes.jar > "media3-$mod-1.4.1.jar"
done
curl --retry 3 -fsSL https://dl.google.com/android/maven2/androidx/exifinterface/exifinterface/1.3.7/exifinterface-1.3.7.aar -o exif.aar
unzip -p exif.aar classes.jar > exifinterface-1.3.7.jar
sha256sum *.jar
for cls in FfmpegAudioRenderer FfmpegAudioDecoder FfmpegLibrary FfmpegDecoderException; do
  curl --retry 3 -fsSL "https://raw.githubusercontent.com/androidx/media/c35a9d62baec57118ea898e271ac66819399649b/libraries/decoder_ffmpeg/src/main/java/androidx/media3/decoder/ffmpeg/$cls.java" | sed -E '/import (androidx.annotation.Nullable|org.checkerframework.checker.nullness.qual.MonotonicNonNull);/d; s/@(Nullable|MonotonicNonNull) *//g' > "$cls.java"
done
curl --retry 3 -fsSL 'https://raw.githubusercontent.com/androidx/androidx/5c7db04eb6828e4e8bdcfeeaab7484411c7957cf/collection/collection/src/main/java/androidx/collection/CircularIntArray.java' -o CircularIntArray.java
cat > AndroidManifest.xml <<'XML'
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="media.smoke">
<uses-sdk android:minSdkVersion="19" android:targetSdkVersion="35"/>
<uses-permission android:name="android.permission.INTERNET"/>
<application android:usesCleartextTraffic="true" android:extractNativeLibs="true"><activity android:name=".Probe" android:exported="true"/></application></manifest>
XML
cat > test.pro <<'RULES'
-dontoptimize
-keep public class media.smoke.Probe { *; }
-keep class androidx.media3.decoder.ffmpeg.** { *; }
-keep class androidx.media3.decoder.SimpleDecoderOutputBuffer { *; }
-keep class androidx.media3.exoplayer.hls.HlsMediaSource$Factory { public <init>(...); }
-dontwarn androidx.annotation.**
-dontwarn kotlin.annotations.jvm.**
-dontwarn org.checkerframework.**
-dontwarn javax.annotation.**
-dontwarn com.google.errorprone.annotations.**
-dontwarn com.google.j2objc.annotations.**
-dontwarn org.codehaus.mojo.animal_sniffer.**
-dontwarn org.jspecify.annotations.**
RULES
mkdir classes dex
javac --release 8 -g:none -classpath "$api:*" -d classes *.java "$root/Probe.java"
jar cf probe.jar -C classes .
java -cp "$tools/lib/d8.jar" com.android.tools.r8.R8 --release --lib "$api" --min-api 19 --pg-conf test.pro --output dex *.jar
"$tools/aapt2" link -I "$api" --manifest AndroidManifest.xml -o plain.apk
jar uf plain.apk -C dex classes.dex -C . lib
unzip -lv plain.apk | grep libffmpeg
"$tools/aapt" dump badging plain.apk | grep native-code
"$tools/zipalign" -P 16 4 plain.apk aligned.apk
keytool -genkeypair -keystore test.p12 -storepass android -alias test -dname CN=test -keyalg RSA -validity 1
"$tools/apksigner" sign --ks test.p12 --ks-pass pass:android --out test.apk aligned.apk
mkdir files
for codec in mp2 aac ac3 eac3; do
  mkdir -p "files/$codec"
  ffmpeg -nostdin -loglevel error -f lavfi -i 'testsrc2=size=352x288:rate=25' -f lavfi -i 'sine=frequency=523:sample_rate=48000' -t 8 -c:v libx264 -preset ultrafast -profile:v baseline -g 50 -sc_threshold 0 -c:a "$codec" -ac 2 -b:a 192k -f hls -hls_time 2 -hls_list_size 0 "files/$codec/index.m3u8"
done
mkdir -p files/live
ffmpeg -nostdin -loglevel error -f lavfi -i 'testsrc2=size=480x270:rate=25' -f lavfi -i 'sine=frequency=650:sample_rate=48000' -t 68 -c:v libx264 -preset ultrafast -profile:v baseline -g 50 -sc_threshold 0 -c:a mp2 -ac 2 -b:a 192k -f hls -hls_time 2 -hls_list_size 0 files/live/index.m3u8
cat > server.py <<'PY'
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
import time,os
os.chdir('files')
class Media(SimpleHTTPRequestHandler):
    start=None
    def do_GET(self):
        if self.path!='/live/index.m3u8':return super().do_GET()
        if Media.start is None:Media.start=time.monotonic()
        seq=min(26,int((time.monotonic()-Media.start)/2))
        body=('#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:%d\n'%seq+''.join('#EXTINF:2.0,\nindex%d.ts\n'%n for n in range(seq,seq+5))).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/vnd.apple.mpegurl')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
ThreadingHTTPServer(('127.0.0.1',9123),Media).serve_forever()
PY
python3 server.py > http.log 2>&1 &
for i in {1..120}; do
  if ! kill -0 "$emulator_pid"; then tail -70 emu.log; exit 1; fi
  if [[ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]]; then break; fi
  sleep 2
done
adb shell input keyevent 82 || { tail -80 emu.log; exit 1; }
adb reverse tcp:9123 tcp:9123
adb shell getprop ro.product.cpu.abilist
adb install --no-streaming -r test.apk
adb shell dumpsys package media.smoke | grep -Ei 'path=|native|ABI|flags=' | head -32 || true
failed=0
for codec in mp2 aac ac3 eac3 live; do
  adb logcat -c
  adb shell am start -S -n media.smoke/.Probe --es codec "$codec"
  for i in {1..65}; do
    sleep 1
    adb logcat -d AVTest:I ffmpegJNI:V LibraryLoader:V AndroidRuntime:E '*:S' > probe.log
    if grep -Eq "(PASS|FAIL) $codec " probe.log; then break; fi
  done
  cat probe.log
  if ! grep -q "PASS $codec " probe.log; then
    adb logcat -d | grep -E "ExoPlayer|MediaCodecAudioRenderer|Ffmpeg|AudioTrack|AndroidRuntime" | tail -45 || true
    failed=1
  fi
done
exit "$failed"
