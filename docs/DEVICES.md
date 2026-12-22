简体中文 | [English](DEVICES.en.md)

# 连接安卓设备

maa-webui 操作一台已经准备好的安卓设备：明日方舟已安装并登录。本页讲怎样连接它：地址、分辨率、触控模式、由网页启动和停止的容器，以及常见的坑。`scripts/install.sh` 会询问设备并检查它；之后在 设置 → 连接设置（以及 设置 → 容器）中修改。

## 选哪一种

| | Docker 中的 Redroid | Waydroid | AVD 或其他模拟器 | 手机 |
|---|---|---|---|---|
| 一台电脑多人使用 | 可以，每人一个容器 | 不行，一台电脑只能运行一个 Waydroid | 可以，但占资源 | 每人一部手机 |
| 网页在运行前启动、运行后停止它 | 可以 | 启动；只有选了「退出容器」才停止（见下） | 不可以 | 不可以 |
| 地址 | `127.0.0.1:<端口>` | `<IP>:5555` | `emulator-5554` | 序列号，或 `<IP>:<端口>` |

一键长草 的「任务完成后」：「退出 明日方舟」只关闭游戏；「退出容器」在任务列表结束后立即停止 Docker 容器或 Waydroid。

怎样创建：Redroid 见 [redroid-doc](https://github.com/remote-android/redroid-doc)，或者从零开始搭建带 libhoudini 的 Redroid 13 容器的现成方案 [redroid-houdini-maa](https://github.com/gypsyzz/redroid-houdini-maa)。Waydroid 见 [waydro.id](https://waydro.id/)。AVD 见 [Android Studio 的设备管理器](https://developer.android.com/studio/run/managing-avds)。

## 每台设备都需要

- **分辨率 16:9，至少 1280x720。** 最好就是 1280x720。安装时的检查和就绪检查会指出不符合的情况。
- **能运行 ARM64 应用。** 明日方舟只有 ARM 版本，x86 电脑上的安卓需要转译层 libhoudini 或 libndk。**请用 libhoudini**：用 libndk 时，游戏会在进入关卡时卡住，或者关卡直接判定胜利。检查时看的是 `ro.product.cpu.abilist` 里有没有 `arm64-v8a`。
- **触控模式。** 保持默认的 MaaTouch：它不需要 `/dev/input`。Minitouch 在 Waydroid 中不可用（没有 `/dev/input/eventN`），在 Android 10 及以上且 SELinux 为 `Enforcing` 时也不可用。
- **adb 没有密码。** 能连到 adb 端口的人就能控制设备。只放在 `127.0.0.1` 上，至少不要暴露到互联网。
- **游戏已安装，并且手动登录过一次。** MAA 无法替你登录。

## Docker 中的 Redroid

需要 Docker 和内核的 binder 模块（按发行版的做法见 redroid-doc）；x86 上镜像里还要有 libhoudini（上面的现成方案已包含）。

- 只在本机回环地址上发布 adb：`-p 127.0.0.1:5555:5555`。第二个容器用另一个主机端口（`127.0.0.1:5556:5555` ……）和自己的数据目录。
- 地址：`127.0.0.1:5555`（主机端口）。安装时会列出镜像名含 redroid 或发布了 5555 端口的容器，并带上这个地址。
- 分辨率：在创建容器时设置（见 redroid-doc；现成方案设为 1280x720）。
- 启动和停止：网页可以在运行前启动容器，运行结束几分钟后停止它，就像 Windows 上的 MAA 对待模拟器（在「设置 → 容器」里选择容器；选定之前用 `local.env` 中的 `MAA_WEBUI_CONTAINER`）。如果你自己也在上面玩，请关掉「运行后停止」。每个实例用自己的容器：两个实例共用一个容器会互相启动、停止它。
- 你的用户需要有使用 docker 的权限（`docker` 组），安装时和服务运行时都需要。

## Waydroid

需要 Wayland 会话和 binder 模块（见 waydro.id）；x86 上还需要 libhoudini（可以用 [waydroid_script](https://github.com/casualsnek/waydroid_script) 或 [Waydroid Helper](https://github.com/waydroid-helper/waydroid-helper) 安装）。

- 一台电脑只能运行一个 Waydroid：多人使用请用 Redroid。
- 地址：`waydroid status` 显示的 `IP address` 加上 `:5555`；也可以在 设置 → 连接设置 里留空，网页会自动获取。安装前先启动 Waydroid，这样安装时能检查它。
- 启动：运行任务时如果 Waydroid 没有启动，网页会先启动它，结束后让它继续运行。Waydroid 需要桌面（Wayland）会话，所以只有有人登录桌面时，定时任务才能启动它。
- 分辨率，设置后重启 Waydroid：

  ```sh
  waydroid prop set persist.waydroid.width 1280
  waydroid prop set persist.waydroid.height 720
  ```

- 触控模式：不能用 Minitouch（见上文）。

## AVD 和其他模拟器

- AVD：16:9 且高于 720p；x86_64 的系统镜像（例如 R、API 30、Android 11）。地址：`adb devices` 列出的名字，例如 `emulator-5554`。Android 10 及以上且 SELinux 为 `Enforcing` 时不能用 Minitouch。
- Genymotion：高版本安卓自带 x86_64 框架，轻量，但运行明日方舟时容易闪退，还没有严格测试。
- 其他提供 adb 的模拟器：按该模拟器的说明使用它的 adb 地址。

## 手机

- 在开发者选项中打开 USB 调试，连上电脑，在手机上的提示里点「允许」（勾选「始终允许」）。在那之前 adb 会显示 `unauthorized`。
- 地址：`adb devices` 列出的序列号；通过网络时为 `<IP>:<端口>`。
- MAA 需要 16:9：现在大多数手机屏幕更长，直接用不行。

## 常见的坑

- `unauthorized`：设备上的调试提示没有点允许。
- 进入关卡时游戏卡住，或者关卡直接判定胜利：这是 libndk 的问题，请换用 libhoudini。
- adb 端口对网络开放：网络里的任何人都能控制设备。
- 设备在运行，但就绪检查连不上：对照上文核对 设置 → 连接设置 里的地址，然后运行 `scripts/install.sh --check`。

MAA 自己关于 Linux 设备的说明：[maa.plus](https://maa.plus/)。
