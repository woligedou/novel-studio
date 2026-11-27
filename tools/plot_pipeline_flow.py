# -*- coding: utf-8 -*-
"""生成「剧情生成流程」设计示意图（PNG）。

设计稿示意：导演规划方向、多主体沙盘生成过程、情感系统按需参与、用户全程可干预。
不代表软件已全部实现。布局坐标按设计单位书写，绘制时统一乘以缩放系数。
"""

import math
import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(os.path.dirname(HERE), "artifacts")
OUT = os.path.join(OUT_DIR, "plot-pipeline-flow.png")

S = 1.7  # 输出缩放：设计单位 -> 像素
FONT_REG = "C:/Windows/Fonts/msyh.ttc"
FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"

W = 1900
MAIN_X, MAIN_W = 190, 1210
MAIN_R = MAIN_X + MAIN_W
SIDE_X, SIDE_W = 1460, 380
BADGE_CX, BADGE_R = 158, 19
CHANNEL_X = 1428
CENTER = MAIN_X + MAIN_W // 2

BG = (250, 248, 244)
INK = (31, 41, 51)
MUTED = (91, 103, 112)
FAINT = (150, 158, 166)
GRAYLINE = (146, 154, 162)
SHADOW = (236, 232, 225)
WHITE = (255, 255, 255)

PHASE = {
    "intent": ((61, 106, 158), (237, 243, 250)),
    "main": ((46, 122, 111), (234, 244, 241)),
    "node": ((154, 107, 47), (248, 240, 228)),
    "sim": ((100, 84, 143), (240, 237, 247)),
    "write": ((63, 122, 70), (237, 245, 236)),
    "decide": ((180, 91, 62), (251, 238, 233)),
}

_fonts = {}


def F(size, bold=False):
    key = (size, bold)
    if key not in _fonts:
        path = FONT_BOLD if bold else FONT_REG
        _fonts[key] = ImageFont.truetype(path, int(round(size * S)), index=0)
    return _fonts[key]


def tw(text, f):
    """设计单位下的文本宽度。"""
    return f.getlength(text) / S


def s(v):
    return int(round(v * S))


def wrap(text, f, maxw):
    """按设计单位宽度折行；避免行首出现收尾标点。"""
    lines, cur = [], ""
    no_start = "，。；：、？！）」』】,.;:!?)|"
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if not cur:
            cur = ch
            continue
        if tw(cur + ch, f) <= maxw:
            cur += ch
        elif ch in no_start:
            cur += ch  # 标点略微溢出，避免孤零零落到下一行
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def round_path(x0, y0, x1, y1, r, step=3):
    """圆角矩形周长采样点，用于虚线描边。"""
    pts = []
    for x in range(int(x0 + r), int(x1 - r), step):
        pts.append((x, y0))
    cx, cy, rad = x1 - r, y0 + r, r
    for a in range(-90, 1, 5):
        pts.append((cx + rad * math.cos(math.radians(a)), cy + rad * math.sin(math.radians(a))))
    for y in range(int(y0 + r), int(y1 - r), step):
        pts.append((x1, y))
    cx, cy = x1 - r, y1 - r
    for a in range(0, 91, 5):
        pts.append((cx + rad * math.cos(math.radians(a)), cy + rad * math.sin(math.radians(a))))
    for x in range(int(x1 - r), int(x0 + r), -step):
        pts.append((x, y1))
    cx, cy = x0 + r, y1 - r
    for a in range(90, 181, 5):
        pts.append((cx + rad * math.cos(math.radians(a)), cy + rad * math.sin(math.radians(a))))
    for y in range(int(y1 - r), int(y0 + r), -step):
        pts.append((x0, y))
    cx, cy = x0 + r, y0 + r
    for a in range(180, 271, 5):
        pts.append((cx + rad * math.cos(math.radians(a)), cy + rad * math.sin(math.radians(a))))
    return pts


