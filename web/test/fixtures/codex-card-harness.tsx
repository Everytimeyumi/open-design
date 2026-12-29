import { CodexPreview } from "../../src/pages/canvas/codex-preview";
import { createRoot } from "react-dom/client";
import { CodexCard } from "../../src/pages/settings/codex-card";

createRoot(document.getElementById("app")!).render(<><CodexCard /><CodexPreview
    canvasId="c" agentId="director" name="导演" selectedIds={["a"]} disabled={false}
    insert={async () => true} /></>);
