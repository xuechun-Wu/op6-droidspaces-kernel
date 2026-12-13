# Droidspaces 内核编译方案 — OnePlus 6 / 4.9.179 官方树

工作流：`build-droidspaces-4.9.yml`

基线：OnePlus 官方 `android_kernel_oneplus_sdm845` @ `oneplus/SDM845_Q_10.0`

---

## 为什么改用 4.9 官方树

| | 官方 4.9.179（本方案） | resukisu 4.19.325 |
|---|---|---|
| 版本匹配 | **完全一致**（手机就是 4.9.179-perf+） | 高两个大版本 |
| vendor 模块 | vermagic 天然匹配 | 可能不匹配（为 Android 16 编的） |
| 源码完整度 | 缺 techpack（可补） | 完整 |
| Root | 用现有 Magisk 31.1 | 自带 ReSukiSU |
| Droidspaces 档位 | 稳定（4.4–4.19） | 稳定 |

**你手机是 Android 10 HydrogenOS，官方 4.9 树的 vendor 模块不会闹脾气**，这是选它的核心理由。

---

## 源码包现状（已实测 200 MB zip）

**好的部分：**
- `VERSION=4 PATCHLEVEL=9 SUBLEVEL=179`，与你手机完全一致
- defconfig 是 `sdm845-perf_defconfig`（723 行），`LOCALVERSION="-perf"`、`UTS_NS`/`PID_NS` 关闭、`IKCONFIG` 开启 —— 和你导出的 config 逐项吻合
- 主驱动齐全：`drivers/media/platform/msm/` 下有 `sde`（显示）、`camera`/`camera_v2`/`camera_v3`、`vidc`；`drivers/gpu/msm` 86 项；`drivers/platform/msm/ipa` 120 项
- enchilada 设备树完整
- **没有 `net/opsla`** —— resukisu 那套里最麻烦的 opslalib 补丁用不上

**缺的部分：**

`techpack/` 只有 `stub/`（空函数）。`techpack/Kbuild` 用 `find` 自动收集子目录，现在只收集到 stub。

defconfig 669 个配置项中，**13 个在树里找不到 Kconfig 定义**，会被 olddefconfig 丢弃：

| 缺失符号 | 后果 |
|---|---|
| `INPUT_FINGERPRINT` / `FINGERPRINT_*`（5 个） | 屏下指纹失效 |
| `EXFAT_FS` | 不能挂 exFAT |
| `OPCHAIN` / `HOUSTON` / `ADJ_CHAIN` | 一加调度丢失 |
| `MEMPLUS` / `SMART_BOOST` / `ONEPLUS_FG_OPT` | 续航发热变化 |
| `ZRAM_LZ4_COMPRESS` | 内存压缩方式变化 |

**音频整个缺失** —— `sound/soc/qcom/` 只有通用 LPASS 驱动（apq8016 / ipq806x / storm），没有 sdm845。真实音频驱动在 `techpack/audio` 里。

### 补音频

工作流默认会拉（`with_techpack_audio = Yes`）：

```
https://github.com/OnePlusOSS/android_kernel_oneplus_sdm845_techpack_audio
分支：oneplus/SDM845_Q_10.0   （2021-07-21，对应 Android 10）
```

clone 到 `techpack/audio/` 即可，`techpack/Kbuild` 会自动识别。

那 13 个指纹/调度符号可能在别的 techpack 仓库，也可能一加未开源。补上音频后再看 `olddefconfig` 还剩几个缺失。

---

## 相对 4.19 方案改了什么

### 1. 剔除 5 个 4.9 不存在的配置符号

已校验：94 个目标符号中，4.9 树定义了 89 个，**5 个不存在**，已全部剔除：

- `NF_CONNTRACK_NETLINK`（4.12 才引入）
- `NETFILTER_XT_TARGET_MASQUERADE`（4.9 无此独立符号，MASQUERADE 由 `IP_NF_TARGET_MASQUERADE` 提供）
- `IP_NF_TARGET_ULOG`（已移除）
- `FW_LOADER_COMPRESS`（4.13 才引入）
- `CC_WERROR`（4.14 才引入）→ **4.9 默认就没有 `-Werror`，不需要额外处理**

最终：85 条 enable + 2 条 disable。

### 2. 补丁目标路径变了

4.9 还没拆分 cgroup 目录：

- 4.19：`kernel/cgroup/cgroup.c`
- **4.9：`kernel/cgroup.c`**

### 3. 补丁改用 Python 精确替换

**补丁 1（xt_qtaguid）** —— 4.9 的注释格式和原补丁不同（原补丁是 `/*\n * If the meaning...`，4.9 是 `/* If the meaning...`），用 `patch -p1` 会失败。已改为精确字符串替换，并**用真实源码验证过两个匹配串都能命中**。