def dashed_polyline(d, pts, color, width=2, dash=13, gap=9):
    dist_acc = 0.0
    on = True
    for i in range(1, len(pts)):
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg == 0:
            continue
        t = 0.0
        while t < seg:
            left = (dash if on else gap) - dist_acc
            take = min(left, seg - t)
            if on:
                ax = x0 + (x1 - x0) * (t / seg)
                ay = y0 + (y1 - y0) * (t / seg)
                bx = x0 + (x1 - x0) * ((t + take) / seg)
                by = y0 + (y1 - y0) * ((t + take) / seg)
                d.line([s(ax), s(ay), s(bx), s(by)], fill=color, width=s(width))
            t += take
            dist_acc += take
            if dist_acc >= (dash if on else gap) - 1e-6:
                dist_acc = 0.0
                on = not on


class Flow:
    def __init__(self):
        self.blocks = []
        self.y = 190
        self.side = []
        self.sy = 242  # 让出「贯穿全程」标题行

    def box(self, num, phase, title, pre=(), post=(), diagram=None, dashed=False, tag=None):
        f_t, f_b = F(26, True), F(21)
        pre_lines = [ln for p in pre for ln in wrap(p, f_b, MAIN_W - 56)]
        post_lines = [ln for p in post for ln in wrap(p, f_b, MAIN_W - 56)]
        diag_h = diagram["h"] if diagram else 0
        h = 20 + 38 + len(pre_lines) * 31 + (diag_h + 14 if diagram else 0) + len(post_lines) * 31 + 20
        x0 = MAIN_X
        b = dict(kind="box", num=num, phase=phase, title=title, pre=pre_lines, post=post_lines,
                 diagram=diagram, dashed=dashed, tag=tag, x=x0, y=self.y, w=MAIN_W, h=h)
        self.blocks.append(b)
        self.y += h + 34
        return b

    def item(self, b):
        self.blocks.append(b)
        self.y += b["h"] + 34
        return b

    def card(self, title, items):
        f_b = F(18)
        blocks = [[ln for ln in wrap(p, f_b, SIDE_W - 62)] for p in items]
        n = sum(len(b) for b in blocks)
        h = 18 + 30 + n * 27 + (len(blocks) - 1) * 8 + 18
        self.side.append(dict(title=title, items=blocks, y=self.sy, h=h))
        self.sy += h + 18


def chip_row(d, x, y, w, h, labels, subs, color, fill):
    """一排带小注的圆角标签。"""
    n = len(labels)
    gap = 40 if n == 4 else 56
    cw = (w - gap * (n - 1)) / n
    boxes = []
    f_m, f_sub = F(19, True), F(15)
    for i, lab in enumerate(labels):
        cx = x + i * (cw + gap)
        d.rounded_rectangle([s(cx), s(y), s(cx + cw), s(y + h)], radius=s(9), fill=fill, outline=color, width=s(1.6))
        d.text((s(cx + cw / 2), s(y + 10)), lab, font=f_m, fill=INK, anchor="ma")
        if subs and subs[i]:
            d.text((s(cx + cw / 2), s(y + 38)), subs[i], font=f_sub, fill=MUTED, anchor="ma")
        boxes.append((cx, cw))
    for i in range(n - 1):
        x1 = boxes[i][0] + boxes[i][1] + 6
        x2 = boxes[i + 1][0] - 8
        d.line([s(x1), s(y + h / 2), s(x2), s(y + h / 2)], fill=color, width=s(2))
        d.polygon([(s(x2 + 8), s(y + h / 2)), (s(x2 + 1), s(y + h / 2 - 5)), (s(x2 + 1), s(y + h / 2 + 5))], fill=color)
    # 回环：末个标签底部 -> 下方走回 -> 首个标签底部
    yb = y + h + 26
    first_c = boxes[0][0] + boxes[0][1] / 2
    last_c = boxes[-1][0] + boxes[-1][1] / 2
    d.line([s(last_c), s(y + h), s(last_c), s(yb)], fill=color, width=s(2))
    d.line([s(first_c), s(yb), s(last_c), s(yb)], fill=color, width=s(2))
    d.line([s(first_c), s(yb), s(first_c), s(y + h + 8)], fill=color, width=s(2))
    d.polygon([(s(first_c), s(y + h + 1)), (s(first_c - 5), s(y + h + 11)), (s(first_c + 5), s(y + h + 11))], fill=color)


