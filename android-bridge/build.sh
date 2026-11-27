#!/bin/sh
# Builds hyperbridge.dex and the Magisk module zip.
# Needs: JDK (javac/java), Python 3, and r8.jar from Google Maven (com.android.tools:r8).
# Usage: R8_JAR=/path/to/r8.jar ./build.sh
set -e
cd "$(dirname "$0")"
: "${R8_JAR:?set R8_JAR to the r8.jar path}"
PY=""; for c in python python3; do if command -v $c >/dev/null && $c -c "import zipfile" 2>/dev/null; then PY=$c; break; fi; done; : "${PY:?need Python 3}"
rm -rf build && mkdir -p build/classes build/stubs
javac --release 11 -d build/stubs $(find stubs -name '*.java')
javac --release 11 -Xlint:-options -cp build/stubs -d build/classes $(find src -name '*.java')
java -cp "$R8_JAR" com.android.tools.r8.D8 --release --min-api 30 --output build $(find build/classes -name '*.class')
cp build/classes.dex module/hyperbridge.dex
VER=$(sed -n 's/^version=//p' module/module.prop | tr -d '\r')
"$PY" tools/mkzip.py module "build/hyperhdr-bridge-$VER.zip"
