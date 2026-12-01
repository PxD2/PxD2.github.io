@echo off
rem The Lemonade Stand: let this hub hear machines joining from your local network (one time, needs admin).
rem Adds two Windows Firewall rules, local subnet only: UDP 8651 (machines joining) and TCP 8650 (Squawk page and
rem handhelds on your Wi-Fi). Nothing is opened to the internet.
net session >nul 2>&1 || (powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'" & exit /b)
netsh advfirewall firewall delete rule name="Lemonade Stand (UDP 8651)" >nul 2>&1
netsh advfirewall firewall add rule name="Lemonade Stand (UDP 8651)" dir=in action=allow protocol=UDP localport=8651 remoteip=localsubnet profile=any
netsh advfirewall firewall delete rule name="Squawk (TCP 8650)" >nul 2>&1
netsh advfirewall firewall add rule name="Squawk (TCP 8650)" dir=in action=allow protocol=TCP localport=8650 remoteip=localsubnet profile=any
echo.
echo Done. Machines on your network can join this Lemonade Stand, and handhelds can reach Squawk.
timeout /t 5 >nul
