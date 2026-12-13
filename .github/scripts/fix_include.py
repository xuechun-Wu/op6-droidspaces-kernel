#!/usr/bin/env python3
"""把「无法从自身目录解析」的 include 改成显式相对路径，让编译不再依赖任何 -I。

问题是什么
----------
这棵树（Qualcomm CAF 血统）大量使用跨目录的引号 include，靠各模块 Makefile
里的 ccflags-y -I 拼出搜索路径。裸 make 时这些 -I 只对"本模块"生效，于是：

  1. 用尖括号包含**同目录**头文件 → 尖括号不搜当前目录，必然找不到
       drivers/bluetooth/btfm_slim.c:  #include <btfm_slim.h>
       drivers/usb/gadget/configfs.c:  #include <function/u_ncm.h>

  2. 头文件里包含**跨目录**头文件 → 搜索基准是这个头文件自己的目录，
     而不是包含它的 .c 所在模块，所以换个模块包含它就找不到
       cam_utils/cam_trace.h:  #include "cam_context.h"     (在 cam_core/)
       cam_req_mgr/cam_mem_mgr_api.h: #include "cam_smmu_api.h" (在 cam_smmu/)
     注意 cam_trace.h 被 39 处、跨 5 个模块引用，每个模块的 -I 都不一样，
     所以这一条**不可能靠补 -I 修好**。

为什么补 -I 是死路（前 18 轮的实证）
------------------------------------
  * 加少了 → 找不到头（第 17 轮 u_ncm.h）
  * 加多了 → 把模块自己的 -I 顶掉，命中旧版同名头（第 16 轮
    cam_smmu_api.h 被 camera_v2/common 的旧版遮蔽，enum 消失）
  * 而且 KCFLAGS 注入的 -I 排在 ccflags-y **之前**（见 scripts/Makefile.lib
    的 orig_c_flags 展开顺序），天然有遮蔽权。

正确做法
--------
C 语言的规则里，引号 include **先搜索"包含它的那个文件"所在目录**，这个基准
只跟文件物理位置有关，与谁包含它无关。所以只要把跨目录 include 写成相对
该文件自身的路径，就永远正确：

    cam_utils/cam_trace.h:  #include "../cam_core/cam_context.h"
    cam_req_mgr/cam_mem_mgr_api.h: #include "../cam_smmu/cam_smmu_api.h"

不需要任何 -I，也不可能遮蔽——因为它根本不参与搜索路径竞争。

判定逻辑
--------
对每个 include：
  1. 能从本文件所在目录解析（含带子目录的名字，如 function/u_ncm.h）
       -> 尖括号的改成引号；引号的保持不动
  2. 解析不了 -> 在树里找候选头文件
       - 排除 include/、arch/*/include/（标准路径，由 LINUXINCLUDE 负责）
       - 排除相机平行变体死树（camera/、camera_v2/、camera_v3/，
         实际只编 camera_oneplus/，见 drivers/media/platform/msm/Makefile）
       - 按"与当前文件路径的公共前缀最长"选最相关的一个
       - 若最优解不唯一 -> 不猜，跳过并报告（宁可报出来，也不乱改）
  3. 找不到任何候选 -> 保持原样（交给 LINUXINCLUDE / 后续诊断）
"""
import os
import re
import sys
import collections

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'
DRY = '--dry-run' in sys.argv

SCAN_ROOTS = ('drivers', 'techpack', 'sound', 'net', 'fs', 'block',
              'kernel', 'mm', 'security', 'crypto', 'ipc', 'lib',
              'arch/arm64')

SKIP_DIRS = {'.git', 'Documentation', 'tools', 'samples', 'usr', 'virt',
             'scripts', 'certs', 'firmware'}

IGNORE = {'stdarg.h', 'stddef.h', 'stdbool.h', 'stdint.h', 'stdatomic.h'}

CAM_BASE = 'drivers/media/platform/msm'
DEAD_VARIANTS = tuple(CAM_BASE + '/' + x for x in
                      ('camera', 'camera_v2', 'camera_v3'))
CAM_LIVE = CAM_BASE + '/camera_oneplus'
live_exists = os.path.isdir(os.path.join(SRC, CAM_LIVE))

# 匹配两种 include，保留缩进/指令头，只替换名字部分
inc_re = re.compile(r'^([ \t]*#[ \t]*include[ \t]*)([<"])([^>"\n]+)([>"])', re.M)


def norm(p):
    return p.replace('\\', '/')


def is_excluded_candidate(rel):
    """标准搜索路径里的头 + 相机死树，都不作为改写目标。"""
    if rel.startswith('include/'):
        return True
    if rel.startswith('arch/') and '/include/' in rel:
        return True
    if live_exists:
        for d in DEAD_VARIANTS:
            if rel.startswith(d + '/'):
                return True
    return False


