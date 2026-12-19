/**
 * 计划模式命令：输入框里以 `/plan` 开头的那条消息只做调研与计划，不改动画布。
 *
 * 命令只对这一条消息生效：发送时剥掉命令前缀，下一条消息回到普通模式。
 */
export const PLAN_COMMAND = "/plan";

export function parsePlanCommand(text: string): { planMode: boolean; message: string } {
    const trimmed = text.trimStart();
    if (!trimmed.startsWith(PLAN_COMMAND)) return { planMode: false, message: text };
    const rest = trimmed.slice(PLAN_COMMAND.length);
    // `/planning` 这类只是普通文字，命令必须独占一个词。
    if (rest && !/^\s/.test(rest)) return { planMode: false, message: text };
    return { planMode: true, message: rest.trim() };
}
