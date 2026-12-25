# Construye la carpeta portable de Karaoke IA con Python incluido.
# Uso (en Windows, PowerShell):  .\packaging\build_windows.ps1
# Resultado: build\KaraokeIA\  (luego Inno Setup crea el instalador con packaging\installer.iss)
param([switch]$Verificar)
$ErrorActionPreference = "Stop"
$PyVersion = "3.12.10"
$Root = Split-Path -Parent $PSScriptRoot
$Build = Join-Path $Root "build"
$Dist = Join-Path $Build "KaraokeIA"
$Runtime = Join-Path $Dist "runtime"

if (Test-Path $Dist) { Remove-Item -Recurse -Force $Dist }
New-Item -ItemType Directory -Force -Path $Runtime | Out-Null

# 1. Python embebido oficial
$zip = Join-Path $Build "python-embed.zip"
if (-not (Test-Path $zip)) {
    Invoke-WebRequest "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip" -OutFile $zip
}
Expand-Archive $zip -DestinationPath $Runtime -Force

# 2. Activar site-packages y añadir la carpeta de la app al path
$pth = Get-ChildItem $Runtime -Filter "python3*._pth" | Select-Object -First 1
$zipName = (Get-ChildItem $Runtime -Filter "python3*.zip" | Select-Object -First 1).Name
Set-Content -Path $pth.FullName -Encoding ascii -Value @($zipName, ".", "Lib\site-packages", "..", "import site")

# 3. pip y dependencias
$py = Join-Path $Runtime "python.exe"
Invoke-WebRequest "https://bootstrap.pypa.io/get-pip.py" -OutFile (Join-Path $Build "get-pip.py")
& $py (Join-Path $Build "get-pip.py") --no-warn-script-location
if ($LASTEXITCODE -ne 0) { throw "get-pip falló" }
# 0.19.2: con -c constraints.txt cada librería va con la versión exacta probada
$Constraints = Join-Path $PSScriptRoot "constraints.txt"
& $py -m pip install --no-warn-script-location -r (Join-Path $PSScriptRoot "requirements-bundle.txt") -c $Constraints
if ($LASTEXITCODE -ne 0) { throw "pip install falló" }
& $py -m pip install --no-warn-script-location --no-deps -r (Join-Path $PSScriptRoot "requirements-nodeps.txt") -c $Constraints
if ($LASTEXITCODE -ne 0) { throw "pip install (sin dependencias) falló" }

# 4. Librerías de Visual C++ que necesita PyTorch (despliegue local permitido por Microsoft)
foreach ($dll in "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "concrt140.dll", "vcomp140.dll") {
    $src = Join-Path $env:WINDIR "System32\$dll"
    if (Test-Path $src) { Copy-Item $src $Runtime -Force }
}

# 5. Código de la app
Copy-Item -Recurse (Join-Path $Root "karaoke_app") $Dist
Get-ChildItem $Dist -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
Copy-Item (Join-Path $PSScriptRoot "karaoke.ico") $Dist
Copy-Item (Join-Path $Root "README.md") $Dist
Set-Content -Path (Join-Path $Dist "instalado.txt") -Value "Instalado con el instalador de Karaoke IA"

# 5b. cloudflared (0.19): conexión gratuita por internet para el modo fiesta sin wifi.
#     Solo se mete si lleva la firma digital válida de Cloudflare.
$Tools = Join-Path $Dist "herramientas"
New-Item -ItemType Directory -Force -Path $Tools | Out-Null
$cf = Join-Path $Tools "cloudflared.exe"
Invoke-WebRequest "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe" -OutFile $cf
$sig = Get-AuthenticodeSignature -LiteralPath $cf
if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Cloudflare") {
    throw "cloudflared.exe no lleva una firma válida de Cloudflare ($($sig.Status))"
}
& $cf --version
if ($LASTEXITCODE -ne 0) { throw "cloudflared.exe no arranca" }

# 5c. slskd (0.22): descarga de Soulseek lo que piden los invitados. Programa aparte y sin modificar
#     (AGPL-3.0: su LICENSE va en la misma carpeta). Versión fija; no lleva firma digital.
$SlskdVersion = "0.26.2"
$zip = Join-Path $Build "slskd.zip"
Invoke-WebRequest "https://github.com/slskd/slskd/releases/download/$SlskdVersion/slskd-$SlskdVersion-win-x64.zip" -OutFile $zip
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash
Write-Host "slskd $SlskdVersion SHA256: $hash"
if ($hash -ne "FFE186ECBEDCE15BF19B6A690C6213C669F34ACC793EF53AA92390A5CD9C48F0") { throw "El zip de slskd no es el esperado" }
$Slskd = Join-Path $Tools "slskd"
Expand-Archive $zip -DestinationPath $Slskd -Force
Set-Content -Path (Join-Path $Slskd "CODIGO-FUENTE.txt") -Encoding utf8 -Value "slskd $SlskdVersion, sin modificar. Licencia AGPL-3.0 (ver LICENSE). Codigo: https://github.com/slskd/slskd/tree/$SlskdVersion"
if (-not (Test-Path (Join-Path $Slskd "LICENSE"))) { throw "Falta la licencia de slskd" }
& $py (Join-Path $Root "herramientas\probar_slskd.py")
if ($LASTEXITCODE -ne 0) { throw "slskd no arranca desde la app" }

# 6. Comprobación: la app importa sin errores (sin PyTorch todavía)
Push-Location $Dist
& $py -c "import importlib.util as u, karaoke_app.app, karaoke_app.separation, karaoke_app.engine_setup, karaoke_app.alignment, karaoke_app.lyrics_search, karaoke_app.transform, karaoke_app.video, karaoke_app.party, karaoke_app.tunnel, karaoke_app.bgm, karaoke_app.ui.party_panel, karaoke_app.profiles, karaoke_app.ui.profiles_dialog, karaoke_app.ui.lyrics_style_dialog, segno, transformers, pedalboard, av, sentry_sdk, karaoke_app.error_reports; assert __import__('pathlib').Path(karaoke_app.party.PAGE_FILE).exists(); assert karaoke_app.tunnel.bundled_path().is_file(); assert u.find_spec('julius') and u.find_spec('demucs.apply'); print('Importaciones OK')"
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) { throw "La app no importa correctamente" }

# 7. Con -Verificar: instala PyTorch para CPU en una carpeta aparte (no va en el instalador) y
#    comprueba que Demucs, RoFormer y los modelos de letra (transformers) cargan con todas sus dependencias.
if ($Verificar) {
    $tmpTorch = Join-Path $Build "torch-cpu"
    & $py -m pip install --no-warn-script-location --target $tmpTorch torch --index-url https://download.pytorch.org/whl/cpu
    if ($LASTEXITCODE -ne 0) { throw "No se pudo instalar torch de prueba" }
    # El Python embebido ignora PYTHONPATH (por el archivo ._pth): se añade la ruta desde el código
    Push-Location $Dist
    & $py -c "import sys; sys.path.insert(0, r'$tmpTorch'); import demucs.pretrained, demucs.apply, julius; from audio_separator.separator import Separator; import audio_separator.separator.architectures.mdxc_separator, audio_separator.separator.uvr_lib_v5.roformer.mel_band_roformer, audio_separator.separator.uvr_lib_v5.roformer.bs_roformer; from transformers import Wav2Vec2ForCTC, WhisperForConditionalGeneration, pipeline; import karaoke_app.alignment; print('Motor de IA OK')"
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { throw "Faltan dependencias del motor de IA" }
}
Write-Host "Carpeta lista en $Dist"
