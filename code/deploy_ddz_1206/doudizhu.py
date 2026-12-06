# -*- coding: utf-8 -*-
"""斗地主 —— 群里三真人玩，阿萨尔当裁判（发牌/判牌/管回合/算胜负）。

流程：三人 @我 说「斗地主」报名 → 轮流叫地主(叫/不叫) → 地主拿3张底牌先出
     → 三家轮转，@我 说「出 3 4 5」「过」「提示」 → 先出完者结算。
全程必须 @我 + 精确命令词/rule，普通闲聊绝不触发（手册坑：走吧截胡、误触发）。
手牌私聊发，防三家互看。超过10分钟无人动牌，懒结算收局。
"""
import os
import re
import time

from nonebot import on_message, on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent, PrivateMessageEvent
from nonebot.params import CommandArg
from nonebot.rule import Rule, to_me

import doudizhu_engine as E

GAMES: dict[int, dict] = {}          # gid -> 牌局
TIMEOUT = int(os.getenv("DDZ_TIMEOUT", "600"))

# 2026-11-22 用户拍板 B 方案：手牌走「群临时会话」私发——带 group_id，
# 不用玩家加阿萨尔好友，保住暗牌。但临时会话是 QQ 风控重点盯的高频行为，
# 所以：① 每人群内限流；② 发送失败只在群里提示"搭桥后 @我看牌"，绝不亮牌；
# ③ 教程如实告知"需先点我头像搭一次桥、牌绝不群里亮"。
# 2026-11-22 用户二次定版：暗牌是选 B 的初衷，任何降级路径都不得在群里 show_cards。
from collections import defaultdict
_DELIVER_TS: dict[tuple[int, int], float] = defaultdict(float)  # (gid, uid) -> 上次私发时刻
_DELIVER_MIN_GAP = 3.0   # 同一人两次私发最小间隔（秒），防高频触发风控


def gid_of(event: MessageEvent) -> int:
    return getattr(event, "group_id", 0) or event.user_id


async def deliver_hand(bot: Bot, gid: int, uid: int, text: str, force: bool = False) -> bool:
    """B 方案手牌投递：优先群临时会话私发，失败返回 False。返回是否私发成功。

    - 群临时会话：send_private_msg 带 group_id，给群里没加好友的玩家递暗牌。
    - 限流：同一 (gid, uid) 间隔 < _DELIVER_MIN_GAP 秒不重复私发（返回 False→调用方引导重来）。
      force=True 跳过限流——地主加底牌后的手牌更新、提示，是必要响应。
    - 失败：任何异常都吞掉返回 False，由调用方在群里**只给引导、绝不亮牌**。
      保暗牌是 B 方案初衷，任何降级都不得 show_cards 到群里。
    """
    now = time.time()
    if not force and now - _DELIVER_TS[(gid, uid)] < _DELIVER_MIN_GAP:
        return False
    try:
        await bot.call_api("send_private_msg", user_id=uid, group_id=gid, message=text)
        _DELIVER_TS[(gid, uid)] = now
        return True
    except Exception:
        return False


def at(uid):
    return f"[CQ:at,qq={uid}]"


def _expire_if_needed(gid):
    """懒结算：超过 TIMEOUT 无人动牌，收局。下次任何命令进来时触发。"""
    g = GAMES.get(gid)
    if g and time.time() - g.get("last_ts", 0) > TIMEOUT:
        del GAMES[gid]
        return True
    return False


def _in_game(event: MessageEvent) -> bool:
    gid = gid_of(event)
    _expire_if_needed(gid)
    return gid in GAMES


# ---------------------------------------------------------------------------
# 统一错误提示（坑179）：命令词对、@我了，只因牌局状态不对就静默，等于没回应。
# 现在所有状态判断搬进 handler，配一句明确的话：现在什么阶段、轮到谁、该怎么操作。
# ---------------------------------------------------------------------------
def _game_or_none(gid):
    _expire_if_needed(gid)
    return GAMES.get(gid)


def _no_game_msg():
    return "现在没有牌局——@我 说「斗地主」，三人到齐我发牌。"


