; SPDX-License-Identifier: Apache-2.0
Unicode true
RequestExecutionLevel user
!ifdef BUNDLED
Name "ghrah Desktop"
OutFile "ghrah-desktop-windows-x86_64.exe"
InstallDir "$LOCALAPPDATA\Programs\ghrah Desktop"
!define MENU "ghrah Desktop"
!define RUNNER '"$INSTDIR\runtime\python\cpython-3.15.2-windows-x86_64-none\python.exe" -I -B "$INSTDIR\runtime\runtime.py"'
!else
Name "ghrah Observer Desktop"
OutFile "ghrah-observer-windows-x86_64.exe"
InstallDir "$LOCALAPPDATA\Programs\ghrah Observer Desktop"
!define MENU "ghrah Observer Desktop"
!endif
SetCompressor /SOLID lzma
!define MUI_ICON "icon.ico"
!define MUI_UNICON "icon.ico"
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
!ifdef BUNDLED
  File /r "runtime"
  DetailPrint "正在离线安装 ghrah 及其服务…"
  nsExec::ExecToLog '${RUNNER} install'
  Pop $0
  StrCmp $0 "0" installed
    !include "remove-runtime.nsh"
    Delete "$INSTDIR\ghrah-observer-tauri.exe"
    Delete "$INSTDIR\WebView2Loader.dll"
    Delete "$INSTDIR\host.json"
    Delete "$INSTDIR\index.html"
    Delete "$INSTDIR\icon.png"
    SetErrorLevel 2
    Abort "ghrah 安装失败。请展开安装详情查看原因。已有实例数据已保留。"
  installed:
  File "stop-ghrah.cmd"
!endif
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  IfSilent done
  IfFileExists "$SMPROGRAMS\${MENU}.lnk" done
  CreateShortcut "$SMPROGRAMS\${MENU}.lnk" "$INSTDIR\ghrah-observer-tauri.exe"
  IfErrors done
  FileOpen $0 "$INSTDIR\menu.created" w
  FileClose $0
  done:
SectionEnd

Section "Uninstall"
!ifdef BUNDLED
  nsExec::ExecToLog '${RUNNER} check-stopped'
  Pop $0
  StrCmp $0 "0" stopped
    SetErrorLevel 2
    Abort "请先关闭桌面，并在安装目录运行 stop-ghrah.cmd 确认停机后再卸载。"
  stopped:
  !include "remove-runtime.nsh"
  Delete "$INSTDIR\stop-ghrah.cmd"
!endif
  IfFileExists "$INSTDIR\menu.created" 0 +2
    Delete "$SMPROGRAMS\${MENU}.lnk"
  Delete "$INSTDIR\menu.created"
  Delete "$INSTDIR\ghrah-observer-tauri.exe"
  Delete "$INSTDIR\WebView2Loader.dll"
  Delete "$INSTDIR\host.json"
  Delete "$INSTDIR\index.html"
  Delete "$INSTDIR\icon.png"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
