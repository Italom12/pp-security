; Instalador do PP Security (Inno Setup 6). Gera UM único .exe com tudo dentro:
; programa, bibliotecas, ffmpeg e modelos de IA. Gerado pelo empacotar\gerar_exe.bat.
#define AppName "PP Security"
#define AppExe "PP Security.exe"
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6B1C7E52-3F0A-4C8B-9E55-3A7D2C9E41B0}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=PP Security
AppCopyright=Copyright (C) 2026 PP Security
VersionInfoVersion={#AppVersion}
VersionInfoDescription=Instalador do {#AppName}
VersionInfoProductName={#AppName}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
OutputDir=saida
#ifdef SemLicenca
OutputBaseFilename=PP_Security_Instalador_{#AppVersion}_SEM_LICENCA
#else
OutputBaseFilename=PP_Security_Instalador_{#AppVersion}
#endif
SetupIconFile=..\ppsecurity\ui\assets\app.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
WizardSizePercent=110
WizardImageFile=arte\lateral.bmp,arte\lateral_200.bmp
WizardSmallImageFile=arte\topo.bmp,arte\topo_200.bmp
WizardImageStretch=no
WizardImageBackColor=$321A0D
; Um arquivo só (sem dividir em discos), bem comprimido.
DiskSpanning=no
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
PrivilegesRequired=admin
; Fecha o programa aberto antes de atualizar.
CloseApplications=force
RestartApplications=no

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Messages]
ptbr.WelcomeLabel1=Bem-vindo ao PP Security
ptbr.WelcomeLabel2=Este assistente instala o PP Security {#AppVersion} neste computador.%n%nTudo o que o programa precisa já vem neste instalador: vídeo, gravação e os modelos de inteligência artificial. Não é preciso internet.%n%nFeche outros programas antes de continuar.
ptbr.FinishedHeadingLabel=PP Security instalado
ptbr.FinishedLabel=O PP Security está pronto para usar.%n%nNa primeira vez, crie o usuário administrador e cadastre os dispositivos (ou importe a planilha).

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na área de trabalho"; GroupDescription: "Atalhos:"
Name: "startup"; Description: "Abrir o PP Security ao ligar o Windows (recomendado para manter as gravações e alarmes ativos)"; GroupDescription: "Inicialização:"; Flags: unchecked

[Dirs]
; Dados (banco, cadastros, gravações padrão) ficam aqui; todos os usuários do PC podem gravar.
Name: "{commonappdata}\{#AppName}"; Permissions: users-modify

[InstallDelete]
; Atualização: apaga as bibliotecas da versão anterior antes de copiar as novas, para não
; misturar arquivos de versões diferentes do Qt. Os dados ficam em {commonappdata}, não aqui.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\{#AppName}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon
Name: "{commonstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: startup

[Run]
Filename: "{app}\{#AppExe}"; Description: "Abrir o {#AppName} agora"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal\__pycache__"

[Code]
// Ao desinstalar, pergunta se apaga também os dados (cadastros, eventos, gravações padrão).
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{commonappdata}\{#AppName}');
    if DirExists(DataDir) then
      if MsgBox('Apagar também os dados do PP Security?' + #13#10#13#10 +
                'Isso remove usuários, câmeras cadastradas, pessoas, veículos, eventos, ' +
                'licenças e as gravações guardadas em:' + #13#10 + DataDir + #13#10#13#10 +
                'Escolha "Não" para manter os dados (por exemplo, para reinstalar depois).',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