def _stage_text(g):
    """当前阶段的中文说明，拼进错误提示里告诉用户现在该干嘛。"""
    ph = g.get("phase")
    if ph == "signup":
        return f"还在报名（{len(g.get('players', []))}/3 人），先 @我 说「斗地主」凑齐三人。"
    if ph == "bid":
        return f"正在叫地主，轮到 {at(g['players'][g['bid_turn']])}——@我 说「叫」或「不叫」。"
    if ph == "play":
        return f"正在出牌，轮到 {at(g['players'][g['turn']])}——@我 出牌 / 过 / 提示。"
    return "牌局状态异常，@我 说「结束斗地主」重开一局。"


# ---------------------------------------------------------------------------
# 报名：@我 + 精确「斗地主」三字
# ---------------------------------------------------------------------------
async def _is_join(bot, event, state) -> bool:
    if not isinstance(event, MessageEvent):
        return False
    text = re.sub(r"[\s，。！？、,.!?~～……]+", "", event.get_plaintext().strip())
    if text != "斗地主":
        return False
    _expire_if_needed(gid_of(event))
    return bool(getattr(event, "to_me", False))


join_cmd = on_message(rule=Rule(_is_join), priority=15, block=True)


# 坑179：@我 说了含「斗地主」但说法不对/字打错的话，落到 AI 乱答或静默。
# 兜底：@我 + 含"斗地主"字样 + 没被上面报名精确命中 → 给明确用法提示。
# 优先级 25（在报名15、游戏命令20之后），block=True，只兜底、绝不误伤不含斗地主的闲聊。
async def _is_ddz_fuzzy(bot, event, state) -> bool:
    if not isinstance(event, MessageEvent):
        return False
    if not getattr(event, "to_me", False):
        return False
    text = event.get_plaintext()
    if "斗地主" not in text:
        return False
    # 精确「斗地主」是报名命令（priority 15 先命中），兜底不碰——双保险。
    if re.sub(r"[\s，。！？、,.!?~～……]+", "", text.strip()) == "斗地主":
        return False
    # 「斗地主教程/玩法/怎么玩/规则」是关键词词条（priority 80），别被兜底截胡——
    # 让它落到 keyword_reply 出完整教程。
    if any(k in text for k in ("教程", "玩法", "怎么玩", "规则", "怎么打", "怎么出")):
        return False
    # 完整的结束命令也含"斗地主"，由 end_cmd 负责，兜底别重复拦（双保险，不依赖优先级阻断）。
    if any(k in text for k in ("结束斗地主", "不打了", "散局")):
        return False
    return True


ddz_fuzzy = on_message(rule=Rule(_is_ddz_fuzzy), priority=25, block=True)


@ddz_fuzzy.handle()
async def _(event: MessageEvent):
    await ddz_fuzzy.finish(
        "没太看懂这个斗地主指令——正确的说法是：\n"
        "· 报名：@我 说「斗地主」\n"
        "· 叫地主：@我 说「叫」或「不叫」\n"
        "· 出牌：@我 说「出 3 4 5」；过：「过」；想不出：「提示」\n"
        "· 看手牌：@我 说「看牌」；收局：「结束斗地主」")


