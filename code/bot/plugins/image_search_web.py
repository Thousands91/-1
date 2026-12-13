"""
实拍图搜索 —— 二次元之外的万物皆可搜

@机器人 搜图 <关键词> → 从全网搜一张真实照片发出来
- 关键词必填，中英文都行：「搜图 富士山」「搜图 柴犬」「搜图 埃菲尔铁塔」
- 别名「看图」：2026-12-13 用户实锤日常用「看图 苏丹」——当年"找图→看图"插件（10-23 定名）
  被 multisource 整并后此入口消失，"看图 xx"落到 ai_chat 兜底瞎答；现恢复该说法
- 群聊强制严格过滤，私聊中等过滤
- 图源：DuckDuckGo 图片搜索（免注册、免 key）
"""
import asyncio
import random

import aiohttp
from ddgs import DDGS
from nonebot import on_command
from nonebot.params import CommandArg
from nonebot.rule import to_me
from nonebot.adapters.onebot.v11 import (
    GroupMessageEvent,
    Message,
    MessageSegment,
    PrivateMessageEvent,
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )
}

def _no_image(event) -> bool:
    """带图片的「看图」是识图追问（image_see.py 场景），本命令只接纯文字关键词。
    不加这条守卫，priority 20 的 on_command 会把带图消息拦死，识图追问从此失灵。"""
    return not any(getattr(seg, "type", "") == "image" for seg in event.message)


search_img = on_command(
    "搜图",
    aliases={"实拍", "找照片", "搜照片", "看图"},
    rule=to_me() & _no_image,
    priority=20,
    block=True,
)


async def download_image(url: str) -> bytes | None:
    """把搜到的图拉回来，失败自动重试。"""
    for _ in range(3):
        try:
            async with aiohttp.ClientSession() as sess:
                async with sess.get(
                    url,
                    headers=HEADERS,
                    timeout=aiohttp.ClientTimeout(total=12),
                ) as resp:
                    if resp.status != 200:
                        continue
                    ctype = resp.headers.get("content-type", "")
                    if not ctype.startswith("image/"):
                        continue
                    data = await resp.read()
                    # 太小的多半是缩略图/占位图，过滤掉
                    if data and len(data) > 8 * 1024:
                        return data
        except Exception:
            pass
    return None


@search_img.handle()
async def _(event: GroupMessageEvent | PrivateMessageEvent, arg: Message = CommandArg()):
    query = arg.extract_plain_text().strip()
    if not query:
        await search_img.finish("想看什么，报个名字——富士山、柴犬、铁塔，我替您寻一张来。")
        return

    safe = "on" if isinstance(event, GroupMessageEvent) else "moderate"
    urls: list[str] = []
    rate_limited = False
    for attempt in range(2):
        try:
            with DDGS() as d:
                results = d.images(query, max_results=6, safesearch=safe)
                urls = [r.get("image", "") for r in results if r.get("image")]
            if urls:
                break
        except Exception as e:
            # 连续搜索容易触发限流，记住这个状态，如实告诉用户
            if "Ratelimit" in type(e).__name__:
                rate_limited = True
        if attempt == 0:
            await asyncio.sleep(1.5)

    if not urls:
        if rate_limited:
            await search_img.finish("寻图的差役跑得太急，叫门房拦下了。稍候片刻再来。")
            return
        await search_img.finish(f"「{query}」……街面上传闻寥寥，没寻着像样的图。换个说法试试。")
        return

    # 逐个尝试下载（有的站点防盗链拉不动），全部候选都用上
    random.shuffle(urls)
    for u in urls:
        img = await download_image(u)
        if img:
            await search_img.finish(MessageSegment.image(img))
            return
    await search_img.finish(f"「{query}」的图是寻到了，只是那家主人不肯松手。改日再去交涉。")
