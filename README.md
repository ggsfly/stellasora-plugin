# 星塔旅人攻略与排行榜 (Stella Sora Guide)

![Version](https://img.shields.io/badge/version-1.6.1-brightgreen.svg)
![MaiBot](https://img.shields.io/badge/MaiBot-1.4.4--1.4.99-blue.svg)
![SDK](https://img.shields.io/badge/SDK-2.23.0--2.23.99-blue.svg)
![License](https://img.shields.io/badge/License-GPLv3-blue.svg)
![Platform](https://img.shields.io/badge/Platform-QQ%20群聊%20%2F%20私聊-orange.svg)

适用于 **MaiBot** 的《星塔旅人（Stella Sora）》多功能插件，专为 **QQ 群聊与私聊** 场景打造：

- **一图流攻略**：中文自然语言提问即可获取 [GameKee 星塔旅人 wiki](https://www.gamekee.com/stellasora) 攻略原图（@星塔攻略组，附带队伍编成码）及 B 站 `@铃儿的猫猫球` 一图流。
- **全服排行榜**：支持 `/st_bb`、`/st_fe` 斜杠命令与自然语言查榜，覆盖 **国服 / 日服 / 国际服 / 韩服 / 台服 / 全球总榜**，支持高清图片或纯文字发送。
- **客观资料库（WHAT，默认关闭）**：融合 **GameKee** 与 **星塔旅人 WIKI（xtlrwiki）** 双源数据，精准查询能力/潜能倍率、逐级面板、秘纹效果、道具与礼物喜好。

> **内容导览**：功能介绍 · 使用示例 · 安装方式 · 配置说明 · 排行榜区服速查 · 资料查询（WHAT）指南 · 常见问题与已知限制 · 维护与测试 · 开源协议与数据来源

---

## 功能介绍

### 入口一览

| 入口 | 触发方式 | 功能说明 | 输出形式 |
|---|---|---|---|
| `stellasora_how` | 自然语言提问 | 查询角色或属性系的一图流攻略与队伍码 | 合并转发攻略原图（GameKee 源附队伍码） |
| `stellasora_leaderboard` | 自然语言提问 | 查询当期联合讨伐（`bb`）或终焉绝响（`fe`）排行榜，支持同时查多个区服 | 合并转发图片或纯文字榜单（单服通常 Top100，全球 Top500） |
| `stellasora_what` | 自然语言提问（默认关闭） | 查询客观资料与数值（能力/潜能倍率、面板、秘纹、道具、礼物、卡池、兑换码） | 交给回复器整理或直接合并转发文字证据（含出处） |
| `/st_bb [区服]` | 斜杠命令 | 查询当期联合讨伐（Boss Blitz）榜，省略区服默认国服 | 图片或纯文字榜单（合并转发） |
| `/st_fe [区服]` | 斜杠命令 | 查询当期终焉绝响（Finale Echoing）榜，参数同 `/st_bb` | 图片或纯文字榜单（合并转发） |
| `/st_update` | 命令（仅操作员） | 强刷双榜数据并探查攻略源更新；开启 `[what]` 时同步重建资料库 | 文本状态报告 |
| `/st_status` | 命令（仅操作员） | 查看插件版本、配置摘要、缓存情况与 WHAT 检索模式诊断 | 文本状态报告 |

### 核心特性

- **双攻略源自由切换**：支持 `gamekee`（默认，六大属性全覆盖且随图附带队伍码）、`bili`（B 站 `@铃儿的猫猫球` 已审核动态一图流）或 `all` 双源同查，WebUI 修改后即刻生效。
- **图片自动优化与缓存**：GameKee 默认启用 CDN WebP 转换以加速发送；猫猫球原图本地压缩为 WebP 并长期缓存，二次查询零网络开销。
- **高清图片榜单**：经宿主浏览器将排行榜 HTML 渲染为分页长图（分数千分位右对齐、长昵称自动截断、附区服标识与抓取时间），同数据指纹自动复用缓存结果；也可一键切换为纯文字模式。
- **双源资料混合检索**：WHAT 开启后采用 **SQLite FTS5 词面 + 向量（`llm.embed` + FAISS）** 混合检索，冲突事实以 xtlrwiki 为准并保留出处；WHAT 不发图、不附队伍码，也不回显问句原文与调试信息。
- **稳健的降级与报错**：刷新或更新失败时保留上一版已发布数据继续服务，未收录与请求失败区分提示，绝不静默切换来源。

---

## 使用示例

### 自然语言提问

```text
艾蕾攻略                      → 发送艾蕾一图流攻略（GameKee 附水队编成码 / bili 附作者署名）
水系攻略                      → 发送水系全部角色一图流 + 水页队伍码
发一下当期联合讨伐榜          → 发送联合讨伐国服整榜
日服联合讨伐榜看看            → 发送联合讨伐日服榜
发一下国服和日服的联合讨伐榜  → 一次请求同时发送国服与日服两份联合讨伐榜
联合讨伐全球总榜前十是什么    → 发送联合讨伐跨服全球总榜（Top500）
优叶90级攻击                  → 查询优叶 Lv.90 基础面板（需开启 WHAT 并建库）
艾蕾主控技倍率                → 查询指定能力默认 Lv.10 倍率与描述
乙叶喜欢什么礼物              → 直接列出适合乙叶的具体礼物名称（不答礼物类别）
送乙叶奢豪风枪加多少默契？    → 按道具说明报出具体默契点数（如「奢豪风枪能增加 2000 点默契」）
```

### 命令调用

```text
/st_bb                  → 联合讨伐国服榜
/st_bb 日服             → 联合讨伐日服榜
/st_bb 全球             → 联合讨伐全球总榜
/st_fe 韩服             → 终焉绝响韩服榜
/st_update              → [操作员] 强刷排行榜与攻略源（开启 WHAT 时同步建库）
/st_status              → [操作员] 查看运行状态与检索模式
```

---

## 安装方式

### 方式一：通过 MaiBot 插件市场安装（推荐）

进入 **MaiBot WebUI → 插件市场 → 搜索「星塔旅人」→ 点击安装**，重启后生效。

### 方式二：手动安装

```bash
cd MaiBot/plugins
git clone https://github.com/ggsfly/stellasora-plugin.git ggsfly_stellasora-plugin
```

重启 MaiBot 后插件将自动加载并生成默认 `config.toml`：
- **攻略与排行榜**：开箱即用，首次查询攻略时自动拉取索引（也可由操作员发送 `/st_update` 立即预热）。
- **客观资料库（WHAT）**：默认关闭，如需使用请参考下文「资料查询（WHAT）指南」。

### 宿主要求与环境依赖

| 项目 | 要求 / 说明 |
|---|---|
| **插件 ID** | `ggsfly.stellasora-plugin`（当前版本 `1.6.1`） |
| **兼容版本** | MaiBot Host `1.4.4 – 1.4.99` · Plugin SDK `2.23.0 – 2.23.99` |
| **运行依赖** | 直接复用宿主 Python 环境，**无需额外执行 `pip install`** |
| **声明权限** | `send.text`、`send.forward`、`render.html2png`、`chat.get_all_streams`、`component.enable`、`component.disable`、`llm.embed` |

各宿主内置包的用途说明：

- **`pillow`（需启用 WebP）**：`bili` 攻略源压缩图片必需；缺失时 `bili` 查询会明确报错（可用 `python -c "from PIL import features; print(features.check('webp'))"` 验证）。
- **`jieba` / `rapidfuzz` / `pypinyin`**：WHAT 建库与词面检索必需。
- **`numpy` + `faiss-cpu`（可选）**：用于 WHAT 向量混合检索，未安装或宿主未配置 `llm.embed` 时自动退回纯词面检索并在 `/st_status` 中说明原因。
- **图片榜单渲染**：依赖宿主 `plugin_runtime.render`（需宿主机已安装 Chrome/Edge 或配置 `browser_ws_endpoint`）。

---

## 配置说明

插件配置可在 **MaiBot WebUI 插件配置页** 直接修改并热更新，也可手动编辑运行后生成的 `config.toml`（该文件已加入 `.gitignore`，不会纳入版本控制）。

### 完整配置模板

```toml
[plugin]
enabled = true
config_version = "1.6.1"

[access_control]
mode = "off"          # 可选: "off" / "whitelist" / "blacklist"
whitelist = []
blacklist = []

[leaderboard]
ttl_minutes = 10      # 榜单正文缓存有效期（分钟）；0 表示每次非去重调用均刷新
render_images = true  # true = 渲染图片榜单；false = 发送纯文字榜单
proxy = ""            # 仅用于 ssleaderboard 代理（如 "http://127.0.0.1:7890"），留空直连

[gamekee]
index_ttl_minutes = 360   # 攻略索引缓存有效期（分钟）
prefer_webp = true        # true = CDN 转 WebP 压缩发图；false = 发送原 PNG

[how]
source = "gamekee"    # 可选: "gamekee" / "bili" / "all"

[what]
enabled = false          # 是否向模型暴露 stellasora_what 工具
reply_mode = "replyer"   # 可选: "replyer"（回复器整理）/ "direct"（原文合并转发）
stale_warn_hours = 168   # 资料库超过该小时数后仅在答复中提示「资料可能过时」
embedding_enabled = true # 是否启用向量混合检索

[[overrides.aliases]]    # 中文别名映射，可配置多组
alias = "春科"
official = "科洛妮丝（新春）"

[[overrides.aliases]]
alias = "土"
official = "地"
```

### 重点配置说明

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `[access_control] mode` | `"off"` | 访问控制模式：可限制仅白名单群/用户可用，或屏蔽黑名单；仅对 QQ 平台生效 |
| `[how] source` | `"gamekee"` | 攻略来源：`gamekee` 含队伍码、`bili` 为猫猫球 B 站图、`all` 双源同时查询 |
| `[leaderboard] ttl_minutes` | `10` | 榜单正文缓存时长；同一聊天流同一榜在确认送达后约 10 秒内会自动去重 |
| `[what] enabled` | `false` | 启用后仅开放工具能力，不会自动联网建库，仍需操作员执行 `/st_update` |
| `[[overrides.aliases]]` | `春科`、`土` | 玩家常用俗称到官方译名的映射，支持自由追加多条 |

> **代理隔离提醒**：`[leaderboard] proxy` 仅用于排行榜数据源（`ssleaderboard`），**留空即强制直连，不会读取系统的 `HTTP_PROXY` / `HTTPS_PROXY` 环境变量**。若你的部署环境需要代理才能访问排行榜接口，请在此项显式填写代理地址；`xtlrwiki`、GameKee 与 B 站攻略源仍正常遵循系统环境变量代理（无则直连）。

> **推荐操作员权限配置**：在公共群部署时，建议开启白名单并在宿主 `bot_config.toml` 中设置操作员权限，限制 `/st_update` 与 `/st_status` 仅管理员可触发：
> ```toml
> [plugin]
> permission = ["qq:你的QQ号"]
> ```

---

## 排行榜区服速查

`/st_bb` 与 `/st_fe` 支持完全一致的区服参数，**不需要输入方括号**，大小写与全半角均可识别：

| 服务器 | 标准代码 | 常见别名 | 调用示例 |
|---|---|---|---|
| 国服（默认） | `cn` | `国服`、`國服` | `/st_bb`、`/st_bb cn` |
| 日服 | `jp` | `日服`、`日本服`、`日` | `/st_bb 日服` |
| 国际服 | `en` | `国际服`、`國際服`、`美服`、`英语服` | `/st_bb en` |
| 韩服 | `kr` | `韩服`、`韓服`、`韩国服` | `/st_fe 韩服` |
| 台服 | `tw` | `台服`、`臺服`、`港澳台服` | `/st_bb 台服` |
| 全球总榜 | `all` | `全球总榜`、`全球`、`全球榜`、`全服`、`全部` | `/st_bb 全球` |

- 斜杠命令单次仅查一个区服（传入多个会提示分条发送）；多区服同时查询请直接使用自然语言提问。
- `en`（国际服单服 Top100）与 `all`（跨服全球总榜 Top500）为不同榜单。
- 无法识别的参数会返回可选区服提示，不会静默回退至国服。

---

## 资料查询（WHAT）指南

### 启用步骤

1. 在 WebUI 插件设置中将 `[what] enabled` 设为 `true` 并保存（实时热启用，无需重启）。
2. 由操作员在 QQ 中发送 `/st_update`，在同一轮同步完成 **xtlrwiki 快照采集** 与 **GameKee 资料抓取** 并建库。
3. 建库完成后即可自然语言提问。后续仅在执行 `/st_update` 时更新，更新失败会自动保留上一版可用库。

> **升级兼容说明**：从 `1.6.0`（schema v2）升级到 `1.6.1` 后，资料库结构会升级至 v3，建议执行一次 `/st_update` 全量重建以解锁 xtlrwiki 技能倍率、逐级面板与礼物喜好数据；重建前 **v2 旧库** 仍可只读兼容查询旧字段，而 **v1 更早的旧库** 必须先重建后才能查询。

### 回复模式与查询边界

- **`replyer`（默认）**：Planner 获取短版预览并在回复中转交一次性证据引用；当引用有效且宿主钩子接收到该引用时，插件会把完整证据与出处交给宿主回复器组织并发送（若 Planner 未转交、引用失效或未触发钩子，则不会自动补发）。
- **`direct`**：将检索到的客观证据与来源直接合并转发到会话，不经过大语言模型二次改写。
- **消息边界与外部调用**：WHAT 在任何情况下都不会发送图片、附带队伍码或回显问句原文与调试信息（提示：若开启 `embedding_enabled`，向量检索仍会调用宿主配置的 `llm.embed` 模型）。
- **不查实时排名与养成耗材**：询问「多少分进榜」会引导使用榜单功能；具体养成材料数量不入库，泛问材料只引导查看 GameKee 总表。
- **约会事件**：询问「XX 角色/旅人的约会事件选什么」不会触发工具检索，直接回复「约会选项已经可以直接看到选什么」。
- **礼物喜好**：问喜欢什么礼物时直接给出具体礼物名称（不答类别）；问送指定礼物加多少默契时按道具说明报出点数（例如「奢豪风枪能增加 2000 点默契」）。

### 未指定等级时的默认查询档位

当问题中未指定等级时按以下默认档位作答；指定了具体等级则按指定档位查询（若图鉴未收录该档位则如实告知）：

| 查询内容 | 默认档位 | 备注 |
|---|---|---|
| 旅人面板 / 秘纹面板 | `Lv.90` | — |
| 旅人能力（普攻 / 主技 / 援护 / 绝招） | `Lv.10` | 11–13 级需纹章且 wiki 无原文，答复未收录 |
| 核心潜能（有分级） | `Lv.10` | 若条目最高仅到 9 级则取 `Lv.9` 并标注 |
| 核心潜能（无分级） | 固定描述 | 不标等级 |
| 稀有 / 普通潜能 | `Lv.6` | — |
| 秘纹主位效果 / 协奏 | `Lv.1` | 协奏附带完整音符门槛；提问「满叠」取最高档 |
| 秘纹辅位 | 无等级 | 返回初始音符与各音符效果 |
| 天赋 / 道具 / 礼物 | 无等级 | — |

---

## 常见问题与已知限制

**Q：为什么启用了 MaiBot 的 Focus 模式后，自然语言问攻略、查榜或查资料都没反应？**
> 在 Focus 模式下，planner 请求不携带具体会话身份，插件无法判断平台与黑白名单权限，因此不会向模型暴露任何工具。此时仍可使用 `/st_bb`、`/st_fe`、`/st_update`、`/st_status` 等斜杠命令；普通群聊与私聊则完全不受影响。

**Q：同一轮对话里为什么通常不会既发攻略图又查文字资料？**
> 插件工具描述中已引导模型在同一轮内择一调用（询问一图流或队伍码时优先使用 `stellasora_how`），且 `stellasora_what` 本身绝不会发送图片或队伍编成码。

**Q：缺少向量库依赖或开启 `bili` 源时缺少 WebP 支持会怎样？**
> 本插件遵循「失败即暴露」原则：缺少 `numpy`/`faiss-cpu` 或未配置 embed 模型时，WHAT 会明确降级为纯词面检索并告知原因；`bili` 源若遇依赖缺失或动态未收录，会直接向用户给出对应提示，不会静默发原图或偷偷替换为 GameKee 来源。

---

## 维护与测试

### 数据与缓存目录

所有持久化数据与缓存均由宿主通过 `ctx.paths` 分配管理：

| 路径 | 用途 |
|---|---|
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/gamekee/` | GameKee 攻略探查状态与索引快照 |
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/leaderboard/` | 排行榜瘦身缓存 |
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/what/` | 正式发布资料库（`current.json`、`kb-*.sqlite3`、可选的向量索引 `kb-*.faiss`）与 `staging/` |
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/what/wiki-snapshot/` | xtlrwiki 采集快照缓存（并非查询库；`/st_update` 按修订增量采集后再整批建库） |
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/what/embed_cache.sqlite3` | 向量嵌入缓存（含模型指纹隔离） |
| `<MaiBot>/temp/plugins/ggsfly.stellasora-plugin/cache/gamekee_images/` | GameKee 攻略图缓存（7 天 / 128MiB 自动回收） |
| `<MaiBot>/temp/plugins/ggsfly.stellasora-plugin/cache/bili_guides/` | 猫猫球攻略图 WebP 缓存（无 TTL，随临时目录清理） |

### 常用维护脚本

以下命令请在插件根目录（`plugins/ggsfly_stellasora-plugin`）下执行：

```bash
# 离线重建 WHAT 双源资料库（全局选项须写在 build 之前，--build-dir 需指向新目录）
python -B tools/what_offline.py --snapshot "<GameKee快照>" --wiki-snapshot "<xtlrwiki快照>" --build-dir "<新目录>" build

# B 站猫猫球清单核验（仅输出可粘贴候选报告，不修改 assets/bili_guides/manifest.json）
python tools/bili_update.py --ids "opus_id1,opus_id2"
python tools/bili_update.py --dry-run
```

### 运行测试

以下命令同样在插件根目录（`plugins/ggsfly_stellasora-plugin`）下执行（Windows 下可用宿主虚拟环境 Python，如 `F:/MaiBot/.venv/Scripts/python.exe`）：

```bash
# 运行全部单测与集成测试（test_all.py + test_what.py）
python -X utf8 -B -m pytest -p no:cacheprovider tests -v

# 按节快速回归（可用节：A B G I J K R S E T U V W）
python -X utf8 -B tests/test_all.py G S E U V W

# 单独运行 WHAT 内核与 Wiki 采集/解析/合库/查询测试
python -X utf8 -B tests/test_what.py
```

> 依赖本地离线研究快照（`.zcode/what-research/20261125-full/` 与 `.zcode/what-research/20261125-offline-eval/gold.json`）的全量真实语料回归用例，在干净仓库中缺少该快照时会自动跳过（`SKIP`），其余测试均正常执行。

---

## 开源协议与数据来源

- 开源协议：[GPL-3.0-or-later](https://github.com/ggsfly/stellasora-plugin/blob/main/LICENSE)
- 攻略图版权：[@星塔攻略组（GameKee）](https://www.gamekee.com/stellasora) · [@铃儿的猫猫球（B 站）](https://www.bilibili.com/)
- 数据来源：[GameKee 星塔旅人 wiki](https://www.gamekee.com/stellasora) · [星塔旅人 WIKI（xtlrwiki）](https://www.xtlrwiki.cc/) · `ssleaderboard`
