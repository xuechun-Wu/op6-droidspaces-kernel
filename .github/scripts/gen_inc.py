#!/usr/bin/env python3
"""找出「用尖括号包含同目录头文件」的目录，供工作流拼成 -idirafter。

为什么需要这个
--------------
这棵树里有一部分 .c 用尖括号形式包含**同目录**的头文件：

    drivers/bluetooth/btfm_slim.c:26   #include <btfm_slim.h>
    techpack/audio/asoc/sdm845.c:32    #include <device_event.h>

C 语言规则里，`#include <x.h>` 不搜索"当前文件所在目录"，只搜索命令行给出的
搜索路径；只有 `#include "x.h"` 才先搜当前目录。所以这类代码除非构建系统
额外给出路径，否则必然报 "No such file or directory"。

LineageOS / 原厂 OTA 构建时会补这些路径，但直接裸 make 不会。

为什么输出 -idirafter 而不是 -I
--------------------------------
第 16 轮就是被 -I 害的：本脚本给
    drivers/media/platform/msm/camera_v2/common
生成了 -I，而那个目录里躺着一份**旧版 cam_smmu_api.h**（没有
enum cam_smmu_region_id）。-I 排在模块自己 Makefile 的 ccflags-y -I 之前，
于是 camera_oneplus 的代码全部命中旧头，报
    cam_mem_mgr_api.h:51: error: field 'region' has incomplete type

也就是说：这些目录我们只是"兜底补位"，不该拥有抢占能力。
-idirafter 的目录永远排在所有 -I / -isystem 之后，只能补位、不能遮蔽，
语义上完全正确（GCC 从 4.x 起就支持，GCC 4.9 可用）。

做法
----
不做全树引用推导——那会因为 <net/foo.h> 之类的子目录 include 命中
arch/powerpc/net/foo.h 而误加几百个无关路径。只做一件事：

    若某目录下的 .c/.h 用 <name> 引用了**同目录存在**的 name（name 不含 /），
    则该目录入选。

这个规则天然精确：
    drivers/bluetooth/btfm_slim.c 引用 <btfm_slim.h>，同目录确有 →
        drivers/bluetooth 入选
    arch/powerpc/net/foo.c 引用 <foo.h>，但同目录没有 foo.h → 不入选

另外剔除「平行变体死树」：drivers/media/platform/msm 下的 camera/、
camera_v2/、camera_v3/ 与 camera_oneplus/ 是四选一关系，实际编哪个由
drivers/media/platform/msm/Makefile 的 ifeq 决定：

    ifeq ($(CONFIG_SPECTRA2_CAMERA), y)      -> camera_v3/
    else ifeq ($(CONFIG_ONEPLUS_DIR_CAMERA),y) -> camera_oneplus/
    else                                     -> camera/
    obj-$(CONFIG_MSMB_CAMERA) += camera_v2/

enchilada_defconfig 里是 CONFIG_SPECTRA_CAMERA=y + CONFIG_ONEPLUS_DIR_CAMERA=y，
且没有 CONFIG_MSMB_CAMERA，所以只有 camera_oneplus/ 会被编译。另外三棵树
一个目标都不会编，它们的 include 需求根本不会发生，加进来纯属污染。

输出：一行空格分隔的**相对目录**（不带前缀），由调用方决定拼成什么参数。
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

# 编译器内置头，永远不该靠搜索路径找
IGNORE = {'stdarg.h', 'stddef.h', 'stdbool.h', 'stdint.h', 'stdatomic.h'}

# 平行变体死树：四选一，实际只编 camera_oneplus/
CAMERA_BASE = 'drivers/media/platform/msm'
DEAD_VARIANTS = (
    CAMERA_BASE + '/camera',
    CAMERA_BASE + '/camera_v2',
    CAMERA_BASE + '/camera_v3',
)
CAMERA_LIVE = CAMERA_BASE + '/camera_oneplus'

inc_re = re.compile(r'^\s*#\s*include\s*<([^>"]+)>', re.M)

live_exists = os.path.isdir(os.path.join(SRC, CAMERA_LIVE))
skipped_dead = []


def is_dead(rel):
    if not live_exists:
        return False
    for d in DEAD_VARIANTS:
        if rel == d or rel.startswith(d + '/'):
            return True
    return False


hits = collections.Counter()
detail = []
dir_headers = {}          # rel -> 该目录下所有 .h 的名字集合


for top in SCAN_ROOTS:
    base = os.path.join(SRC, top)
    if not os.path.isdir(base):
        continue
    for dp, dn, fn in os.walk(base):
        dn[:] = [x for x in dn if x != '.git']
        rel = os.path.relpath(dp, SRC).replace('\\', '/')
        files = set(fn)
        if is_dead(rel):
            if rel not in skipped_dead:
                skipped_dead.append(rel)
            continue

        for f in fn:
            if not f.endswith(('.c', '.h')):
                continue
            try:
                text = open(os.path.join(dp, f),
                            encoding='utf-8', errors='replace').read()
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
                    hits[rel] += 1
                    detail.append('%s/%s -> <%s>' % (rel, f, name))
                    dir_headers.setdefault(rel, set()).update(
                        x for x in files if x.endswith('.h'))

dirs = [d for d, _ in hits.most_common()]

# ── 诊断：入选目录之间的同名头文件（潜在遮蔽面）──
providers = collections.defaultdict(list)
for d in dirs:
    for h in dir_headers.get(d, ()):
        providers[h].append(d)
conflicts = {h: ds for h, ds in providers.items() if len(ds) > 1}

print('扫描子树: %s' % ', '.join(SCAN_ROOTS), file=sys.stderr)
if skipped_dead:
    print('已剔除平行变体死树 %d 个目录（编译期不参与，加进来只会污染）:'
          % len(skipped_dead), file=sys.stderr)
    for d in skipped_dead:
        print('  skip %s' % d, file=sys.stderr)
print('入选目录 %d 个（共 %d 处尖括号同目录引用）'
      % (len(dirs), sum(hits.values())), file=sys.stderr)
for d in dirs:
    print('  %-58s %d 处' % (d, hits[d]), file=sys.stderr)

if conflicts:
    print('注意：%d 个同名头文件被多个入选目录同时提供。'
          '因为工作流用 -idirafter（永远排在最后），'
          '不会遮蔽模块 Makefile 指定的路径，此处仅作记录:' % len(conflicts),
          file=sys.stderr)
    for h in sorted(conflicts)[:10]:
        print('  %s <- %s' % (h, ', '.join(conflicts[h])), file=sys.stderr)

if detail:
    print('样例（前 12 条）:', file=sys.stderr)
    for x in detail[:12]:
        print('  ' + x, file=sys.stderr)

# ── 附带检查：TRACE_INCLUDE_PATH 用了相对路径的 trace 头文件 ──
# 这类头文件会被 include/trace/define_trace.h 展开成
# #include "<TRACE_INCLUDE_PATH>/<TRACE_INCLUDE_FILE>.h"，工作流随后会把
# "." 逐文件改写成"该头文件自己所在目录的绝对路径"，这里只做清单输出。
trace_re = re.compile(r'#\s*define\s+TRACE_INCLUDE_PATH\s+(\S+)', re.M)
trace_hits = []
for top in SCAN_ROOTS:
    base = os.path.join(SRC, top)
    if not os.path.isdir(base):
        continue
    for dp, dn, fn in os.walk(base):
        dn[:] = [x for x in dn if x != '.git']
        rel = os.path.relpath(dp, SRC).replace('\\', '/')
        if is_dead(rel):
            continue
        for f in fn:
            if not f.endswith('.h'):
                continue
            try:
                text = open(os.path.join(dp, f),
                            encoding='utf-8', errors='replace').read()
            except OSError:
                continue
            for m in trace_re.finditer(text):
                val = m.group(1).strip('"\'')
                if val in ('.', '..'):
                    trace_hits.append((rel, f, val))

if trace_hits:
    print('TRACE_INCLUDE_PATH 用了相对路径的头文件 %d 处（工作流会改写）:'
          % len(trace_hits), file=sys.stderr)
    seen = set()
    for rel, f, val in trace_hits:
        k = (rel, val)
        if k in seen:
            continue
        seen.add(k)
        print('  %-56s %s -> %s' % (rel, f, val), file=sys.stderr)

print(' '.join(dirs))
