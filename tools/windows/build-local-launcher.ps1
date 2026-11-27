param([switch]$UpdateDesktopShortcut, [switch]$UseScriptShortcut)
$ErrorActionPreference = 'Stop'
$taskRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
$taskOutput = Join-Path $taskRoot '小说工作台.exe'
$taskCertificateDir = Join-Path $taskRoot 'data/local-signing'
$taskCompiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
if (-not (Test-Path -LiteralPath $taskCompiler)) { throw '缺少 Windows .NET Framework C# 编译器。' }
New-Item -ItemType Directory -Path $taskCertificateDir -Force | Out-Null
$taskStamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
if (Test-Path -LiteralPath $taskOutput) {
    Copy-Item -LiteralPath $taskOutput -Destination (Join-Path $taskCertificateDir ("launcher-before-" + $taskStamp + '.exe'))
}
& $taskCompiler /nologo /target:winexe /platform:anycpu /optimize+ /utf8output /reference:System.Windows.Forms.dll ("/win32manifest:" + (Join-Path $PSScriptRoot 'StudioLauncher.manifest')) ("/out:" + $taskOutput) (Join-Path $PSScriptRoot 'StudioLauncher.cs')
if ($LASTEXITCODE -ne 0) { throw '启动器编译失败。' }

# 只复用本安装登记的证书，不碰其他应用或系统证书；私钥不可导出。
$taskRecord = Join-Path $taskCertificateDir 'signing.json'
$taskCert = $null
if (Test-Path -LiteralPath $taskRecord) {
    $taskOldRecord = Get-Content -LiteralPath $taskRecord -Raw | ConvertFrom-Json
    $taskCert = Get-Item -LiteralPath ("Cert:/CurrentUser/My/" + $taskOldRecord.thumbprint) -ErrorAction SilentlyContinue
    if ($taskCert -and ($taskCert.NotAfter -le (Get-Date).AddDays(30) -or -not $taskCert.HasPrivateKey -or $taskCert.Subject -ne 'CN=小说工作台（本机自用）')) { throw '现有本机签名证书失效或不匹配，请先检查登记记录。' }
}
if (-not $taskCert) {
    $taskCert = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=小说工作台（本机自用）' -FriendlyName '小说工作台本机代码签名' -CertStoreLocation 'Cert:/CurrentUser/My' -KeyAlgorithm RSA -KeyLength 3072 -HashAlgorithm SHA256 -KeyExportPolicy NonExportable -NotAfter (Get-Date).AddYears(3)
}
$taskPublicFile = Join-Path $taskCertificateDir 'publisher.cer'
Export-Certificate -Cert $taskCert -FilePath $taskPublicFile -Force | Out-Null
# 当前用户的 Root 用于验证自签名链，TrustedPublisher 记录明确认可的发布者。
foreach ($taskStore in @('Root','TrustedPublisher')) {
    if (-not (Test-Path -LiteralPath ("Cert:/CurrentUser/" + $taskStore + '/' + $taskCert.Thumbprint))) {
        $taskStoreObject = New-Object Security.Cryptography.X509Certificates.X509Store($taskStore, 'CurrentUser')
        try { $taskStoreObject.Open('ReadWrite'); $taskStoreObject.Add($taskCert) } finally { $taskStoreObject.Close() }
    }
}
$taskSignature = Set-AuthenticodeSignature -LiteralPath $taskOutput -Certificate $taskCert -HashAlgorithm SHA256
$taskVerified = Get-AuthenticodeSignature -LiteralPath $taskOutput
if ($taskVerified.Status -ne 'Valid') { throw ("本机签名验证失败：" + $taskVerified.Status) }

if ($UpdateDesktopShortcut) {
    $taskDesktop = [Environment]::GetFolderPath('Desktop')
    $taskShortcutPath = Join-Path $taskDesktop '小说工作台.lnk'
    if (Test-Path -LiteralPath $taskShortcutPath) {
        Copy-Item -LiteralPath $taskShortcutPath -Destination (Join-Path $taskCertificateDir ("desktop-before-" + $taskStamp + '.lnk'))
    }
    $taskShell = New-Object -ComObject WScript.Shell
    $taskShortcut = $taskShell.CreateShortcut($taskShortcutPath)
    # 本机 EXE 继承低完整性标记时无法正常拉起浏览器，可保留原脚本入口。
    $taskShortcut.TargetPath = if ($UseScriptShortcut) { Join-Path $taskRoot '启动小说工作台.cmd' } else { $taskOutput }
    $taskShortcut.Arguments = ''
    $taskShortcut.WorkingDirectory = $taskRoot
    $taskShortcut.Description = if ($UseScriptShortcut) { '小说工作台 · 一键启动' } else { '小说工作台 · 本机已签名启动器' }
    $taskShortcut.WindowStyle = if ($UseScriptShortcut) { 7 } else { 1 }
    $taskShortcut.Save()
}
$taskResult = [ordered]@{ publisher=$taskCert.Subject; thumbprint=$taskCert.Thumbprint; expires=$taskCert.NotAfter.ToString('o'); executable=$taskOutput; signature=$taskVerified.Status.ToString(); sha256=(Get-FileHash -LiteralPath $taskOutput -Algorithm SHA256).Hash; trust_scope='CurrentUser'; private_key_exportable=$false; desktop_updated=[bool]$UpdateDesktopShortcut }
$taskResult | ConvertTo-Json | Set-Content -LiteralPath $taskRecord -Encoding utf8
$taskResult | ConvertTo-Json
