#!/usr/bin/env bash
set -euo pipefail
out="$PWD/outputs"
mkdir -p "$out"
tmp=$(mktemp -d)
cd "$tmp"
ndk="${ANDROID_NDK_HOME:-${ANDROID_NDK_LATEST_HOME:-}}"
tool="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin"
test -x "$tool/clang"
cat "$ndk/source.properties"
curl -fsSL --retry 4 https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/64f08760e20e4b48b5278f1cc1f8829f3c198f5c -o ffmpeg.tar.gz
tar xf ffmpeg.tar.gz
curl -fsSL --retry 4 https://raw.githubusercontent.com/androidx/media/c35a9d62baec57118ea898e271ac66819399649b/libraries/decoder_ffmpeg/src/main/jni/ffmpeg_jni.cc -o ffmpeg_jni.cc
mkdir -p bundle/lib
for url in com/google/guava/guava/33.0.0-android/guava-33.0.0-android.jar com/google/guava/failureaccess/1.0.2/failureaccess-1.0.2.jar; do
  curl --retry 4 -fsSL "https://repo.maven.apache.org/maven2/$url" -o "bundle/${url##*/}"
done
src=$PWD/FFmpeg-64f08760e20e4b48b5278f1cc1f8829f3c198f5c
cp "$src/COPYING.LGPLv2.1" bundle/
cp ffmpeg_jni.cc bundle/
for abi in arm64-v8a armeabi-v7a x86 x86_64; do
  case "$abi" in
    arm64-v8a) arch=aarch64; target=aarch64-linux-android21 ;;
    armeabi-v7a) arch=arm; target=armv7a-linux-androideabi21 ;;
    x86) arch=x86; target=i686-linux-android21 ;;
    x86_64) arch=x86_64; target=x86_64-linux-android21 ;;
  esac
  dest="$tmp/bundle/lib/$abi"
  mkdir -p "$dest" "$tmp/$abi"
  cd "$tmp/$abi"
  "$src/configure" --target-os=android --arch="$arch" --enable-cross-compile \
    --cc="$tool/$target-clang" --cxx="$tool/$target-clang++" --ar="$tool/llvm-ar" --nm="$tool/llvm-nm" \
    --ranlib="$tool/llvm-ranlib" --strip="$tool/llvm-strip" --disable-autodetect --disable-asm \
    --disable-debug --disable-doc --disable-everything --disable-programs --disable-network --disable-avdevice \
    --disable-avfilter --disable-avformat --disable-swscale --disable-postproc --disable-symver --enable-small \
    --disable-gpl --disable-nonfree --enable-swresample --enable-avcodec --enable-pic --enable-static \
    --enable-decoder=mp3,mp2,ac3,eac3 --extra-cflags="-Os -fdata-sections -ffunction-sections" \
    || { tail -80 ffbuild/config.log; exit 1; }
  grep -q '^#define CONFIG_MP3_DECODER 1' config_components.h
  grep -q '^#define CONFIG_AC3_DECODER 1' config_components.h
  make -s -j"$(nproc)" libavcodec/libavcodec.a libavutil/libavutil.a libswresample/libswresample.a > build.log
  "$tool/$target-clang++" -std=c++17 -Os -fPIC -shared -static-libstdc++ -I. -I"$src" "$tmp/ffmpeg_jni.cc" \
    -Wl,--start-group libavcodec/libavcodec.a libswresample/libswresample.a libavutil/libavutil.a -Wl,--end-group \
    -Wl,--gc-sections,--exclude-libs,ALL,-z,max-page-size=16384,-z,defs,-Bsymbolic,-s,-soname,libffmpegJNI.so \
    -llog -landroid -lm -latomic -o "$dest/libffmpegJNI.so"
  "$tool/llvm-readelf" -lW "$dest/libffmpegJNI.so" | grep LOAD
  "$tool/llvm-nm" -D "$dest/libffmpegJNI.so" | grep Java_androidx_media3_decoder_ffmpeg_
done
cd "$tmp/bundle"
find . -type f | sort | xargs sha256sum > ../SHA256SUMS
zip -q -9 -r - . | split -b 480K -d - "$out/dependency.zip."
cp ../SHA256SUMS "$out/"
cd "$out"
sha256sum dependency.zip.* > parts.sha256
cat SHA256SUMS
