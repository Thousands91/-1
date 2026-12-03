"""
连接探针 link_probe.py —— 掉线原因定位的"协议层权威日志"

为什么需要它（补的就是"能做但没做"的日志）：
  NapCat 的日志是文本、会被重启覆盖，而且不记录 WS 层的连接状态。
  OneBot v11 协议层其实会主动上报两类元事件，是判断"掉线性质"的权威信号：
    - lifecycle 元事件：connect / disconnect / enable / disable —— WS 连接什么时候断的
    - heartbeat 元事件：status.online / status.good —— 协议层自报"账号在不在、连接好不好"
  这两类此前 bot 端完全没监听（main.py 没有任何 on_meta_event），是最大的采集盲区。

它能回答的关键问题（此前只能猜）：
  掉线那一刻，是 WS 连接先断（网络/冻结/进程重启），还是连接还在但 status.online=false（服务端踢号）？
  —— heartbeat 的 online/good 是协议层自己报的，比 grep 日志准，且不受日志覆盖影响。

设计原则：
  - priority=1, block=False：绝不拦截/影响任何消息处理
  - 本地写文件同步（微秒级，无阻塞）；GitHub 推送丢后台线程，不拖事件循环
  - 只在状态跳变时推 GitHub（不刷屏）；心跳只记计数与最后时间
  - 任何异常都吞掉，探针绝不能让 bot 崩
"""
import asyncio
import threading
from datetime import datetime
from pathlib import Path

from nonebot import on_metaevent, get_driver
from nonebot.adapters.onebot.v11 import LifecycleMetaEvent, HeartbeatMetaEvent
from nonebot.log import logger

LOG = Path("/root/link_probe.log")
PBOX = Path("/root/.remote_pending")
PBOX.mkdir(parents=True, exist_ok=True)

# 内存状态：只在跳变时落盘+推送，避免每30秒心跳刷屏
_last_status = {"online": None, "good": None}
_hb_count = 0


def _ts() -> str:
    return datetime.now().strftime("%m-%d %H:%M:%S.%f")[:-3]


def _write(line: str):
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _push_github(msg: str):
    """后台线程推 GitHub remote/link.txt，不阻塞事件循环。复用 autoheal 的 token 通道。"""
    def _do():
        try:
            import subprocess
            url = "https://api.github.com/repos/Thousands91/-1/contents/remote/link.txt"
            tok = subprocess.run(
                "printf 'protocol=https\\nhost=github.com\\n\\n' | "
                "timeout 10 git credential fill 2>/dev/null | sed -n 's/^password=//p' | head -1",
                shell=True, capture_output=True, text=True, timeout=15).stdout.strip()
            if not tok:
                return
            import urllib.request, json, base64, time
            req = urllib.request.Request(url + "?cb=" + str(time.time()),
                                        headers={"Authorization": "token " + tok, "User-Agent": "x"})
            sha = ""
            try:
                d = json.load(urllib.request.urlopen(req, timeout=15))
                sha = d.get("sha", "")
            except Exception:
                pass
            body = {"message": "连接状态跳变 " + datetime.now().strftime("%m-%d %H:%M"),
                    "content": base64.b64encode((msg + "\n").encode()).decode()}
            if sha:
                body["sha"] = sha
            r = urllib.request.Request(url, data=json.dumps(body).encode(),
                                       headers={"Authorization": "token " + tok,
                                                "User-Agent": "x", "Content-Type": "application/json"},
                                       method="PUT")
            urllib.request.urlopen(r, timeout=20).read()
        except Exception:
            pass
    try:
        threading.Thread(target=_do, daemon=True).start()
    except Exception:
        pass


meta_probe = on_metaevent(priority=1, block=False)


@meta_probe.handle()
async def _on_meta(event):
    global _hb_count
    try:
        ts = _ts()
        if isinstance(event, LifecycleMetaEvent):
            # WS 连接生命周期：connect/disconnect/enable/disable
            sub = getattr(event, "sub_type", "?")
            line = f"[{ts}] LIFECYCLE sub_type={sub} self_id={event.self_id}"
            _write(line)
            logger.warning("[连接探针] " + line)
            _push_github(line)
        elif isinstance(event, HeartbeatMetaEvent):
            _hb_count += 1
            st = event.status
            online = getattr(st, "online", None)
            good = getattr(st, "good", None)
            # 只在 online/good 跳变时落盘+推送；平时只更新内存计数（不写文件，防刷屏）
            if online != _last_status["online"] or good != _last_status["good"]:
                line = (f"[{ts}] HEARTBEAT 状态跳变 online={online} good={good} "
                        f"自启动累计心跳={_hb_count} self_id={event.self_id}")
                _write(line)
                logger.warning("[连接探针] " + line)
                _push_github(line)
                _last_status["online"] = online
                _last_status["good"] = good
    except Exception as e:
        # 探针绝不能拖垮 bot
        try:
            logger.warning(f"[连接探针] 异常(已忽略): {type(e).__name__}: {e}")
        except Exception:
            pass


@get_driver().on_startup
async def _probe_startup():
    line = f"[{_ts()}] 连接探针启动 (NoneBot已连上WS,等待lifecycle/heartbeat事件)"
    _write(line)
    logger.info("[连接探针] 已启动，监听 lifecycle + heartbeat")
