; SPDX-License-Identifier: Apache-2.0
Unicode true
RequestExecutionLevel user
Name "ghrah Observer Desktop"
OutFile "ghrah-observer-windows-x86_64.exe"
InstallDir "$LOCALAPPDATA\Programs\ghrah Observer Desktop"
SetCompressor /SOLID lzma
Icon "icon.ico"
!include "MUI2.nsh"
!include "x64.nsh"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\ghrah-observer-tauri.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Section
  ${IfNot} ${RunningX64}
    Abort "需要 64 位 Windows。"
  ${EndIf}
  IfFileExists "$INSTDIR\*.*" 0 +2
    Abort "请选择空目录，或先卸载已有桌面宿主。"
  SetOutPath "$INSTDIR"
  File "ghrah-observer-tauri.exe"
  File "WebView2Loader.dll"
  File "host.json"
  File "index.html"
  File "icon.png"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  IfSilent done
  IfFileExists "$SMPROGRAMS\ghrah Observer Desktop.lnk" done
  CreateShortcut "$SMPROGRAMS\ghrah Observer Desktop.lnk" "$INSTDIR\ghrah-observer-tauri.exe"
  IfErrors done
  FileOpen $0 "$INSTDIR\menu.created" w
  FileClose $0
  done:
SectionEnd

Section "Uninstall"
  IfFileExists "$INSTDIR\menu.created" 0 +2
    Delete "$SMPROGRAMS\ghrah Observer Desktop.lnk"
  Delete "$INSTDIR\menu.created"
  Delete "$INSTDIR\ghrah-observer-tauri.exe"
  Delete "$INSTDIR\WebView2Loader.dll"
  Delete "$INSTDIR\host.json"
  Delete "$INSTDIR\index.html"
  Delete "$INSTDIR\icon.png"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
