# =============================================================================
# build.ps1 —— tuxun-monitor-extension.jar 一键编译打包脚本
#
# 用法：  powershell -ExecutionPolicy Bypass -File .\build.ps1
# 产物：  dist\tuxun-monitor-extension.jar
# 依赖：  JDK 21+（默认取 C:\Program Files\Java\jdk-25，可用 $env:JAVA_HOME 覆盖）
#         montoya-api（编译期依赖，不打进最终 jar；脚本自动从 Maven 仓库下载）
# =============================================================================
$ErrorActionPreference = 'Stop'

$root = $PSScriptRoot
if (-not $root) { $root = Split-Path -Parent $MyInvocation.MyCommand.Path }

# ---- JDK 定位 ----
$jdk = if ($env:JAVA_HOME) { $env:JAVA_HOME } else { 'C:\Program Files\Java\jdk-25' }
$javac = Join-Path $jdk 'bin\javac.exe'
$jarExe = Join-Path $jdk 'bin\jar.exe'
if (-not (Test-Path $javac)) { throw "找不到 javac: $javac（请安装 JDK 或设置 JAVA_HOME）" }
if (-not (Test-Path $jarExe)) { throw "找不到 jar: $jarExe" }
Write-Host "[build] JDK: $jdk"

# ---- montoya-api 依赖下载（仅编译用，不打包进 jar）----
$montoyaVer = '2026.7'
$artifact = "montoya-api-$montoyaVer.jar"
$libDir = Join-Path $root 'lib'
$montoyaJar = Join-Path $libDir $artifact
New-Item -ItemType Directory -Force -Path $libDir | Out-Null

if (-not (Test-Path $montoyaJar)) {
    $urls = @(
        "https://repo1.maven.org/maven2/net/portswigger/burp/extensions/montoya-api/$montoyaVer/$artifact",
        "https://maven.aliyun.com/repository/central/net/portswigger/burp/extensions/montoya-api/$montoyaVer/$artifact",
        "https://repo.huaweicloud.com/repository/maven/net/portswigger/burp/extensions/montoya-api/$montoyaVer/$artifact"
    )
    $ok = $false
    foreach ($u in $urls) {
        try {
            Write-Host "[build] 下载 $u"
            Invoke-WebRequest -Uri $u -OutFile $montoyaJar -UseBasicParsing -TimeoutSec 120
            $ok = $true
            Write-Host "[build] 下载成功: $montoyaJar"
            break
        } catch {
            Write-Warning "[build] 下载失败 $u : $($_.Exception.Message)"
        }
    }
    if (-not $ok) { throw "montoya-api $montoyaVer 从所有镜像下载失败" }
} else {
    Write-Host "[build] 已存在依赖: $montoyaJar"
}

# ---- 清理 / 准备输出目录 ----
$buildDir = Join-Path $root 'build'
$classesDir = Join-Path $buildDir 'classes'
$distDir = Join-Path $root 'dist'
if (Test-Path $buildDir) { Remove-Item -Recurse -Force $buildDir }
New-Item -ItemType Directory -Force -Path $classesDir, $distDir | Out-Null

# ---- 编译（--release 21 兼容 Burp 内置 JRE；UTF-8 源码）----
$sources = @(Get-ChildItem -Recurse -Filter '*.java' (Join-Path $root 'src') | ForEach-Object { $_.FullName })
if ($sources.Count -eq 0) { throw "src\ 下没有 .java 源文件" }
Write-Host "[build] 编译 $($sources.Count) 个源文件 ..."

& $javac --release 21 -encoding UTF-8 -cp $montoyaJar -d $classesDir @sources
$javacExit = $LASTEXITCODE
Write-Host "[build] javac 退出码: $javacExit"
if ($javacExit -ne 0) { throw "javac 编译失败，退出码 $javacExit" }

# ---- MANIFEST.MF（入口类声明，见 BUILD-NOTES.md 的依据说明）----
$manifest = Join-Path $buildDir 'MANIFEST.MF'
@(
    'Manifest-Version: 1.0'
    'Burp-Extension-Class: com.tuxun.monitor.TuxunMonitorExtension'
    'Implementation-Title: tuxun-monitor-extension'
    'Implementation-Version: 1.0.0'
    'Created-By: build.ps1 (javac/jar from JDK 25)'
) | Set-Content -Path $manifest -Encoding ASCII

# ---- 打包（montoya-api 不打入最终 jar）----
$outJar = Join-Path $distDir 'tuxun-monitor-extension.jar'
& $jarExe --create --file $outJar --manifest $manifest -C $classesDir .
$jarExit = $LASTEXITCODE
Write-Host "[build] jar 退出码: $jarExit"
if ($jarExit -ne 0) { throw "jar 打包失败，退出码 $jarExit" }

Write-Host "[build] 产物: $outJar"
Write-Host '[build] 完成。可在 Burp: Extensions > Installed > Add > Java 中加载该 jar。'
