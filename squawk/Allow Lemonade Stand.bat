@echo off
rem The Lemonade Stand: let this hub hear machines joining from your local network (one time, needs admin).
rem Adds one Windows Firewall rule: inbound UDP 8651, local subnet only. Nothing is opened to the internet.
net session >nul 2>&1 || (powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'" & exit /b)
netsh advfirewall firewall delete rule name="Lemonade Stand (UDP 8651)" >nul 2>&1
netsh advfirewall firewall add rule name="Lemonade Stand (UDP 8651)" dir=in action=allow protocol=UDP localport=8651 remoteip=localsubnet profile=any
echo.
echo Done. Machines on your network can now join this Lemonade Stand.
timeout /t 5 >nul
