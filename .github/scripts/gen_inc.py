#!/usr/bin/env python3
"""生成内核编译所需的额外 -I 路径。

背景
----
这棵树里部分 .c 用尖括号包含非标准路径下的头文件：

    drivers/bluetooth/btfm_slim.c:26   #include <btfm_slim.h>     (同目录)
    techpack/audio/asoc/sdm845.c:32    #include <device_event.h>  (同目录)

尖括号形式不搜索"当前文件所在目录"，只能靠 -I 显式给出。
LineageOS/原厂的构建脚本会补这些路径（techpack/audio/Makefile 自己就
加了 -I techpack/audio/include），裸 make 不会，所以必须补。

设计原则
--------
1. 只扫真正参与 arm64 编译的子树（SCAN_ROOTS），不碰其它架构。
2. 只采纳落在这棵树里、且不在排除列表的目录，杜绝把
   arch/powerpc/net 之类当成 <net/foo.h> 的目标。
3. 子目录形式的 include（<dsp/audio_notifier.h>）只在候选中
   挑「与引用方路径最接近」的那个，避免后缀匹配误伤。
4. 同目录命中的目录排在最前（权重 +1000），保证同名头文件不被遮蔽。

输出：一行空格分隔的 "-Idir ..."，按优先级降序。
诊断信息走 stderr。
"""
import os
import re
import sys
import collections

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'

SKIP_TOP = {'.git', 'Documentation', 'tools', 'samples', 'usr', 'virt',
            'scripts', 'certs', 'firmware', 'KernelSU'}

# 参与 arm64 编译的子树
SCAN_ROOTS = ('drivers', 'techpack', 'sound', 'net', 'fs', 'block',
              'kernel', 'mm', 'security', 'crypto', 'ipc', 'lib',
              'arch/arm64')

# 明确排除：非 arm64 平台或本配置不会编译的代码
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
    'drivers/gpu/drm/amd/', 'drivers/gpu/drm/i915/',
    'drivers/staging/', 'drivers/infiniband/', 'drivers/scsi/',
    'drivers/mtd/', 'drivers/media/dvb-frontends/', 'drivers/media/pci/',
    'drivers/net/wireless/ath/ath6kl/',
    'sound/soc/blackfin/', 'sound/soc/sh/', 'sound/soc/pxa/',
    'sound/soc/omap/', 'sound/soc/kirkwood/', 'sound/soc/davinci/',
)

# 编译器内置头 / 构建期生成的头，不靠 -I 解决
IGNORE_INC = {
    'stdarg.h', 'stddef.h', 'stdbool.h', 'stdint.h', 'stdatomic.h',
    'linux/version.h', 'linux/utsrelease.h', 'generated/autoconf.h',
    'generated/utsrelease.h', 'generated/compile.h',
    'asm/mach-types.h', 'asm/sizes.h',
}