def main():
    fl = Flow()

    # 输入
    inp = dict(kind="chip", x=MAIN_X + 105, y=fl.y, w=MAIN_W - 210, h=78,
               text="你的输入（可省略）：题材｜人物｜世界｜剧情片段｜或只给一种感觉与爽点；缺的部分系统自拟")
    fl.y += inp["h"] + 30
    fl.blocks.append(inp)

    fl.box(1, "intent", "明确导演意图",
           pre=["整理：希望带来什么体验｜读者主要期待什么｜哪些必须保留｜哪些处理不能接受",
                "三类信息分开标注：你的要求（硬约束）｜已确认方案｜系统暂定创意（不得当成你的要求）",
                "产出「导演意图卡」：等待兑现的问题、爽点落在哪几段、禁止用的手段"])

    fl.box(2, "main", "补充材料，探索主线候选",
           pre=["核心主体（人／城市／国家／文明）｜追求｜限制｜机会；其他主体的目标、资源与回应理由",
                "每条候选写明：承发展什么、转改变什么、兑现节奏与风险；优先贴合你的核心要求",
                "展示推荐路线与理由；难取舍时并列几条"],
           tag=("你选定全书主线", PHASE["decide"][0]))

    fl.box(3, "main", "先设计「承」：故事怎样持续发展",
           pre=["每轮四问，一步步把局势推到下一轮："],
           diagram=dict(h=116, kind="chips4"),
           post=["可成功、合作、受挫、缓和，不必一直加灾难；但每轮都要改变筹码或立场。空转＝连续几轮目标/手段/对手不变"])

    fl.box(4, "main", "再设计「转」，然后「起」和「合」",
           pre=["转：由前面积累产生、改变后续方向；判据：可溯源｜换问题｜旧法失效｜不降智｜不靠天降",
                "验收句：回头看，承里的某件事现在意思不同了",
                "起：进入主线的初始条件（筹码、限制来源、会反目的盟友、待兑现的承诺）；过程中才需要的条件可后置",
                "合：回应转折提出的新问题，呈现结果与回报"])

    fl.box(5, "node", "沿主线设计关键节点",
           pre=["每个节点只定三项：主要事件｜剧情作用｜必要条件；不预写对白、情感反应和行动过程",
                "节点是计划，不是既成事实；配套保存：参与主体｜前后依赖｜所属层级｜状态｜版本"])

    fl.box(6, "node", "逆向规划，连接节点",
           pre=["从下一个节点倒推所需条件 → 与当前状态比较 → 找出缺口 → 设计少量可能路径",
                "区分「事件真正必需的条件」与「某条路线才需要的条件」；检查时间、信息、资源、关系冲突",
                "路径是探索，不是演员必须照做的剧本"])

    fl.box(7, "sim", "沙盘创建或唤醒演员",
           pre=["依据当前情境自动创建；已有主体加载历史、目标、认知、关系、资源",
                "集体演员（城市／国家／文明）需内部决策机制，不能默认全体一个想法",
                "演员单位＝能形成意图、作出决定并行动的主体"])

    fl.box(8, "sim", "多主体交互，环境裁定",
           pre=["交涉、试探、合作、拒绝或行动；演员只能决定尝试什么，不能宣布对方被说服"],
           diagram=dict(h=116, kind="chips3"))

    fl.box(9, "sim", "情感系统：按需挂载", dashed=True, tag=("按需 · 可跳过", PHASE["sim"][0]),
           pre=["何时启用：需要细腻情感，或情感会左右选择与剧情；流程固定、缺少情感基础时可跳过",
                "内部：总结上文 → 定向检索记忆 → 认知与旧情绪 → 八情感评分（强度，不累加）→ 较强情感交互 → 复合结果",
                "输出感受、冲突、行动冲动、状态变化；演员再结合目标与现实约束选择行为",
                "八情感：快乐 悲伤 愤怒 恐惧 信任 厌恶 期待 惊讶；不强迫主体产生导演想要的情绪"])

    fl.box(10, "sim", "检查推演结果，推进或调整",
           pre=["结果可能实现原节点，也可能出现更合理的发展",
                "处理：接受不同的发生方式｜修改连接路径｜提议调整节点；不靠不断加巧合把演员逼到预定结果"])

    # 判断：局部还是重大
    dia = dict(kind="diamond", cx=CENTER, y=fl.y + 6, w=380, h=156,
               lines=["局部调整，", "还是重大改变？"])
    fl.y = dia["y"] + dia["h"] + 26
    fl.blocks.append(dia)

    chips = dict(kind="branch", y=fl.y, h=104,
                 left=dict(x=MAIN_X, w=520, title="局部：自主推进并展示", sub="记录变更，不打断你"),
                 right=dict(x=MAIN_X + 690, w=520, title="重大：交你决定", sub="你的明确要求｜全书主线｜核心转折｜结局方向"))
    fl.y += chips["h"] + 34
    fl.blocks.append(chips)

    fl.box(11, "write", "归档事件与情感，形成记忆",
           pre=["事件进行中持续记录复合情感；结束或转入关联不大的新事件时，归档整段经历",
                "每个主体提取「第一情感」：整段经历留下最深印象的情感（不是最后一刻，也不等于最高分）",
                "以后想到该事件先唤起第一情感，再与新刺激交互；完整过程保留；跨事件保留规则待细化"])

    fl.box(12, "write", "写成正文，核对后更新后续计划",
           pre=["沙盘交付事件过程、主体选择、状态变化 → 导演与正文岗位决定视点、详略、信息揭示顺序、具体表达",
                "正文完成后核对：实际写出的与事件依据是否一致；按确认流程更新正式记录",
                "据此调整未来节点，进入下一轮；候选分支的事件与情感先独立保存，确认后才进正式历史"])

    # 右侧贯穿规则
    fl.card("节点全程可改", [
        "增删查改；编辑后检查依赖、伏笔、关系、正文与记忆的影响",
        "只重查或重演相关部分；已确认内容通过修订保留历史"])
    fl.card("你随时可以介入", [
        "可随时加要求、剧情或情感元素，也可以不加，系统继续推进",
        "加入后判断影响范围并调整，不悄悄覆盖已确认内容"])
    fl.card("可见，但不必逐步审批", [
        "每步展示成果、简要理由与未决问题",
        "缺失必要信息或重大决定时，暂停依赖部分，其余照常"])
    fl.card("持续检查全书完整性", [
        "主线推进、支线关联、伏笔、未兑现期待、节奏",
        "不强制三幕比例、每章钩子或固定桥段"])
    fl.card("候选分支隔离", [
        "未采用推演的事件与情感先独立保存",
        "确认后才进正式历史，避免污染后续"])
    fl.card("每步交付什么", [
        "①意图卡 ②主线候选 ③承的环与每轮结算 ④转的判据、起与合条件",
        "⑤节点表 ⑥条件缺口与候选路径 ⑦⑧事件过程、选择与裁定",
        "⑨复合情感 ⑩调整决定 11 第一情感档案 12 正文与核对结论"])
    fl.card("每阶段自检问题", [
        "意图：期待可验收？禁止手段明确？",
        "承：每轮都改变了筹码或立场吗？",
        "转：能用「回头看重估句」证伪吗？",
        "节点：必要条件写清了吗？",
        "推演：结果由条件裁定吗？"])
    fl.card("常见跑偏与对策", [
        "意图只有形容词 → 换成可验收的期待句",
        "承变成不断遇难而筹码没变 → 每轮结算",
        "转靠突然出现更强的敌人 → 回到积累里找",
        "为到达节点不断塞巧合 → 改路径或调节点",
        "情感写成标签 → 让它影响选择与行动"])
    fl.card("读图顺序", [
        "主线自上而下 1→12；⑨只在该步需要时启用",
        "右栏规则叠加在每一步，不占流程顺序",
        "虚线箭头＝下一轮，回到节点重新规划"])
    fl.card("本图不覆盖", [
        "数据结构与字段、调度与存储、界面与权限",
        "先定流程顺序与依赖，再定实现形态"])
    fl.card("与讨论稿的关系", [
        "按 2026-11-25 的 10 步设计展开；承与转·起·合拆开，故编号为 12 个环节",
        "只画顺序、依赖与判断，字段与实现以合同文档为准"])
    fl.card("怎么用这张图", [
        "设计时逐步对照：这一步的产出能否直接交给下一步",
        "评审时用右栏问题逐条挑错",
        "虚线步骤（情感系统）按需要启用，不是必选"])

    total_h = max(fl.y, fl.sy) + 96

    img = Image.new("RGB", (s(W), s(total_h)), BG)
    d = ImageDraw.Draw(img)

    # 页眉
    d.text((s(70), s(46)), "剧情生成流程：从导演意图到正文", font=F(40, True), fill=INK)
    d.text((s(70), s(112)), "导演规划方向 · 多主体沙盘生成具体过程 · 情感系统按需参与 · 你全程可干预",
           font=F(21), fill=MUTED)
    note = "设计示意 · 不代表已全部实现"
    d.text((s(W - 70 - tw(note, F(17))), s(114)), note, font=F(17), fill=(176, 96, 58))
    d.line([s(70), s(166), s(W - 70), s(166)], fill=(214, 208, 199), width=s(1.6))

    # 贯穿规则卡片
    d.text((s(SIDE_X), s(fl_side_title_y())), "贯穿全程 · 不属于某一步", font=F(21, True), fill=INK)
    for c in fl.side:
        x0, x1 = SIDE_X, SIDE_X + SIDE_W
        d.rounded_rectangle([s(x0 + 3), s(c["y"] + 4), s(x1 + 3), s(c["y"] + c["h"] + 4)], radius=s(10), fill=SHADOW)
        d.rounded_rectangle([s(x0), s(c["y"]), s(x1), s(c["y"] + c["h"])], radius=s(10), fill=(244, 242, 237),
                            outline=(209, 203, 193), width=s(1.2))
        d.rounded_rectangle([s(x0), s(c["y"] + 12), s(x0 + 5), s(c["y"] + 24)], radius=s(2), fill=(150, 158, 166))
        d.text((s(x0 + 20), s(c["y"] + 14)), c["title"], font=F(20, True), fill=INK)
        yy = c["y"] + 52
        for bi, block in enumerate(c["items"]):
            if bi:
                yy += 8
            for li, ln in enumerate(block):
                if li == 0:
                    d.ellipse([s(x0 + 25), s(yy + 11), s(x0 + 30), s(yy + 16)], fill=(158, 150, 140))
                d.text((s(x0 + 38), s(yy)), ln, font=F(18), fill=MUTED)
                yy += 27

    # 主体框
    f_t = F(26, True)
    for b in fl.blocks:
        if b["kind"] == "chip":
            x0, x1 = b["x"], b["x"] + b["w"]
            dashed_polyline(d, round_path(x0, b["y"], x1, b["y"] + b["h"], 12), (176, 168, 156), 1.8)
            lines = wrap(b["text"], F(20), b["w"] - 40)
            d.text((s(x0 + b["w"] / 2), s(b["y"] + b["h"] / 2 - (len(lines) - 1) * 13)),
                   "\n".join(lines), font=F(20), fill=MUTED, anchor="ma", align="center", spacing=s(6))
        elif b["kind"] == "box":
            color, light = PHASE[b["phase"]]
            x0, y0, x1, y1 = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
            d.rounded_rectangle([s(x0 + 4), s(y0 + 5), s(x1 + 4), s(y1 + 5)], radius=s(12), fill=SHADOW)
            d.rounded_rectangle([s(x0), s(y0), s(x1), s(y1)], radius=s(12), fill=WHITE if not b["dashed"] else (247, 244, 251),
                                outline=None if b["dashed"] else color, width=s(1.8))
            if b["dashed"]:
                dashed_polyline(d, round_path(x0, y0, x1, y1, 12), color, 1.8)
            # 左侧色条 + 序号
            d.rounded_rectangle([s(x0), s(y0 + 10), s(x0 + 6), s(y1 - 10)], radius=s(3), fill=color)
            d.ellipse([s(BADGE_CX - BADGE_R), s(y0 + 20 - BADGE_R), s(BADGE_CX + BADGE_R), s(y0 + 20 + BADGE_R)],
                      fill=color)
            d.text((s(BADGE_CX), s(y0 + 20)), str(b["num"]), font=F(21, True), fill=WHITE, anchor="mm")
            d.text((s(x0 + 28), s(y0 + 18)), b["title"], font=f_t, fill=INK)
            if b["tag"]:
                text, tc = b["tag"]
                f_tag = F(15, True)
                wtag = tw(text, f_tag) + 22
                tx = x0 + 28 + tw(b["title"], f_t) + 14
                d.rounded_rectangle([s(tx), s(y0 + 22), s(tx + wtag), s(y0 + 50)], radius=s(11), fill=tc)
                d.text((s(tx + wtag / 2), s(y0 + 36)), text, font=f_tag, fill=WHITE, anchor="mm")
            yy = y0 + 20 + 38
            for ln in b["pre"]:
                d.text((s(x0 + 28), s(yy)), ln, font=F(21), fill=INK if not b["dashed"] else (58, 48, 78))
                yy += 31
            if b["diagram"]:
                if b["diagram"]["kind"] == "chips4":
                    chip_row(d, x0 + 28, yy + 2, MAIN_W - 56, 64,
                             ["主体行动", "其他主体回应", "结果与代价", "新局面"],
                             ["动用哪份筹码", "按各自利益", "谁改变了立场", "为何不能照旧"],
                             color, light)
                else:
                    chip_row(d, x0 + 28, yy + 2, MAIN_W - 56, 64,
                             ["演员决定尝试", "环境按条件裁定", "交互产生新局势"],
                             ["想说/想做什么", "成功与否不由演员自定", "推动下一轮行动"],
                             color, light)
                yy += b["diagram"]["h"] + 14
            for ln in b["post"]:
                d.text((s(x0 + 28), s(yy)), ln, font=F(21), fill=INK)
                yy += 31
        elif b["kind"] == "diamond":
            color, light = PHASE["decide"]
            cx, cy, hw, hh = b["cx"], b["y"] + b["h"] / 2, b["w"] / 2, b["h"] / 2
            pts = [(cx, cy - hh), (cx + hw, cy), (cx, cy + hh), (cx - hw, cy)]
            d.polygon([(s(px), s(py)) for px, py in pts], fill=light, outline=color)
            for i in range(4):
                d.line([s(pts[i][0]), s(pts[i][1]), s(pts[(i + 1) % 4][0]), s(pts[(i + 1) % 4][1])],
                       fill=color, width=s(1.8))
            d.text((s(cx), s(cy - 4)), b["lines"][0], font=F(21, True), fill=INK, anchor="mm")
            d.text((s(cx), s(cy + 28)), b["lines"][1], font=F(21, True), fill=INK, anchor="mm")
        elif b["kind"] == "branch":
            for side_key in ("left", "right"):
                c = b[side_key]
                color, light = PHASE["decide"] if side_key == "right" else PHASE["main"]
                x0, y0, x1 = c["x"], b["y"], c["x"] + c["w"]
                d.rounded_rectangle([s(x0 + 3), s(y0 + 4), s(x1 + 3), s(y0 + b["h"] + 4)], radius=s(10), fill=SHADOW)
                d.rounded_rectangle([s(x0), s(y0), s(x1), s(y0 + b["h"])], radius=s(10),
                                    fill=light if side_key == "right" else (250, 250, 247), outline=color, width=s(1.6))
                d.text((s(x0 + 18), s(y0 + 16)), c["title"], font=F(20, True), fill=INK)
                sub = wrap(c["sub"], F(17), c["w"] - 36)
                yy = y0 + 50
                for ln in sub:
                    d.text((s(x0 + 18), s(yy)), ln, font=F(17), fill=MUTED)
                    yy += 24

    # 连接箭头
    boxes = [b for b in fl.blocks if b["kind"] in ("box", "chip", "diamond", "branch")]
    for prev, nxt in zip(boxes, boxes[1:]):
        x = CENTER
        y0 = prev["y"] + prev["h"]
        y1 = nxt["y"]
        if prev["kind"] == "branch":
            # 两条支线向下汇合
            lx = prev["left"]["x"] + prev["left"]["w"] / 2
            rx = prev["right"]["x"] + prev["right"]["w"] / 2
            ym = y0 + 26
            for px in (lx, rx):
                d.line([s(px), s(y0), s(px), s(ym)], fill=GRAYLINE, width=s(2))
            d.line([s(lx), s(ym), s(rx), s(ym)], fill=GRAYLINE, width=s(2))
            d.line([s(x), s(ym), s(x), s(y1 - 2)], fill=GRAYLINE, width=s(2))
            d.polygon([(s(x), s(y1 - 1)), (s(x - 6), s(y1 - 12)), (s(x + 6), s(y1 - 12))], fill=GRAYLINE)
            continue
        if prev["kind"] == "diamond":
            # 判断分出左右两支
            lx = prev["cx"] - prev["w"] / 4
            rx = prev["cx"] + prev["w"] / 4
            ymid = prev["y"] + prev["h"]
            target_l = nxt["left"]["x"] + nxt["left"]["w"] / 2
            target_r = nxt["right"]["x"] + nxt["right"]["w"] / 2
            for sx, tx in ((lx, target_l), (rx, target_r)):
                start = prev["y"] + prev["h"] * 0.78
                d.line([s(sx), s(start), s(sx), s(y0 + 22)], fill=GRAYLINE, width=s(2))
                d.line([s(sx), s(y0 + 22), s(tx), s(y0 + 22)], fill=GRAYLINE, width=s(2))
                d.line([s(tx), s(y0 + 22), s(tx), s(y1 - 2)], fill=GRAYLINE, width=s(2))
                d.polygon([(s(tx), s(y1 - 1)), (s(tx - 6), s(y1 - 12)), (s(tx + 6), s(y1 - 12))], fill=GRAYLINE)
            continue
        d.line([s(x), s(y0), s(x), s(y1 - 2)], fill=GRAYLINE, width=s(2))
        d.polygon([(s(x), s(y1 - 1)), (s(x - 6), s(y1 - 12)), (s(x + 6), s(y1 - 12))], fill=GRAYLINE)

    # 下一轮回线：末框右侧 -> 通道向上 -> 关键节点右侧
    b12 = [b for b in fl.blocks if b["kind"] == "box" and b["num"] == 12][0]
    b5 = [b for b in fl.blocks if b["kind"] == "box" and b["num"] == 5][0]
    y_from = b12["y"] + b12["h"] / 2
    y_to = b5["y"] + b5["h"] / 2
    pts = [(MAIN_R, y_from), (CHANNEL_X, y_from), (CHANNEL_X, y_to), (MAIN_R + 2, y_to)]
    dashed_polyline(d, pts, (168, 160, 150), 1.8, dash=11, gap=8)
    d.polygon([(s(MAIN_R + 1), s(y_to)), (s(MAIN_R + 12), s(y_to - 6)), (s(MAIN_R + 12), s(y_to + 6))],
              fill=(168, 160, 150))
    lab = "下一轮：调整未来节点"
    f_lab = F(16)
    timg = Image.new("RGBA", (s(tw(lab, f_lab)) + 8, s(24)), (0, 0, 0, 0))
    ImageDraw.Draw(timg).text((0, 0), lab, font=f_lab, fill=(120, 112, 104))
    timg = timg.rotate(90, expand=True)
    mid = (y_from + y_to) / 2
    img.paste(timg, (s(CHANNEL_X + 6), s(mid - timg.size[1] / S / 2)), timg)

    # 图例
    ly = total_h - 96
    d.line([s(70), s(ly - 16), s(W - 70), s(ly - 16)], fill=(214, 208, 199), width=s(1.2))
    d.text((s(70), s(ly + 4)), "阶段：", font=F(17, True), fill=MUTED)
    lx = 70 + 62
    for name, key in (("意图", "intent"), ("主线（承·转·起·合）", "main"), ("节点", "node"),
                      ("沙盘推演", "sim"), ("归档与成文", "write")):
        d.rounded_rectangle([s(lx), s(ly + 8), s(lx + 18), s(ly + 26)], radius=s(4), fill=PHASE[key][0])
        d.text((s(lx + 26), s(ly + 4)), name, font=F(17), fill=MUTED)
        lx += 26 + tw(name, F(17)) + 26
    ly2 = ly + 40
    d.text((s(70), s(ly2)), "图例：", font=F(17, True), fill=MUTED)
    legend = "实线框＝步骤　虚线框＝按需/可跳过　菱形＝判断　红色＝交你决定　虚线箭头＝下一轮"
    d.text((s(70 + 62), s(ly2)), legend, font=F(17), fill=MUTED)
    d.text((s(W - 70 - tw("novel-studio · 剧情生成流程（设计稿）", F(15))), s(ly2 + 4)),
           "novel-studio · 剧情生成流程（设计稿）", font=F(15), fill=FAINT)

    os.makedirs(OUT_DIR, exist_ok=True)
    img.save(OUT)
    print("saved", OUT, img.size)


def fl_side_title_y():
    return 196


if __name__ == "__main__":
    main()