@join_cmd.handle()
async def _(bot: Bot, event: MessageEvent):
    if isinstance(event, PrivateMessageEvent):
        await join_cmd.finish("斗地主得三个真人，来群里 @我 说「斗地主」，凑齐三位我发牌。")
    gid = gid_of(event)
    g = GAMES.get(gid)
    if g and g["phase"] != "signup":
        await join_cmd.finish("这局正打到一半呢，先把它打完——@我 说「结束斗地主」能收局。")
    if not g:
        g = {"phase": "signup", "players": [], "last_ts": time.time()}
        GAMES[gid] = g
    if event.user_id in g["players"]:
        await join_cmd.finish(at(event.user_id) + " 您已经报过名了，等其他人。")
    if len(g["players"]) >= 3:
        await join_cmd.finish("三位已经齐了，正要发牌——这局没您的位置，等下局 @我 报名。")
        return
    g["players"].append(event.user_id)
    g["last_ts"] = time.time()
    left = 3 - len(g["players"])
    if left > 0:
        await join_cmd.finish(
            at(event.user_id) + f" 入座。还差 {left} 位，@我 说「斗地主」报名。")
    # 三人齐，发牌
    hands, bottom = E.deal()
    g.update({
        "phase": "bid", "hands": {g["players"][i]: hands[i] for i in range(3)},
        "bottom": bottom, "bid_turn": 0, "bids": {}, "bid_high": 0,
        "bid_winner": None, "last_ts": time.time(),
    })
    # 手牌必须在 finish 之前发出（finish 抛异常中断，之后的代码不执行）
    # B 方案：群临时会话私发。绝不在群里亮牌——保暗牌是选 B 的初衷。
    # 私发失败只点名引导对方点我头像搭桥后私聊「看牌」，绝不 show_cards。
    failed: list[int] = []
    for uid in g["players"]:
        text = f"【斗地主·您的手牌】\n{E.show_cards(g['hands'][uid])}"
        ok = await deliver_hand(bot, gid, uid, text)
        if not ok:
            failed.append(uid)
    lines = ["三位到齐，牌发好了。"]
    for i, uid in enumerate(g["players"]):
        lines.append(f"{i+1}. {at(uid)}")
    if failed:
        # 不亮牌：只点名 + 引导私聊拿牌
        lines.append("\n⚠️ 有几位的牌没递进去（多半是还没点我头像搭过话）："
                     + " ".join(at(u) for u in failed))
        lines.append("牌我不在群里亮——请先点我头像发句话（比如「1」）搭个桥，再回来 @我说「看牌」，我单独递给您。")
    else:
        lines.append("各家手牌我私下递过去了，别让人偷看。")
    lines.append(f"\n轮到 {at(g['players'][0])} 叫地主：@我 说「叫」或「不叫」。")
    await join_cmd.finish("\n".join(lines))


# ---------------------------------------------------------------------------
# 叫地主
# ---------------------------------------------------------------------------
def _cur_bidder(g):
    return g["players"][g["bid_turn"]]


async def _game_msg_rule(event: MessageEvent) -> bool:
    """游戏命令粗筛：@我了 + 群里有局（含超时检查）。阶段/轮次/身份细判放 handler 里给提示。
    只认群聊局——私聊 gid_of 返回 user_id，定位不到群局，统一在 handler 里回引导。"""
    if not isinstance(event, MessageEvent):
        return False
    return bool(getattr(event, "to_me", False))


bid_cmd = on_command("叫地主", aliases={"叫", "抢", "不叫", "不抢"}, rule=to_me() & Rule(_game_msg_rule), priority=20, block=True)


@bid_cmd.handle()
async def _(bot: Bot, event: MessageEvent, arg: Message = CommandArg()):
    gid = gid_of(event)
    g = _game_or_none(gid)
    if not g:
        await bid_cmd.finish(_no_game_msg())
        return
    uid = event.user_id
    if g["phase"] != "bid":
        await bid_cmd.finish("这会儿不叫地主。" + _stage_text(g))
        return
    if uid != _cur_bidder(g):
        await bid_cmd.finish(f"叫地主还没轮到您。" + _stage_text(g))
        return
    raw = arg.extract_plain_text().strip()
    # 命令词本身就带"不叫/不抢"，或参数里写了"不叫/不要/不"
    yes = not any(k in (raw or "") for k in ("不",)) and "不叫" not in str(event.get_plaintext()) and "不抢" not in str(event.get_plaintext())
    # 用完整原话判定"不叫"更准（命令词可能被 on_command 拆掉）
    full = event.get_plaintext()
    if any(k in full for k in ("不叫", "不抢", "不要", "不叫地主")):
        yes = False
    g["bids"][uid] = 1 if yes else 0
    word = "叫了地主" if yes else "不叫"
    nxt = g["bid_turn"] + 1
    if nxt < 3:
        g["bid_turn"] = nxt
        g["last_ts"] = time.time()
        await bid_cmd.finish(
            f"{at(uid)} {word}。轮到 {at(g['players'][nxt])} 叫地主：@我 说「叫」或「不叫」。")
    else:
        await _settle_bid(bid_cmd, gid, g, bot)


