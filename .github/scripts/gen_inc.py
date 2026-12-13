#!/usr/bin/env python3
"""为「用尖括号包含同目录头文件」的目录生成 -I 参数。

为什么需要这个
--------------
这棵树里有一部分 .c 用尖括号形式包含**同目录**的头文件：

    drivers/bluetooth/btfm_slim.c:26   #include <btfm_slim.h>
    techpack/audio/asoc/sdm845.c:32    #include <device_event.h>

C 语言规则里，`#include <x.h>` 不搜索"当前文件所在目录"，只搜索 -I 指定
的路径和系统路径；只有 `#include "x.h"` 才先搜当前目录。所以这类代码
除非构建系统额外传 -I，否则必然报 "No such file or directory"。

LineageOS / 原厂 OTA 构建时会补这些路径（例如 techpack/audio/Makefile
自己加了 -I techpack/audio/include），但直接裸 make 不会。

做法
----
不做全树引用推导——那会因为 <net/foo.h> 之类的子目录 include 命中
arch/powerpc/net/foo.h 而误加几百个无关 -I，反而造成同名头文件遮蔽。

只做一件事：找出所有「尖括号包含的目标头文件就在该 .c 同目录」的
目录，把这些目录加进 -I。这个规则天然精确，不会误伤：

    drivers/bluetooth/btfm_slim.c 引用了 <btfm_slim.h>，
    而 btfm_slim.h 确实在 drivers/bluetooth/ 下 → 加 -Idrivers/bluetooth

    arch/powerpc/net/foo.c 引用了 <foo.h>，
    但 foo.c 所在目录没有 foo.h → 不加

输出：一行空格分隔的 -Idir，按命中次数降序。
"""
import os
import re
import sys
import collections

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'

# 只扫参与 arm64 编译的子树，减少无关遍历
SCAN_ROOTS = ('drivers', 'techpack', 'sound', 'net', 'fs', 'block',
              'kernel', 'mm', 'security', 'crypto', 'ipc', 'lib',
              'arch/arm64')

SKIP_TOP = {'.git', 'Documentation', 'tools', 'samples', 'usr', 'virt',
            'scripts', 'certs', 'firmware'}

# 编译器内置头，永远不该靠 -I 找
IGNORE = {'stdarg.h', 'stddef.h', 'stdbool.h', 'stdint.h', 'stdatomic.h'}

inc_re = re.compile(r'^\s*#\s*include\s*<([^>"]+)>', re.M)

hits = collections.Counter()
detail = []

for top in SCAN_ROOTS:
    base = os.path.join(SRC, top)
    if not os.path.isdir(base):
        continue
    for dp, dn, fn in os.walk(base):
        dn[:] = [x for x in dn if x != '.git']
        rel = os.path.relpath(dp, SRC).replace('\\', '/')
        files = set(fn)

        for f in fn:
            if not f.endswith(('.c', '.h')):
                continue
            p = os.path.join(dp, f)
            try:
                text = open(p, encoding='utf-8', errors='replace').read()
            except OSError:
                continue

            for m in inc_re.finditer(text):
                name = m.group(1)
                if name in IGNORE:
                    continue
                # 只看「不带子目录」的名字：这种情况才可能是同目录头文件。
                # 带子目录的（<dsp/xxx.h>）由库自己的 Makefile 负责。
                if '/' in name:
                    continue
                if name in files and name != f:
                    # 目标就在同目录 → 该目录需要 -I
                    hits[rel] += 1
                    detail.append('%s/%s -> <%s>' % (rel, f, name))

dirs = [d for d, _ in hits.most_common()]

print('扫描子树: %s' % ', '.join(SCAN_ROOTS), file=sys.stderr)
print('需要额外 -I 的目录 %d 个（共 %d 处尖括号同目录引用）'
      % (len(dirs), sum(hits.values())), file=sys.stderr)
for d in dirs:
    print('  -I%-56s %d 处' % (d, hits[d]), file=sys.stderr)

if detail:
    print('样例（前 12 条）:', file=sys.stderr)
    for x in detail[:12]:
        print('  ' + x, file=sys.stderr)

print(' '.join('-I%s' % d for d in dirs))
