#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Builds the synthetic native-defect APK without Gradle: build.sh <defect|fixed> <out.apk>
# Needs ANDROID_HOME (or ANDROID_SDK_ROOT) with build-tools and a platform, and a JDK (javac, keytool).
set -euo pipefail

variant="${1:?usage: build.sh <defect|fixed> <out.apk>}"
out="${2:?usage: build.sh <defect|fixed> <out.apk>}"
case "$variant" in defect|fixed) ;; *) echo "variant must be defect or fixed" >&2; exit 2 ;; esac

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:?ANDROID_HOME or ANDROID_SDK_ROOT must be set}}"
build_tools="$(ls -d "$sdk"/build-tools/*/ | sort -V | tail -n 1)"
platform_jar="$(ls -d "$sdk"/platforms/android-*/android.jar | sort -V | tail -n 1)"
echo "build-tools: $build_tools"
echo "platform:    $platform_jar"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/gen" "$work/classes" "$work/dex" "$work/src"
cp -r "$here/src/." "$work/src/"
cp "$here/variants/$variant/ShipLogic.java" "$work/src/com/example/bugclone/warehouse/ShipLogic.java"

"$build_tools/aapt2" compile --dir "$here/res" -o "$work/res.zip"
"$build_tools/aapt2" link -o "$work/unsigned.apk" -I "$platform_jar" --manifest "$here/AndroidManifest.xml" \
  --java "$work/gen" --min-sdk-version 24 --target-sdk-version 34 --version-code 1 --version-name "1.0-$variant" \
  "$work/res.zip"
find "$work/src" "$work/gen" -name '*.java' > "$work/sources.txt"
javac --release 11 -classpath "$platform_jar" -d "$work/classes" @"$work/sources.txt"
find "$work/classes" -name '*.class' > "$work/classes.txt"
"$build_tools/d8" --release --min-api 24 --lib "$platform_jar" --output "$work/dex" @"$work/classes.txt"
(cd "$work/dex" && zip -q -j "$work/unsigned.apk" classes.dex)
"$build_tools/zipalign" -f 4 "$work/unsigned.apk" "$work/aligned.apk"

# Throw-away signing key, generated per build and deleted with the work directory.
pass="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
keytool -genkeypair -keystore "$work/throwaway.jks" -storepass "$pass" -keypass "$pass" -alias synthetic \
  -keyalg RSA -keysize 2048 -validity 1 -dname "CN=BugClone synthetic build" >/dev/null 2>&1
mkdir -p "$(dirname "$out")"
"$build_tools/apksigner" sign --ks "$work/throwaway.jks" --ks-pass "pass:$pass" --key-pass "pass:$pass" \
  --out "$out" "$work/aligned.apk"
"$build_tools/apksigner" verify "$out"
echo "built $variant -> $out"
