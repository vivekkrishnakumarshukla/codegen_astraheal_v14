@echo off
call "%~dp0run.cmd" configure-mcp %*
exit /b %ERRORLEVEL%
