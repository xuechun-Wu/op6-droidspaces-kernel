#!/usr/bin/env python3
"""生成内核编译所需的额外 -I 路径。

背景：这棵树里大量 .c 用尖括号包含头文件，但目标并不在
标准搜索路径（include/、arch/*/include/、*/include/）里：

    drivers/bluetooth/btfm_slim.c:26   #include <btfm_slim.h>      (同目录)
    techpack/audio/asoc/sdm845.c:32    #include <device_event.h>   (同目录)

尖括号形式不走"先搜当前文件所在目录"的规则，只能靠 -I 显式给出。
原厂/LineageOS 的构建脚本会补这些路径，直接裸 make 则会失败。

策略：扫全树 .c/.h 的 #include，若目标头文件能在树里找到，
但所在目录不属于标准搜索路径，就把该目录收进 -I 列表。
只输出真正需要的目录，避免几十个 -I 造成的同名头文件遮蔽。
"""
import os
import re
import sys
import collections

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'

SKIP_TOP = {'.git', 'Documentation', 'tools', 'samples', 'usr', 'virt',
            'scripts', 'certs', 'firmware', 'KernelSU', 'Kbuild'}

inc_re = re.compile(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', re.M)


def is_std_dir(d):
    """该目录是否已经在标准头文件搜索路径里。"""
    parts = d.replace('\\', '/').strip('./').split('/')
    if not parts or parts == ['']:
        return True
    if parts[0] in ('include',):
        return True
    if len(parts) >= 3 and parts[0] == 'arch' and parts[2] == 'include':
        return True
    if 'include' in parts:
        return True
    return False


def walk_src(root):
    for dp, dn, fn in os.walk(root):
        rel = os.path.relpath(dp, root).replace('\\', '/')
        if rel == '.':
            dn[:] = [x for x in dn if x not in SKIP_TOP]
            rel = ''
        else:
            dn[:] = [x for x in dn if x != '.git']
        yield rel, fn


# ── 1. 索引所有头文件：basename -> {所在目录} ──
index = collections.defaultdict(set)
for rel, fn in walk_src(SRC):
    for f in fn:
        if f.endswith('.h'):
            index[f].add(rel)

print('索引头文件 %d 个唯一文件名' % len(index), file=sys.stderr)

# ── 2. 找出需要 -I 的目录 ──
# 权重规则：同目录命中 +1000，跨目录 +1。
# -I 是按顺序搜索的，同目录必须排在前面，否则同名头文件会互相遮蔽。
need = collections.Counter()
unresolved = collections.Counter()

for rel, fn in walk_src(SRC):
    for f in fn:
        if not f.endswith(('.c', '.h')):
            continue
        path = os.path.join(SRC, rel, f) if rel else os.path.join(SRC, f)
        try:
            text = open(path, encoding='utf-8', errors='replace').read()
        except OSError:
            continue

        for m in inc_re.finditer(text):
            name = m.group(1)
            base = os.path.basename(name)
            sub = os.path.dirname(name)          # 可能为空
            same_dir = (rel == sub) if sub else True

            cands = index.get(base)
            if not cands:
                unresolved['%s (未找到)' % name] += 1
                continue

            matched = False
            for c in cands:
                if sub:
                    # 需要 c 以 sub 结尾，-I 取 c 去掉 sub 的部分
                    if c == sub or c.endswith('/' + sub):
                        inc = c[:-len(sub)].rstrip('/') or ''
                        if not is_std_dir(inc):
                            need[inc] += 1000 if c == rel else 1
                        matched = True
                else:
                    if not is_std_dir(c):
                        need[c] += 1000 if c == rel else 1
                    matched = True
            if not matched:
                unresolved['%s (路径不匹配)' % name] += 1

# ── 3. 输出（按权重降序，同目录命中的排前面）──
dirs = [d for d, _ in need.most_common()]
print('需要额外 -I 的目录 %d 个' % len(dirs), file=sys.stderr)
for d in dirs:
    print('  -I%-50s 权重 %d' % (d, need[d]), file=sys.stderr)

if unresolved:
    print('未能解析的头文件（前 15 条）：', file=sys.stderr)
    for k, v in unresolved.most_common(15):
        print('  %-60s x%d' % (k, v), file=sys.stderr)

print(' '.join('-I%s' % d for d in dirs))
