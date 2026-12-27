import { useState } from "react";
import { Button } from "antd";
import { AlertCircle, AlertTriangle, Check, ExternalLink, Info } from "lucide-react";

import { ModelLogo } from "@/components/model-logo";
import { MODELSCOPE_BINDING_HINT, type ModelScopeConnectPhase } from "@/lib/modelscope-connect";

type ModelScopeConnectCardProps = {
    phase: ModelScopeConnectPhase;
    username: string;
    avatarUrl: string;
    maskedToken: string;
    busy?: boolean;
    onOpenTokenPage: () => void;
    onReplace: () => void;
    onRetry: () => void;
    onOpenAccount: () => void;
    onOpenBindingDoc: () => void;
};

/** 连接步的 ModelScope 账号连接卡：六态展示 + 常驻绑定提示（邮箱 / 阿里云账号）。 */
export function ModelScopeConnectCard({
    phase,
    username,
    avatarUrl,
    maskedToken,
    busy = false,
    onOpenTokenPage,
    onReplace,
    onRetry,
    onOpenAccount,
    onOpenBindingDoc,
}: ModelScopeConnectCardProps) {
    const [failedAvatarUrl, setFailedAvatarUrl] = useState("");
    const showAvatar = Boolean(avatarUrl) && failedAvatarUrl !== avatarUrl;
    const maskText = maskedToken || "已保存令牌";

    let body;
    if (phase === "connected") {
        body = (
            <div className="modelscope-connect-row">
                {showAvatar ? (
                    <img
                        className="modelscope-connect-avatar"
                        src={avatarUrl}
                        alt=""
                        referrerPolicy="no-referrer"
                        onError={() => setFailedAvatarUrl(avatarUrl)}
                    />
                ) : (
                    <ModelLogo icon="ModelScope" size={28} />
                )}
                <div className="modelscope-connect-main">
                    <p className="modelscope-connect-title">
                        {username || "魔搭账号"}
                        <span className="modelscope-connect-badge"><Check size={11} />已连接</span>
                    </p>
                    <p className="modelscope-connect-desc">
                        <span className="modelscope-connect-masked">{maskText}</span> · 仅保存在这台设备上
                    </p>
                </div>
                <Button size="small" disabled={busy} onClick={onReplace}>更换</Button>
            </div>
        );
    } else if (phase === "verifying") {
        body = (
            <div className="modelscope-connect-row">
                <span className="modelscope-connect-spinner" role="status" aria-label="正在验证令牌" />
                <div className="modelscope-connect-main">
                    <p className="modelscope-connect-title">正在验证令牌…</p>
                    <p className="modelscope-connect-desc">调用魔搭接口确认令牌有效，并读取账号信息。</p>
                </div>
            </div>
        );
    } else if (phase === "awaiting-paste") {
        body = (
            <div className="modelscope-connect-hintline">
                <Info size={16} />
                <div className="modelscope-connect-main">
                    已在浏览器打开令牌页，复制后粘贴到下方。<br />
                    <button type="button" className="modelscope-connect-link" onClick={onOpenTokenPage}>重新打开</button>
                </div>
            </div>
        );
    } else if (phase === "invalid-token") {
        body = (
            <div className="modelscope-connect-error">
                <AlertCircle size={16} />
                <div className="modelscope-connect-main">
                    令牌无效或已被重置，请重新复制。<br />
                    <button type="button" className="modelscope-connect-link" onClick={onOpenTokenPage}>重新打开</button>
                </div>
            </div>
        );
    } else if (phase === "network-failed") {
        body = (
            <div className="modelscope-connect-warning">
                <AlertTriangle size={16} />
                <div className="modelscope-connect-main">
                    网络不通，请重试。<br />
                    <button type="button" className="modelscope-connect-link" onClick={onRetry}>重试</button>
                </div>
            </div>
        );
    } else {
        body = (
            <div className="modelscope-connect-row">
                <ModelLogo icon="ModelScope" size={28} />
                <div className="modelscope-connect-main">
                    <p className="modelscope-connect-title">连接你的魔搭账号</p>
                    <p className="modelscope-connect-desc">浏览器已登录的话，只需点一下复制。</p>
                </div>
                <Button type="primary" icon={<ExternalLink size={14} />} disabled={busy} onClick={onOpenTokenPage}>
                    打开魔搭获取令牌
                </Button>
            </div>
        );
    }

    return (
        <div className="modelscope-connect-card">
            {body}
            <div className="modelscope-connect-hint">
                <Info size={14} />
                <span>{MODELSCOPE_BINDING_HINT}</span>
                <button type="button" className="modelscope-connect-link" onClick={onOpenAccount}>打开魔搭账号设置</button>
                <button type="button" className="modelscope-connect-link" onClick={onOpenBindingDoc}>如何绑定阿里云账号</button>
            </div>
        </div>
    );
}
