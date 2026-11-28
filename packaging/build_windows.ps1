# Construye la carpeta portable de Karaoke IA con Python incluido.
# Uso (en Windows, PowerShell):  .\packaging\build_windows.ps1
# Resultado: build\KaraokeIA\  (luego Inno Setup crea el instalador con packaging\installer.iss)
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
& $py -m pip install --no-warn-script-location -r (Join-Path $PSScriptRoot "requirements-bundle.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install falló" }
& $py -m pip install --no-warn-script-location --no-deps "demucs>=4.1.0" julius
if ($LASTEXITCODE -ne 0) { throw "pip install demucs falló" }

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

# 6. Comprobación: la app importa sin errores (sin PyTorch todavía)
Push-Location $Dist
& $py -c "import importlib.util as u, karaoke_app.app, karaoke_app.separation, karaoke_app.engine_setup, karaoke_app.alignment, karaoke_app.lyrics_search, transformers; assert u.find_spec('julius') and u.find_spec('demucs.apply'); print('Importaciones OK')"
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) { throw "La app no importa correctamente" }
Write-Host "Carpeta lista en $Dist"
