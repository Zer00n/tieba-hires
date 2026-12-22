@echo off
title hires 吧 · 本地音乐库
cd /d "%~dp0"

echo.
echo  ==============================================
echo        hires 吧 · 本地音乐库  一键控制台
echo  ==============================================
echo.

:: ---------- 环境检查 ----------
where python >nul 2>nul
if errorlevel 1 (
    echo  [错误] 未找到 Python。请先安装 Python 3.11+ 并勾选 "Add Python to PATH"
    echo  下载地址: https://www.python.org/downloads/
    pause
    exit /b 1
)

python -c "import aiotieba, flask, requests, pypinyin" >nul 2>nul
if errorlevel 1 (
    python -c "import sys; sys.exit(sys.version_info < (3, 11))"
    if errorlevel 1 (
        echo  [错误] Python 版本过低，依赖需要 Python 3.11 或更高版本
        pause
        exit /b 1
    )
    echo  [提示] 首次运行，正在安装依赖，请稍候（约 1-2 分钟）...
    python -m pip install -r requirements.txt
    python -c "import aiotieba, flask, requests, pypinyin" >nul 2>nul
    if errorlevel 1 (
        echo  [错误] 依赖安装失败，请检查网络后重新运行本脚本
        pause
        exit /b 1
    )
    echo  [完成] 依赖安装成功
)

:: ---------- 加载大模型配置（可选） ----------
set LLM_READY=0
if exist llm_config.txt (
    for /f "usebackq eol=# tokens=1,* delims==" %%a in ("llm_config.txt") do set "%%a=%%b"
    set LLM_READY=1
)

if not exist hires.db (
    echo  [提示] 尚未抓取过数据，建议先选择 [2] 或 [3] 抓取帖子
)

:: ---------- 主菜单 ----------
:MENU
echo.
echo  请选择要执行的操作  （15 秒无输入将自动启动 Web 服务）：
echo.
echo     [1]  启动 Web 检索服务
echo     [2]  先抓取最新帖子，再启动服务
echo     [3]  抓取 + 大模型智能分类 + 启动服务 （全自动）
echo     [4]  仅抓取最新帖子
echo     [5]  仅运行大模型智能分类
echo     [6]  用词典重新分类全部标题
echo     [0]  退出
echo.
choice /c 1234560 /n /t 15 /d 1 /m "  请输入编号: "
if errorlevel 7 goto :EXIT
if errorlevel 6 goto :RECLASSIFY
if errorlevel 5 goto :LLM_ONLY
if errorlevel 4 goto :CRAWL_ONLY
if errorlevel 3 goto :FULL
if errorlevel 2 goto :CRAWL_THEN_WEB
goto :WEB_ONLY

:: ---------- 各分支 ----------
:WEB_ONLY
call :START_WEB
goto :BACK

:CRAWL_THEN_WEB
call :CRAWL
call :START_WEB
goto :BACK

:FULL
call :CRAWL
call :LLM
call :START_WEB
goto :BACK

:CRAWL_ONLY
call :CRAWL
goto :BACK

:LLM_ONLY
call :LLM
goto :BACK

:RECLASSIFY
echo.
echo  ===== 用词典重新分类全部标题 =====
python crawler.py --reclassify
echo  ===== 完成 =====
goto :BACK

:: ---------- 子过程 ----------
:CRAWL
echo.
echo  ===== 开始抓取最新帖子（增量，中断后可续抓） =====
python crawler.py
echo  ===== 抓取结束 =====
exit /b 0

:LLM
if not "%LLM_READY%"=="1" (
    echo.
    echo  [跳过] 未找到 llm_config.txt，无法进行智能分类。
    echo          如需使用，在本目录新建 llm_config.txt，内容为三行：
    echo              LLM_API_BASE=https://maas-api.antdigital.com/v1
    echo              LLM_API_KEY=sk-你的key
    echo              LLM_MODEL=模型ID
    echo          保存后重新运行本脚本即可。
    exit /b 0
)
echo.
echo  ===== 开始大模型智能分类 =====
python mistral_classify.py
echo  ===== 智能分类结束 =====
exit /b 0

:START_WEB
echo.
echo  ===== 启动 Web 检索服务 =====
netstat -ano | findstr ":5000 " | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo  服务已在运行，直接打开浏览器...
    start "" http://127.0.0.1:5000
    exit /b 0
)
start "hires-web" cmd /k python app.py
timeout /t 3 /nobreak >nul
start "" http://127.0.0.1:5000
echo  服务已在新窗口启动，浏览器将自动打开 http://127.0.0.1:5000
echo  关闭标题为 hires-web 的窗口即可停止服务。
exit /b 0

:: ---------- 返回菜单 ----------
:BACK
echo.
echo  操作完成。按任意键返回菜单，或直接关闭本窗口退出。
pause >nul
goto :MENU

:EXIT
exit /b 0
