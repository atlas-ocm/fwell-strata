[CmdletBinding()]
param(
    [ValidateSet('default', 'hybrid', 'both')][string]$Variant = 'both',
    [string]$WorkRoot,
    [ValidateRange(1, 1024)][int]$Jobs = 6,
    [string]$CudaRoot = $env:CUDA_PATH,
    [switch]$DryRun,
    [switch]$CheckTools,
    [switch]$AllowDirty
)
$ErrorActionPreference = 'Stop'
$repo = $PSScriptRoot
if (-not $WorkRoot) { $WorkRoot = Join-Path ([IO.Path]::GetPathRoot($repo)) 'fws-build' }
$WorkRoot = [IO.Path]::GetFullPath($WorkRoot)
if (-not $CudaRoot) { $CudaRoot = 'C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8' }
$CudaRoot = [IO.Path]::GetFullPath($CudaRoot)

function Capture([string]$Program, [string[]]$Arguments) {
    $preference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $lines = & $Program @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $preference }
    if ($code -ne 0) { throw "$Program failed ($code): $lines" }
    return ($lines -join "`n").Trim()
}
function JsonFile([string]$Path, $Value) {
    [IO.File]::WriteAllText($Path, (($Value | ConvertTo-Json -Depth 20) + "`n"), (New-Object Text.UTF8Encoding($false)))
}
function Logged([string[]]$Arguments, [string]$Log) {
    $preference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & cmake @Arguments 2>&1 | Tee-Object -FilePath $Log | Out-Host
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $preference }
    if ($code -ne 0) { throw "cmake failed; see $Log" }
}
function Hash([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }

function Get-VcEnvironment([string]$BatchFile) {
    return Capture 'cmd.exe' @('/d','/s','/c',('call "' + $BatchFile + '" >nul && set'))
}
function Test-PrivateIdentifiers([byte[]]$Bytes, [string[]]$Paths, [string[]]$Names) {
    $texts = @([Text.Encoding]::ASCII.GetString($Bytes), [Text.Encoding]::Unicode.GetString($Bytes))
    if ($Bytes.Length -gt 1) { $texts += [Text.Encoding]::Unicode.GetString($Bytes, 1, $Bytes.Length - 1) }
    foreach ($text in $texts) {
        foreach ($path in $Paths) {
            if ($path -and $text.Replace('/', '\').IndexOf($path.Replace('/', '\'), [StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
        }
        foreach ($name in $Names) {
            if ($name -and [regex]::IsMatch($text, '(?<![a-z0-9])' + [regex]::Escape($name) + '(?![a-z0-9])', [Text.RegularExpressions.RegexOptions]::IgnoreCase)) { return $true }
        }
    }
    return $false
}

$inside = Capture 'git' @('-C', $repo, 'rev-parse', '--is-inside-work-tree')
$top = Capture 'git' @('-C', $repo, 'rev-parse', '--show-toplevel')
if ($inside -ne 'true' -or [IO.Path]::GetFullPath($top) -ne [IO.Path]::GetFullPath($repo)) { throw 'Build.ps1 must be at the root of a git checkout.' }
$status = Capture 'git' @('--no-optional-locks', '-C', $repo, 'status', '--porcelain')
$dirty = [bool]$status
if ($dirty -and -not $AllowDirty -and -not $CheckTools) { throw 'Repository is dirty; use -AllowDirty to record an override.' }
$commit = Capture 'git' @('-C', $repo, 'rev-parse', 'HEAD')
$tree = Capture 'git' @('-C', $repo, 'rev-parse', 'HEAD^{tree}')
$variants = @($Variant)
if ($Variant -eq 'both') { $variants = @('default', 'hybrid') }
$options = [ordered]@{
    CMAKE_BUILD_TYPE = 'Release'
    STRATA_ENABLE_CUDA = 'ON'
    CMAKE_CUDA_ARCHITECTURES = '61'
    STRATA_EXPERIMENTAL_SM60 = 'ON'
    STRATA_GEOMETRY = 'q4_lite'
    STRATA_BUILD_TESTS = 'OFF'
    CMAKE_CUDA_COMPILER = (Join-Path $CudaRoot 'bin\nvcc.exe')
    CUDAToolkit_ROOT = $CudaRoot
    CMAKE_EXE_LINKER_FLAGS = '/PDBALTPATH:%_PDB% /Brepro'
}
$programFiles32 = ${env:ProgramFiles(x86)}
if (-not $programFiles32) { $programFiles32 = 'C:\Program Files (x86)' }
$vswhere = Join-Path $programFiles32 'Microsoft Visual Studio\Installer\vswhere.exe'
$missing = @()
foreach ($tool in @('cmake', 'ninja', 'git')) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { $missing += $tool }
}
if (-not (Test-Path -LiteralPath $vswhere)) { $missing += 'vswhere' }
foreach ($tool in @('nvcc.exe', 'cuobjdump.exe')) {
    if (-not (Test-Path -LiteralPath (Join-Path $CudaRoot ('bin\' + $tool)))) { $missing += $tool }
}
$plans = @()
foreach ($v in $variants) {
    $dir = Join-Path $WorkRoot ($commit.Substring(0, 12) + '-' + $v + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fffffff'))
    if (Test-Path -LiteralPath $dir) { throw "Build directory already exists: $dir" }
    $src = Join-Path $dir 'src'
    $build = Join-Path $dir 'build'
    $patches = @()
    if ($v -eq 'hybrid') { $patches = @('patches/hybrid/0001-up32.patch', 'patches/hybrid/0002-zero-copy-combine.patch') }
    $configure = @('-S', (Join-Path $src 'engine'), '-B', $build, '-G', 'Ninja')
    foreach ($key in $options.Keys) { $configure += ('-D' + $key + '=' + $options[$key]) }
    $commands = @(@{program='git'; args=@('-C', $repo, '-c', 'core.autocrlf=false', '-c', 'core.eol=lf', 'archive', '--format=tar', ('--output=' + (Join-Path $dir 'source.tar')), $commit, 'engine/', 'terminal/tools/')},
                  @{program='cmake'; args=@('-E', 'tar', 'xf', (Join-Path $dir 'source.tar')); cwd=$src})
    if ($patches.Count) {
        $commands += @{program='git'; args=@('-C', $repo, '-c', 'core.autocrlf=false', '-c', 'core.eol=lf', 'archive', '--format=tar', ('--output=' + (Join-Path $dir 'patches.tar')), $commit, 'patches/hybrid/')}
        $commands += @{program='cmake'; args=@('-E', 'tar', 'xf', (Join-Path $dir 'patches.tar')); cwd=$dir}
    }
    foreach ($patch in $patches) {
        $commands += @{program='git'; args=@('-C', $src, '-c', 'core.autocrlf=false', 'apply', '--check', (Join-Path $dir $patch))}
        $commands += @{program='git'; args=@('-C', $src, '-c', 'core.autocrlf=false', 'apply', (Join-Path $dir $patch))}
    }
    $commands += @{program='cmake'; args=$configure}
    $commands += @{program='cmake'; args=@('--build', $build, '--target', 'strata', '-j', "$Jobs")}
    $commands += @{program=(Join-Path $CudaRoot 'bin\cuobjdump.exe'); args=@('--list-elf', (Join-Path $build 'strata.exe'))}
    $commands += @{program='dumpbin'; args=@('/dependents', (Join-Path $build 'strata.exe'))}
    $plans += @{variant=$v; directory=$dir; src=$src; build=$build; patches=$patches; options=$options; commands=$commands; configure=$configure}
}
if ($DryRun -and -not $CheckTools) {
    [ordered]@{commit=$commit; tree=$tree; dirty=$dirty; allow_dirty=[bool]$AllowDirty; variants=$plans; missing=$missing} | ConvertTo-Json -Depth 20
    exit 0
}
if ($missing.Count) { throw ('Missing tools: ' + ($missing -join ', ')) }

$saved = @{}
Get-ChildItem Env: | ForEach-Object { $saved[$_.Name] = $_.Value }
$oldLocation = Get-Location
$results = @()
try {
    $install = Capture $vswhere @('-latest', '-products', '*', '-requires', 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64', '-property', 'installationPath')
    if (-not $install) { throw 'Visual C++ x64 tools were not found.' }
    $vcvars = Join-Path $install 'VC\Auxiliary\Build\vcvars64.bat'
    $envText = Get-VcEnvironment $vcvars
    foreach ($line in ($envText -split "`r?`n")) {
        if ($line -match '^([^=]+)=(.*)$') { [Environment]::SetEnvironmentVariable($matches[1], $matches[2], 'Process') }
    }
    $env:NVCC_PREPEND_FLAGS = '--use-local-env'
    $env:CL = '/utf-8'
    # Prevent inherited compiler hooks and caches from reusing objects.
    $env:CCACHE_DISABLE = '1'
    Remove-Item Env:CMAKE_TOOLCHAIN_FILE -ErrorAction SilentlyContinue
    Remove-Item Env:CMAKE_C_COMPILER_LAUNCHER -ErrorAction SilentlyContinue
    Remove-Item Env:CMAKE_CXX_COMPILER_LAUNCHER -ErrorAction SilentlyContinue
    Remove-Item Env:CMAKE_CUDA_COMPILER_LAUNCHER -ErrorAction SilentlyContinue
    foreach ($tool in @('cl.exe', 'dumpbin.exe')) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Missing Visual C++ tool: $tool" }
    }
    if (-not $env:WindowsSDKVersion) { throw 'The Windows SDK was not initialized by vcvars64.' }
    $nvcc = Capture (Join-Path $CudaRoot 'bin\nvcc.exe') @('--version')
    if ($nvcc -notmatch 'release (12\.[0-9]+)\b') { throw 'CUDA nvcc 12.x is required (CUDA 13 dropped sm_61).' }
    $nvccVersion = $matches[1]
    # cl prints its banner to stderr and returns a nonzero code with no input.
    $clText = (& cmd.exe /d /c 'cl 2>&1') -join "`n"
    if ($clText -notmatch '(\d+\.\d+\.\d+(?:\.\d+)?)') { throw 'Cannot read cl version.' }
    $clVersion = $matches[1]
    $versions = @{cmake=(Capture 'cmake' @('--version')).Split("`n")[0]; ninja=(Capture 'ninja' @('--version')); cl=$clVersion; nvcc=$nvccVersion; SDK=$env:WindowsSDKVersion}
    if ($CheckTools) { $versions | ConvertTo-Json; exit 0 }
    foreach ($plan in $plans) {
        $timer = [Diagnostics.Stopwatch]::StartNew()
        # CreateNew establishes ownership; no pre-existing directory is reused or removed.
        if (Test-Path -LiteralPath $plan.directory) { throw 'Build directory already exists.' }
        $null = New-Item -ItemType Directory -Path $plan.directory
        $null = New-Item -ItemType Directory -Path $plan.src
        $env:GIT_CEILING_DIRECTORIES = $plan.directory
        $patchInfo = @()
        foreach ($command in $plan.commands) {
            if ($command.program -eq 'dumpbin' -or $command.program -like '*cuobjdump.exe') { continue }
            if ($command.ContainsKey('cwd')) { Set-Location -LiteralPath $command.cwd } else { Set-Location -LiteralPath $plan.directory }
            if ($command.program -eq 'cmake' -and $command.args[0] -eq '-S') {
                $sources = @(Get-ChildItem -LiteralPath $plan.src -File -Recurse -Force | Sort-Object FullName | ForEach-Object {
                    @{path=$_.FullName.Substring($plan.src.Length + 1).Replace('\', '/'); sha256=(Hash $_.FullName)}
                })
                JsonFile (Join-Path $plan.directory 'sources.sha256.json') $sources
                Logged $command.args (Join-Path $plan.directory 'configure.log')
            } elseif ($command.program -eq 'cmake' -and $command.args[0] -eq '--build') {
                Logged $command.args (Join-Path $plan.directory 'build.log')
            } else { $null = Capture $command.program $command.args }
        }
        foreach ($patch in $plan.patches) { $patchInfo += @{path=$patch; sha256=(Hash (Join-Path $plan.directory $patch))} }
        $cache = @{}
        foreach ($line in (Get-Content -LiteralPath (Join-Path $plan.build 'CMakeCache.txt'))) {
            if ($line -match '^([^/#][^:]*):[^=]+=(.*)$') { $cache[$matches[1]] = $matches[2] }
        }
        foreach ($key in $options.Keys) {
            $actual = $cache[$key]
            $wanted = $options[$key]
            if ($key -in @('CMAKE_CUDA_COMPILER', 'CUDAToolkit_ROOT')) {
                $actual = "$actual".Replace('\', '/').TrimEnd('/')
                $wanted = $wanted.Replace('\', '/').TrimEnd('/')
            }
            if ($actual -cne $wanted) { throw "CMake cache mismatch: $key" }
        }
        if ($cache['CMAKE_GENERATOR'] -ne 'Ninja') { throw 'CMake generator must be Ninja.' }
        foreach ($key in @('CMAKE_C_COMPILER_LAUNCHER', 'CMAKE_CXX_COMPILER_LAUNCHER', 'CMAKE_CUDA_COMPILER_LAUNCHER')) {
            if ($cache[$key]) { throw 'Compiler launchers are not permitted.' }
        }
        $exe = Join-Path $plan.build 'strata.exe'
        $elf = Capture (Join-Path $CudaRoot 'bin\cuobjdump.exe') @('--list-elf', $exe)
        [IO.File]::WriteAllText((Join-Path $plan.directory 'cuobjdump.log'), $elf)
        $images = @([regex]::Matches($elf, '(?m)^\s*ELF file\s+\d+\s*:\s*(.+)$'))
        if (-not $images.Count) { throw 'No CUDA ELF images were found.' }
        foreach ($image in $images) {
            $arch = [regex]::Matches($image.Groups[1].Value, 'sm_\d+')
            if (-not $arch.Count) { throw 'Unrecognized CUDA ELF image.' }
            foreach ($a in $arch) { if ($a.Value -ne 'sm_61') { throw 'CUDA image is not sm_61.' } }
        }
        $dependents = Capture 'dumpbin' @('/dependents', $exe)
        [IO.File]::WriteAllText((Join-Path $plan.directory 'dependents.log'), $dependents)
        $dlls = @([regex]::Matches($dependents, '(?im)^\s*([\w.+-]+\.dll)\s*$') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
        $bytes = [IO.File]::ReadAllBytes($exe)
        if (Test-PrivateIdentifiers $bytes @($repo, $env:USERPROFILE) @($env:USERNAME, $env:COMPUTERNAME)) {
            throw 'Executable contains a private build identifier.'
        }
        $sha = Hash $exe
        $timer.Stop()
        # Only the neutral work directory may appear as an absolute metadata path.
        $recordedOptions = [ordered]@{}
        foreach ($key in $options.Keys) {
            $value = $options[$key]
            if ($key -eq 'CMAKE_CUDA_COMPILER') { $value = 'bin/nvcc.exe' }
            if ($key -eq 'CUDAToolkit_ROOT') { $value = 'CUDA-' + $nvccVersion }
            $recordedOptions[$key] = $value
        }
        JsonFile (Join-Path $plan.directory 'variant-info.json') @{
            variant=$plan.variant; commit=$commit; tree=$tree; dirty=$dirty; allow_dirty=[bool]$AllowDirty
            patches=$patchInfo; versions=$versions; options=$recordedOptions
            exe_sha256=$sha; exe_size=$bytes.Length; sm_61_images=$images.Count; imported_dlls=$dlls; seconds=$timer.Elapsed.TotalSeconds
        }
        $results += "$exe $sha"
    }
} finally {
    Set-Location -LiteralPath $oldLocation.Path
    foreach ($item in @(Get-ChildItem Env:)) {
        if (-not $saved.ContainsKey($item.Name)) { [Environment]::SetEnvironmentVariable($item.Name, $null, 'Process') }
    }
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
}
$results | ForEach-Object { Write-Output $_ }
