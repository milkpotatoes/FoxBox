#!/bin/sh
# Scenario (POSIX shell): a prefix arg with an embedded space (quoted), plus
# forwarded args containing a space, an apostrophe, and a backslash-escaped
# literal quote.
#
#   XDB_ADB_PREFIX="-s 'xxx xxx'" adb shell echo "hello I'm jack" and "this is my \"cat\""
#
# Expected argv to the real tool (after the tool path):
#   -s | xxx xxx | shell | echo | hello I'm jack | and | this is my "cat"
#
# Usage:   sh test_scenario_linux.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$(cd "$HERE/.." && pwd)
WRK=${WRK:-/tmp/xdb-scen-linux}
rm -rf "$WRK"; mkdir -p "$WRK/libs"
g++ -std=c++17 -O2 -o "$WRK/xdb"      "$SRC/main.cc"
g++ -std=c++17 -O2 -o "$WRK/libs/adb" "$HERE/scen_mock.cc"
cp "$WRK/xdb" "$WRK/adb"
cd "$WRK"

echo "===== LINUX SCENARIO TEST ====="
echo 'XDB_ADB_PREFIX="-s '"'"'xxx xxx'"'"'" ./adb shell echo "hello I'"'"'m jack" and "this is my \"cat\""'

XDB_ADB_PREFIX="-s 'xxx xxx'" ./adb shell echo "hello I'm jack" and "this is my \"cat\"" 2>/dev/null > out.txt

echo "----- mock received -----"
cat out.txt
echo "----- assertions -----"
fail=0
check() { if grep -qF "$2" out.txt; then echo "PASS: $1"; else echo "FAIL: $1 (want line: $2)"; fail=1; fi; }
check "argc=8 (tool + 7 args)"    "argc=8"
check "prefix -s"                 "$(printf '1\t-s')"
check "prefix xxx xxx one arg"    "$(printf '2\txxx xxx')"
check "shell"                     "$(printf '3\tshell')"
check "echo"                      "$(printf '4\techo')"
check "hello I'm jack one arg"    "$(printf "5\thello I'm jack")"
check "and"                       "$(printf '6\tand')"
check 'this is my "cat" one arg'  "$(printf '7\tthis is my "cat"')"
if [ $fail -eq 0 ]; then echo "===== ALL PASS ====="; else echo "===== FAILURES ====="; exit 1; fi
