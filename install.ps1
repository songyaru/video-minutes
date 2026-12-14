# video-minutes 一键安装(Windows / PowerShell)
# 用法: powershell -ExecutionPolicy Bypass -File install.ps1
#       加 -Yes 跳过所有确认
param([switch]$Yes)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
# Windows 控制台默认编码可能带不动中文输出,统一切 UTF-8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"

function Confirm-Action($prompt) {
  if ($Yes) { return $true }
  $ans = Read-Host "$prompt [y/N]"
  return ($ans -match '^[yY]')
}

# ---------- 1. 系统依赖 ----------
Write-Host "`n== 检查系统依赖 =="
# uv/pip --user 装的工具落在 %USERPROFILE%\.local\bin,新终端默认不认
$env:Path = "$env:USERPROFILE\.local\bin;" + $env:Path
$need = @()
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { $need += "ffmpeg" }
if (-not (Get-Command yt-dlp -ErrorAction SilentlyContinue)) { $need += "yt-dlp" }
if (-not (Get-Command whisper-cli -ErrorAction SilentlyContinue)) { $need += "whisper-cli" }
foreach ($dep in $need) {
  Write-Host "缺少 $dep"
  $done = $false
  if ($dep -eq "whisper-cli") {
    if (Confirm-Action "  运行 choco install whisper-cpp ?") {
      choco install whisper-cpp -y
      $done = $true
    }
  } elseif (Confirm-Action "  运行 winget install $dep ?") {
    winget install $dep --accept-source-agreements --accept-package-agreements
    $done = $true
  } elseif ($dep -eq "yt-dlp" -and (Get-Command uv -ErrorAction SilentlyContinue)) {
    # 和 install.sh 对齐:没有 winget 时用 uv 装;uv 把可执行文件放 .local\bin,上面已加进 PATH
    Write-Host "  未找到 winget,改用 uv tool install yt-dlp"
    & uv tool install yt-dlp
    $done = $true
  }
  if (-not $done) {
    Write-Host "  请手动安装 $dep 后重跑" -ForegroundColor Red
    exit 1
  }
  # winget/choco 装完当前会话的 PATH 可能没刷新,重读注册表里的 PATH
  $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
              [System.Environment]::GetEnvironmentVariable("Path", "User")
  if (-not (Get-Command $dep -ErrorAction SilentlyContinue)) {
    Write-Host "  $dep 仍不可用:请开新终端再重跑" -ForegroundColor Red
    exit 1
  }
}

# ---------- 2. Python(3.10-3.12,更新版部分包没有轮子) ----------
Write-Host "`n== 选择 Python =="
$pyExe = $null
$pyPre = @()
$cands = @(
  @("py", "-3.12"), @("py", "-3.11"), @("py", "-3.10"),
  @("python3.12", ""), @("python3.11", ""), @("python3.10", ""),
  @("python", "")
)
foreach ($c in $cands) {
  $exe = $c[0]
  if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
  $pre = @($c[1] | Where-Object { $_ })
  $verOut = (& $exe @pre --version 2>&1 | Out-String).Trim()
  if ($verOut -match 'Python 3\.(\d+)') {
    $minor = [int]$Matches[1]
    if ($minor -ge 10 -and $minor -le 12) { $pyExe = $exe; $pyPre = $pre; break }
  }
}
if (-not $pyExe) {
  Write-Host "  需要 Python 3.10-3.12(更新的版本部分包没有轮子)" -ForegroundColor Red
  Write-Host "  安装: winget install Python.Python.3.12" -ForegroundColor Red
  exit 1
}
Write-Host "  使用 $($pyExe) $($pyPre -join ' ')"

# ---------- 3. venv + Python 包(幂等) ----------
Write-Host "`n== 创建虚拟环境并安装依赖 =="
$pyVenv = Join-Path ".venv" "Scripts\python.exe"
$haveVenv = $false
if (Test-Path $pyVenv) {
  & $pyVenv -c "import av, requests" *> $null
  $haveVenv = ($LASTEXITCODE -eq 0)
}
if ($haveVenv) {
  Write-Host "  .venv 已装好依赖,跳过(要重装: Remove-Item -Recurse -Force .venv)"
} else {
  if (-not (Test-Path ".venv")) {
    & $pyExe @pyPre -m venv .venv
  }
  & $pyVenv -m pip install -U pip
  & $pyVenv -m pip install -r requirements.txt
}

# ---------- 4. 配置 ----------
Write-Host "`n== 生成配置 =="
if (Test-Path "pipeline.env") {
  Write-Host "  pipeline.env 已存在,保留不动"
} else {
  Copy-Item "pipeline.env.example" "pipeline.env"
  Write-Host "  已从模板创建 pipeline.env"
  $ep = Read-Host "  多模态端点地址(如 http://localhost:1234/v1,回车保留默认)"
  if ($ep) {
    $lines = Get-Content "pipeline.env" -Encoding UTF8 |
      ForEach-Object { if ($_ -like "VM_ENDPOINT=*") { "VM_ENDPOINT=$ep" } else { $_ } }
    Set-Content "pipeline.env" -Value $lines -Encoding UTF8
    Write-Host "  VM_ENDPOINT 已写入: $ep"
  }
}

# ---------- 5. 冒烟测试 ----------
Write-Host "`n== 冒烟测试 =="
& $pyVenv -c "import av, requests; print('  Python 包导入 OK')"
if (Get-Command whisper-cli -ErrorAction SilentlyContinue) { Write-Host "  whisper-cli 就绪" } else { Write-Host "  警告: whisper-cli 未找到,ASR 阶段会失败" -ForegroundColor Yellow }
$epLine = Select-String -Path "pipeline.env" -Pattern '^VM_ENDPOINT=' | Select-Object -First 1
if ($epLine) {
  $ep = $epLine.Line.Split("=", 2)[1].Trim()
  if ($ep) {
    try {
      Invoke-WebRequest -Uri ($ep.TrimEnd("/") + "/models") -TimeoutSec 5 -UseBasicParsing *> $null
      Write-Host "  端点可达: $ep"
    } catch {
      Write-Host "  提示: 端点 $ep 现在不通(不算失败,之后可在 pipeline.env 里改)"
    }
  }
}

Write-Host @"

安装完成。下一步:
  .venv\Scripts\python.exe run.py "<视频地址>"
  .venv\Scripts\python.exe batch.py "<url1>" "<url2>"
首次运行需要下载 whisper GGML 模型(约几百 MB):
  New-Item -ItemType Directory -Force -Path "$HOME\models\whisper.cpp"
  Invoke-WebRequest -Uri "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-small.bin" -OutFile "$HOME\models\whisper.cpp\ggml-small.bin"
"@
# yt-dlp 若经 uv 装到 .local\bin,当前终端还找不到它
if ((Get-Command uv -ErrorAction SilentlyContinue) -and (Test-Path "$env:USERPROFILE\.local\bin\yt-dlp.exe")) {
  Write-Host "`n提示: yt-dlp 在 %USERPROFILE%\.local\bin,当前终端还找不到;跑一次 uv tool update-shell 或重开终端即可。"
}