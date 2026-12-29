import { Modal } from "antd";
import type { ReactNode } from "react";

/** 单图和系列共享弹窗，提交中由任务自身控制停止与关闭。 */
export function GenerationDialog({ children, open, close, series, busy }: {
    children: ReactNode; open: boolean; close: () => void; series?: boolean; busy?: boolean;
}) {
    return <Modal title={series ? "生成设置 · 系列创作" : "生成设置"} open={open} width={series ? 740 : 540}
        onCancel={close} closable={!busy} keyboard={!busy} maskClosable={!busy} footer={null}
        styles={{ body: { maxHeight: "74vh", overflowY: "auto" } }} destroyOnHidden>
        <div onKeyDown={e => { if (e.key !== "Escape") e.stopPropagation(); }}>{children}</div>
    </Modal>;
}
