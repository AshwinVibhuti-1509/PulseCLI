param([switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\dist')).Path
$files = @{}
Get-ChildItem -LiteralPath $root -File -Recurse | ForEach-Object {
    $files[$_.FullName.Substring($root.Length).Replace('\','/')] = $_.FullName
}
$files['/'] = $files['/index.html']
$mime = @{ '.html'='text/html; charset=utf-8'; '.js'='application/javascript'; '.css'='text/css'; '.woff2'='font/woff2'; '.svg'='image/svg+xml'; '.txt'='text/plain' }
$server = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,41819)
$server.ExclusiveAddressUse = $true
$server.Start()
try {
    $url = 'http://127.0.0.1:41819/'
    Write-Host "PulseCLI Studio at $url"
    Write-Host 'Keep this window open. Press Ctrl+C to stop.'
    if (!$NoBrowser) { Start-Process -FilePath $url }
    while ($true) {
        if (!$server.Pending()) { Start-Sleep -Milliseconds 20; continue }
        $client = $server.AcceptTcpClient()
        try {
            $client.ReceiveTimeout = 2000
            $client.SendTimeout = 4000
            $stream = $client.GetStream()
            $reader = [IO.StreamReader]::new($stream,[Text.Encoding]::ASCII)
            $request = $reader.ReadLine()
            $validHost = $false
            while ($line = $reader.ReadLine()) {
                if ($line -eq 'Host: 127.0.0.1:41819') { $validHost = $true }
            }
            $status = '404 Not Found'
            $type = 'text/plain'
            $content = [byte[]]@()
            if ($validHost -and $request -match '^GET ([^ ?]+)(?:\?[^ ]*)? HTTP/1\.[01]$') {
                $file = $files[$Matches[1]]
                if ($file) {
                    $content = [IO.File]::ReadAllBytes($file)
                    $type = $mime[[IO.Path]::GetExtension($file)]
                    $status = '200 OK'
                }
            }
            $head = "HTTP/1.1 $status`r`nConnection: close`r`nCache-Control: no-cache`r`nX-Content-Type-Options: nosniff`r`nContent-Type: $type`r`nContent-Length: $($content.Length)`r`n`r`n"
            $bytes = [Text.Encoding]::ASCII.GetBytes($head)
            $stream.Write($bytes,0,$bytes.Length)
            $stream.Write($content,0,$content.Length)
        } catch [IO.IOException] {
            # A browser may close an unused connection.
        } finally { $client.Dispose() }
    }
} finally { $server.Stop() }
