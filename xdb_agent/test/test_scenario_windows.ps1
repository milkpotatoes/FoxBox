# Scenario (Windows / PowerShell): prefix arg with an embedded space, plus
# forwarded args containing a space, an apostrophe, and a literal embedded
# quote (escaped as \" so the MSVC CRT decodes it to ").
#
# Expected argv to the real tool (after the tool path):
#   -s | xxx xxx | shell | echo | hello I'm jack | and | this is my "cat"
#
# We use Start-Process with a single -ArgumentList string, which PowerShell
# passes verbatim to the process. This bypasses Windows PowerShell 5.1's
# broken native-argument encoder (which strips embedded double-quotes from
# strings passed to native commands). Redirection separates stdout (mock
# output) from xdb's stderr log.
#
# Prereq: xdb.exe (built) copied to $ROOT\adb.exe, and the scenario mock built
# as $ROOT\libs\adb.exe. Adjust $ROOT to your deploy directory.
$ErrorActionPreference = 'Continue'
$ROOT = 'C:\Users\milkp\xdb-test'
Set-Location $ROOT

Write-Output "===== WINDOWS SCENARIO TEST ====="
$env:XDB_ADB_PREFIX = '-s "xxx xxx"'
Write-Output "XDB_ADB_PREFIX = $env:XDB_ADB_PREFIX"

$arglist = 'shell echo "hello I''m jack" and "this is my \"cat\""'
Write-Output "adb $arglist"

$outFile = "$ROOT\mock_out.txt"
$errFile = "$ROOT\mock_err.txt"
Remove-Item $outFile,$errFile -ErrorAction SilentlyContinue
Start-Process -FilePath "$ROOT\adb.exe" -ArgumentList $arglist `
    -RedirectStandardOutput $outFile -RedirectStandardError $errFile `
    -WindowStyle Hidden -Wait

$out = Get-Content $outFile
Write-Output "----- mock received -----"
$out | ForEach-Object { Write-Output $_ }
Write-Output "----- assertions -----"

$lines = @($out)
$script:fail = 0
function Check($label, $index, $expected) {
    $line = $lines | Where-Object { $_ -like "$index`t*" } | Select-Object -First 1
    $actual = if ($null -ne $line) { $line.Substring($index.ToString().Length + 1) } else { $null }
    if ($actual -ceq $expected) { Write-Output "PASS: $label" }
    else { Write-Output "FAIL: $label (want: [$expected] ; got: [$actual])"; $script:fail = 1 }
}
if ($lines[0] -ceq 'argc=8') { Write-Output 'PASS: argc=8' }
else { Write-Output "FAIL: argc (want argc=8 ; got $($lines[0]))"; $script:fail = 1 }
Check 'prefix -s'                 1 '-s'
Check 'prefix xxx xxx one arg'  2 'xxx xxx'
Check 'shell'                   3 'shell'
Check 'echo'                    4 'echo'
Check "hello I'm jack one arg"  5 "hello I'm jack"
Check 'and'                     6 'and'
Check 'this is my "cat" one arg' 7 'this is my "cat"'
if ($script:fail -eq 0) { Write-Output '===== ALL PASS =====' } else { Write-Output '===== FAILURES =====' }