async def _settle_bid(matcher, gid, g, bot):
    if not any(g["bids"].values()):
        # 三家都不叫，重发——牌变了，必须重新私发三家新牌，否则玩家拿旧牌出不去。
        hands, bottom = E.deal()
        g.update({"hands": {g["players"][i]: hands[i] for i in range(3)},
                  "bottom": bottom, "bid_turn": 0, "bids": {}, "last_ts": time.time()})
        failed = []
        for uid in g["players"]:
            text = f"【斗地主·重新发牌·您的手牌】\n{E.show_cards(g['hands'][uid])}"
            ok = await deliver_hand(bot, gid, uid, text, force=True)
            if not ok:
                failed.append(uid)
        msg = "三家都不叫，重新发牌。"
        if failed:
            msg += ("\n⚠️ 有几位的牌没递进去：" + " ".join(at(u) for u in failed)
                    + "——先点我头像搭个桥，再 @我说「看牌」。牌我绝不在群里亮。")
        else:
            msg += "\n各家新牌我私下递过去了。"
        msg += "\n轮到 " + at(g["players"][0]) + " 叫地主：@我 说「叫」或「不叫」。"
        await matcher.finish(msg)
    # 第一个叫的人当地主（简化抢地主：谁先叫谁得）
    winner = next((u for u in g["players"] if g["bids"].get(u)), g["players"][0])
    g["landlord"] = winner
    g["hands"][winner] = sorted(g["hands"][winner] + g["bottom"])
    g["phase"] = "play"
    g["turn"] = g["players"].index(winner)
    g["last_play"] = None
    g["last_player"] = None
    g["pass_count"] = 0
    g["last_ts"] = time.time()
    # 地主手牌变了(加底牌)，必须更新——force 跳过限流；失败只引导搭桥重来、不亮牌
    ok = await deliver_hand(bot, gid, winner,
                            f"【斗地主·地主手牌(含底牌)】\n{E.show_cards(g['hands'][winner])}",
                            force=True)
    msg = (f"地主定了：{at(winner)}。三张底牌翻开：{E.show_cards(g['bottom'])}\n")
    if not ok:
        msg += (f"⚠️ {at(winner)} 的新手牌（含底牌）没递进去——"
                f"先点我头像发句话搭个桥，再 @我说「看牌」，我单独递给您。\n")
    msg += f"地主先出。轮到 {at(winner)}：@我 说「出 3 4 5」或「提示」。"
    await matcher.finish(msg)


# ---------------------------------------------------------------------------
# 出牌 / 过 / 提示 / 看牌
# ---------------------------------------------------------------------------
def _cur_player(g):
    return g["players"][g["turn"]]


play_cmd = on_command("出", rule=to_me() & Rule(_game_msg_rule), priority=20, block=True)
pass_cmd = on_command("过", aliases={"不出", "要不起"}, rule=to_me() & Rule(_game_msg_rule), priority=20, block=True)
hint_cmd = on_command("提示", rule=to_me() & Rule(_game_msg_rule), priority=20, block=True)
hand_cmd = on_command("看牌", aliases={"手牌"}, rule=to_me() & Rule(_game_msg_rule), priority=20, block=True)


def _next_turn(g):
    g["turn"] = (g["turn"] + 1) % 3


