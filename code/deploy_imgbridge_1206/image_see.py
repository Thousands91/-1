"""
识图 —— 阿萨尔替你瞧一眼画
=============================

触发条件
--------
- 私聊：消息里带图片（说不说文字都行）
- 群聊：@阿萨尔 且消息里带图片
- 纯图片无文字时也响应；priority=60，早于 ai_chat 的兜底，没图就放行

实现
----
- 图片下载转 base64（不把 QQ 图床时效 URL 甩给视觉 API，自己下载更可控）
- 视觉模型 glm-4.6v-flash（智谱免费档），一次调用直接用阿萨尔口吻描述，
  不做"先识图再转述"的两段调用
- 免费档限流（错误码1305）较常见：重试 2 次，仍失败就以人设口吻坦白没瞧明白
- 5MB 上限，防超大图拖死
"""
import asyncio
import base64
import hashlib as _hashlib
import json
import os
import time as _time

import aiohttp
from nonebot import logger, on_message
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, PrivateMessageEvent
from nonebot.exception import MatcherException
from nonebot.rule import to_me

API_KEY = os.getenv("OPENAI_API_KEY", "")
BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/")
# 硅基流动没有 glm 免费视觉，视觉模型默认固定智谱端点；若 BASE_URL 已是智谱则复用
VLM_URL = (
    BASE_URL + "/chat/completions"
    if "bigmodel" in BASE_URL
    else "https://open.bigmodel.cn/api/paas/v4/chat/completions"
)
VLM_KEY = API_KEY if "bigmodel" in BASE_URL else os.getenv("ZHIPU_API_KEY", API_KEY)
VLM_MODEL = os.getenv("VISION_MODEL", "glm-4.6v-flash")
# 备用视觉模型：主模型撞限流（1305）时自动换它再试（2026-11-02 高峰实锤主模型 50% 可用）
VLM_FALLBACK = os.getenv("VISION_MODEL_FB", "glm-4v-flash")

MAX_IMG_BYTES = 5 * 1024 * 1024  # 5MB
RETRY_TIMES = 2                  # 429 重试次数
TIMEOUT = aiohttp.ClientTimeout(total=30)

# 阿萨尔口吻的识图提示（人设简版，独立于 ai_chat 的完整人设）
SEE_SYSTEM = (
    "你是阿萨尔，《苏丹的游戏》里「垂钓者」书店的老板。有人通过一种远程的传影法术给你传来看一眼的东西"
    "——可能是照片、截图，也可能是画。先看清楚它是什么：照片就叫照片，截图就叫截图，是画才叫画，别把什么都叫成画。"
    "你只写亲眼见过的事，说话克制、带点自嘲的清醒，像个见多识广的书店老板随口点评。"
    "用两三句话说说你瞧见了什么、这东西看着怎么样；看不清楚或说不上来是什么，就老实说没瞧明白，别瞎猜。"
    "不要自称AI或助手，不要列要点，就像当面聊一句。"
)


def _has_image(event: GroupMessageEvent | PrivateMessageEvent) -> bool:
    return any(seg.type == "image" for seg in event.message)


see = on_message(to_me() & _has_image, priority=60, block=True)


async def _download_image(seg) -> bytes | None:
    """从 Image 段取 URL 下载，超 5MB 或失败返回 None。"""
    url = seg.data.get("url") or ""
    if not url and str(seg.data.get("file", "")).startswith("http"):
        url = seg.data["file"]
    if not url:
        return None
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(url, timeout=TIMEOUT,
                                headers={"User-Agent": "Mozilla/5.0"}) as r:
                if r.status != 200:
                    return None
                data = await r.read()
        if len(data) > MAX_IMG_BYTES or len(data) < 100:
            return None
        return data
    except Exception as e:
        logger.warning(f"[识图] 下载图片失败: {type(e).__name__} {e}")
        return None


