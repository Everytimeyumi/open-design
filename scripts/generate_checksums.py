#!/usr/bin/env python3
"""发布产物 SHA256SUMS.txt 生成工具（仅标准库，macOS / Linux / Windows 通用）。

用法：
    python3 scripts/generate_checksums.py <目录或文件>... [--output SHA256SUMS.txt]

输出格式与 `sha256sum` 兼容：每行 `<sha256 小写十六进制><两个空格><文件名>`，
固定使用 LF 换行，避免 Windows 上的 CRLF 导致其他平台校验失败。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

CHUNK_SIZE = 1024 * 1024
DEFAULT_OUTPUT = "SHA256SUMS.txt"


def sha256_file(path: Path) -> str:
    """分块计算文件 SHA256 摘要（小写十六进制），避免大安装包整文件读入内存。"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect_entries(inputs: list[Path], output: Path) -> list[tuple[str, Path]]:
    """收集待校验文件，返回按文件名排序的 (校验文件名, 路径) 列表。

    目录只取第一层常规文件，跳过隐藏文件、符号链接与输出文件自身；
    不同输入目录出现同名文件会让校验文件产生歧义，直接报错。
    """
    resolved_output = output.resolve()
    entries: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for item in inputs:
        if not item.exists():
            raise ValueError(f"路径不存在：{item}")
        candidates = [item] if item.is_file() else sorted(item.iterdir())
        for candidate in candidates:
            if not candidate.is_file() or candidate.is_symlink():
                continue
            if candidate.name.startswith("."):
                continue
            if candidate.resolve() == resolved_output:
                continue
            if candidate.name in seen:
                raise ValueError(f"校验文件名重复：{candidate.name}")
            seen.add(candidate.name)
            entries.append((candidate.name, candidate))
    if not entries:
        raise ValueError("没有可生成校验和的文件")
    return sorted(entries, key=lambda entry: entry[0])


def build_checksum_text(entries: list[tuple[str, Path]]) -> str:
    """生成 SHA256SUMS 文本内容（LF 换行，每行以换行符结尾）。"""
    return "".join(f"{sha256_file(path)}  {name}\n" for name, path in entries)


def main(argv: list[str] | None = None) -> int:
    """命令行入口：生成校验文件并打印内容，失败时返回退出码 2。"""
    parser = argparse.ArgumentParser(description="为发布产物生成 SHA256SUMS.txt")
    parser.add_argument("inputs", nargs="+", type=Path, help="待校验的目录或文件")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(DEFAULT_OUTPUT),
        help=f"校验文件输出路径（默认 ./{DEFAULT_OUTPUT}）",
    )
    args = parser.parse_args(argv)
    try:
        entries = collect_entries(args.inputs, args.output)
        text = build_checksum_text(entries)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8", newline="\n")
    except (OSError, ValueError) as error:
        print(f"生成失败：{error}", file=sys.stderr)
        return 2
    print(f"已写入 {args.output}（{len(entries)} 个文件）：")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())