@play_cmd.handle()
async def _(bot: Bot, event: MessageEvent, arg: Message = CommandArg()):
    gid = gid_of(event)
    g = _game_or_none(gid)
    if not g:
        await play_cmd.finish(_no_game_msg())
        return
    uid = event.user_id
    if g["phase"] != "play":
        await play_cmd.finish("这会儿不出牌。" + _stage_text(g))
        return
    if uid != _cur_player(g):
        await play_cmd.finish(f"还没轮到您出牌。" + _stage_text(g))
        return
    raw = arg.extract_plain_text().strip()
    cards, err = E.parse_cards(raw)
    if err:
        await play_cmd.finish(err + "\n例：@我 出 3 4 5")
    typ = E.classify(cards)
    if not typ:
        await play_cmd.finish(E.invalid_hint(cards) + "\n换个出法——@我 说「提示」我给您想。")
    if not E.hand_has(g["hands"][uid], cards):
        await play_cmd.finish("您手里没这些牌，看清楚手牌再出——@我 说「看牌」重看一遍。")
    if not E.can_beat(typ, g["last_play"]):
        await play_cmd.finish(
            "压不过上家——得同牌型更大，或者炸弹/王炸。@我 说「过」跳过。")
    # 合法，扣牌
    g["hands"][uid] = E.remove_cards(g["hands"][uid], cards)
    g["last_play"] = typ
    g["last_player"] = uid
    g["pass_count"] = 0
    g["last_ts"] = time.time()
    left = len(g["hands"][uid])
    head = (f"{at(uid)} 出 {E.show_cards(cards)}（{E.TYPE_NAME[typ['type']]}）\n"
            f"还剩 {left} 张。")
    if left == 0:
        await _game_over(play_cmd, gid, g, uid)
        return
    _next_turn(g)
    # 2026-12-06 用户拍板：对齐他玩过的其他机器人——每次出牌后私发更新手牌给出牌者。
    # 「过」不投递（手牌没变）；提示/看牌原有投递不变。失败只补引导、绝不亮牌。
    ok_hand = await deliver_hand(
        bot, gid, uid,
        f"【斗地主·出牌后您的手牌（{left}张）】\n{E.show_cards(g['hands'][uid])}",
        force=True)
    tail = f"\n轮到 {at(_cur_player(g))}：@我 出牌 / 过 / 提示。"
    if not ok_hand:
        tail += "\n（手牌私发没送到——@我 说「看牌」重看一遍）"
    await play_cmd.finish(head + tail)


@pass_cmd.handle()
async def _(event: MessageEvent):
    gid = gid_of(event)
    g = _game_or_none(gid)
    if not g:
        await pass_cmd.finish(_no_game_msg())
        return
    uid = event.user_id
    if g["phase"] != "play":
        await pass_cmd.finish("这会儿不能过。" + _stage_text(g))
        return
    if uid != _cur_player(g):
        await pass_cmd.finish(f"还没轮到您。" + _stage_text(g))
        return
    if g["last_play"] is None:
        await pass_cmd.finish("这手是您领出，不能过——@我 出牌，或说「提示」。")
    g["pass_count"] += 1
    g["last_ts"] = time.time()
    if g["pass_count"] >= 2:
        # 两家都过 → 最后出牌者重新领出
        leader = g["last_player"]
        g["turn"] = g["players"].index(leader)
        g["last_play"] = None
        g["last_player"] = None
        g["pass_count"] = 0
        await pass_cmd.finish(
            f"{at(uid)} 过。两家都不要，{at(leader)} 重新领出：@我 出牌 / 提示。")
    else:
        _next_turn(g)
        await pass_cmd.finish(f"{at(uid)} 过。轮到 {at(_cur_player(g))}：@我 出牌 / 过 / 提示。")


@hint_cmd.handle()
async def _(bot: Bot, event: MessageEvent):
    gid = gid_of(event)
    g = _game_or_none(gid)
    if not g:
        await hint_cmd.finish(_no_game_msg())
        return
    uid = event.user_id
    if g["phase"] != "play":
        await hint_cmd.finish("这会儿不给提示。" + _stage_text(g))
        return
    if uid != _cur_player(g) or uid not in g.get("hands", {}):
        await hint_cmd.finish(f"还没轮到您。" + _stage_text(g))
        return
    hand = g["hands"][uid]
    target = g["last_play"]
    # 穷举手牌里所有子集代价高；按常见牌型生成候选：单/对/三/炸弹顺子等简化提示
    cand = _hint(hand, target)
    if not cand:
        if target is None:
            tip = "建议您先出小的：@我 出 " + E.show_cards([min(hand)])
        else:
            tip = "我一时没找出能压的单/对/三/炸弹（复杂牌型得您自己拆），@我 说「过」也行。"
    else:
        tip = "可以出：@我 出 " + E.show_cards(cand)
    # 2026-11-22 修复：提示绝不在群里亮牌——它泄露您的具体手牌。
    # 私聊里直接回；群里走临时会话私发（force 跳限流，提示是必要响应）。
    # 私发失败只说一句引导，绝不把 tip 内容发群里。
    if isinstance(event, PrivateMessageEvent):
        await hint_cmd.finish(tip)
    else:
        ok = await deliver_hand(bot, gid, uid, "【斗地主·提示】\n" + tip, force=True)
        if ok:
            await hint_cmd.finish(f"{at(uid)} 提示我私下递您了，照着出就行。")
        else:
            await hint_cmd.finish(
                f"{at(uid)} 提示递不进去——先点我头像发句话搭个桥，再 @我说「提示」，我单独说给您。")


