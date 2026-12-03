Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"

Name "参考图工作台"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\VisualReferenceHub"
InstallDirRegKey HKCU "Software\VisualReferenceHub" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey /LANG=2052 "ProductName" "参考图工作台"
VIAddVersionKey /LANG=2052 "FileDescription" "参考图工作台 · 含 Python 与 MCP"
VIAddVersionKey /LANG=2052 "FileVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "Visual Reference Hub"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\runtime\pythonw.exe"
!define MUI_FINISHPAGE_RUN_PARAMETERS '-B -X utf8 $\"$INSTDIR\app\desktop.py$\"'
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "需要 64 位 Windows 10 或更新版本。"
    Abort
  ${EndIf}
FunctionEnd

!macro StopRunning PREFIX
Function ${PREFIX}StopRunning
  IfFileExists "$INSTDIR\runtime\python.exe" 0 probe_runtime
  IfFileExists "$INSTDIR\app\desktop.py" 0 probe_runtime
  IfFileExists "$INSTDIR\runtime\python312.dll" 0 probe_runtime
  nsExec::ExecToStack '"$INSTDIR\runtime\python.exe" -B -X utf8 "$INSTDIR\app\desktop.py" --stop'
  Pop $0
  Pop $1
  StrCmp $0 "0" probe_runtime
  MessageBox MB_ICONEXCLAMATION "请先在工作台停止进行中的任务，等待结束后再更新或卸载。"
  Abort
  probe_runtime:
  ; A stdio MCP client or another profile may still map the same Python DLL.
  ; Request an exclusive write handle before touching any installed files.
  IfFileExists "$INSTDIR\runtime\python312.dll" 0 finished
  System::Call 'kernel32::CreateFileW(w "$INSTDIR\runtime\python312.dll", i 0x40000000, i 0, p 0, i 3, i 0, p 0) p.r0'
  IntCmp $0 -1 runtime_locked runtime_open runtime_open
  runtime_open:
  System::Call 'kernel32::CloseHandle(p r0)'
  Goto finished
  runtime_locked:
  MessageBox MB_ICONEXCLAMATION "安装文件仍在使用中。请先断开 AI 软件中的 MCP 连接并退出工作台，再重试。"
  Abort
  finished:
FunctionEnd
!macroend
!insertmacro StopRunning ""
!insertmacro StopRunning "un."

Section "Install"
  SetShellVarContext current
  Call StopRunning
  SetOutPath "$INSTDIR"
  File /r "${PAYLOAD}\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\VisualReferenceHub" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\VisualReferenceHub" "DisplayName" "参考图工作台"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\VisualReferenceHub" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\VisualReferenceHub" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\VisualReferenceHub" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\VisualReferenceHub" "NoRepair" 1
  CreateDirectory "$SMPROGRAMS\参考图工作台"
  CreateShortCut "$SMPROGRAMS\参考图工作台\参考图工作台.lnk" "$INSTDIR\runtime\pythonw.exe" '-B -X utf8 "$INSTDIR\app\desktop.py"'
  CreateShortCut "$SMPROGRAMS\参考图工作台\MCP 接入.lnk" "$INSTDIR\runtime\pythonw.exe" '-B -X utf8 "$INSTDIR\app\desktop.py" --connections'
  CreateShortCut "$SMPROGRAMS\参考图工作台\花瓣专用浏览器.lnk" "$INSTDIR\runtime\pythonw.exe" '-B -X utf8 "$INSTDIR\app\desktop.py" --huaban-browser'
  CreateShortCut "$SMPROGRAMS\参考图工作台\卸载.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortCut "$DESKTOP\参考图工作台.lnk" "$INSTDIR\runtime\pythonw.exe" '-B -X utf8 "$INSTDIR\app\desktop.py"'
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Call un.StopRunning
  Delete "$DESKTOP\参考图工作台.lnk"
  RMDir /r "$SMPROGRAMS\参考图工作台"
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\runtime"
  Delete "$INSTDIR\build-info.json"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\VisualReferenceHub"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\VisualReferenceHub"
  ; User configuration and images under LOCALAPPDATA\VisualReferenceHub survive.
SectionEnd