inc_re = re.compile(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', re.M)


def in_scan_roots(d):
    return any(d == r or d.startswith(r + '/') for r in SCAN_ROOTS)


def is_skipped(d):
    return any(d == s.rstrip('/') or d.startswith(s) for s in SKIP_SUB)


def is_std_dir(d):
    """该目录是否已在标准头文件搜索路径里。"""
    if d in ('', '.'):
        return True
    parts = d.split('/')
    if parts[0] == 'include':
        return True
    if len(parts) >= 3 and parts[0] == 'arch' and parts[2] == 'include':
        return True
    if 'include' in parts:
        return True
    return False


def usable(d):
    """该目录是否值得加进 -I。"""
    if d in ('', '.'):
        return False
    # 不能把 SCAN_ROOTS 的根目录本身加进来：
    # <scsi/scsi.h> 会在 drivers/scsi 命中，去掉后缀就剩 "drivers"，
    # 把整个 drivers/ 塞进搜索路径会造成大量同名头文件遮蔽。
    if d in SCAN_ROOTS:
        return False
    return (in_scan_roots(d)
            and not is_skipped(d)
            and not is_std_dir(d))


def walk_all(root):
    """索引头文件用：范围要广，避免漏掉可被引用的头文件。"""
    for dp, dn, fn in os.walk(root):
        rel = os.path.relpath(dp, root).replace('\\', '/')
        if rel == '.':
            dn[:] = [x for x in dn if x not in SKIP_TOP and x != '.git']
            rel = ''
        else:
            dn[:] = [x for x in dn if x != '.git']
        yield rel, fn


def walk_src(root):
    """找出引用关系用：只扫参与编译的子树。"""
    for top in SCAN_ROOTS:
        base = os.path.join(root, top)
        if not os.path.isdir(base):
            continue
        for dp, dn, fn in os.walk(base):
            rel = os.path.relpath(dp, root).replace('\\', '/')
            dn[:] = [x for x in dn if x != '.git']
            if is_skipped(rel):
                dn[:] = []
                continue
            yield rel, fn


# ── 1. 头文件索引：basename -> {所在目录} ──
index = collections.defaultdict(set)
for rel, fn in walk_all(SRC):
    for f in fn:
        if f.endswith('.h'):
            index[f].add(rel)
print('索引头文件 %d 个唯一文件名' % len(index), file=sys.stderr)

# ── 2. 逐文件解析 #include，收集需要的 -I ──
need = collections.Counter()
unresolved = collections.Counter()
n_files = 0

for rel, fn in walk_src(SRC):
    for f in fn:
        if not f.endswith(('.c', '.h')):
            continue
        n_files += 1
        path = os.path.join(SRC, rel, f) if rel else os.path.join(SRC, f)
        try:
            text = open(path, encoding='utf-8', errors='replace').read()
        except OSError:
            continue

        for m in inc_re.finditer(text):
            name = m.group(1)
            if name in IGNORE_INC:
                continue

            # 以 ../ 或 ./ 开头的相对引用：直接按引用方目录解析
            if name.startswith(('../', './')):
                tgt = os.path.normpath(os.path.join(rel, os.path.dirname(name)))
                tgt = tgt.replace('\\', '/')
                if tgt.startswith('..'):
                    continue
                if usable(tgt):
                    need[tgt] += 1
                continue

            sub = os.path.dirname(name)
            base = os.path.basename(name)
            cands = index.get(base)
            if not cands:
                unresolved['%s (未找到)' % name] += 1
                continue

            best = None
            best_score = -1
            for c in cands:
                if sub:
                    # 候选目录必须以 /sub 结尾，才可能是 <sub/base> 的目标
                    if not (c == sub or c.endswith('/' + sub)):
                        continue
                    inc = c[:-len(sub)].rstrip('/') if len(c) > len(sub) else ''
                else:
                    inc = c
                if not usable(inc):
                    continue
                # 与引用方目录的公共前缀越长越可信，避免后缀匹配误伤
                score = 0
                a, b = rel.split('/'), inc.split('/')
                for x, y in zip(a, b):
                    if x != y:
                        break
                    score += 1
                if score > best_score:
                    best_score = score
                    best = (inc, c == rel)

            if best is None:
                unresolved['%s (无可用目录)' % name] += 1
                continue
            inc, same = best
            need[inc] += 1000 if same else 1

# ── 3. 输出 ──
dirs = [d for d, _ in need.most_common()]
print('扫描 %d 个源文件' % n_files, file=sys.stderr)
print('需要额外 -I 的目录 %d 个' % len(dirs), file=sys.stderr)
for d in dirs:
    print('  -I%-52s 权重 %d' % (d, need[d]), file=sys.stderr)

if unresolved:
    print('未能解析（前 10 条，通常无害）:', file=sys.stderr)
    for k, v in unresolved.most_common(10):
        print('  %-58s x%d' % (k, v), file=sys.stderr)

print(' '.join('-I%s' % d for d in dirs))
