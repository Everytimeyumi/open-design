"""诊断发现分析。

只读已导出证据，不信任预计算 findings；确认的是阶段观察，绝不推断整体故障原因。
"""
import io
import json
import zipfile
from datetime import datetime

SCHEMA_VERSION = 3


def _record_ref(path, record_id):
    if not record_id:
        return path
    return path + "#" + record_id


def _parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def _event_after(after, before):
    a, b = _parse_ts(after), _parse_ts(before)
    return a is not None and b is not None and a >= b


def _same_binding(a, b):
    if not a.get("taskId") or a.get("taskId") != b.get("taskId"):
        return False
    ab, bb = a.get("canvasBinding"), b.get("canvasBinding")
    if not ab or not bb or not ab.get("nodeId"):
        return False
    return ab.get("nodeId") == bb.get("nodeId") and ab.get("clientOperationId") == bb.get("clientOperationId")


def analyze(c):
    findings = []

    def add(status, stage, reason, explanation, refs, missing=None):
        findings.append({
            "id": "finding-%03d" % (len(findings) + 1), "status": status, "stage": stage,
            "reason": reason, "explanation": explanation, "evidenceRefs": refs,
            **({"missingEvidence": missing} if missing else {}),
        })

    boot = c.get("BootEvents") or []
    if boot:
        latest = boot[-1]
        stage = "desktop_boot"
        if latest.get("phase"):
            stage += "/" + latest["phase"]
        if latest.get("state") == "failed":
            add("confirmed", stage, latest.get("reason") or "desktop_startup_failed",
                "桌面启动记录确认本地工作区在启动阶段失败，尚未进入正常服务。",
                [_record_ref("desktop/boot.jsonl", latest.get("id", ""))])
        elif latest.get("state") == "starting":
            add("inconclusive", stage, "desktop_boot_in_progress",
                "桌面启动记录显示当前实例仍在执行启动阶段，尚未写入就绪或失败终态。",
                [_record_ref("desktop/boot.jsonl", latest.get("id", ""))], ["terminal_boot_state"])

    for task in c.get("Tasks") or []:
        ref = _record_ref("backend/tasks.jsonl", task.get("id", ""))
        if task.get("status") != "failed":
            continue
        d = task.get("failureDiagnostics")
        if d and d.get("source") == "local_network":
            stage = "local_network"
            if d.get("transportPhase") and d["transportPhase"] != "unknown":
                stage += "/" + d["transportPhase"]
            add("confirmed", stage, "local_network_failed",
                "记录确认本机访问外部服务时发生网络故障；已有上游任务应继续查询原任务，不能据此认定模型生成失败。", [ref])
        elif d and d.get("source") == "upstream_response" and (d.get("httpStatus") or 0) < 400:
            add("confirmed", d.get("stage", ""), "upstream_business_failed",
                "上游已返回业务失败；HTTP 成功不代表生成成功，素材读取失败也不等于用户电脑下载失败。", [ref])
        elif d and d.get("source") == "reference_upload":
            stage = "reference_upload"
            if d.get("failedOperation") and d["failedOperation"] != "unknown":
                stage = d["failedOperation"]
            if d.get("transportPhase") and d["transportPhase"] != "unknown":
                stage += "/" + d["transportPhase"]
            elif d.get("failedOperation"):
                for request in reversed(d.get("requests") or []):
                    if request.get("operation") == d["failedOperation"]:
                        if request.get("transportPhase") and request["transportPhase"] != "unknown":
                            stage += "/" + request["transportPhase"]
                        break
            add("confirmed", stage, "reference_preparation_failed",
                "记录确认参考素材准备失败，尚未进入后续生成提交；连接阶段说明失败位置，不能单凭这一点判定是哪一方网络故障。", [ref])
        elif d and d.get("source") == "local_result" and d.get("executionResult") == "completed":
            add("confirmed", "result_delivery", "local_result_failed",
                "模型已完成，任务记录确认本地结果处理失败；应继续取回原任务，避免重复生成。", [ref])
        elif d and (d.get("httpStatus") or 0) >= 400 and d.get("source") in ("upstream_http", "upstream_response"):
            add("confirmed", "upstream", "upstream_request_failed",
                "任务记录确认上游请求失败；是否扣费仍需对应账单证据。", [ref])
        else:
            add("inconclusive", "generation", "failed_task_cause_unknown",
                "任务已失败，但当前证据不能确定具体原因。", [ref], ["structured_failure_reason"])

    client_events = c.get("ClientEvents") or []
    for event in client_events:
        if event.get("code") == "turn_interrupted" and event.get("assistantTurnId"):
            add("confirmed", "assistant", "assistant_interrupted",
                "客户端记录确认助手轮次曾中断；仍需后续恢复记录判断是否恢复。",
                [_record_ref("client/events.jsonl", event.get("id", ""))])
        if event.get("code") == "generation_bind_refused" and event.get("reason"):
            confirmed = any(
                later.get("code") == "generation_bind_confirmed" and _same_binding(event, later)
                and _event_after(later.get("timestamp", ""), event.get("timestamp", ""))
                for later in client_events)
            if not confirmed:
                add("confirmed", "canvas_binding", event["reason"],
                    "结果绑定曾被拒绝，包内未记录同一节点随后绑定成功；该记录只能确认绑定阶段的问题。",
                    [_record_ref("client/events.jsonl", event.get("id", ""))], ["subsequent_binding_receipt"])
        media = event.get("media")
        if media and media.get("errorCode") and media["errorCode"] > 0:
            add("confirmed", "playback", "media_element_error",
                "播放器记录了媒体错误；不能据此断定上游生成失败。",
                [_record_ref("client/events.jsonl", event.get("id", ""))])
        if event.get("code") == "desktop_loopback_fallback":
            add("confirmed", "desktop_transport", "loopback_blocked_using_asset_proxy",
                "客户端记录确认本机回环端口直连失败，已自动切换为窗口内同源通道（实时流受限）。",
                [_record_ref("client/events.jsonl", event.get("id", ""))])
        if event.get("code") == "workspace_bootstrap_failed":
            add("confirmed", "workspace_bootstrap", event.get("reason") or "workspace_bootstrap_failed",
                "客户端记录确认工作区初始化失败，界面已阻止降级写入临时本地作用域。",
                [_record_ref("client/events.jsonl", event.get("id", ""))])

    backend_events = c.get("BackendEvents") or []
    for event in backend_events:
        if event.get("phase") == "start" and event.get("spanId"):
            ended = any(end.get("phase") == "end" and end.get("traceId") == event.get("traceId")
                        and end.get("spanId") == event.get("spanId") for end in backend_events)
            if not ended:
                add("inconclusive", event.get("name", ""), "operation_end_not_recorded",
                    "已记录步骤开始，未记录结束；可能仍在运行、进程退出或结束记录缺失，不能仅凭这一点确认故障。",
                    [_record_ref("backend/events.jsonl", event.get("id", ""))], ["operation_end_or_recovery_event"])
        if event.get("phase") != "end" or event.get("status") != "error" or not event.get("reason"):
            continue
        if event.get("name") == "generation.download" and event.get("reason") == "download_not_started":
            add("inconclusive", "result_download", "download_not_started",
                "本次取回在开始前停止，不能据此判断下载失败，也不能把先前失败标为已恢复。",
                [_record_ref("backend/events.jsonl", event.get("id", ""))])
            continue
        stage = {"generation.download": "result_download", "generation.persist": "result_persistence",
                 "canvas.bind": "canvas_binding"}.get(event.get("name"))
        if not stage:
            continue
        recovered = any(
            later.get("name") == event.get("name") and later.get("phase") == "end" and later.get("status") == "ok"
            and later.get("taskId") == event.get("taskId") and later.get("nodeId") == event.get("nodeId")
            and later.get("operationId") == event.get("operationId")
            and _event_after(later.get("timestamp", ""), event.get("timestamp", ""))
            for later in backend_events)
        if not recovered:
            add("confirmed", stage, event["reason"],
                "持久记录确认该步骤曾失败，包内未记录同一操作随后成功；不能据此推断未记录的后续行为。",
                [_record_ref("backend/events.jsonl", event.get("id", ""))])

    for resource in c.get("Resources") or []:
        if resource.get("storage") == "local" and resource.get("status") == "ready" and (
                resource.get("fileStatus") == "missing" or resource.get("fileSize") == 0):
            add("confirmed", "local_resource", "ready_resource_file_missing",
                "资源被标记为可用，但导出时本地文件不存在或为空。",
                [_record_ref("backend/resources.jsonl", resource.get("id", ""))])

    turns = c.get("AssistantTurns") or []
    evidence_list = c.get("AssistantEvidence") or []
    owned_sessions = {t["sessionId"] + "|" + t["canvasId"] for t in turns if t.get("sessionId") and t.get("canvasId")}
    for evidence in evidence_list:
        key = evidence.get("sessionId", "") + "|" + evidence.get("canvasId", "")
        if key in owned_sessions:
            stage = reason = explanation = missing_reason = ""
            if evidence.get("kind") == "tool" and evidence.get("status") == "failed":
                stage, reason, missing_reason = "assistant_tool", "assistant_tool_failed", "tool_failure_reason"
                explanation = "所属助手会话的工具记录确认这次操作失败；不能把其他操作随后成功当作这次操作已恢复，也不能据此认定完整故障原因。"
            elif evidence.get("kind") == "model_call" and evidence.get("name") == "model.response" and evidence.get("status") == "error":
                stage, reason, missing_reason = "assistant_model", "model_attempt_failed", "model_failure_reason"
                explanation = "所属助手会话的模型响应记录确认这次尝试失败；这不证明进程崩溃或重开后无法操作。"
            if stage:
                missing = []
                if not evidence.get("turnId"):
                    missing.append("assistant_turn_link")
                    explanation += "历史记录缺少确切轮次关联。"
                code = _sanitize_assistant_failure_reason(evidence.get("failureReason", ""))
                if code:
                    reason = code
                else:
                    missing.append(missing_reason)
                add("confirmed", stage, reason, explanation,
                    [_record_ref("backend/assistant-runtime.jsonl", evidence.get("id", ""))], missing)
        if key in owned_sessions and evidence.get("kind") == "model_call" and evidence.get("name") == "model.response" and evidence.get("status") in ("aborted", "interrupted"):
            add("confirmed", "assistant_model", "model_attempt_interrupted",
                "所属助手会话的模型响应记录确认这次模型尝试已中断；不能据此确定进程崩溃、未关联的业务轮次或重开后的操作状态。",
                [_record_ref("backend/assistant-runtime.jsonl", evidence.get("id", ""))])
        if evidence.get("turnId") and evidence.get("kind") == "recovery" and (
                evidence.get("status") in ("interrupted", "aborted") or evidence.get("reason") == "process_interrupted"):
            add("confirmed", "assistant", "assistant_interrupted",
                "助手记录确认执行曾中断；这不证明重开后无法操作，也不代表工具操作已回滚。",
                [_record_ref("backend/assistant-runtime.jsonl", evidence.get("id", ""))])
    for turn in turns:
        if turn.get("state") == "open":
            add("inconclusive", "assistant", "assistant_turn_unsettled",
                "助手轮次尚未结算；缺少中断或恢复证据时不能判断是运行中、退出还是故障。",
                [_record_ref("backend/assistant-turns.jsonl", turn.get("id", ""))], ["assistant_execution_or_recovery_event"])

    missing = sorted(name + ":" + cov.get("status", "") for name, cov in (c.get("Collectors") or {}).items()
                     if cov.get("status") != "complete")
    if missing:
        add("inconclusive", "collection", "evidence_incomplete",
            "部分记录未采集、已过期或被截断；没有记录不代表没有发生。", ["manifest.json#/collectors"], missing)
    if not findings:
        add("inconclusive", "unknown", "no_confirmed_failure",
            "包内没有足以确认故障原因的记录；需要故障时的执行和显示证据。", ["manifest.json"], ["failure_time_evidence"])
    return findings


