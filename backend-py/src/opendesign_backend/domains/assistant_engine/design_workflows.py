"""内置专项任务。阶段顺序由依赖和用户指定的席位优先级共同决定。"""

# 阶段 ID、角色、依赖、任务。无额外任务文本时沿用已校验的席位交付说明。
WORKFLOWS = {
    "od_team_graphic": [
        ("brief", "od_creative", [], "核对画幅、渠道、必填内容、安全区与禁改项"),
        ("direction", "od_creative", ["brief"], "确定视觉层级和风格方向，列出可沿用的已批样式"),
        ("copy", "od_copy", ["direction"], ""),
        ("od_visual", "od_visual", ["direction"], ""),
        ("page", "od_graphic", ["copy", "od_visual"], "合并文字与画面，提交主稿、可编辑版位表和裁切边界"),
        ("variants", "od_graphic", ["page"], "按确认主稿逐渠道重排，列出字数和裁切冲突"),
    ],
    "od_team_commerce": [
        ("brief", "od_creative", [], "按 SKU 整理用户资料、规格、渠道和禁用承诺"),
        ("evidence", "od_strategy", ["brief"], "逐 SKU 提取卖点、证据与缺口"),
        ("appearance", "od_product", ["brief"], "逐 SKU 锁定外观、尺寸和不允许变动的细节"),
        ("direction", "od_creative", ["evidence", "appearance"], "列出事实冲突和方向选项，排除无证据卖点"),
        ("copy", "od_copy", ["direction", "evidence"], ""),
        ("scene", "od_product", ["direction", "appearance"], ""),
        ("page", "od_graphic", ["copy", "scene"], "按 SKU 组合首图与详情页样板，标注尺寸与卖点"),
        ("variants", "od_graphic", ["page"], "按确认样板扩展尺寸变体，保留 SKU 与文案对应关系"),
    ],
    "od_team_ip": [
        ("brief", "od_visual", [], "核对角色用途、受众、画风及系列范围"),
        ("voice", "od_copy", ["brief"], "探索角色语气、词表和语言边界"),
        ("outline", "od_character", ["brief"], "探索轮廓、比例和识别点"),
        ("character", "od_character", ["voice", "outline"], "合并角色设定，标明不变量和可变项"),
        ("direction", "od_visual", ["character"], "提交代表样张方案与锁定项，等待用户选择"),
        ("illustrations", "od_illustration", ["direction", "character"], ""),
        ("copy", "od_copy", ["direction", "voice"], "逐幅补标题，遵循已锁定的角色语气"),
    ],
    "od_team_product": [
        ("brief", "od_strategy", [], "汇总使用需求、已知尺寸、限制和证据"),
        ("direction", "od_product", ["brief"], "提出形态草案和待测项，等待用户选择形态"),
        ("parts", "od_product", ["direction"], "锁定部件结构、材质、单位和未测尺寸"),
        ("od_visual", "od_visual", ["parts"], ""),
        ("identity", "od_brand", ["parts"], ""),
        ("views", "od_product", ["parts", "od_visual", "identity"], "整合多视图并列出品牌与结构冲突"),
    ],
    "od_team_film": [
        ("brief", "od_film", [], "核对片长、节拍、叙事范围与交付画幅"),
        ("dialogue", "od_copy", ["brief"], "按节拍拆分对白与配时"),
        ("direction", "od_film", ["brief", "dialogue"], "核对片长与节拍，列出关键创作方向"),
        ("character", "od_character", ["direction"], ""),
        ("scene", "od_visual", ["direction"], ""),
        ("shots", "od_storyboard", ["character", "scene", "dialogue"], "拆镜，列明镜号、时长、首尾状态和素材引用"),
    ],
}


def build(source, slots, add):
    by_id = {s["id"]: s for s in slots}
    pending = list(WORKFLOWS[source])
    order = list(by_id)
    complete = set()
    work = []
    while pending:
        ready = [row for row in pending if set(row[2]) <= complete]
        if not ready:
            raise ValueError("工作流存在缺失或循环依赖")
        row = min(ready, key=lambda r: order.index(r[1]))
        key, role, deps, task = row
        add(key, role, deps, task or by_id[role]["output"])
        pending.remove(row)
        complete.add(key)
        if key not in ("brief", "direction"):
            work.append(key)
    return work
