# -*- coding: utf-8 -*-
"""斗地主纯逻辑引擎（无 NoneBot 依赖，可独立单测）。

牌用点数(int)表示：
  3..10 -> 3..10, J=11, Q=12, K=13, A=14, 2=15, 小王=16, 大王=17
牌型判定 classify(cards) -> dict(type, main, n, len) 或 None(非法)
压牌 can_beat(a, b)：a 能否压过 b（b=None 表示自由出牌）
"""
import random
from collections import Counter

# 显示
_SHOW = {11: "J", 12: "Q", 13: "K", 14: "A", 15: "2", 16: "小王", 17: "大王"}
for _v in range(3, 11):
    _SHOW[_v] = str(_v)


def show_rank(r):
    return _SHOW.get(r, str(r))


def show_cards(cards):
    """把点数列表显示成可读牌面，从大到小。"""
    return " ".join(show_rank(c) for c in sorted(cards, reverse=True))


def _parse_token(tok):
    t = tok.strip().lower()
    if t == "2":
        return 15
    if t in ("小王", "xw", "x", "jokers"):
        return 16
    if t in ("大王", "dw", "d"):
        return 17
    if t == "王":  # 单独的"王"按小王处理，避免歧义时至少能出牌
        return 16
    if t == "10":
        return 10
    if t.isdigit():
        v = int(t)
        if 3 <= v <= 15:
            return v
        return None
    if t in ("j",):
        return 11
    if t in ("q",):
        return 12
    if t in ("k",):
        return 13
    if t in ("a",):
        return 14
    if t == "2":
        return 15
    return None


def parse_cards(text):
    """把用户输入解析成点数列表。支持 '3 4 5'/'34567'/'10JQKA'/'3334'/'小王 大王' 等。
    返回 (cards, err)；err 为 None 表示成功。
    """
    if not text or not text.strip():
        return None, "没写要出的牌。"
    s = text.strip()
    # 统一：中文大小王先加空格隔开（处理 大王小王 / 3小王 等连写）
    s = s.replace("大王", " 大王 ").replace("小王", " 小王 ")
    # 用正则切 token：10 / 单个数字 / JQKAjqka / 2 / 小王大王 / xw dw
    import re
    pat = r"10|[3-9]|2|[JQKAjqka]|大王|小王|xw|dw"
    # 坑175：孤立数字1不是牌，却被旧正则静默吞掉（18→8、110→10、大王1→大王）。
    # 把合法token从串里抠掉，若还剩非空白字符（如1），说明有非法字符被吞，报错而不是误出牌。
    # 注意不能简单禁止相邻字符——910/a3/Q10/10JQKA 都是合理连写，抠完无残留，不受影响。
    residual = re.sub(r"\s", "", re.sub(pat, "", s))
    if residual:
        return None, f"「{residual[0]}」不是牌，牌里没有这个。"
    toks = re.findall(pat, s)
    if not toks:
        return None, "没认出牌，试试「3 4 5」这样写。"
    cards = []
    for t in toks:
        v = _parse_token(t)
        if v is None:
            return None, f"「{t}」不是牌。"
        cards.append(v)
    return cards, None


def _is_consecutive(ranks):
    sr = sorted(ranks)
    return all(sr[i] + 1 == sr[i + 1] for i in range(len(sr) - 1))


def _no_two_no_joker(ranks):
    return all(r <= 14 for r in ranks)