_ASSISTANT_FAILURE_CODES = (
    "turn_authorization_unavailable", "skill_context_unavailable", "skill_context_service_unavailable",
    "skill_context_model_unavailable", "skill_context_budget_exceeded", "skill_context_identity_mismatch",
    "skill_context_changed", "skill_context_pin_unavailable", "skill_context_revision_conflict",
)


def _sanitize_assistant_failure_reason(value):
    return value if value in _ASSISTANT_FAILURE_CODES else ""


_MEMBER_TARGETS = {
    "backend/tasks.jsonl": "Tasks", "backend/canvas-bindings.jsonl": "CanvasBindings",
    "client/events.jsonl": "ClientEvents", "backend/events.jsonl": "BackendEvents",
    "backend/assistant-turns.jsonl": "AssistantTurns", "backend/assistant-runtime.jsonl": "AssistantEvidence",
    "backend/resources.jsonl": "Resources", "desktop/boot.jsonl": "BootEvents",
}
_REQUIRED_FILES = {
    "tasks": "backend/tasks.jsonl", "canvasBindings": "backend/canvas-bindings.jsonl",
    "clientEvents": "client/events.jsonl", "backendEvents": "backend/events.jsonl",
    "assistantTurns": "backend/assistant-turns.jsonl", "assistantRuntime": "backend/assistant-runtime.jsonl",
    "resources": "backend/resources.jsonl",
}


