# Windows PowerShell 5.1。只替换便携版的两项程序文件，不解压到正在使用的目录。
param([int]$ParentId, [string]$Root, [string]$Archive, [string]$Digest, [string]$Version,
      [string]$CurrentVersion, [string]$Ready)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression
$program = 'WanxiangDownloader.exe'
$marker = '_internal\product-version.txt'

function Expand-Package([string]$Archive, [string]$Digest, [string]$Version, [string]$Destination) {
    # 校验和解压始终使用同一个只读、禁止并发写入和删除的文件句柄。
    $file = [IO.File]::OpenRead($Archive)
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        if ($file.Length -gt 1GB -or [BitConverter]::ToString($sha.ComputeHash($file)).Replace('-', '') -ne $Digest) {
            throw '便携包 SHA-256 校验失败或文件过大'
        }
        $file.Position = 0
        $zip = [IO.Compression.ZipArchive]::new($file, [IO.Compression.ZipArchiveMode]::Read)
        if ($zip.Entries.Count -gt 4096) { throw '便携包文件过多' }
        $prefix = '万象下载器/'
        $names = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        $buffer = [byte[]]::new(256KB)
        $total = 0L
        foreach ($entry in $zip.Entries) {
            $name = $entry.FullName
            if (!$name.StartsWith($prefix, [StringComparison]::Ordinal)) { throw '便携包根目录不符' }
            $name = $name.Substring($prefix.Length)
            $type = ($entry.ExternalAttributes -shr 16) -band 0xf000
            if (($name -cne $program -and !$name.StartsWith('_internal/', [StringComparison]::Ordinal)) -or
                $type -notin 0, 0x8000 -or ($entry.ExternalAttributes -band 0x410) -or !$names.Add($name)) {
                throw '便携包含有重复文件、链接或程序以外的文件'
            }
            foreach ($part in $name.Split('/')) {
                if (!$part -or $part -match '[\\<>:"|?*~\x00-\x1f]|[. ]$|^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(\.|$)') {
                    throw '便携包内的文件名不安全'
                }
            }
            $total += $entry.Length
            if ($entry.Length -gt 512MB -or $total -gt 2GB) { throw '解压后数据过大' }
            $path = [IO.Path]::GetFullPath([IO.Path]::Combine($Destination, $name))
            if (!$path.StartsWith($Destination + '\', [StringComparison]::OrdinalIgnoreCase)) {
                throw '文件超出暂存目录'
            }
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
            $inputStream = $entry.Open()
            try {
                $output = [IO.File]::Open($path, [IO.FileMode]::CreateNew)
                try {
                    $left = $entry.Length
                    while (($n = $inputStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                        $left -= $n
                        if ($left -lt 0) { throw '解压大小异常' }
                        $output.Write($buffer, 0, $n)
                    }
                    if ($left -ne 0) { throw '便携包不完整' }
                } finally { $output.Dispose() }
            } finally { $inputStream.Dispose() }
        }
    } finally {
        if ($zip) { $zip.Dispose() }
        $sha.Dispose()
        $file.Dispose()
    }
    foreach ($required in $program, $marker, '_internal\base_library.zip', '_internal\PySide6\Qt6Core.dll') {
        if (![IO.FileInfo]::new("$Destination\$required").Length) { throw "缺少程序文件 $required" }
    }
    if ([IO.FileInfo]::new("$Destination\$marker").Length -gt 64 -or
        [IO.File]::ReadAllText("$Destination\$marker").Trim() -cne $Version) { throw '便携包版本不符' }
    $reader = [IO.BinaryReader]::new([IO.File]::OpenRead("$Destination\$program"))
    try {
        if ($reader.ReadUInt16() -ne 0x5a4d) { throw '程序格式错误' }
        $reader.BaseStream.Position = 60
        $reader.BaseStream.Position = $reader.ReadUInt32()
        if ($reader.ReadUInt32() -ne 0x4550 -or $reader.ReadUInt16() -ne 0x8664) { throw '需要 Windows x64 便携包' }
    } finally { $reader.Dispose() }
}

function Assert-LocalPath([string]$Path) {
    if ([IO.File]::GetAttributes($Path) -band [IO.FileAttributes]::ReparsePoint) { throw "不能更新链接目录或文件 $Path" }
}

function Get-Inventory([string]$Dir, [string]$Base = $Dir) {
    Assert-LocalPath $Dir
    foreach ($entry in [IO.DirectoryInfo]::new($Dir).GetFileSystemInfos()) {
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "目录中有链接 $Dir" }
        $rel = $entry.FullName.Substring($Base.Length + 1)
        if ($entry -is [IO.DirectoryInfo]) {
            $rel + '\'
            Get-Inventory $entry.FullName $Base
        } elseif ($rel -ne '.wanxiang-files') {
            "$rel|$($entry.Length)|$($entry.LastWriteTimeUtc.Ticks)"
        }
    }
}

