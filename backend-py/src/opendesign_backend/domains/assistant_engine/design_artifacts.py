"""只解析成果业务字段。身份、权限、版本与引用范围均来自宿主。"""
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]
Names = Annotated[list[Text], Field(min_length=1, max_length=100)]
Positive = Annotated[float, Field(gt=0, le=100000)]


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Draft(Fields):
    summary: Text
    unverified: list[Text]
    nodeIds: list[Text] = Field(default_factory=list)
    assetIds: list[Text] = Field(default_factory=list)
    references: dict[Text, int] = Field(default_factory=dict)

    def check(self):
        return None


class Requirement(Fields):
    item: Text
    source: Text


class Brief(Draft):
    goal: Text
    audience: Text
    required: list[Requirement]
    variable: list[Text]
    source: Text


class Direction(Brief):
    directions: Annotated[dict[Text, Text], Field(min_length=1, max_length=10)]

    def check(self):
        if any(len(k) > 64 or len(v) > 900 for k, v in self.directions.items()):
            raise ValueError("方向 ID 限 64 字，方向描述限 900 字")


class Size(Fields):
    width: Positive
    height: Positive
    unit: Literal["px", "mm", "cm", "pt", "dp"]


class Identity(Draft):
    mark: Text
    palette: Annotated[list[Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]], Field(min_length=1)]
    fonts: Names
    size: Size
    rules: Names


class Placement(Fields):
    slot: Text
    text: Text
    sku: Text | None
    crop: Text
    x: Annotated[float, Field(ge=0)]
    y: Annotated[float, Field(ge=0)]
    width: Positive
    height: Positive


class Layout(Draft):
    frame: Size
    placements: Annotated[list[Placement], Field(min_length=1, max_length=64)]

    def check(self):
        for i, item in enumerate(self.placements):
            if item.x + item.width > self.frame.width or item.y + item.height > self.frame.height:
                raise ValueError(f"placements.{i} 超出画幅")
            if any(max(item.x, p.x) < min(item.x + item.width, p.x + p.width)
                   and max(item.y, p.y) < min(item.y + item.height, p.y + p.height)
                   for p in self.placements[:i]):
                self.unverified.append(f"版位 {item.slot} 与前序版位存在重叠，请人工核对")


class State(Fields):
    page: Text
    trigger: Text
    target: Text
    component: Text
    variable: Text
    error: bool
    recovery: Text | None


class Interface(Draft):
    states: Annotated[dict[Text, State], Field(min_length=1)]
    components: Names
    variables: Annotated[dict[Text, Text], Field(min_length=1)]

    def check(self):
        for key, state in self.states.items():
            if state.target not in self.states:
                raise ValueError(f"states.{key}.target 不存在")
            if state.component not in self.components or state.variable not in self.variables:
                raise ValueError(f"states.{key} 组件或变量未定义")
            if state.error and (state.recovery not in self.states or self.states[state.recovery].error):
                raise ValueError(f"states.{key}.recovery 缺少可用退路")


class ObjectViews(Draft):
    objectId: Text
    fixed: Annotated[dict[Text, Text], Field(min_length=1)]
    variable: list[Text]
    views: Annotated[dict[Text, dict[Text, Text]], Field(min_length=1)]
    materials: Names

    def check(self):
        if set(self.fixed).intersection(self.variable):
            raise ValueError("fixed 与 variable 重复")
        for name, view in self.views.items():
            for key, value in self.fixed.items():
                if view.get(key) != value:
                    raise ValueError(f"views.{name}.{key} 与锁定项不一致")


class Shot(Fields):
    number: int
    seconds: Positive
    start: Text
    end: Text


class Film(Draft):
    shots: Annotated[list[Shot], Field(min_length=1, max_length=128)]
    totalSeconds: Positive

    def check(self):
        if not self.references:
            raise ValueError("references 需要引用上游成果版本")
        for i, shot in enumerate(self.shots, 1):
            if shot.number != i:
                raise ValueError(f"shots.{i - 1}.number 镜号不连续")
            if i > 1 and self.shots[i - 2].end != shot.start:
                self.unverified.append(f"第 {i} 镜首尾衔接需复核")
        if abs(sum(s.seconds for s in self.shots) - self.totalSeconds) > 0.001:
            raise ValueError("totalSeconds 与各镜时长之和不符")


def contract(key, owner):
    if key == "page":
        return Interface if owner == "od_ui" else Layout
    return {"brief": Brief, "direction": Direction, "identity": Identity, "applications": Layout,
            "variants": Interface if owner == "od_ui" else Layout, "character": ObjectViews,
            "parts": ObjectViews, "views": ObjectViews, "shots": Film}.get(key, Draft)


def instructions(key, stage, refs):
    schema = contract(key, stage["owner"]).model_json_schema()
    return ("只输出符合下列结构的 JSON 对象，summary 是给用户的完整可读交付；不附代码围栏。"
            "未知项列入 unverified，缺必要事实时指出缺口，勿杜撰。nodeIds、assetIds 只能引用本轮授权项。"
            "references 仅可引用下列阶段及其整数版本：" + json.dumps(refs) + "。格式：" +
            json.dumps(schema, ensure_ascii=False, separators=(",", ":")))


def validate(key, stage, raw, refs, nodes, assets):
    try:
        data = contract(key, stage["owner"]).model_validate_json(raw)
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, first["loc"])) or "JSON"
        raise ValueError(f"{field[:120]} 格式无效或缺失（{first['type']}）") from None
    data.check()
    if any(refs.get(k) != v for k, v in data.references.items()):
        raise ValueError("references 引用了未知或错误版本")
    if not set(data.nodeIds) <= set(nodes) or not set(data.assetIds) <= set(assets):
        raise ValueError("nodeIds 或 assetIds 含未授权引用")
    return data.model_dump()
