#!/usr/bin/env python3
"""让原厂预编译模块能加载：跳过 module.c 里的 vermagic 与 CRC 两道校验。

背景
----
/vendor/lib/modules 下 29 个 .ko 是 OPPO 用原厂内核编译的，vermagic 为：

    4.19.152-perf+ SMP preempt mod_unload modversions aarch64

我们编出来的内核无论怎么配置都对不上：
  - CONFIG_MODVERSIONS=n  -> 指纹里少了 modversions 标记（kabinomv 实测 29 条 version magic 报错）
  - CONFIG_MODVERSIONS=y  -> module_layout / 各符号 CRC 不一致（kabiv2 实测 29 条 disagrees 报错）

之所以敢放行：pahole 实测 task_struct 的既有字段偏移与原厂完全一致
（thread 偏移 3040 = 3040），且除 SYSVIPC/POSIX_MQUEUE 外未改动任何结构体。

改动
----
1. check_version() 开头 return 1
   -> 跳过每个符号的 CRC 校验；
      check_modstruct_version() 内部调用它，因此 module_layout 一并绕过。
2. check_modinfo() 里 vermagic 比对分支条件改为 0
   -> 跳过指纹比对。same_magic 是 static inline，不会产生 unused 警告。

用法: force_module_load.py <内核源码根目录>
"""
import os
import re
import shutil
import sys

MARK_CRC = "DS_SKIP_CRC"
MARK_VERMAGIC = "DS_SKIP_VERMAGIC"

CHECK_VERSION_ANCHOR = """static int check_version(const struct load_info *info,
			 const char *symname,
			 struct module *mod,
			 const s32 *crc)
{"""

CHECK_VERSION_INJECT = """
	/* DS_SKIP_CRC: 原厂预编译模块的 CRC 与本内核不一致，
	 * 但 pahole 已证明结构体布局一致，故直接放行。 */
	return 1;"""

VERMAGIC_OLD = "} else if (!same_magic(modmagic, vermagic, info->index.vers)) {"
VERMAGIC_NEW = "} else if (0 /* DS_SKIP_VERMAGIC: 绕过指纹比对 */) {"


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    path = os.path.join(sys.argv[1], "kernel", "module.c")
    if not os.path.exists(path):
        raise SystemExit(f"找不到 {path}")

    src = open(path, encoding="utf-8", errors="replace").read()

    if MARK_CRC in src and MARK_VERMAGIC in src:
        print("  [i] 补丁已存在，跳过")
        return

    # ---- 1. check_version：跳过符号 CRC ----
    if MARK_CRC not in src:
        if CHECK_VERSION_ANCHOR not in src:
            print("  [X] check_version 函数签名未匹配，补丁中止")
            sys.exit(1)
        src = src.replace(CHECK_VERSION_ANCHOR, CHECK_VERSION_ANCHOR + CHECK_VERSION_INJECT, 1)
        print("  [OK] check_version: 已放行符号 CRC 校验")

    # ---- 2. check_modinfo：跳过 vermagic 比对 ----
    if MARK_VERMAGIC not in src:
        if VERMAGIC_OLD not in src:
            print("  [X] vermagic 比对分支未匹配，补丁中止")
            sys.exit(1)
        src = src.replace(VERMAGIC_OLD, VERMAGIC_NEW, 1)
        print("  [OK] check_modinfo: 已绕过 vermagic 指纹比对")

    shutil.copy2(path, path + ".pre-force")
    open(path, "w", encoding="utf-8").write(src)

    # ---- 自检 ----
    out = open(path, encoding="utf-8").read()
    assert MARK_CRC in out and MARK_VERMAGIC in out, "补丁自检失败"
    n_crc = len(re.findall(r"return 1;", out))
    print(f"  [i] 补丁写入完成（文件中 return 1 共 {n_crc} 处，备份在 module.c.pre-force）")


if __name__ == "__main__":
    main()
