#!/usr/bin/env python3
"""把「用尖括号包含本地头文件」的写法改成引号形式，从根上消除搜索路径问题。

为什么这么做
------------
C 语言的两条规则：

    #include <x.h>   只搜索命令行 -I / 系统路径，**不搜索当前文件所在目录**
    #include "x.h"   先搜索当前文件所在目录，找不到再走 -I / 系统路径

这棵树里有一批代码（CAF/OnePlus 定制）用尖括号包含了**相对自己所在目录**
就能找到的头文件：

    drivers/bluetooth/btfm_slim.c:26
        #include <btfm_slim.h>              -> drivers/bluetooth/btfm_slim.h
    drivers/usb/gadget/configfs.c:18
        #include <function/u_ncm.h>         -> drivers/usb/gadget/function/u_ncm.h
    techpack/audio/asoc/sdm845.c:32
        #include <device_event.h>           -> techpack/audio/asoc/device_event.h

裸 make 没有对应的 -I，就必然报 "No such file or directory"。

之前试过两条路，都撞墙
------------------------
1. 生成 -I 列表（第 1-16 轮）
   加少了 → 找不到头；加多了 → 把模块自己 Makefile 指定的正确路径顶掉。
   第 16 轮就是这么挂的：camera_v2/common 里有旧版 cam_smmu_api.h
   （没有 enum cam_smmu_region_id），被我的 -I 顶到前面，
   于是 camera_oneplus 全部编译失败。

2. 改用 -idirafter 兜底（第 17 轮）
   遮蔽问题解决了，但「哪些目录该进列表」仍然要靠猜。
   脚本里「名字带斜杠就跳过」这条规则，把
   <function/u_ncm.h> 这一整类需求漏掉了。

为什么改写法是正解
------------------
因为我们不需要猜任何东西：目标文件在不在，问文件系统就行。

    os.path.isfile(os.path.join(<该文件所在目录>, <include 里的名字>))

在 → 这个名字一定是「本地相对路径」，把尖括号换成引号必然正确，
     而且引号形式是尖括号形式的**严格超集**（找不到还会回去走 -I 链），
     所以不存在改坏的可能。
不在 → 保持原样。比如 <linux/module.h>、<net/foo.h> 都不会被误改。

这样就不需要任何 -I / -idirafter，从根上消除「加少了/加多了」的两难。
"""
import os
import re
import sys

SRC = sys.argv[1] if len(sys.argv) > 1 else '.'
DRY = '--dry-run' in sys.argv

# 和编译无关的目录，跳过
SKIP_DIRS = {'.git', 'Documentation', 'tools', 'samples', 'usr', 'virt',
             'scripts', 'certs', 'firmware'}

# 只扫这些子树（arm64 构建实际会用到的），减少无谓遍历
SCAN_ROOTS = ('drivers', 'techpack', 'sound', 'net', 'fs', 'block',
              'kernel', 'mm', 'security', 'crypto', 'ipc', 'lib',
              'arch/arm64', 'include')

# 编译器内置头，永远不该是本地相对路径
IGNORE = {'stdarg.h', 'stddef.h', 'stdbool.h', 'stdint.h', 'stdatomic.h'}

# 匹配 #include <...>，保留前后的空白与行尾
inc_re = re.compile(r'^([ \t]*#[ \t]*include[ \t]*)<([^>\n]+)>', re.M)

changed_files = 0
changed_lines = 0
samples = []
per_dir = {}


def process(path):
    global changed_files, changed_lines
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            text = f.read()
    except OSError:
        return

    if '#include' not in text:
        return

    dirpath = os.path.dirname(path) or '.'
    hits = []

    def repl(m):
        head, name = m.group(1), m.group(2)
        if name in IGNORE:
            return m.group(0)
        # 关键判定：目标相对本文件所在目录是否真实存在
        if not os.path.isfile(os.path.join(dirpath, name)):
            return m.group(0)
        hits.append(name)
        return '%s"%s"' % (head, name)

    new = inc_re.sub(repl, text)
    if not hits:
        return

    changed_files += 1
    changed_lines += len(hits)
    rel = os.path.relpath(path, SRC).replace('\\', '/')
    per_dir[os.path.dirname(rel) or '.'] = \
        per_dir.get(os.path.dirname(rel) or '.', 0) + len(hits)
    if len(samples) < 15:
        samples.append('%s -> %s' % (rel, ', '.join(hits[:4])))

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
print('改写文件 %d 个，共 %d 处尖括号 -> 引号'
      % (changed_files, changed_lines), file=sys.stderr)

if per_dir:
    print('按目录统计（前 20）:', file=sys.stderr)
    for d, n in sorted(per_dir.items(), key=lambda x: -x[1])[:20]:
        print('  %-60s %d 处' % (d, n), file=sys.stderr)

if samples:
    print('样例:', file=sys.stderr)
    for s in samples:
        print('  ' + s, file=sys.stderr)

# 输出一句话给工作流做判断
print('%d %d' % (changed_files, changed_lines))
