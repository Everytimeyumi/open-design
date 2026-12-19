import { ArrowRight, Plus, RefreshCw } from "lucide-react";
import { Link, useNavigate } from "react-router";
import { isEmbeddedRuntime } from "@/lib/embedded-runtime";
import type { CanvasLibrarySummary } from "@/services/api/workspace/workspace-data";
import { ProjectPreview } from "@/components/canvas/canvas-project-card";
import { openDesignCapabilityItems } from "./home-data";
function formatDate(value: string) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "刚刚更新";
    return new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" }).format(date).replaceAll("/", "-");
}

export function HomeDashboard({ projects, loading, error, onRetry }: { projects: CanvasLibrarySummary[]; loading: boolean; error: boolean; onRetry: () => void }) {
    const navigate = useNavigate();
    return (
        <main className="opendesign-home" aria-label="openDesign 首页">
            <section className="opendesign-home-hero" aria-label="新建画布">
                <span className="opendesign-home-dot-base" aria-hidden />
                <span className="opendesign-home-dot-flow" aria-hidden />
                <span className="opendesign-home-dot-flow opendesign-home-dot-flow-delay" aria-hidden />
                <button type="button" className="opendesign-home-create" onClick={() => navigate("/canvas?mode=new")}>
                    <span className="opendesign-home-create-icon"><Plus /></span>
                    <span className="opendesign-home-create-title">新建画布创作</span>
                </button>
            </section>

            <nav className="opendesign-capabilities" aria-label="创作能力">
                {openDesignCapabilityItems.filter((item) => item.id !== "agent" || !isEmbeddedRuntime()).map(({ id, label, detail, to, icon: Icon, disabled }) => (
                    disabled ? (
                        <span key={id} className="opendesign-capability is-disabled" aria-disabled="true" title={`${label}：${detail}`}>
                            <span className="opendesign-capability-icon"><Icon /></span>
                            <strong>{label}</strong>
                        </span>
                    ) : (
                        <Link key={id} to={to} className="opendesign-capability" title={detail}>
                            <span className="opendesign-capability-icon"><Icon /></span>
                            <strong>{label}</strong>
                        </Link>
                    )
                ))}
            </nav>

            <section className="opendesign-home-section opendesign-recents">
                <header className="opendesign-section-heading"><h2>最近项目</h2><Link to="/project">查看全部 <ArrowRight /></Link></header>
                {error ? (
                    <button className="opendesign-home-error" type="button" onClick={onRetry}><RefreshCw />画布读取失败，点击重试</button>
                ) : (
                    <div className="opendesign-recent-grid">
                        {loading ? Array.from({ length: 4 }, (_, index) => <div className="opendesign-recent-card is-loading" key={index} />) : projects.length ? projects.map((project) => {
                            return <Link to={`/canvas/${project.id}`} className="opendesign-recent-card" key={project.id}>
                                <span className="opendesign-recent-preview"><ProjectPreview project={{ id: project.id, nodes: project.previewNodes }} emptyVariant="libtv" /></span>
                                <span className="opendesign-recent-copy"><strong>{project.title || "未命名"}</strong><small>{formatDate(project.updatedAt)}</small></span>
                                <ArrowRight className="opendesign-recent-arrow" />
                            </Link>;
                        }) : <button type="button" className="opendesign-recent-card is-empty" onClick={() => navigate("/canvas?mode=new")}><span className="opendesign-recent-preview"><Plus /></span><span className="opendesign-recent-copy"><strong>创建第一个画布</strong><small>让灵感有一个开始的地方</small></span></button>}
                    </div>
                )}
            </section>
        </main>
    );
}
