!macro NSIS_HOOK_POSTINSTALL
  ; Remove default ASCII shortcuts created for productName ("gewuzone")
  Delete "$DESKTOP\${PRODUCTNAME}.lnk"
  Delete "$SMPROGRAMS\${PRODUCTNAME}.lnk"
  Delete "$SMPROGRAMS\${PRODUCTNAME}\${PRODUCTNAME}.lnk"
  RMDir "$SMPROGRAMS\${PRODUCTNAME}"

  ; Create Chinese display shortcuts ("格物域") pointing to $INSTDIR\${MAINBINARYNAME}.exe
  CreateShortcut "$DESKTOP\格物域.lnk" "$INSTDIR\${MAINBINARYNAME}.exe" "" "$INSTDIR\${MAINBINARYNAME}.exe" 0
  CreateShortcut "$SMPROGRAMS\格物域.lnk" "$INSTDIR\${MAINBINARYNAME}.exe" "" "$INSTDIR\${MAINBINARYNAME}.exe" 0

  ; Display "格物域" in Windows Installed Apps / Programs & Features
  WriteRegStr SHCTX "${UNINSTKEY}" "DisplayName" "格物域"
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  Delete "$DESKTOP\格物域.lnk"
  Delete "$SMPROGRAMS\格物域.lnk"
!macroend