def classify(cards):
    """判定牌型。返回 dict(type, main, n) 或 None。
    main=比较用的主牌点数；n=连续组数(顺子/连对/飞机)或主体张数。
    """
    if not cards:
        return None
    # 防御：合法点数只有 3..17（3..15 普通牌，16小王17大王）。
    # 用户路径 parse_cards 不会产生点数 2（"2"被解析成15），但 classify 是纯函数，
    # 不该接受越界点数（如误传字面 2 会被顺子判定当成 2 而放行）。
    if any(r < 3 or r > 17 for r in cards):
        return None
    n = len(cards)
    cnt = Counter(cards)
    ranks = sorted(cnt)

    # 大小王每样只有一张，重复王（16或17出现多次）必非法
    if cnt.get(16, 0) > 1 or cnt.get(17, 0) > 1:
        return None

    # 王炸
    if n == 2 and set(cards) == {16, 17}:
        return {"type": "rocket", "main": 17, "n": 1}

    # 炸弹
    if n == 4 and len(cnt) == 1:
        return {"type": "bomb", "main": ranks[0], "n": 1}

    # 单张
    if n == 1:
        return {"type": "single", "main": cards[0], "n": 1}

    # 对子
    if n == 2 and len(cnt) == 1 and cnt[ranks[0]] == 2:
        return {"type": "pair", "main": ranks[0], "n": 1}

    # 三张
    if n == 3 and len(cnt) == 1 and cnt[ranks[0]] == 3:
        return {"type": "triple", "main": ranks[0], "n": 1}

    # 三带一 / 三带二
    triples = [r for r in ranks if cnt[r] == 3]
    if n == 4 and len(triples) == 1:
        rest = [r for r in ranks if r != triples[0]]
        if len(rest) == 1 and cnt[rest[0]] == 1:
            return {"type": "triple_single", "main": triples[0], "n": 1}
    if n == 5 and len(triples) == 1:
        rest = [r for r in ranks if r != triples[0]]
        if len(rest) == 1 and cnt[rest[0]] == 2:
            return {"type": "triple_pair", "main": triples[0], "n": 1}

    # 顺子：>=5 张，全单张，无2无王，连续
    if n >= 5 and all(cnt[r] == 1 for r in ranks) and _no_two_no_joker(ranks) and _is_consecutive(ranks):
        return {"type": "straight", "main": max(ranks), "n": n}

    # 连对：>=3对，全对子，无2无王，连续
    if n >= 6 and n % 2 == 0 and all(cnt[r] == 2 for r in ranks) and _no_two_no_joker(ranks) and _is_consecutive(ranks):
        return {"type": "pair_straight", "main": max(ranks), "n": n // 2}

    # 飞机相关：主体是 count==3 且连续的 rank（无2无王）
    tri_ranks = sorted([r for r in ranks if cnt[r] == 3 and r <= 14])
    if len(tri_ranks) >= 2 and _is_consecutive(tri_ranks):
        k = len(tri_ranks)
        body = k * 3
        # 纯飞机：全部是三张，连续
        if n == body and all(cnt[r] == 3 for r in ranks):
            return {"type": "plane", "main": max(tri_ranks), "n": k}
        # 飞机带单：主体连续三张 + k 张单牌（按剩余张数算，翅膀点数可重复，如 333444 55）
        if n == body + k:
            rest = [c for c in cards if c not in tri_ranks]
            if len(rest) == k:
                return {"type": "plane_single", "main": max(tri_ranks), "n": k}
        # 飞机带对：主体连续三张 + k 个对子
        if n == body + 2 * k:
            rest = [r for r in ranks if r not in tri_ranks]
            if len(rest) == k and all(cnt[r] == 2 for r in rest):
                return {"type": "plane_pair", "main": max(tri_ranks), "n": k}

    # 四带二（两个单 / 一对）/ 四带两对
    # 完整规则：3333 44（四带一对）也算四带二。按"剩余张数"判断，不按去重 rank 个数。
    quads = [r for r in ranks if cnt[r] == 4]
    if n == 6 and len(quads) == 1:
        rest = [c for c in cards if c != quads[0]]
        if len(rest) == 2:  # 两张任意：两个单 或 一对（3333 44）都合法
            return {"type": "four_two_single", "main": quads[0], "n": 2}
    if n == 8 and len(quads) == 1:
        rest = [c for c in cards if c != quads[0]]
        if len(rest) == 4 and all(cnt[r] == 2 for r in ranks if r != quads[0]):
            return {"type": "four_two_pair", "main": quads[0], "n": 2}

    return None


# 牌型名（发消息用）
TYPE_NAME = {
    "single": "单张", "pair": "对子", "triple": "三张",
    "triple_single": "三带一", "triple_pair": "三带二",
    "straight": "顺子", "pair_straight": "连对",
    "plane": "飞机", "plane_single": "飞机带单", "plane_pair": "飞机带对",
    "four_two_single": "四带二", "four_two_pair": "四带两对",
    "bomb": "炸弹", "rocket": "王炸",
}


def invalid_hint(cards):
    """出牌非法时的具体提示：尽量说清为什么、给个合法写法示例。"""
    from collections import Counter
    n = len(cards)
    cnt = Counter(cards)
    hi = max(cnt.values())
    if n == 2:
        return "两张牌只有成对（如「3 3」）或大小王（王炸）才能一起出。"
    if n == 3:
        return "三张得是同一个点数（如「3 3 3」）才能一起出。"
    if n == 4:
        if hi == 3:
            return "三带一是三张同点 + 一张单牌，您这种凑法不成。"
        return "四张只有炸弹（四个同点）、或三带一才能出。"
    if n == 5:
        if hi == 3:
            return "三带二是三张同点 + 一对，您这种凑法不成。"
        return "五张得是顺子（5 张连续、不含 2 和王）或三带二。"
    if n == 6:
        if hi == 4:
            return "四带二是四个同点 + 两张（可一对，如「3333 44」）；您这两张不成对也行，但得写两张单。"
        return "六张常见是连对（三对连续）或四带二；您这组不满足。"
    return "这组牌凑不成任何合法牌型——@我 说「提示」我帮您想。"


def can_beat(a, b):
    """a 能否压过 b。b=None 表示自由出牌（新一轮领出）。"""
    if a is None:
        return False
    if b is None:
        return True
    if b["type"] == "rocket":
        return False
    if a["type"] == "rocket":
        return True
    if b["type"] == "bomb" and a["type"] != "bomb":
        return False
    if a["type"] == "bomb" and b["type"] != "bomb":
        return True
    if a["type"] != b["type"]:
        return False
    if a.get("n") != b.get("n"):
        return False
    return a["main"] > b["main"]


def hint_same_type(hand, target):
    """生成与 target 同牌型、同张数的候选（按主牌点数从小到大），不含炸弹/王炸。

    这里只生成"结构模板"：每个候选仍需经 classify + can_beat + hand_has
    校验后才能用（见 hint()）。覆盖单/对/三/三带/顺子/连对/飞机/四带二/炸弹。
    王炸压不了，不生成；炸弹/王炸作为最后手段由 hint() 单独处理。
    """
    if not target:
        return []
    cnt = Counter(hand)
    t = target["type"]
    main = target["main"]
    out, seen = [], set()

    def add(cards):
        key = tuple(sorted(cards))
        if key not in seen:
            seen.add(key)
            out.append(list(cards))

    def wings(exclude, per=2):
        """翅膀候选池：不在 exclude 里的点数，每点数最多 per 张，按点数升序。"""
        return [w for w in sorted(cnt) if w not in exclude
                for _ in range(min(cnt[w], per))]

    if t == "single":
        for r in sorted(cnt):
            if r > main:
                add([r])
    elif t == "pair":
        for r in sorted(cnt):
            if r > main and cnt[r] >= 2:
                add([r, r])
    elif t == "triple":
        for r in sorted(cnt):
            if r > main and cnt[r] >= 3:
                add([r, r, r])
    elif t == "triple_single":
        pool = wings(set())
        for r in sorted(cnt):
            if r > main and cnt[r] >= 3:
                pick = next((w for w in pool if w != r), None)
                if pick is not None:
                    add([r, r, r, pick])
    elif t == "triple_pair":
        for r in sorted(cnt):
            if r > main and cnt[r] >= 3:
                pick = next((w for w in sorted(cnt) if w != r and cnt[w] >= 2), None)
                if pick is not None:
                    add([r, r, r, pick, pick])
    elif t == "straight":
        L = target["n"]
        # 起点 a..a+L-1 必须全在 3..14（A），故最大牌 a+L-1<=14 → a<=15-L。
        # range 上限取 16-L（不含），让 a 最大到 15-L，才能覆盖以 A 收尾的顺子。
        for a in range(3, 16 - L):
            seq = list(range(a, a + L))
            if all(cnt[r] >= 1 for r in seq) and seq[-1] > main:
                add(seq)
    elif t == "pair_straight":
        K = target["n"]
        for a in range(3, 16 - K):
            seq = list(range(a, a + K))
            if all(cnt[r] >= 2 for r in seq) and seq[-1] > main:
                add([r for r in seq for _ in range(2)])
    elif t in ("plane", "plane_single", "plane_pair"):
        K = target["n"]
        bases = [s for s in (list(range(a, a + K)) for a in range(3, 16 - K))
                 if all(cnt[r] >= 3 for r in s) and s[-1] > main]
        if t == "plane":
            for seq in bases:
                add([r for r in seq for _ in range(3)])
        elif t == "plane_single":
            for seq in bases:
                body = [r for r in seq for _ in range(3)]
                pool = wings(set(seq))
                if len(pool) >= K:
                    add(body + pool[:K])
        else:  # plane_pair
            for seq in bases:
                body = [r for r in seq for _ in range(3)]
                pairs = [w for w in sorted(cnt) if w not in seq and cnt[w] >= 2]
                if len(pairs) >= K:
                    add(body + [x for w in pairs[:K] for x in (w, w)])
    elif t == "four_two_single":
        for r in sorted(cnt):
            if r > main and cnt[r] >= 4:
                pick = [w for w in wings({r}) if w != r][:2]
                if len(pick) == 2:
                    add([r] * 4 + pick)
    elif t == "four_two_pair":
        for r in sorted(cnt):
            if r > main and cnt[r] >= 4:
                pairs = [w for w in sorted(cnt) if w != r and cnt[w] >= 2][:2]
                if len(pairs) == 2:
                    add([r] * 4 + [x for w in pairs for x in (w, w)])
    elif t == "bomb":
        for r in sorted(cnt):
            if r > main and cnt[r] == 4:
                add([r] * 4)
    # rocket 无法被压，不生成
    return out


def hint(hand, target):
    """完整提示选牌：同牌型最小能压 > 最小炸弹 > 王炸；target=None 给最小单张。

    返回的牌一定合法、手里有、能压过 target——候选都经 classify/can_beat/hand_has 校验。
    """
    if target is None:
        return [min(hand)] if hand else []
    cnt = Counter(hand)

    def usable(cards):
        typ = classify(cards)
        return typ is not None and can_beat(typ, target) and hand_has(hand, cards)

    # ① 同牌型同张数，优先最小的能压牌（省炸弹、省大牌）
    for cand in hint_same_type(hand, target):
        if usable(cand):
            return cand
    # ② 同牌型压不了，才动最小的炸弹
    if target["type"] not in ("bomb", "rocket"):
        for r in sorted(cnt):
            if cnt[r] == 4 and usable([r] * 4):
                return [r] * 4
    # ③ 最后手段才是王炸
    if target["type"] != "rocket" and 16 in cnt and 17 in cnt and usable([16, 17]):
        return [16, 17]
    return []


def deal():
    """洗一副牌，发三家各17张，底牌3张。返回 (hands[3], bottom)。"""
    deck = list(range(3, 18)) * 4  # 3..王 各4张（大小王各4张仅在此用于洗牌，实际每样1张）
    # 上面会让王各4张，纠正：标准54张 = 3..2(13种)*4 + 小王1 + 大王1
    deck = [r for r in range(3, 16) for _ in range(4)] + [16, 17]
    random.shuffle(deck)
    hands = [sorted(deck[:17]), sorted(deck[17:34]), sorted(deck[34:51])]
    bottom = sorted(deck[51:54])
    return hands, bottom


def remove_cards(hand, play):
    """从手牌里扣掉要出的牌（按点数计数扣）。返回新列表；不足返回 None。"""
    h = list(hand)
    for c in play:
        if c not in h:
            return None
        h.remove(c)
    return h


def hand_has(hand, play):
    return remove_cards(hand, play) is not None