function Get-Manifest([string]$Dir) {
    $items = [string[]]@(Get-Inventory $Dir)
    [Array]::Sort($items, [StringComparer]::Ordinal)
    return 'WanxiangDownloader previous version' + [Environment]::NewLine + ($items -join [Environment]::NewLine)
}

function Assert-Backup([string]$Previous) {
    # 未知的同名目录、后来加过文件或包含链接的备份都交用户处理。
    $inventory = Get-Manifest $Previous
    if (![IO.File]::Exists("$Previous\$program") -or ![IO.File]::Exists("$Previous\$marker") -or
        ![IO.File]::Exists("$Previous\.wanxiang-files") -or
        [IO.File]::ReadAllText("$Previous\.wanxiang-files") -cne $inventory) {
        throw "请先移走原有备份目录 $Previous"
    }
}

function Assert-Installation {
    if ($Root -notmatch '^[A-Za-z]:\\.' -or [IO.Path]::GetFullPath($Root) -ne $Root -or
        [IO.Directory]::GetFiles($Root, 'unins*.exe').Length -or
        $Version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$' -or [version]$Version -le [version]$CurrentVersion) {
        throw '当前目录或目标版本不符合便携版更新条件'
    }
    foreach ($path in $Root, "$Root\$program", "$Root\_internal", "$Root\$marker") { Assert-LocalPath $path }
    if ([IO.File]::ReadAllText("$Root\$marker").Trim() -cne $CurrentVersion) { throw '当前版本已变化，请重新检查更新' }
}

function Move-Component([string]$From, [string]$To) {
    Assert-LocalPath $From
    if ([IO.Directory]::Exists($From)) { [IO.Directory]::Move($From, $To) }
    else { [IO.File]::Move($From, $To) }
}

function Install-Package {
    Assert-Installation
    $previous = "$Root\.wanxiang-previous"
    $stage = "$Root\.wx-" + [guid]::NewGuid().ToString('N')
    $keep = $false
    [void][IO.Directory]::CreateDirectory($stage)
    try {
        Expand-Package $Archive $Digest $Version "$stage\new"
        Assert-Installation
        [void][IO.Directory]::CreateDirectory("$stage\old")
        $undo = [Collections.Stack]::new()
        try {
            # 每次移动成功后才登记逆操作，任何一步失败都按相反顺序恢复。
            $moves = @(
                if ([IO.Directory]::Exists($previous)) {
                    Assert-Backup $previous
                    ,@($previous, "$stage\previous")
                }
                ,@("$Root\$program", "$stage\old\$program")
                ,@("$Root\_internal", "$stage\old\_internal")
                ,@("$stage\new\_internal", "$Root\_internal")
                ,@("$stage\new\$program", "$Root\$program")
                ,@("$stage\old", $previous)
            )
            foreach ($pair in $moves) {
                Move-Component $pair[0] $pair[1]
                $undo.Push($pair)
            }
            [IO.File]::WriteAllText("$previous\.wanxiang-files", (Get-Manifest $previous))
            $start = [Diagnostics.ProcessStartInfo]::new("$Root\$program")
            $start.WorkingDirectory = $Root
            $start.UseShellExecute = $false
            $start.EnvironmentVariables['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
            $app = [Diagnostics.Process]::Start($start)
            if ($app.WaitForExit(2000) -and $app.ExitCode -ne 0) { throw '新版启动失败' }
        } catch {
            while ($undo.Count) {
                $pair = $undo.Pop()
                try { Move-Component $pair[1] $pair[0] }
                catch { $keep = $true }
            }
            if ($keep) { throw "自动恢复未完成，请保留并检查 $previous 和 $stage" }
            throw
        }
    } finally {
        if (!$keep) {
            # 仅清理本次生成的临时目录。绝不递归删除程序根目录或未知备份。
            Assert-LocalPath $Root
            if ([IO.Directory]::Exists("$stage\previous")) { Assert-Backup "$stage\previous" }
            [void](Get-Inventory $stage)
            [IO.Directory]::Delete($stage, $true)
        }
    }
}

# 载入脚本时只定义函数，便于在隔离目录里测试解压和回滚。
if ($MyInvocation.InvocationName -ne '.') {
    Assert-Installation
    $parent = [Diagnostics.Process]::GetProcessById($ParentId)
    [void]$parent.Handle
    $event = [Threading.EventWaitHandle]::OpenExisting($Ready)
    [void]$event.Set()
    $event.Dispose()
    try {
        if (!$parent.WaitForExit(120000)) { throw '程序尚未退出，已取消更新' }
        Install-Package
    } catch {
        Add-Type -AssemblyName System.Windows.Forms
        [void][Windows.Forms.MessageBox]::Show($_.Exception.Message, '万象下载器 · 便携版更新异常')
        exit 1
    }
}
