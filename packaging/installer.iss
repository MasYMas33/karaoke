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
; Instalación solo para el usuario: no pide permisos de administrador.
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
; Actualizar: el mismo AppId hace que la versión nueva se instale encima de la anterior,
; en la misma carpeta y sin preguntar dónde. Cierra la app si está abierta.
UsePreviousAppDir=yes
CloseApplications=force
RestartApplications=no

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"

[InstallDelete]
; Al actualizar se reemplazan el código y Python enteros, para no dejar archivos viejos.
; El motor de IA, los modelos, la biblioteca y los ajustes están fuera de esta carpeta.
Type: filesandordirs; Name: "{app}\karaoke_app"
Type: filesandordirs; Name: "{app}\runtime"

[Files]
Source: "..\build\KaraokeIA\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Karaoke IA"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m karaoke_app"; WorkingDir: "{app}"; IconFilename: "{app}\karaoke.ico"
Name: "{autodesktop}\Karaoke IA"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m karaoke_app"; WorkingDir: "{app}"; IconFilename: "{app}\karaoke.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m karaoke_app"; WorkingDir: "{app}"; Description: "Abrir Karaoke IA"; Flags: nowait postinstall skipifsilent
; Actualización desde la app (modo silencioso): volver a abrirla al terminar
Filename: "{app}\runtime\pythonw.exe"; Parameters: "-m karaoke_app"; WorkingDir: "{app}"; Flags: nowait; Check: WizardSilent

[UninstallDelete]
; Tu biblioteca (Música\Karaoke IA) y el motor de IA (%LOCALAPPDATA%\Karaoke IA) no se tocan,
; así una reinstalación no tiene que volver a descargar nada.
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\karaoke_app"