**补丁 2（cgroup 前缀）** —— 正则定位 `cgroup_add_file` 里的 `spin_unlock_irq` 后插入。已验证：
- `kernfs_create_link` 在 4.9 可用（`include/linux/kernfs.h:319`）
- 插入后 `cft` 和 `name` 变量都在作用域内
- `CGRP_ROOT_NOPREFIX` 和 `CGROUP_FILE_NAME_MAX` 都存在

### 4. 去掉 KernelSU 子模块步骤

官方树没有 KernelSU，root 用你现有的 Magisk 31.1。

### 5. 工具链可选

`toolchain` 输入：
- **`gcc49`**（默认）—— `aarch64-linux-android-4.9`，OnePlus 官方就是用它编 4.9
- **`clang`** —— NDK clang-r416183b + GCC 4.9 汇编器

---

## 使用步骤

### 1. 备份 boot（务必先做！）

```bash
adb shell su -c "dd if=/dev/block/sde11 of=/sdcard/boot_a_backup.img"
adb pull /sdcard/boot_a_backup.img
```

`boot_a` = `/dev/block/sde11`，64 MB。这是你唯一的退路。

### 2. 建仓库跑 CI

```bash
mkdir op6-droidspaces-4.9 && cd op6-droidspaces-4.9
mkdir -p .github/workflows
# 把 build-droidspaces-4.9.yml 放到 .github/workflows/
git init && git add . && git commit -m "init"
git remote add origin <你的仓库>
git push -u origin main
```

GitHub Actions 手动触发 `Build Droidspaces Kernel (OnePlus 6 / 4.9.179)`。

### 3. 验证产物

下载 artifact `droidspaces-op6-4.9-kernel`，先打开 `.config` 确认：
```
CONFIG_PID_NS=y
CONFIG_IPC_NS=y
CONFIG_UTS_NS=y
CONFIG_USER_NS=y
CONFIG_SYSVIPC=y
CONFIG_POSIX_MQUEUE=y
CONFIG_DEVTMPFS=y
# CONFIG_ANDROID_PARANOID_NETWORK is not set
```

### 4. 刷入

**先临时引导测试**：
```bash
adb reboot bootloader
fastboot boot boot.img
```

确认能开机、显示正常、有声音后再永久刷：
```bash
fastboot flash boot_a boot.img
fastboot flash boot_b boot.img
fastboot reboot
```

或用 TWRP 刷 `AnyKernel3-op6-4.9-droidspaces.zip`。

### 5. 验证

```bash
adb shell
su
unshare -i true && echo "IPC_NS OK"
unshare -p --fork true && echo "PID_NS OK"
unshare -U true && echo "USER_NS OK"
unshare -n true && echo "NET_NS OK"
cat /proc/cmdline
zcat /proc/config.gz | grep -E "PID_NS|IPC_NS|UTS_NS|USER_NS|DEVTMPFS"
```

然后 Droidspaces App → 设置 → 要求 → 检查要求。

### 回滚

```bash
adb reboot bootloader
fastboot flash boot_a boot_a_backup.img
fastboot flash boot_b boot_a_backup.img
fastboot reboot
```

---

## 风险

**指纹会失效**（5 个符号缺失）。如果这台手机日常要用指纹，这是个问题。

**一加性能调度丢失**（OPCHAIN / HOUSTON / ADJ_CHAIN / MEMPLUS / SMART_BOOST / ONEPLUS_FG_OPT）。续航和发热可能变化，需要观察几天。

**音频必须补 techpack_audio**，否则没声音。

**`fastboot boot` 可能不可靠**。社区里小米 9 Pro（同 sdm845 系）反馈过这点，如果 `fastboot boot` 不成功，就只能直接 flash——所以备份务必先做。

---

## 4.9 档位说明

Droidspaces 官方分档：
- 3.10–3.18：最低门槛，systemd 发行版可能不稳定
- **4.4–4.19：稳定** ← 你在这里
- 5.4–5.10：一切可用
- 5.15+：性能最佳

4.9 可用任何 systemd 早于 258 的发行版，容器内可跑 Docker。稳妥选择是 Alpine、Artix 或带 OpenRC 的 Gentoo。

---

## 已验证 / 未验证

**已验证**（读 zip 内实际文件）：
- Makefile 版本 4.9.179、readme.txt 确认 OxygenOS 10.3.8
- defconfig 723 行内容及 13 个缺失符号
- 94 个目标配置符号中 89 个在 4.9 树有 Kconfig 定义
- `cgroup_add_file` 在 `kernel/cgroup.c:3758`，插入点上下文匹配
- `kernfs_create_link` 在 `include/linux/kernfs.h:319` 可用
- 补丁 1 的两个匹配字符串在真实源码中精确命中
- 补丁 2 正则命中且插入后变量作用域正确
- `scripts/config` 存在；enchilada dts 完整

**未验证**（需 CI 实跑）：
- techpack_audio 分支内容与合并后是否还有缺失符号
- GCC 4.9 能否一次编译通过（4.9 + GCC 4.9 是官方组合，理论最稳）
- 编译产物的开机情况
