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
!ifdef BUNDLED
  IfFileExists "$INSTDIR\host.json" 0 stage
    MessageBox MB_OKCANCEL|MB_ICONINFORMATION "请先保存工作并关闭 ghrah 桌面窗口。继续安装将停止后台服务，在原目录更新程序，保留实例数据和配置。" /SD IDOK IDOK stage
    Abort
  stage:
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File "windows_install.py"
  SetOutPath "$PLUGINSDIR\app"
!else
  IfFileExists "$INSTDIR\*.*" 0 +2
    Abort "请选择空目录，或先卸载已有桌面宿主。"
  SetOutPath "$INSTDIR"
!endif
  File "ghrah-observer-tauri.exe"
  File "WebView2Loader.dll"
  File "host.json"
  File "index.html"
  File "icon.png"
!ifdef BUNDLED
  File /r "runtime"
  File "stop-ghrah.cmd"
  WriteUninstaller "$PLUGINSDIR\app\Uninstall.exe"
  DetailPrint "正在校验并离线安装或升级 ghrah…"
  nsExec::ExecToLog '"$PLUGINSDIR\app\runtime\python\cpython-3.15.2-windows-x86_64-none\python.exe" -I -B "$PLUGINSDIR\windows_install.py" "$INSTDIR"'
  Pop $0
  StrCmp $0 "0" installed
    SetErrorLevel 2
    Abort "安装未完成。请确认窗口已关闭，选择原安装目录并查看安装详情。"
  installed:
!else
  WriteUninstaller "$INSTDIR\Uninstall.exe"
!endif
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
