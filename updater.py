# -*- coding: utf-8 -*-
"""在 Web 服务的后台线程里运行抓取，供网页上的"更新"按钮使用。"""
import asyncio
import threading
import time
import traceback

# 网页提供的两种更新方式，对应 crawler.py 的命令行参数
MODES = {"fast": ["--fast"], "full": []}


class Updater:
    """同一时间只运行一个更新。所有状态都在 self._status 里，读写时持有 self._lock。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._status = {"state": "idle"}
        self._loop = self._task = None
        self._stopping = False

    def status(self) -> dict:
        with self._lock:
            return dict(self._status)

    def start(self, mode: str) -> bool:
        """开始更新；已有更新在运行时返回 False。"""
        with self._lock:
            if self._status["state"] == "running":
                return False
            self._stopping = False
            self._status = {"state": "running", "mode": mode, "phase": "list",
                            "page": 0, "new": 0, "started_at": time.time()}
        threading.Thread(target=self._run, args=(mode,), daemon=True).start()
        return True

    def stop(self) -> bool:
        """请求停止；已抓到的内容都已入库。没有更新在运行时返回 False。"""
        with self._lock:
            if self._status["state"] != "running":
                return False
            self._stopping = True
            if self._task is not None:
                self._loop.call_soon_threadsafe(self._task.cancel)
            return True

    def _report(self, **progress):
        with self._lock:
            if progress["phase"] != self._status["phase"]:
                self._status["phase_started_at"] = time.time()
            self._status.update(progress)

    def _finish(self, state: str, **extra):
        with self._lock:
            self._loop = self._task = None
            self._status.update(state=state, finished_at=time.time(), **extra)

    async def _main(self, mode):
        import crawler  # 用到时再加载，不拖慢网页启动
        with self._lock:
            self._loop, self._task = asyncio.get_running_loop(), asyncio.current_task()
            if self._stopping:  # 线程刚启动就点了停止
                raise asyncio.CancelledError
        args = crawler.build_parser().parse_args(MODES[mode])
        return await crawler.crawl(args, self._report)

    def _run(self, mode):
        try:
            result = asyncio.run(self._main(mode))
        except asyncio.CancelledError:
            print("更新已停止，已抓取的数据已保存")
            self._finish("stopped")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._finish("error", error=str(e))
        else:
            self._finish("error" if result["error"] else "done", **result)
