import { Button, Input } from "antd";
import type { DirectionQuestion } from "@/services/api/assistant-agents";

export type Answers = Record<string, string | string[]>;

/** 空白自定义值与空多选均视为未填写。字数按服务端拼接后的 Unicode 码点计算。 */
export function decisionSummary(questions: DirectionQuestion[], answers: Answers, choice: string) {
    const missing: string[] = [];
    const accepted: Answers = Object.create(null);
    const lines = [choice.trim()];
    for (const q of questions) {
        const value = Object.hasOwn(answers, q.id) ? answers[q.id] : [];
        const text = typeof value === "string" ? value.trim() :
            value.map(id => q.options.find(o => o.id === id)?.label).join("、");
        if (!text) {
            if (q.required) missing.push(q.label);
            continue;
        }
        accepted[q.id] = value;
        lines.push(q.label + "：" + text);
    }
    return { missing, tooLong: [...lines.join("\n")].length > 1000, accepted };
}

export function DirectionQuestions({ questions, answers, busy, onChange }: {
    questions: DirectionQuestion[]; answers: Answers; busy: boolean; onChange: (answers: Answers) => void;
}) {
    const defaults = questions.filter(q => q.recommended.length);
    return <>
        {!!defaults.length && <Button size="small" disabled={busy} onClick={() =>
            onChange({ ...answers, ...Object.fromEntries(defaults.map(q => [q.id, q.recommended])) })}>填入推荐选项</Button>}
        {questions.map(q => {
            const value = Object.hasOwn(answers, q.id) ? answers[q.id] : [];
            const selected = Array.isArray(value) ? value : [];
            const update = (next: string | string[]) => onChange({ ...answers, [q.id]: next });
            return <fieldset key={q.id} className="design-question" disabled={busy}>
                <legend>{q.label} · {q.multiple ? "多选" : "单选"}{q.required ? "（必选）" : ""}</legend>
                {q.options.map(o => <button type="button" key={o.id} aria-pressed={selected.includes(o.id)}
                    onClick={() => update(selected.includes(o.id) ? selected.filter(id => id !== o.id)
                        : q.multiple ? [...selected, o.id] : [o.id])}>
                    {o.colors.map((color, i) => <span key={i} title={color} style={{ backgroundColor: color }} />)}
                    {o.label}
                </button>)}
                {q.allowCustom && <button type="button" aria-pressed={typeof value === "string"}
                    onClick={() => update("")}>自定义</button>}
                {typeof value === "string" && <Input aria-label={q.label + "自定义"} maxLength={200}
                    value={value} onChange={event => update(event.target.value)} />}
                {!!q.recommended.length && <p>推荐 · {q.options.filter(o => q.recommended.includes(o.id)).map(o => o.label).join("、")}
                    {q.reason && " · " + q.reason}</p>}
            </fieldset>;
        })}
    </>;
}
