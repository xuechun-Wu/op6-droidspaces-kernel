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

# 只扫真正参与 arm64 编译的子树。
# 全树扫描会把 arch/powerpc、drivers/uwb、drivers/gpu/drm/nouveau 这类
# 与本平台无关的代码也收进来，产生 1800+ 个 -I，既拖慢编译又容易遮蔽。
SCAN_ROOTS = ['drivers', 'techpack', 'sound', 'net', 'fs', 'block',
              'kernel', 'mm', 'security', 'crypto', 'ipc', 'lib',
              'arch/arm64']

# 明确排除的子目录（非 arm64 平台代码，编译时不会被选中）
SKIP_SUB = (
    'arch/arm/', 'arch/powerpc/', 'arch/x86/', 'arch/mips/',
    'arch/s390/', 'arch/sparc/', 'arch/ia64/', 'arch/alpha/',
    'arch/arc/', 'arch/avr32/', 'arch/blackfin/', 'arch/c6x/',
    'arch/cris/', 'arch/frv/', 'arch/h8300/', 'arch/hexagon/',
    'arch/m32r/', 'arch/m68k/', 'arch/metag/', 'arch/microblaze/',
    'arch/mn10300/', 'arch/nios2/', 'arch/openrisc/', 'arch/parisc/',
    'arch/sh/', 'arch/tile/', 'arch/um/', 'arch/unicore32/',
    'arch/xtensa/', 'arch/score/',
    'drivers/uwb/', 'drivers/gpu/drm/nouveau/', 'drivers/gpu/drm/radeon/',
    'drivers/gpu/drm/amd/', 'drivers/gpu/drm/i915/', 'drivers/staging/',
    'drivers/net/wireless/ath/', 'drivers/media/dvb-frontends/',
    'drivers/infiniband/', 'drivers/scsi/', 'drivers/mtd/',
    'sound/soc/blackfin/', 'sound/soc/sh/', 'sound/soc/pxa/',
    'sound/soc/omap/', 'sound/soc/kirkwood/', 'sound/soc/davinci/',
)


def skipped(rel):
    return any(rel == s.rstrip('/') or rel.startswith(s) for s in SKIP_SUB)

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
    """遍历参与编译的子树。root 为内核源码根。"""
    for top in SCAN_ROOTS:
        base = os.path.join(root, top)
        if not os.path.isdir(base):
            continue
        for dp, dn, fn in os.walk(base):
            rel = os.path.relpath(dp, root).replace('\\', '/')
            dn[:] = [x for x in dn if x != '.git']
            if skipped(rel):
                dn[:] = []
                continue
            yield rel, fn


def walk_all(root):
    """索引全树头文件用：范围要广，避免漏掉可被引用的头文件。"""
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
for rel, fn in walk_all(SRC):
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

            # 跳过编译器内置头与构建期生成的头，它们不靠 -I 解决
            if name in ('stdarg.h', 'stddef.h', 'stdbool.h'):
                continue
            if name.startswith('generated/'):
                continue
            if name == 'linux/version.h' or name == 'linux/utsrelease.h':
                continue

            # 以 ../ 开头的相对引用：按「引用方目录 + 该相对路径」解析，
            # 解析出的目录不一定在标准路径里（如 drivers/net/wireless/../wifi.h）
            if name.startswith('../'):
                tgt = os.path.normpath(os.path.join(rel, os.path.dirname(name))) \
                    .replace('\\', '/')
                if tgt.startswith('..'):
                    continue
                if not is_std_dir(tgt):
                    need[tgt] += 1
                continue

            base = os.path.basename(name)
            sub = os.path.dirname(name)          # 可能为空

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
