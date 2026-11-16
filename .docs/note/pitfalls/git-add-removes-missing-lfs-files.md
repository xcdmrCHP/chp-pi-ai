# LFS 文件缺失时 `git add -A` 会把它们提交成删除

> 状态：current（踩坑记录）。已在本仓真实发生过一次并已修复，见提交 `07f95e18`。

## 症状

工作区里 `assets/execute/gtsp/gtsp-*` 五个二进制不存在（clone 中断、`git lfs pull` 没跑完），`git status` 把它们显示为已删除。此时执行 `git add -A` 并提交，就会把「删除这五个文件」写进提交历史。

后续表现是：打包与容器相关测试全部失败，报「缺少产物 `gtsp-linux-amd64`」，看起来像代码回归。

## 为什么容易误判

- `git status` 里这五个文件是 `D`，和「真的删掉了」完全同形，肉眼分不出是缺 LFS 还是删文件。
- 提交本身不会报错，`git add -A` 也不提示。
- 失败点在测试里（`test_packaging_gtsp_assets`、`test_tsp_driver`、容器相关用例），与提交说明（当时是文档重构）毫无关系，排查方向容易跑偏。
- 缺的是二进制，不在源码 diff 里，code review 时也容易略过。

## 根因

这五个文件由 `.gitattributes` 交给 git-lfs 管理。仓库里存的是几百字节的指针，真实内容在 `~/.git/lfs/objects`。clone 中断时指针被检出成普通文件、内容下载失败，随后文件被清理掉，于是「工作区没有这个文件」= 「git 认为它被删除」。

## 正确做法

1. 提交前先看有没有 LFS 相关缺失：

   ```bash
   git lfs ls-files          # 正常应能列出全部受管文件
   git status --short | grep -E '^ ?D '   # 有 D 就先确认是不是 LFS 文件
   ```

2. 是 LFS 缺失就恢复指针，而不是提交删除：

   ```bash
   git checkout <上游分支> -- assets/execute/gtsp/
   git lfs pull              # 需要联网拉真实内容
   ```

3. 批量暂存前用 `git status` 复核，不要在不清楚 `D` 含义时直接 `git add -A`。

## 自查方法

```bash
# 文件存在但内容是指针（说明 LFS 内容缺失）
head -3 assets/execute/gtsp/gtsp-linux-amd64
# 文件存在且是真实二进制（说明正常）
file assets/execute/gtsp/gtsp-linux-amd64
```

`git lfs ls-files` 每行前缀 `*` 表示内容已在本地，`-` 表示只有指针。

## 相关

- 打包依赖这几个产物，见 `../current/10_release/packaging_design.md`。
- 环境类其他陷阱见 `../current/07_test/local_env_selfcheck.md`。
