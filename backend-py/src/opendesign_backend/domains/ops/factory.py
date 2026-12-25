"""ops 注册表装配工厂：注册 canvas 读/编辑/整文档提交 ops，供 /api/ops/{op} 路由与
AgentScope 工具（B12）共用。canvas.document.commit 改走注册表幂等框架（去硬编码）。
"""
from ..canvas.ops_edit import register_canvas_edit_ops
from ..canvas.ops_read import _decode, _map_domain_error, register_canvas_read_ops
from ..canvas.storyboard import register_storyboard_ops
from ..operations.errors import invalid_arg
from ..operations.registry import Op, Registry


def op_canvas_document_commit(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    rev = args.get("expectedRevision")
    document = args.get("document")
    if not canvas_id:
        raise invalid_arg("invalid_params", "canvasId 必填")
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 0:
        raise invalid_arg("invalid_params", "expectedRevision 无效")
    if not isinstance(document, dict):
        raise invalid_arg("invalid_params", "document 必填")
    try:
        summary = ctx.domain.commit_user_canvas_document(ctx.user_id, canvas_id, rev, document)
    except Exception as err:
        raise _map_domain_error(err)
    return {"canvasId": canvas_id, "revision": summary["revision"],
            "title": summary["title"], "updatedAt": summary["updatedAt"]}


def build_ops_registry(data_dir=None) -> Registry:
    registry = Registry()
    register_canvas_read_ops(registry)
    register_canvas_edit_ops(registry)
    register_storyboard_ops(registry)
    from ..task.ops import register_task_ops
    register_task_ops(registry)
    from ..asset_ops import register_asset_ops
    register_asset_ops(registry)
    from .misc import register_misc_ops
    register_misc_ops(registry)
    from ..task.wait_ops import register_task_wait_op
    register_task_wait_op(registry)
    from ..skill.ops import register_skill_ops
    register_skill_ops(registry, data_dir)
    from ..canvas.ops_nodes import register_canvas_node_ops
    register_canvas_node_ops(registry)
    from .external_undo import register_external_write_undo_op
    register_external_write_undo_op(registry)
    from ..canvas.ops_bind import register_canvas_bind_asset_op
    register_canvas_bind_asset_op(registry)
    from ..canvas.ops_media import register_canvas_render_op
    register_canvas_render_op(registry)
    from ..task.binding_ops import register_canvas_task_bind_op
    register_canvas_task_bind_op(registry)
    from ..generation.submit import register_generation_submit_op
    register_generation_submit_op(registry, data_dir)
    registry.register(Op(id="canvas.document.commit", summary="按 revision 提交整份画布文档",
                         scope="canvas", replay_safe=True,
                         params=b'{"type":"object","properties":{"canvasId":{"type":"string"},"expectedRevision":{"type":"integer"},"document":{"type":"object"}},"required":["canvasId","expectedRevision","document"]}',
                         handler=op_canvas_document_commit))
    if data_dir is not None:
        from .. import model_catalog_ops
        from ..assistant import provider as assistant_provider
        from ..generation.propose import register_generation_propose_op
        from ..model_catalog_ops import register_model_catalog_op
        # 企业目录价格表（image_price_table 等）尚未接入；当前 estimate 为 unknown。
        register_generation_propose_op(registry, lambda: assistant_provider.assistant_config(data_dir),
                                       lambda model_key: model_catalog_ops.model_price_table(
                                           assistant_provider.assistant_config(data_dir), model_key))
        register_model_catalog_op(registry, lambda: assistant_provider.assistant_config(data_dir))
        from ..canvas.ops_configure import register_canvas_configure_ops
        register_canvas_configure_ops(registry, lambda: assistant_provider.assistant_config(data_dir))
        from ..canvas.ops_media import register_canvas_export_op
        register_canvas_export_op(registry, data_dir)
        from ..canvas.ops_prepare import register_canvas_script_prepare_op
        register_canvas_script_prepare_op(registry, lambda: assistant_provider.assistant_config(data_dir))
        from ..canvas.ops_media_review import register_media_review_op
        register_media_review_op(registry, lambda: assistant_provider.assistant_config(data_dir), data_dir)
    return registry