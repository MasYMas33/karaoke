; Instalador de Karaoke IA (Inno Setup 6)
; Compilar con:  iscc /DAppVersion=0.1.0 packaging\installer.iss
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{1B96C1FE-07D0-46F0-B8ED-6C28CD6F9223}
AppName=Karaoke IA
AppVersion={#AppVersion}
AppPublisher=Mario
DefaultDirName={localappdata}\Programs\Karaoke IA
DefaultGroupName=Karaoke IA
DisableProgramGroupPage=yes
; Instalación solo para el usuario: no pide permisos de administrador y la app puede
; descargar el motor de IA dentro de su propia carpeta.
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\build\installer
OutputBaseFilename=KaraokeIA-Setup-{#AppVersion}
SetupIconFile=karaoke.ico
UninstallDisplayIcon={app}\karaoke.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"

[Files]
Source: "..\build\KaraokeIA\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Karaoke IA"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m karaoke_app"; WorkingDir: "{app}"; IconFilename: "{app}\karaoke.ico"
Name: "{autodesktop}\Karaoke IA"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m karaoke_app"; WorkingDir: "{app}"; IconFilename: "{app}\karaoke.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m karaoke_app"; WorkingDir: "{app}"; Description: "Abrir Karaoke IA"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Borra también el motor de IA descargado después de instalar. Tu biblioteca (Música\Karaoke IA) no se toca.
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\karaoke_app"
