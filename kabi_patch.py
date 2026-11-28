#!/usr/bin/env python3
"""kABI 安全补丁：让 CONFIG_SYSVIPC / CONFIG_POSIX_MQUEUE 不再改变结构体字段偏移。

参考 Droidspaces 官方 GKI kABI 补丁思路：
  - CONFIG_SYSVIPC       → task_struct 中部插入 sysvsem(8B) + sysvshm(16B)
  - CONFIG_POSIX_MQUEUE  → user_struct 中部插入 mq_bytes(8B)

厂商预编译模块按原厂布局编译，偏移一变就读到错位内存（本例表现为 ADSP 通道起不来）。

处理优先级：
  1) 内核有 ANDROID_KABI_RESERVE 预留位 → 字段塞进预留位，偏移与结构体总大小都不变（最优）
  2) 没有预留位 → 字段追加到结构体末尾，保证所有既有字段偏移不变

用法: kabi_patch.py <内核源码根目录>
"""
import os
import re
import sys


def struct_end(s: str, marker: str) -> int:
    """返回 marker 对应结构体闭合花括号的下标（先抹掉注释再数括号）。"""
    start = s.index(marker)
    body = s[start:]
    clean = re.sub(r"/\*.*?\*/", lambda m: " " * len(m.group(0)), body, flags=re.S)
    clean = re.sub(r"//[^\n]*", lambda m: " " * len(m.group(0)), clean)
    depth = 0
    for i, ch in enumerate(clean):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return start + i
    raise SystemExit(f"找不到 {marker} 的结构体结尾")


def kabi_available(root: str) -> bool:
    """判断内核是否提供 ANDROID_KABI_USE / _ANDROID_KABI_REPLACE 宏。"""
    h = os.path.join(root, "include", "linux", "android_kabi.h")
    if not os.path.exists(h):
        return False
    try:
        txt = open(h, encoding="utf-8", errors="replace").read()
    except OSError:
        return False
    return "ANDROID_KABI_USE" in txt and "_ANDROID_KABI_REPLACE" in txt


def patch_sched(path: str, kabi: bool) -> None:
    s = open(path, encoding="utf-8").read()
    pat = re.compile(
        r"#ifdef CONFIG_SYSVIPC\n"
        r"(\tstruct sysv_sem[^\n]*\n\tstruct sysv_shm[^\n]*\n)"
        r"#endif\n"
    )
    m = pat.search(s)
    if not m:
        print("  [i] sched.h: sysvsem/sysvshm 已不在原位置，跳过")
        return
    block = m.group(1)
    s = s[: m.start()] + s[m.end():]

    res = re.search(
        r"\tANDROID_KABI_RESERVE\(6\);\n"
        r"\tANDROID_KABI_RESERVE\(7\);\n"
        r"\tANDROID_KABI_RESERVE\(8\);\n",
        s,
    )
    if kabi and res:
        new = (
            "#ifdef CONFIG_SYSVIPC\n"
            "\tANDROID_KABI_USE(6, struct sysv_sem sysvsem);\n"
            "\t_ANDROID_KABI_REPLACE(ANDROID_KABI_RESERVE(7); ANDROID_KABI_RESERVE(8),"
            " struct sysv_shm sysvshm);\n"
            "#else\n"
            "\tANDROID_KABI_RESERVE(6);\n"
            "\tANDROID_KABI_RESERVE(7);\n"
            "\tANDROID_KABI_RESERVE(8);\n"
            "#endif\n"
        )
        s = s[: res.start()] + new + s[res.end():]
        mode = "塞进 KABI 预留位 6/7/8（偏移与总大小均不变）"
    else:
        e = struct_end(s, "struct task_struct {")
        s = s[:e] + "#ifdef CONFIG_SYSVIPC\n" + block + "#endif\n" + s[e:]
        mode = "追加到 task_struct 末尾（该内核无 KABI 预留位）"
    open(path, "w", encoding="utf-8").write(s)
    print("  [OK] sched.h:", mode)


def patch_user(path: str, kabi: bool) -> None:
    if not os.path.exists(path):
        print("  [i] 没有 user.h，跳过")
        return
    s = open(path, encoding="utf-8").read()
    if "mq_bytes" not in s:
        print("  [i] user.h 里没有 mq_bytes，跳过")
        return
    line = re.search(r"[ \t]*unsigned long mq_bytes;[^\n]*\n", s)
    if not line:
        print("  [i] 找不到 mq_bytes 定义，跳过")
        return
    decl = line.group(0).strip()
    s = s[: line.start()] + s[line.end():]

    res = re.search(
        r"\tANDROID_KABI_RESERVE\(1\);\n"
        r"\tANDROID_KABI_RESERVE\(2\);\n"
        r"\tANDROID_OEM_DATA_ARRAY\(1, 2\);\n",
        s,
    )
    if kabi and res:
        new = (
            "#if defined(CONFIG_POSIX_MQUEUE)\n"
            "\tANDROID_KABI_USE(1, unsigned long mq_bytes);\n"
            "\tANDROID_KABI_RESERVE(2);\n"
            "\tANDROID_OEM_DATA_ARRAY(1, 2);\n"
            "#else\n"
            "\tANDROID_KABI_RESERVE(1);\n"
            "\tANDROID_KABI_RESERVE(2);\n"
            "\tANDROID_OEM_DATA_ARRAY(1, 2);\n"
            "#endif\n"
        )
        s = s[: res.start()] + new + s[res.end():]
        mode = "塞进 KABI 预留位"
    else:
        e = struct_end(s, "struct user_struct {")
        s = s[:e] + "#ifdef CONFIG_POSIX_MQUEUE\n\t" + decl + "\n#endif\n" + s[e:]
        mode = "追加到 user_struct 末尾"
    open(path, "w", encoding="utf-8").write(s)
    print("  [OK] user.h:", mode)


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    root = sys.argv[1]
    kabi = kabi_available(root)
    print(f"  [i] KABI 预留位可用: {kabi}")
    patch_sched(os.path.join(root, "include", "linux", "sched.h"), kabi)
    patch_user(os.path.join(root, "include", "linux", "sched", "user.h"), kabi)


if __name__ == "__main__":
    main()
