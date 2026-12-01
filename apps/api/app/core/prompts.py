"""LLM 输出格式规范集中地(方案 A 提取)——两个职责:

1. **prompt 片段常量**:各调用点的输出排版/格式纪律,点单拼装进各自 prompt。
   改排版只动这里(单一事实源),拼装方需保持既有 prompt 字节不变
   (system 前缀缓存稳定 + 行为零漂移)。
2. **parse_json_reply**:「剥围栏→括号截取→loads→对象校验」的统一回复解析,
   替代 grader/self_eval/归位/research 四处手抄(提炼自 research._json_from_text)。

归位:app/core(§1.2 基础设施层),agent 与 services 双向可 import,无环。
"""

from __future__ import annotations

import json
from typing import Any

# ---- 通用格式纪律(各调用点统一口径) ----
JSON_OUTPUT_RULE = "按 JSON 输出(不要其他内容):"

# ---- 答疑(tutor)输出排版:窄框对话 + 引用规范(前端 linkifyCitations/linkifyUrls 与之配对) ----
# 底料是节级窗口(当前节±相邻+全课目录):引用只允许窗口内;窗口外如实说没带
CITE_COURSE_RULE = (
    "1. **课件优先**:问题能从课件内容回答的,基于课件答,注明「课件第N节」;"
    "只引用底料窗口内的节(窗口外只知标题——问及时如实说「当前上下文没带那节,"
    "可翻到该节再问」),不许凭目录标题猜内容。"
)
CITE_WEB_RULE = (
    "2. **课件之外**:涉及最新实践/版本/课件没讲的知识,用 web_search 查,\n"
    "回答时用 [1][2] 标注来源,末尾列来源链接。"
)
CHAT_NARROW_RULE = (
    "7. **回答显示在窄对话框**:少用标题和多级列表;短问题 1-3 句直接答;\n"
    "确需分点用单层短横线列表,不嵌套;加粗只标关键词。像口头答疑,不是写文档。"
)

# ---- 复述批改(grader)产出规范:score/comment/gaps/precise 的 JSON + 标尺 ----
# 后续批改排版改版在此单点改(2026-11 拍板,先提取后改版)
# gaps=T2 错因结构化(2026-11-24):comment 三行制管展示,gaps 是平行的机器可读错因,
# 落 learning_grades.gaps 列 → 复习卡「上次漏了」+ 答疑对症引导两个消费方
GRADE_OUTPUT_SPEC = (
    JSON_OUTPUT_RULE
    + "\n"
    + '{{"score": 0~100 的整数,\n'
    '  "comment": "恰好三行,每行一条(配结算环+分条展示):\\n'
    "✓ 对在哪——一条具体的,不空夸\\n"
    "✗ 缺在哪——一条最值得补的\\n"
    '→ 下一步——一句行动:怎么补/下次复述先想什么",\n'
    '  "gaps": ["结构化缺失点,从「✗缺在哪」平行拆出:每条一句、点名一个具体缺失的点'
    "(可拆多条,最多 4 条;不写套话不复述整句评语);全对时给空数组 []],\n"
    '  "precise": "标准表述——分数再高也给,pass 时作为「更完整的说法」"}}\n'
    "\n"
    "评分标尺:\n"
    "- 85~100:核心关系/步骤全对,细节小瑕疵不扣\n"
    "- 70~84:核心说清,且能说清「什么时候用、怎么选」;个别小漏不扣\n"
    "- 40~69:方向对但漏了关键一半,或踩了标准里点名的坑\n"
    "- 0~39:说反了/完全没说到点子上\n"
    "- 反背诵:只复述课件原文或背定义、没有自己的组织与使用判断 → 上限 60(不过,"
    "引导先问 AI 老师再用自己的话重述)\n"
    "\n"
    "判定尺度(服务端按 score≥70 判过):\n"
    "- 70 以上:核心说清即过,措辞小瑕疵不扣\n"
    "- 70 以下:漏关键或说反——学员会先问 AI 老师再重新复述"
)

