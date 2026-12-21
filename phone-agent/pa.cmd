@echo off
rem Windows launcher: runs the phone agent inside the "phone-agent" WSL distro.
rem Secrets stay in Windows user env vars and reach WSL through WSLENV (never written to disk on the Windows side).
rem PA_HOST_IP = this PC's source address towards the SIP server; Asterisk in WSL (NAT mode) advertises it, so the
rem router's SIP ALG can rewrite the addresses as it does for a client running on Windows itself.
setlocal
for %%V in (ASIATECH_SIP_USER ASIATECH_SIP_PASSWORD GEMINI_GATE_TOKEN PA_TG_TOKEN PA_TG_API_ROOT) do (
  for /f "tokens=2,*" %%A in ('%SystemRoot%\System32\reg.exe query HKCU\Environment /v %%V 2^>nul ^| %SystemRoot%\System32\find.exe "%%V"') do set "%%V=%%B"
)
if not defined PA_SIP_HOST set "PA_SIP_HOST=voip.asiatech.ir"
for /f %%I in ('powershell -NoProfile -Command "$a=[Net.Dns]::GetHostAddresses($env:PA_SIP_HOST)|?{$_.AddressFamily -eq 'InterNetwork'}|select -First 1; (Find-NetRoute -RemoteIPAddress $a.IPAddressToString)[0].IPAddress"') do set "PA_HOST_IP=%%I"
set "WSLENV=ASIATECH_SIP_USER/u:ASIATECH_SIP_PASSWORD/u:GEMINI_GATE_TOKEN/u:PA_TG_TOKEN/u:PA_TG_API_ROOT/u:PA_HOST_IP/u"
set "HERE=%~dp0"
for /f "delims=" %%P in ('wsl.exe -d phone-agent -u pa -- wslpath -a "%HERE:\=/%scripts/pa.sh"') do set "PASH=%%P"
wsl.exe -d phone-agent -u pa -- bash "%PASH%" %*