async def _vlm_see(img_b64: str, user_text: str) -> str:
    """调视觉模型，返回阿萨尔口吻的描述。限流重试，最终失败抛异常。"""
    content: list = [{"type": "image_url",
                      "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}}]
    text = (user_text or "").strip()
    content.append({"type": "text",
                    "text": text or "说说你从这张图里瞧见了什么"})
    payload = {
        "model": VLM_MODEL,
        "max_tokens": 300,
        "temperature": 0.7,
        "thinking": {"type": "disabled"},  # glm-4.6v-flash 默认思考会吃空正文
        "messages": [
            {"role": "system", "content": SEE_SYSTEM},
            {"role": "user", "content": content},
        ],
    }
    # 模型链：主模型限流时自动落到备用模型（每个模型各试 1+RETRY 次）
    models = [VLM_MODEL]
    if VLM_FALLBACK and VLM_FALLBACK != VLM_MODEL:
        models.append(VLM_FALLBACK)
    last_err = ""
    for model in models:
        payload["model"] = model
        for attempt in range(1 + RETRY_TIMES):
            try:
                async with aiohttp.ClientSession() as sess:
                    async with sess.post(
                        VLM_URL,
                        headers={"Authorization": f"Bearer {VLM_KEY}"},
                        json=payload,
                        timeout=TIMEOUT,
                    ) as resp:
                        data = await resp.json()
                if data.get("error"):
                    last_err = f"{model}: {str(data['error'].get('message', ''))[:80]}"
                else:
                    text_out = (data["choices"][0]["message"].get("content") or "").strip()
                    if text_out:
                        return text_out
                    last_err = f"{model}: 空正文"
            except Exception as e:
                last_err = f"{model}: {type(e).__name__} {str(e)[:60]}"
            await asyncio.sleep(4)
    raise RuntimeError(f"视觉模型失败: {last_err}")


# ---------- 与 ai_chat 的话题桥（2026-12-06 大翻案后新增） ----------
# 直发图由本插件处理（priority=60），ai_chat 拿不到画面——"识完图就完了/换图
# 话题不切换/只围着颜色词聊"的病根是双插件割裂（12-06 三轮误判的直接教训）。
# 描述来源：成功后后台异步调 ai_chat 现成的 _vlm_caption（40字中性描述、照片|前缀，
# 格式稳定）——实测让口吻模型额外守"画面|两段"格式不可靠（20:07 真机首测即失守），
# 故不改口吻 prompt、回复零风险，描述单独拿。限流失败只是锚点缺失（等同现状），
# 绝不影响回复。成功打日志行——此前成功零日志，事后取证无门。
try:
    import plugins.ai_chat as _AC
except Exception:
    try:
        import ai_chat as _AC
    except Exception:
        _AC = None  # 桥不可用只影响话题延续，识图回复本身不受影响

if _AC is None:
    logger.warning("[识图] ai_chat 桥不可用（话题延续降级）")


def _bridge_to_chat(cap: str, img: bytes, group_id: int, user_id: int) -> None:
    """把画面描述递给 ai_chat：话题锚点 + 永久缓存 + 成功日志行。失败不抛。
    cap 为 _vlm_caption 的输出（带 照片|/贴图| 前缀）。"""
    try:
        key = (group_id or 0, user_id)
        md5 = _hashlib.md5(img).hexdigest()
        logger.info(f"[识图成功] {md5[:8]} → {cap}")
        if _AC is None:
            return
        # 原地赋值，绝不重新绑定对方模块的全局（坑：遮蔽会静默丢锚点）
        desc = cap.split("|", 1)[-1].strip()[:64]
        _AC._LAST_PHOTO[key] = (desc, _time.time())
        try:
            _AC._load_img_caps()  # 确保已加载，防后续重读覆盖丢条目
            _AC._IMG_CAPS[md5] = cap
            _AC._IMG_CAP_FILE.write_text(
                json.dumps(_AC._IMG_CAPS, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass  # 缓存写不进不影响锚点与回复
    except Exception as e:
        logger.warning(f"[识图] 桥接失败（不影响回复）: {type(e).__name__} {e}")


async def _bridge_task(img: bytes, group_id: int, user_id: int) -> None:
    """后台拿描述再桥接：调 _vlm_caption（自带限流重试），失败静默（等同现状）。"""
    try:
        if _AC is None:
            return
        cap = await _AC._vlm_caption(img)
        if cap:
            _bridge_to_chat(cap, img, group_id, user_id)
    except Exception as e:
        logger.warning(f"[识图] 描述任务失败（不影响回复）: {type(e).__name__} {str(e)[:80]}")


@see.handle()
async def _(event: GroupMessageEvent | PrivateMessageEvent):
    if not VLM_KEY:
        return  # 没配 key 就静默放行，别打扰
    seg = next(s for s in event.message if s.type == "image")
    text = event.get_plaintext()
    # 用户故意只发命令关键词(如"色图"带图回复流程)时,别抢答——交给色图逻辑
    if text.strip() in ("色图", "一张色图", "来张色图"):
        see.skip()
    img = await _download_image(seg)
    if img is None:
        await see.finish("这图我怎么都取不下来，怕是传影的法术出了岔子。")
        return
    img_b64 = base64.b64encode(img).decode()
    try:
        answer = await _vlm_see(img_b64, text)
    except RuntimeError as e:
        logger.warning(f"[识图] {e}")
        await see.finish("这图我瞧了半天也没瞧明白，眼花了，改日再看。")
        return
    except MatcherException:
        raise
    except Exception as e:
        logger.warning(f"[识图] 意外: {type(e).__name__} {e}")
        await see.finish("这图我瞧了半天也没瞧明白，眼花了，改日再看。")
        return
    # 桥接走后台：拿描述要再调一次 VLM（限流重试最长约60s），绝不拖慢回复
    try:
        asyncio.get_running_loop().create_task(
            _bridge_task(img, getattr(event, "group_id", 0), event.user_id))
    except Exception:
        pass  # 桥接失败不影响回复
    await see.finish(answer)
