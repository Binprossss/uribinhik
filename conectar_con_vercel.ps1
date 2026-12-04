# Conecta Vercel con el motor de IA local mediante un tunel de Cloudflare.
# 1) inicia cuda_ai_service.py  2) abre el tunel  3) valida la URL
# 4) si el CLI de Vercel esta instalado y el proyecto enlazado, actualiza las variables y redespliega.
$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir
$port = 8000

function Test-Local {
    try { return ((Invoke-WebRequest "http://127.0.0.1:$port/api/health" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200) }
    catch { return $false }
}

# --- Clave compartida (Vercel -> tunel -> motor) ---
$keyFile = Join-Path $dir '.urbin_key'
$key = ''
if (Test-Path $keyFile) { $key = (Get-Content $keyFile -Raw).Trim() }
if (-not $key) {
    $bytes = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $key = ($bytes | ForEach-Object { $_.ToString('x2') }) -join ''
    Set-Content -Path $keyFile -Value $key -NoNewline
}
$env:PIMUS_API_KEY = $key

# --- 1. Motor de IA ---
if (Test-Local) {
    Write-Host '[1/4] El motor de IA ya estaba activo en el puerto 8000.'
} else {
    Write-Host '[1/4] Iniciando el motor de IA (la primera vez tarda por la carga del modelo)...'
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'No se encontro Python en el PATH.' }
    Start-Process python -ArgumentList 'cuda_ai_service.py' -WorkingDirectory $dir | Out-Null
    $ok = $false
    for ($i = 0; $i -lt 120; $i++) { if (Test-Local) { $ok = $true; break }; Start-Sleep -Seconds 1 }
    if (-not $ok) { throw 'El motor de IA no respondio en 120 s. Revisa la ventana de Python.' }
}

# --- 2. Tunel ---
$cf = Join-Path $dir 'cloudflared.exe'
if (-not (Test-Path $cf)) {
    $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($cmd) { $cf = $cmd.Source } else { throw 'No se encontro cloudflared.exe ni cloudflared en el PATH.' }
}
$log = Join-Path $env:TEMP 'urbin_cloudflared.log'
Remove-Item $log, "$log.out" -ErrorAction SilentlyContinue
Write-Host '[2/4] Abriendo el tunel de Cloudflare...'
$tun = Start-Process $cf -ArgumentList @('tunnel', '--url', "http://127.0.0.1:$port", '--no-autoupdate') `
    -RedirectStandardError $log -RedirectStandardOutput "$log.out" -WindowStyle Hidden -PassThru

try {
    $url = $null
    for ($i = 0; $i -lt 60 -and -not $url; $i++) {
        Start-Sleep -Seconds 1
        $txt = Get-Content $log -Raw -ErrorAction SilentlyContinue
        if ($txt -match 'https://[a-z0-9-]+\.trycloudflare\.com') { $url = $Matches[0] }
    }
    if (-not $url) { throw "No se obtuvo la URL del tunel. Revisa $log" }

    # --- 3. Validacion ---
    Write-Host "[3/4] Tunel creado: $url  (validando...)"
    $valido = $false
    for ($i = 0; $i -lt 25 -and -not $valido; $i++) {
        try {
            $r = Invoke-WebRequest "$url/api/health" -Headers @{ 'X-API-Key' = $key } -UseBasicParsing -TimeoutSec 8
            if ($r.StatusCode -eq 200) { $valido = $true }
        } catch { Start-Sleep -Seconds 2 }
    }
    if (-not $valido) { Write-Warning 'El tunel aun no responde; puede tardar unos segundos mas en propagarse.' }
    $apiBase = "$url/api/v1"

    # --- 4. Vercel ---
    $ErrorActionPreference = 'Continue'
    $vercel = Get-Command vercel -ErrorAction SilentlyContinue
    $enlazado = Test-Path (Join-Path $dir '.vercel\project.json')
    if ($vercel -and $enlazado) {
        Write-Host '[4/4] Actualizando variables en Vercel y redesplegando...'
        foreach ($par in @(@('URBIN_API_BASE_URL', $apiBase), @('PIMUS_API_KEY', $key))) {
            & vercel env rm $par[0] production -y 2>&1 | Out-Null
            $par[1] | & vercel env add $par[0] production 2>&1 | Out-Null
        }
        & vercel deploy --prod --yes
    } else {
        Write-Host '[4/4] Configura estas variables en Vercel (Settings > Environment Variables > Production):'
        Write-Host ''
        Write-Host "   URBIN_API_BASE_URL = $apiBase"
        Write-Host "   PIMUS_API_KEY      = $key"
        Write-Host ''
        Write-Host '   Luego haz Redeploy. (La URL ya quedo copiada al portapapeles.)'
        try { Set-Clipboard $apiBase } catch {}
        Write-Host '   Tip: con "npm i -g vercel" y "vercel link" en esta carpeta, este script lo hace solo.'
    }

    Write-Host ''
    Write-Host 'Todo listo. Deja esta ventana abierta mientras uses el sitio.'
    Write-Host 'La URL del tunel cambia cada vez que se reinicia; vuelve a ejecutar este script y se actualiza sola.'
    Read-Host 'Presiona Enter para cerrar el tunel'
}
finally {
    if ($tun -and -not $tun.HasExited) { Stop-Process -Id $tun.Id -Force -ErrorAction SilentlyContinue }
}