# ---- 备课(prep)教学四宝石:老 Claude 会话制出课的优点制度化(2026-11-17 考据拍板) ----
# 坑是主菜:老笔记里最值钱的部分(每子题必讲生产踩坑)
PITFALL_RULE = (
    "# 坑是主菜(每节必配)\n"
    "每节至少一个 callout(warn) 讲「生产踩坑」:这个知识点落地时最容易踩的具体坑——"
    "症状是什么、为什么发生、怎么避免。优先取自备课材料里的反面案例;"
    "材料没有时按该主题公认工程教训补(例:「参数必填太多→模型连环追问;"
    "工具不报缺参→模型瞎编」)。坑是主菜,不是配菜——不能等读者踩了才说。"
)
# 开发落地三问:老模板的必填骨架(触发场景/设计决策/实现要点)
DEV_LANDING_RULE = (
    "# 开发落地三问(每节收尾必答)\n"
    "每节最后用 1~2 个 p 块回答三问:①造什么的时候会碰到它(触发场景,给可观察症状);"
    "②设计时怎么决策(判断标准/取舍条件,可给小表);③实现上具体怎么做(要点级做法或现成件)。"
    "三问答不出 = 这节还不该动笔。"
)
# 现成件:可直接抄的参考实现清单
OFF_THE_SHELF_RULE = (
    "# 现成件(全课至少一处)\n"
    "至少一节给「可直接抄的参考实现/库」清单:真实存在的库函数、框架组件或知名开源里的对应物"
    "(例:SWE-agent 的 last_n_observations、LangGraph 的 trim_messages、Claude Code 的 "
    "auto-compaction),并写清各自对应本课哪个概念。不许编造不存在的库。"
)
# 可溯源断言:禁止无出处的量化成效数字(2026-11-23 parsing-layer 复审 11 条 unsupported 暴露的病灶)
TRACEABLE_CLAIM_RULE = (
    "# 断言必须可溯源(硬纪律)\n"
    "禁止无出处的量化成效断言:「提升/降低 N%」「成功率从 A% 到 B%」「稳定在 N% 以上」这类数字,"
    "只有直接来自备课材料原文摘录(挂得上证据)才能写;材料里没有就改写成定性表述"
    "(例:「显著减少语法错误」而不是「减少 40% 语法错误」)。同理:「效果最好」「适用性最广」这类"
    "无来源的横向排名断言也不许写。检查点/测验的判分标准不得要求学员复述材料里不存在的数字或事实——"
    "学员会被要求背下编造的内容才能过关。代码示例的输入输出可以对齐官方文档常见行为,但不得声称已运行。"
)
# 只写材料撑得住的:备课深度受材料密度约束(2026-11-23 E2E:20 要点撑 49 块,8 块 partial 被门禁拦截)
STAY_WITHIN_EVIDENCE_RULE = (
    "# 只写材料撑得住的内容(硬纪律)\n"
    "每个事实断言都要能挂上备课材料的具体要点;材料里没有的内容不要写——宁浅勿编。"
    "块数规模与该节材料要点数匹配:一个事实块至少对应一个要点,要点少就少写几块,"
    "5 个要点撑 12 个块的课会在发布门禁被逐块打回。深度来自对已证据化内容的解释、组织、"
    "对比和示例(示例须申报 exemplary),不来自无据补充新事实。写节前先核对该节 covers "
    "对应的材料组;觉得材料不足以撑起规划深度,就交回较薄的节,不要脑补扩展。"
)
# 测验反出千(2026-11-24 T1 借鉴 /teach):学员该靠理解作答,不靠猜出题习惯——
# 长短/位置/格式三类泄漏口全堵住。T3 追加应用型题面纪律:考「会不会用」不考「背没背」,
# 与批改端反背诵条款(复述原文/纯背定义上限 60)两头咬合。
QUIZ_FAIRNESS_RULE = (
    "# 测验公平性(出测验题时适用)\n"
    "出测验题守住三条,不许出千:①同一题的各选项长度尽量接近(字数相当),"
    "不靠长短泄露答案;②正确答案的位置在多题间随机分布,不固定落在同一序号;"
    "③禁止用格式差异给答案暗示——正确项不加粗、不独享标点或句式,各选项措辞风格一致。\n"
    "题面尽量情境化:优先「遇到 X 情况,你会怎么判断/排查/选」这类应用题,"
    "考「换个场景会不会用」,少出「A 是什么」的直接复述题;"
    "通过标准(pass_rule)相应写明「能把概念用到新情境」,而不是「说出定义原文」。"
)


def parse_json_reply(
    text: str, *, diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """模型回复 → JSON 对象;容忍 ```json 围栏与前置废话(找 {…} 截取),
    零文本/坏 JSON/非对象一律返回 None,兜底语义由调用方定(重试/skipped/报错)。
    """
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`").removeprefix("json").strip()
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        if diagnostic is not None:
            diagnostic.update(code="json_object_missing", message="Expected a JSON object")
        return None
    try:
        d = json.loads(t[start : end + 1])
    except json.JSONDecodeError as error:
        if diagnostic is not None:
            diagnostic.update(code="invalid_json", message=error.msg,
                              line=error.lineno, column=error.colno, position=error.pos,
                              position_basis="extracted_json_object",
                              excerpt=t[start + max(0, error.pos - 80):
                                        start + error.pos + 80])
        return None
    if not isinstance(d, dict) and diagnostic is not None:
        diagnostic.update(code="json_object_required", message="Expected a JSON object")
    return d if isinstance(d, dict) else None