# ── 建索引：所有 .h 的仓库相对路径 ──
header_index = {}      # basename -> [rel...]
suffix_index = {}      # 路径后缀(含/) -> [rel...]
n_headers = 0
for top in SCAN_ROOTS:
    base = os.path.join(SRC, top)
    if not os.path.isdir(base):
        continue
    for dp, dn, fn in os.walk(base):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        rel_dir = norm(os.path.relpath(dp, SRC))
        for f in fn:
            if not f.endswith('.h'):
                continue
            rel = (rel_dir + '/' + f) if rel_dir != '.' else f
            n_headers += 1
            header_index.setdefault(f, []).append(rel)
            # 记录所有目录边界起始的后缀，用于解析 a/b.h 这种带斜杠的名字
            parts = rel.split('/')
            for i in range(1, len(parts)):
                suffix_index.setdefault('/'.join(parts[i:]), []).append(rel)


def common_prefix_depth(a, b):
    pa, pb = a.split('/'), b.split('/')
    n = 0
    for x, y in zip(pa, pb):
        if x != y:
            break
        n += 1
    return n


def resolve_cross(filedir_rel, filedir_abs, name):
    """返回 (目标绝对路径, 相对路径) 或 (None, 原因)"""
    pool = []
    if '/' in name:
        pool = suffix_index.get(name, [])
    else:
        pool = header_index.get(name, [])
    pool = [p for p in pool if not is_excluded_candidate(p)]
    if not pool:
        return None, 'none'
    # 排除自己
    pool = [p for p in pool
            if norm(os.path.dirname(p)) != filedir_rel]
    if not pool:
        return None, 'none'
    if len(pool) == 1:
        best = pool[0]
    else:
        scored = sorted(((-common_prefix_depth(filedir_rel, p), p)
                         for p in pool))
        top_score = scored[0][0]
        tied = [p for s, p in scored if s == top_score]
        if len(tied) > 1:
            return None, 'ambiguous: ' + ', '.join(tied[:4])
        best = tied[0]
    target_abs = os.path.normpath(os.path.join(SRC, best))
    rel = os.path.relpath(target_abs, filedir_abs).replace('\\', '/')
    return rel, 'ok'


changed_files = 0
n_angle_local = 0
n_cross = 0
ambig = []
missing = []
samples = []


def process(path):
    global changed_files, n_angle_local, n_cross
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            text = f.read()
    except OSError:
        return
    if '#include' not in text:
        return

    dir_abs = os.path.dirname(os.path.abspath(path))
    dir_rel = norm(os.path.relpath(dir_abs, os.path.abspath(SRC)))
    if dir_rel == '.':
        dir_rel = ''

    hits = []

    def repl(m):
        global n_angle_local, n_cross
        head, lb, name, rb = m.group(1), m.group(2), m.group(3), m.group(4)
        if name in IGNORE:
            return m.group(0)

        # ① 能按相对本文件解析
        if os.path.isfile(os.path.join(dir_abs, name)):
            if lb == '<':
                hits.append('<%s> -> local' % name)
                n_angle_local += 1
                return '%s"%s"' % (head, name)
            return m.group(0)

        # ② 跨目录：解析成显式相对路径
        rel, why = resolve_cross(dir_rel, dir_abs, name)
        if rel is None:
            if why.startswith('ambiguous'):
                ambig.append('%s: %s (%s)' % (
                    norm(os.path.relpath(path, SRC)), name, why))
            else:
                missing.append('%s: %s' % (
                    norm(os.path.relpath(path, SRC)), name))
            return m.group(0)

        hits.append('%s%s%s -> %s' % (lb, name, rb, rel))
        n_cross += 1
        return '%s"%s"' % (head, rel)

    new = inc_re.sub(repl, text)
    if not hits:
        return

    changed_files += 1
    if len(samples) < 18:
        rel_f = norm(os.path.relpath(path, SRC))
        for h in hits[:3]:
            samples.append('%s :: %s' % (rel_f, h))

    if not DRY:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(new)


for top in SCAN_ROOTS:
    base = os.path.join(SRC, top)
    if not os.path.isdir(base):
        continue
    for dp, dn, fn in os.walk(base):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in fn:
            if f.endswith(('.c', '.h', '.S')):
                process(os.path.join(dp, f))

print('模式: %s' % ('DRY-RUN（不落盘）' if DRY else '应用修改'), file=sys.stderr)
print('索引 .h 文件 %d 个' % n_headers, file=sys.stderr)
print('改写文件 %d 个：尖括号同目录 %d 处，跨目录改相对路径 %d 处'
      % (changed_files, n_angle_local, n_cross), file=sys.stderr)

if ambig:
    print('有歧义、按规则跳过 %d 处（不猜，留给后续诊断）:' % len(ambig),
          file=sys.stderr)
    for a in ambig[:12]:
        print('  ' + a, file=sys.stderr)

if missing:
    print('树内找不到候选 %d 处（多半是标准头，正常）:' % len(missing),
          file=sys.stderr)
    seen = set()
    for m in missing:
        n = m.split(': ', 1)[1]
        if n in seen:
            continue
        seen.add(n)
        print('  ' + m, file=sys.stderr)
        if len(seen) >= 12:
            break

if samples:
    print('样例:', file=sys.stderr)
    for s in samples:
        print('  ' + s, file=sys.stderr)

print('%d %d %d' % (changed_files, n_angle_local, n_cross))
