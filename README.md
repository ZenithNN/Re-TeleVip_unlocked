<p align="center"><img src="banner.png" width="640" alt="Re: TeleVIP Unlocked"></p>

# Re: TeleVIP — 本地解锁版

[Re: TeleVIP](https://github.com/Xposed-Modules-Repo/io.github.re_televip.televip) 的本地解锁补丁，去除服务器判决、付费门控与盗版判定弹窗。仅供研究与自用。

## 背景

上游是开源项目 [TeleVip](https://github.com/mustafa1dev/TeleVip-LSPosed)（GPL-3.0）。作者 1.5.4 起改名 Re: TeleVIP、闭源并转为订阅制，而 1.5.3 及以前仍按 GPL-3.0 发布。本仓库据此提供本地解锁补丁，仅作研究、学习与自用。

## 下载

见 [Releases](../../releases)，校验值见 [SHA256SUMS.txt](SHA256SUMS.txt)。

## 需要

- LSPosed / Vector（API 102）或 LSPatch
- Android 8.1+

## 安装

1. 卸载已装的 Re: TeleVIP（官方版或其它破解版），保留 Telegram。
2. 安装 Release 里的 `ReTeleVip-<版本>-unlocked.apk`。
3. LSPosed → 模块 → 启用 Re: TeleVIP → 作用域勾选 Telegram。
4. 强停 Telegram，重开。

> 各版本签名可能不同，覆盖装不上就卸载重装；卸载会清作用域，装完需重新勾选。

## 说明

见 [PATCHES.md](PATCHES.md)。

## 已知限制

- 云备份、实时名单刷新依赖作者服务器，不可用。
- Telegram 服务端按账号校验的功能（真 Premium、下载加速）绕不过。

## License

1.5.3 及以前的 GPL-3.0 部分按 GPL-3.0 提供；其余仅作研究与兼容用途。
