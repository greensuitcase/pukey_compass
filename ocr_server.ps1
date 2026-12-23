param()
# 常驻 OCR 服务：从 stdin 读图片路径（一行一个），把词框 JSON（一行）写到 stdout。
# 常驻进程省掉每次 0.4s 的 PowerShell 启动，适合插件每帧多次取词。
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]

function Await($op, $type) {
  $m = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
  })[0]
  $task = $m.MakeGenericMethod($type).Invoke($null, @($op))
  $task.Wait()
  $task.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
  [Console]::Out.WriteLine('{"error":"no-ocr-engine"}')
  [Console]::Out.Flush()
  exit 1
}

while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  $path = $line.Trim()
  if ($path -eq '') { continue }
  if ($path -eq '__quit__') { break }
  try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $out = @()
    foreach ($l in $res.Lines) { foreach ($w in $l.Words) {
      $r = $w.BoundingRect
      $out += [pscustomobject]@{ text = $w.Text; x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height }
    } }
    if ($out.Count -eq 0) { [Console]::Out.WriteLine('[]') }
    else { [Console]::Out.WriteLine(($out | ConvertTo-Json -Compress)) }
    [Console]::Out.Flush()
    $stream.Dispose()
  } catch {
    [Console]::Out.WriteLine('[]')
    [Console]::Out.Flush()
  }
}
