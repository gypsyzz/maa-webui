简体中文 | [English](README.en.md)

# maa-webui

仿 [MAA](https://github.com/MaaAssistantArknights/MaaAssistantArknights) 桌面 GUI 的网页界面，底层调用 [maa-cli](https://github.com/MaaAssistantArknights/maa-cli)。适合没有官方图形界面的 Linux 主机：在浏览器里编辑任务、一键长草、自动战斗、跑牛杂、设置定时执行。

一个实例管理一台设备。

![一键长草](docs/images/farm.png)

![牛杂](docs/images/niuza.png)

## 功能

- **一键长草**：任务列表（勾选、拖动排序、添加、重命名、复制、删除、导入 maa-cli 任务文件），每种任务都有与 GUI 对应的设置表单（常规设置 / 高级设置），理智作战、基建换班、仓库识别和干员识别可设周计划（只在勾选的星期随 Link Start! 和定时执行运行，按游戏时间 4:00 换日），实时日志，设备截图。自动公招的设置里显示上次公招时读到的招聘许可数量。
- **库存合成**：一键长草里的任务，先识别仓库，再在加工站把勾选的全部金色、全部紫色、技巧概要·卷3、卷2 合成到各自的目标数量，已达到的跳过，缺少的下级材料顺带合成；勾选双芯片时再到制造站做双芯片。
- **关卡掉落与库存**：理智作战的关卡选择像 GUI 一样显示关卡掉落及其库存数量，库存来自本实例最近一次仓库识别，之后每次战斗的掉落自动累加。MAA 的数据没有写明掉落物品的关卡（例如活动关只写了「每理智0.7玉」），官服和 B 服会另外参考游戏的关卡表，显示其常规掉落，如 `UR-5: 固源岩 (库存 540，每理智0.7玉) / 糖 (库存 2885)`（与「玉」有关的说明跟在能合成玉的固源岩或装置后面）。
- **自动战斗**：理智作业、保全派驻和悖论模拟：粘贴 prts.plus 的作业或作业集代码（`prts://12345`、`prts://s12345`），页面显示关卡、干员和说明，作业集读成可排序、可勾选突袭的列表。自动肉鸽、生息演算和卫戍协议：与一键长草任务列表中第一个同类任务共用设置（列表中没有时单独保存），可以在这里单独启动（自动肉鸽会一直玩到点击停止）。
- **牛杂**：活动商店、绿票 / 黄票商店、生息演算商店、自动提升潜能、缺口材料合成、刷傀影皇冠、隐秘战线，以及从 MAA 接口取得的当期活动小游戏。
- **设置**：连接设置、游戏设置（客户端类型）、定时执行（8 个定时器）、性能设置、软件更新（MAA：maa-cli、MaaCore、资源；WebUI：从 GitHub 发布版本更新自身，点击后才安装；自动更新按设定的间隔（默认每天）更新 MAA 并检查 WebUI 新版本，默认关闭）、界面语言（中文 / English）和主题（跟随系统 / 浅色 / 深色），以及「关于」（本项目和 MAA 的链接）。

比 MAA 多出或做法不同的功能见 [FEATURES.md](FEATURES.md)。

界面文案和任务参数与 GUI 保持一致，但表单直接对应 MaaCore 的任务参数。GUI 在此之上的逻辑没有照搬：按开放日自动换关、基建排班表按时间轮换、账号切换、作业站浏览与评分、视频识别、本地作业文件、仓库 / 干员识别结果页、远程控制、外部通知、像素画。

## 安装

安装前请确认：安卓设备已经准备好，明日方舟已安装并登录。怎样连接 Redroid、Waydroid、模拟器或手机，见 [docs/DEVICES.md](docs/DEVICES.md)。

只支持 Linux；其他电脑和手机用浏览器打开页面即可（Windows 和 macOS 有官方客户端）。需要 Python 3.11 以上、`adb`、`curl` 和 `tar`；缺口材料合成的「合成数量」和库存合成另需 C 编译器（如 `gcc`），见下文。

```bash
git clone https://github.com/gypsyzz/maa-webui.git
cd maa-webui
scripts/install.sh
```

在终端里运行时，新安装会先问几个问题（中文或英文），每题都有默认值，直接回车即可：

- 语言（也是网页的语言）；
- 一个人还是几个人使用：几个人时每人一个实例，再加上网关（见下文），所有人从同一个地址进入；名字可以是任何文字；
- 每个人的设备：Docker 容器（Redroid；列出找到的容器，并问网页是否在运行前启动、运行后停止它）、Waydroid、通过 adb 连接的模拟器或手机（adb 已知的设备，或输入地址），或者以后在网页上设置。随后只读地检查设备：连接、安卓是否启动完成、分辨率（16:9，至少 1280x720）、能否运行 ARM64 应用、装了哪个客户端的明日方舟；没有运行的容器要你同意后才会为检查而启动，检查完再停止；
- 游戏版本（客户端），默认是设备上找到的那个；
- 谁可以打开网页：只有这台电脑，还是家里网络中的其他设备也可以（网页没有登录：绝不要把端口转发到互联网）；
- 没有人登录时是否也运行（`loginctl enable-linger`），以及结束后是否在浏览器中打开网页。

然后是一份汇总和一次确认；确认前什么也不写，按 Ctrl-C 结束时也什么都不写。下面的步骤完成后，安装以就绪检查结束，每人一个结论：`✓ 就绪：打开 <地址> ，点击 Link Start!`，或者还缺什么、每一项下一步怎么做。`scripts/install.sh --check` 再做一次这个检查，不提问，也不修改任何东西。

已有的安装不会被提问，也不会被修改。`scripts/install.sh --setup` 在已有的安装上也提问，以当前设置为默认值；汇总里列出要修改的内容（旧 → 新），没有提到的实例保持不变，也不会删除任何东西。不在终端里运行或加上 `--yes` 时，脚本不提问，为地址 `127.0.0.1:5555` 的设备安装一个实例。

脚本可以重复执行，每一步都会先检查现状：

1. 创建 `.venv` 并安装 `requirements.txt`。
2. 查找 maa-cli：`local.env` 里的 `MAA_WEBUI_MAA_BIN`、`data/bin/maa`、`PATH` 上的 `maa`；都没有时从 GitHub 下载最新发布版，按发布接口给出的 SHA-256 校验后解压到 `data/bin/maa`。
3. 没有安装 MaaCore 时执行 `maa install`。
4. 没有 `local.env` 时从 `local.env.example` 复制一份。
5. 用 `CC`（未设置时为 `cc`）编译「合成数量」用的小程序库到 `data/lib/`。没有编译器不算安装失败：只是该选项不可用，其他功能照常。
6. 安装并启动用户级 systemd 服务 `maa-webui.service`。加 `--no-service` 可跳过这一步，之后用 `scripts/run.sh` 在前台启动。

装好后打开 <http://127.0.0.1:3001/>（或就绪检查给出的地址）。没有回答安装问题时，想让服务在未登录时也运行，执行一次 `loginctl enable-linger "$USER"`。在设备第一次应答之前，一键长草页面会显示一条提示，带你到 设置 → 连接设置。

**更新 WebUI**：「设置 → 软件更新 → WebUI」显示 GitHub 上的最新发布版本和更新内容；有新版本时，顶栏会出现一个灰色的「有新版本」标签。点「更新到 x.y.z」才会安装：取回该版本的标签、快进、需要时安装依赖、试启动新版本、重启 WebUI 的服务，任何一步失败都会回到原来的版本。设置、任务列表和日志不受影响。这需要用 `git clone` 安装、没有改动已跟踪的文件、并作为 systemd 用户服务运行；否则页面会说明原因，并给出手动更新的命令。

## 配置

机器相关的设置写在 `local.env`（不进版本库），改完后重启服务。

| 变量 | 默认值 | 含义 |
|---|---|---|
| `MAA_WEBUI_HOST` | `127.0.0.1` | 监听地址 |
| `MAA_WEBUI_PORT` | `3001` | 监听端口 |
| `MAA_WEBUI_ALLOWED_HOSTS` | 空 | 额外接受的 `Host` 值，逗号分隔，如 `192.0.2.10:3001` |
| `MAA_WEBUI_DATA` | `data` | 数据目录 |
| `MAA_WEBUI_MAA_BIN` | `data/bin/maa`，否则 `PATH` 上的 `maa` | maa-cli 可执行文件 |
| `MAA_WEBUI_ADB_BIN` | `adb` | 截图和连接测试使用的 adb |
| `MAA_WEBUI_RESOURCE_DIR` | maa-cli 数据目录下的 `resource` | 已安装的 MAA 资源（只读） |
| `MAA_WEBUI_ACTIVITY_URL` | MAA 接口的 `StageActivityV2.json` | 当期活动列表 |
| `MAA_WEBUI_STAGE_TABLE_URLS` | GitHub 上两份游戏数据中的 `stage_table.json` | 游戏的关卡表（补充关卡掉落），逗号分隔，按顺序尝试；设为空则不使用 |
| `MAA_WEBUI_COPILOT_URL` | `https://prts.maa.plus` | 自动战斗页读取作业和作业集的 prts.plus 接口地址（`http://` 或 `https://`） |
| `MAA_WEBUI_SHARED_CACHE` | `~/.cache/maa-webui`（或 `$XDG_CACHE_HOME/maa-webui`） | 同一用户的所有实例共用的缓存目录 |
| `MAA_WEBUI_NAME` | 空 | 显示在标签页标题和顶栏的实例名称 |
| `MAA_WEBUI_SLUG` | `main` | 主实例在网关后面的路径，即 `/main/`（见下文） |
| `MAA_WEBUI_CONTAINER` | 空 | 设备所在的 Docker 容器，在「设置 → 容器」里选定之前用它（见下文「设备在 Docker 容器里」） |
| `MAA_WEBUI_DOCKER_BIN` | `docker` | 启动和停止该容器用的 docker |
| `MAA_WEBUI_TOUCH` | 空 | 设为 `1` 时可以在截图上点击设备（见下文） |
| `CC` | `cc` | 编译「合成数量」程序库用的 C 编译器 |

连接地址、触控模式、客户端类型、定时器等在网页的「设置」里修改，保存在 `data/config.json`。

### 从其他设备访问

把 `MAA_WEBUI_HOST` 设为本机的局域网地址（或 `0.0.0.0`），并把浏览器里实际输入的 `主机:端口` 写进 `MAA_WEBUI_ALLOWED_HOSTS`。有多个实例时，可以改用下文的网关，把它们都放到同一个地址和端口上。

**没有登录。** 能访问这个端口的人都可以启动任务，包括会消耗游戏内资源的商店兑换。只在可信的局域网里使用，不要暴露到公网。为挡住来自其他网站的请求，服务端会检查 `Host` 和 `Origin`，拒绝跨站请求，写操作必须带自定义请求头。

## 使用须知

- **不检查其他控制端。** 如果另一份 MAA（GUI、maa-cli、别的脚本）同时在操作同一台设备，两边会互相干扰。什么时候运行由你决定，定时器也一样。
- **商店类牛杂会消耗游戏内资源**（活动代币、凭证、信物、龙门币），开始前会要求确认。
- **在截图上操作设备**：`local.env` 里设置 `MAA_WEBUI_TOUCH=1` 后，取消截图面板的「仅查看」，就可以点击、滑动、长按，或按「返回键」。页面没有登录，开启后任何能打开页面的人都能操作设备，只在可信的网络里开启。任务运行时点击无效；需要时可在截图面板「暂停」任务（最多 5 分钟），操作完再「继续」。
- 运行由网页服务的子进程执行。重启服务会结束正在进行的任务，就像关闭 GUI 一样。
- **联网**：除了 maa-cli 自己的更新，网页服务只会请求这些地址：上表中的当期活动列表，以及（官服和 B 服、且当期活动有 MAA 数据未写明掉落的关卡时）游戏的关卡表；WebUI 自己的发布信息 `https://api.github.com/repos/gypsyzz/maa-webui/releases/latest`（开启自动更新后每个间隔最多一次，所有实例共用一次结果，或点「检查更新」时）；以及安装新版本时从这份代码的 `origin` 执行的 `git fetch`。对 GitHub 的请求都不登录。关卡表约 20 MB（压缩后约 0.8 MB），由一个短暂的子进程下载并只保留掉落摘要，所有实例共用；没有找到所需关卡或下载失败后，6 小时内不再尝试。开启自动更新后，maa-cli 会按设定的间隔自行连接它的更新服务器（maa-cli、MaaCore 和资源）；该选项默认关闭。
- 一个实例对应一台设备。更多设备用同一份代码再开实例，见下一节。

### 多台设备：再开一个实例

安装时的问题可以一次设好几个人（每人一个实例，再加上网关）。手动添加：

```sh
scripts/add-instance.sh second 3002
```

这会创建 `instances/second/`（不进 git）：自己的 `local.env`（端口 3002、页面上显示的名称 `second`）和数据文件夹，并安装、启用、启动用户服务 `maa-webui@second.service`。其余设置沿用项目的 `local.env`（端口、允许的主机名、数据文件夹和名称除外）。然后打开 `http://127.0.0.1:3002/`，在「设置 → 连接设置」里填这台设备。不装服务时加 `--no-service`，再用 `scripts/run.sh second` 在前台启动。重复运行是安全的：已有的 `local.env` 不会被改动。有网关（见下文）时，也可以在网关首页填个名字添加用户，再到这个用户的「设置」里填设备。

删除：`systemctl --user disable --now maa-webui@second.service`，再删掉 `instances/second`。

每个实例的顶栏（以及网关选择页的每个方框，见下文）都有一个「定时已启用 / 定时已停用」开关，点一下即可切换，像在 Windows 上关掉 MAA 一样：停用后到点的定时什么也不做（不停止正在运行的任务，也不启动容器），手动启动（Link Start!、单项运行、自动战斗、牛杂）和更新照常可用，正在运行的任务也不会被停止。定时设置本身保持不变，重新启用即可恢复。

所有实例共用同一套 maa-cli、MaaCore 和资源，因此有一把锁：某个实例在更新时，其他实例的「Link Start!」、单项运行、自动战斗和牛杂会被拒绝（409），定时启动会等更新结束（最多 30 分钟）；有实例在运行 maa 时，更新会被拒绝，自动更新会等到之后。开一个实例的自动更新就够了。

### 所有实例一个地址：网关

```sh
scripts/install-gateway.sh
```

网关是一个独立的小进程（`maa-webui-gateway.service`），只占一个端口，默认 3000。它的首页 `/` 列出这份代码的所有实例（包括主实例；只有一个实例时 `/` 直接打开它，`/?list` 仍然显示列表）：每个实例一个大方框，每行两个，显示名称、是否在运行、下次定时启动和定时开关。点一下就在该实例自己的路径下打开它：主实例是 `/main/`（可用 `local.env` 里的 `MAA_WEBUI_SLUG` 修改），`instances/second` 是 `/second/`。实例顶栏里的名称是回到 `/` 的链接。新增或删除的实例无需重启就会出现或消失；某个实例停了，不影响其他实例和列表。各实例在自己的端口上也照常可用。

网关的设置在 `gateway.env`（由 `gateway.env.example` 生成）：`MAA_WEBUI_GATEWAY_HOST`、`MAA_WEBUI_GATEWAY_PORT` 和 `MAA_WEBUI_GATEWAY_ALLOWED_HOSTS`，用法和实例的相同。用网关时，让各实例只监听 `127.0.0.1`（`local.env` 里 `MAA_WEBUI_HOST=127.0.0.1`），只把网关开放给局域网。加 `--no-service` 时只创建 `gateway.env`，之后用 `scripts/run-gateway.sh` 启动。

**目前没有登录。** 能访问网关端口的人可以操作所有实例和它们的设备。不要就这样把这个端口开放或转发到公网。

把现有的安装搬到网关后面，并沿用主实例原来的端口（例如 3001）作为唯一地址：

1. 在 `local.env` 里给主实例换一个空闲端口（`MAA_WEBUI_PORT=3005`），设 `MAA_WEBUI_HOST=127.0.0.1`，并从 `MAA_WEBUI_ALLOWED_HOSTS` 删掉局域网地址。额外实例沿用这里的监听地址；它们自己的 `local.env` 里如有 `MAA_WEBUI_HOST` 或局域网的 `MAA_WEBUI_ALLOWED_HOSTS`，一并删掉。
2. 重启它们：`systemctl --user restart maa-webui.service maa-webui@second.service …`。
3. 运行 `scripts/install-gateway.sh --no-service`，然后在 `gateway.env` 里把 `MAA_WEBUI_GATEWAY_HOST` 设为局域网地址，`MAA_WEBUI_GATEWAY_PORT=3001`。
4. 运行 `scripts/install-gateway.sh`，打开 `http://<局域网地址>:3001/`。以前收藏的 `/farm` 之类地址现在会落到网关的「没有这个实例」页面，上面有回到列表的链接。

### 设备在 Docker 容器里

如果设备是一个 Docker 容器（例如 Redroid，见 [docs/DEVICES.md](docs/DEVICES.md)），可以像 Windows 版 MAA 启动和关闭模拟器那样处理它（安装时的问题会设置好）：在「设置 → 容器」里从找到的安卓容器中选一个（选择即生效，不用重启）；`local.env`（额外实例则是 `instances/<名称>/local.env`，或 `add-instance.sh` 的 `--container 容器名`）里的 `MAA_WEBUI_CONTAINER=容器名` 是选定之前的默认值。「容器」一栏还有：

- **运行前启动容器**：一键长草、单项运行、自动战斗和牛杂开始前，容器没有运行就 `docker start`，等 Android 启动完成（最多 3 分钟）再启动 maa。等待期间可以停止。
- **运行结束后停止容器**：运行结束后等待设定的分钟数（默认 6），期间没有新的运行就 `adb disconnect` 并 `docker stop`；定时任务即将开始时保持运行。
- **任务完成后 → 退出容器**（一键长草）：任务列表结束后立即停止容器或 Waydroid；「退出 明日方舟」只关闭游戏。

只能选像安卓设备的容器（镜像名含 redroid，或发布了 5555 端口）。运行日志里不会出现容器名。更新不会启动或停止容器。

## 数据目录

```text
data/
  config.json          设置
  queue.json           任务列表
  maa/                 交给 maa-cli 的配置目录（每次运行前生成）
  state/               maa-cli 的状态目录（MaaCore 调试日志）
  cache/activity.json  当期活动列表缓存
  copilot/             自动战斗页读取的作业，`<编号>.json`（自动清理）
  logs/                运行日志，按日期分文件
  bin/maa              maa-cli（仅当由安装脚本下载时）
  lib/                 「合成数量」和库存合成用的程序库（编译生成）
```

同一用户的所有实例另外共用 `~/.cache/maa-webui/`（`MAA_WEBUI_SHARED_CACHE`）：`stage_drops.json` 是从游戏关卡表提取的关卡掉落，`stage_drops_attempt.json` 记录上次下载的时间和结果，`stage_drops.lock` 保证同一时间只有一个实例下载。

MaaCore 和资源使用 maa-cli 的默认数据目录，与本机上其他使用 maa-cli 的程序共用。

## 开发

```bash
.venv/bin/python -m unittest discover -s tests   # 后端与目录数据，使用假的 maa 和 adb
node --test tests/js/                            # 前端的纯逻辑
.venv/bin/ruff check .
```

后端、目录数据和前端之间的约定见 [docs/DESIGN.md](docs/DESIGN.md)。添加或修改任务表单只需要改 `maa_webui/catalog/tasks/` 下的 JSON。

## 许可与致谢

本项目以 [AGPL-3.0](LICENSE) 发布。界面文案、任务参数表和牛杂条目改编自 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights)（AGPL-3.0），运行依赖 [maa-cli](https://github.com/MaaAssistantArknights/maa-cli)。本项目与 MAA 团队没有隶属关系。
