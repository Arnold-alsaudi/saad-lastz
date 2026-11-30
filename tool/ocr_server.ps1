# Long-running Windows OCR worker. Reads one image path per line on stdin and writes one JSON line:
#   {"lines":[{"text":"...","x":..,"y":..,"w":..,"h":..}, ...]}
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(); $task.Result }

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
[Console]::Out.WriteLine('{"ready":true}')
[Console]::Out.Flush()

while ($true) {
    $path = [Console]::In.ReadLine()
    if ($null -eq $path -or $path -eq 'quit') { break }
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = @()
        foreach ($line in $result.Lines) {
            $x1 = 1e9; $y1 = 1e9; $x2 = 0; $y2 = 0
            foreach ($word in $line.Words) {
                $r = $word.BoundingRect
                $x1 = [Math]::Min($x1, [double]$r.X); $y1 = [Math]::Min($y1, [double]$r.Y)
                $x2 = [Math]::Max($x2, [double]$r.X + [double]$r.Width); $y2 = [Math]::Max($y2, [double]$r.Y + [double]$r.Height)
            }
            $lines += @{ text = $line.Text; x = [int]$x1; y = [int]$y1; w = [int]($x2 - $x1); h = [int]($y2 - $y1) }
        }
        $stream.Dispose()
        [Console]::Out.WriteLine((ConvertTo-Json @{ lines = $lines } -Compress -Depth 4))
    } catch {
        [Console]::Out.WriteLine((ConvertTo-Json @{ error = $_.Exception.Message; lines = @() } -Compress))
    }
    [Console]::Out.Flush()
}