@hand_cmd.handle()
async def _(bot: Bot, event: MessageEvent):
    gid = gid_of(event)
    g = _game_or_none(gid)
    if not g:
        await hand_cmd.finish(_no_game_msg())
        return
    uid = event.user_id
    if uid not in g.get("hands", {}):
        if g["phase"] == "signup" and uid in g.get("players", []):
            await hand_cmd.finish("还在报名、没发牌呢。" + _stage_text(g))
        else:
            await hand_cmd.finish("您不在这局里。" + _stage_text(g))
        return
    text = "【斗地主·您的手牌】\n" + E.show_cards(g["hands"][uid])
    if isinstance(event, PrivateMessageEvent):
        # 已经是私聊（真好友/临时会话），直接回文本
        await hand_cmd.finish(text)
    else:
        # 群里看牌：B 方案群临时会话私发。失败绝不群里明牌——保暗牌。
        ok = await deliver_hand(bot, gid, uid, text, force=True)
        if ok:
            await hand_cmd.finish("手牌我私下递您了，别让人偷看。")
        else:
            await hand_cmd.finish("这会儿递不进去——先点我头像发句话搭个桥，再 @我说「看牌」，我单独递给您。")


def _hint(hand, target):
    """提示选牌全权交给引擎纯函数（见 doudizhu_engine.hint）：
    同牌型最小能压 > 最小炸弹 > 王炸；复杂牌型同样先找同牌型候选，
    不再像旧版那样一遇复杂牌型就甩炸弹/王炸。
    每个候选都经 classify + can_beat + hand_has 校验，保证真能出、真能压。
    """
    return E.hint(hand, target)


async def _game_over(matcher, gid, g, winner):
    landlord = g["landlord"]
    is_landlord = winner == landlord
    peasants = [u for u in g["players"] if u != landlord]
    result = ("地主" if is_landlord else "农民") + "胜"
    del GAMES[gid]
    await matcher.finish(
        f"{at(winner)} 出完了！{result}——"
        + (f"地主 {at(landlord)} 一手牌压到底，厉害。"
           if is_landlord else f"农民 {at(peasants[0])}、{at(peasants[1])} 联手扳倒了地主。")
        + "\n这局账记下了，想再来 @我 说「斗地主」。")


# ---------------------------------------------------------------------------
# 结束 / 超时
# ---------------------------------------------------------------------------
end_cmd = on_command("结束斗地主", aliases={"不打了", "散局"}, rule=to_me() & Rule(_game_msg_rule), priority=20, block=True)


@end_cmd.handle()
async def _(event: MessageEvent):
    gid = gid_of(event)
    g = _game_or_none(gid)
    if not g:
        await end_cmd.finish(_no_game_msg())
        return
    if g["phase"] != "signup" and event.user_id not in g.get("players", []):
        await end_cmd.finish("这局没您的份，别替人散场。")
        return
    del GAMES[gid]
    await end_cmd.finish("牌收了。想玩随时 @我 说「斗地主」。")


async def _timeout_check(event: MessageEvent) -> bool:
    """任何游戏命令进来前，先懒结算超时局。"""
    g = GAMES.get(gid_of(event))
    if g and time.time() - g["last_ts"] > TIMEOUT:
        del GAMES[gid_of(event)]
        return True
    return False