def analyze_bundle(data):
    archive = zipfile.ZipFile(io.BytesIO(data))
    c = {key: [] for key in _MEMBER_TARGETS.values()}
    manifest = {}
    seen = set()
    total = 0
    for info in archive.infolist():
        if info.filename in seen:
            raise ValueError("duplicate diagnostic file")
        seen.add(info.filename)
        if info.file_size > (32 << 20) - total:
            raise ValueError("diagnostic input exceeds read limit")
        total += info.file_size
        body = archive.read(info)
        if info.filename == "manifest.json":
            manifest = json.loads(body)
        elif info.filename in _MEMBER_TARGETS:
            rows = [json.loads(line) for line in body.decode("utf-8").splitlines() if line.strip()]
            c[_MEMBER_TARGETS[info.filename]] = rows
    if manifest.get("schemaVersion") != SCHEMA_VERSION or manifest.get("collectors") is None:
        raise ValueError("schema 3 manifest required")
    c["Collectors"] = dict(manifest["collectors"])
    for name, path in _REQUIRED_FILES.items():
        if path not in seen:
            c["Collectors"][name] = {"status": "failed", "scope": "bundle", "reason": "evidence_file_missing"}
    boot_cov = c["Collectors"].get("bootLog") or {}
    if boot_cov.get("records", 0) > 0 and "desktop/boot.jsonl" not in seen:
        c["Collectors"]["bootLog"] = {"status": "failed", "scope": "bundle", "reason": "evidence_file_missing"}
    return analyze(c)