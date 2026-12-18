[CmdletBinding()]
param(
  [ValidateSet('GUI','Tournament','Training','Check','Test','Stop','Finish','Export','Import','Profiles','Candidate','Resume')]
  [string]$Action='GUI',
  [ValidateSet('test','final')][string]$Server='test',
  [double]$Hours=12,
  [string]$Profile='A0',
  [string]$Source='',
  [string]$Python=''
)
$ErrorActionPreference='Stop'
if ($Action -eq 'Training' -and $Server -ne 'test') { throw 'Training requires test.' }
$prefix=@()
if (-not $Python) {
    $local=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $local) { $Python=$local }
    elseif (Get-Command py.exe -ErrorAction SilentlyContinue) {
        & py.exe -3.12 -V 2>$null
        if ($LASTEXITCODE -eq 0) { $Python='py.exe'; $prefix=@('-3.12') }
    }
    if (-not $Python) { $Python='python.exe' }
}
& $Python @prefix -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)"
if ($LASTEXITCODE -ne 0) { throw 'Use -Python C:\path\to\Python312\python.exe' }
if ($Action -eq 'Import') { $Source=(Resolve-Path -LiteralPath $Source).Path }
Push-Location -LiteralPath $PSScriptRoot
try {
    switch ($Action) {
        'GUI' { & $Python @prefix -B gui.py }
        'Tournament' { & $Python @prefix -B main.py play --mode Tournament --server $Server --profile $Profile }
        'Training' { & $Python @prefix -B main.py play --mode Training --server test --hours ($Hours.ToString([Globalization.CultureInfo]::InvariantCulture)) --profile $Profile }
        'Check' { & $Python @prefix -B main.py check }
        'Test' { & $Python @prefix -B -m unittest discover -v }
        'Stop' { & $Python @prefix -B main.py stop }
        'Finish' { & $Python @prefix -B main.py stop --finish }
        'Export' { & $Python @prefix -B tools.py export }
        'Import' { & $Python @prefix -B tools.py import $Source }
        'Profiles' { & $Python @prefix -B tools.py list }
        'Candidate' { & $Python @prefix -B tools.py candidate }
        'Resume' { & $Python @prefix -B main.py play --resume $Source }
    }
    if ($LASTEXITCODE -ne 0) { throw "Adaptive Swarm exit $LASTEXITCODE" }
} finally { Pop-Location }
