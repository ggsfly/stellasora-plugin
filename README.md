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
| `stellasora_what` | 自然语言提问（默认关闭） | 查询客观资料与数值（能力/潜能倍率、面板、秘纹、道具、礼物、卡池、兑换码） | 交给 Planner 或同时交给回复器整理，也可直接合并转发原文（含出处） |
| `/st_bb [区服]` | 斜杠命令 | 查询当期联合讨伐（Boss Blitz）榜，省略区服默认国服 | 图片或纯文字榜单（合并转发） |
| `/st_fe [区服]` | 斜杠命令 | 查询当期终焉绝响（Finale Echoing）榜，参数同 `/st_bb` | 图片或纯文字榜单（合并转发） |
| `/st_update` | 命令（仅操作员） | 强刷双榜、探查 GameKee 攻略；`bili` / `all` 时同时同步猫猫球新攻略，开启 `[what]` 时同步重建资料库 | 文本状态报告 |
| `/st_status` | 命令（仅操作员） | 查看插件版本、配置摘要、缓存情况与 WHAT 检索模式诊断 | 文本状态报告 |

### 核心特性

- **双攻略源自由切换**：支持 `gamekee`（默认，六大属性页随图附队伍码）、`bili`（B 站 `@铃儿的猫猫球` 一图流）或 `all` 双源同查，WebUI 修改后即刻生效。`bili` / `all` 下，`/st_update` 和定时检查都会增量发现新攻略；不向群主动发图，用户查询时才下载。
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
优叶Q/R、E和平A10级倍率       → 查询优叶绝招、主控技/援护技双槽与普攻 Lv.10 倍率
《浮光掠影》三音30级协奏几档  → 按结构化音符门槛判定 Lv.2《碧海回音》与《白沙映日》
薇洛的专武主位、协奏和辅位    → 经卡池表二跳至《浮光掠影》并分轴列出 Lv.1 / Lv.0 默认效果
乙叶的心钥和心链有什么区别    → 区分重复抽卡心钥（726575）与桃信式心链 / HeartLibrary（702541）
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

下列配置节按 WebUI 的显示顺序排列；`[plugin]` 是宿主基础配置，其中版本号不在可视化表单中编辑。

```toml
[plugin]
enabled = true
config_version = "1.6.3"

[access_control]
mode = "off"          # 可选: "off" / "whitelist" / "blacklist"
whitelist = []
blacklist = []

[[overrides.aliases]]    # 中文别名映射，可配置多组
alias = "春科"
official = "科洛妮丝（新春）"

[[overrides.aliases]]
alias = "土"
official = "地"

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
reply_mode = "both"      # 可选: "planner" / "both" / "direct"
stale_warn_hours = 168   # 资料库超过该小时数后仅在答复中提示「资料可能过时」
embedding_enabled = true # 是否启用向量混合检索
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
2. 由操作员在 QQ 中发送 `/st_update`，在同一轮同步完成 **xtlrwiki 快照采集（仅旅人 `ns3000` + 道具 `ns3004` 两族）** 与 **GameKee 资料抓取（含秘纹独占数据）** 并建库。
3. 建库完成后即可自然语言提问。后续仅在执行 `/st_update` 时更新，更新失败会自动保留上一版可用库。

> **双源范围、向量发布与升级兼容说明**：
> - **双源分工（策略 `gk-sigil_xw-3000-3004/v1`）**：秘纹资料、主/协/辅三轴效果、音符门槛与面板**仅由 GameKee 提供**；`xtlrwiki` 生产快照仅采集与入库 **旅人（`ns3000`）+ 道具（`ns3004`）** 两族（历史 `ns3002` 不再进入生产采集、合库或检索卡片，也不会自动删除用户既有历史目录）。
> - **向量发布阻断与分批缓存语义**：`embedding_enabled = true` 且依赖/能力已启用时，Stage B 按 batch 返回顺序依赖宿主 SDK 顺序契约（批内每条结果需带一致模型名、维度与有限非零模长）后以事务写入 `embed_cache.sqlite3`（`max_concurrent` 与 `batch_size` 独立），发布前由同步工作线程执行 `validate_staging_faiss` 校验索引 `id_map` 与维度；若探针、批请求、模型指纹或 FAISS 校验失败，本代将停在向量阶段并阻断发布（保留旧代继续服务，取消时亦须等同步线程收尾再释放写租约）。仅当显式设置 `embedding_enabled = false` 或明确缺少 `numpy`/`faiss-cpu`/宿主 `llm.embed` 时，才以合法的 `lexical_only` 模式运行（可在 `/st_status` 查看 `mode`、`degraded_reason` 与 `source_policy`）。
> - **v1 / v2 / dev v3 升级兼容与拒绝口径**：从 `1.6.0`（**正式 `v2`**）升级后，重建前仍延续旧字段只读兼容；**正式 `v1` 旧库**会返回 `schema_upgrade` 并提示操作员执行 `/st_update` 重建；**无 `source_policy` 或含旧策略的实验 `dev v3` 库**会返回 `source_policy_mismatch` 并提示人工移开后重建，不会被静默打开或自动删除。

### 回复模式与查询边界

- **`planner`**：向 Planner 返回完整证据，由宿主走正常回复流程；插件不向回复器另行注入证据。
- **`both`（默认）**：Planner 收到证据正文和一次性引用；Planner 发起回复时带上有效引用，插件把同一份正文交给回复器。若宿主开启「超长工具结果整理」，Planner 最终看到的可能是宿主整理过的文本；引用未转交或失效时不会自动补发。旧配置的 `replyer` 在重载插件后自动转为 `both`，无需重建资料库。
- **`direct`**：插件把证据与出处直接合并转发，不经模型改写；长文按顺序拆分，全部确认送达后才结束本轮，不自动重发失败的包。
- **消息边界与外部调用**：WHAT 在任何情况下都不会发送图片、附带队伍码或回显问句原文与调试信息（提示：若开启 `embedding_enabled`，向量检索仍会调用宿主配置的 `llm.embed` 模型）。
- **不查实时排名与养成耗材**：询问「多少分进榜」会引导使用榜单功能；具体养成材料数量不入库，泛问材料只引导查看 GameKee 总表，而具名道具（如「后台旧帽」「罐装干劲汽水」）会直查 `item.desc` / `item.literary`，不被泛材料表截胡。
- **心钥 vs 心链（机制规则为产品确认 `product_confirmed`）**：
  - **心钥**：抽卡抽到重复旅人时获得的道具，用于解锁该旅人天赋（与外游「命座」「星魂」类比），送礼不会获得心钥，未标注单次重复获得把数或解锁消耗数量；心钥文本与道具风味同文时通用池去重并保留 `xtlrwiki` 与 GameKee `726575` 双出处。
  - **心链与约会边界**：心链是游戏内「桃信」式角色对话互动、送礼与邀约系统；`HeartLibrary`（`702541`）仅用于第三方对话档案查阅与导出，不能替代游戏内送礼、邀约或好感互动操作。含糊询问「约会/邀约剧情去哪看、属于心链还是限时活动」时会澄清范围并说明过期/限时邀约剧情正文不收录；具名秘纹《甜蜜邀约》（`713178`）不会被「邀约/约会」误截；仅问「XX 角色/旅人的约会事件选什么」不触发工具检索，直接回复「约会选项已经可以直接看到选什么」。
- **潜能与天赋边界**：潜能与天赋（星魂/命座）为两套独立系统。按序号询问潜能时会标明「按图鉴收录顺序，不承诺游戏内 UI 顺序」，无可靠顺序时拒绝猜测；指定 `N 星魂 / N 命` 仅返回对应第 `N` 天赋，不泄露其余天赋。
- **黑话术语、面板与专武二跳**：
  - 精确映射：`大招 / Q / R → 绝招`、`E / 战技 → 主控技 / 援护技`（分槽作答、不合并倍率）、`平A → 普攻`、`命座 / 星魂 → 天赋`、`原石 → 星之砂`、`体力 / 理智 → 干劲`（保护 `体力之音` 等音符跨度不被误替换）、`前台 / 后台 → 主控 / 援护`（保护 `后台旧帽` 等具名道具跨度）；ASCII 按键仅按独立词界匹配，不误伤拉丁人名/编号。
  - 类比隔离：`圣遗物 → 纹章` 仅作概念类比，不映射为秘纹结构字段。
  - 面板与专武：秘纹面板支持 `攻击` 与 `普攻伤害 / 技能伤害 / 绝招伤害` 独立查询；问「专武 / 卡池配套秘纹」先查 `712509`《角色卡池一览》，再按 `sigil_cid` 严格二跳至 GameKee 秘纹词条（裸名「薇洛」在专武/面板意图转向 `薇洛(盛夏)` `713800`，立绘/剧情保持 NPC `715279`）；裸称「尘沙」并列原版与 `尘沙(源初)`，显式形态/「艾琳娜」只答该形态，默认「魔王」指向 `魔王(女)`（`715262`）。
- **礼物喜好**：按游戏道具 ID 关联，支持偏好列表、反向适用角色与默契点数多意图共存；问喜欢什么礼物时直接给出具体礼物名称（不答类别）；未标注偏好时仅说明「未标注」，不说「不能送」；点数仅来自道具说明原文，不据此猜测偏好倍率。

### 未指定等级时的默认查询档位

当问题中未指定等级时按以下默认档位作答；指定了具体等级则按指定档位查询（若图鉴未收录该档位则如实告知，绝不换邻档插值）：

| 查询内容 | 默认档位 | 备注 |
|---|---|---|
| 旅人面板 / 秘纹面板 | `Lv.90` | 秘纹含攻击/生命及 `普攻/技能/绝招伤害` |
| 旅人能力（普攻 / 主技 / 援护 / 绝招） | `Lv.10` | 11–13 级需纹章且 wiki 无原文，答复未收录；战技/`E` 分主控/援护两槽 |
| 核心潜能（有分级） | `Lv.10` | 若条目最高仅到 9 级则取 `Lv.9` 并标注 |
| 核心潜能（无分级） | 固定描述 | 不标等级 |
| 稀有 / 普通潜能 | `Lv.6` | 按图鉴顺序定位时显式注明非 UI 承诺 |
| 秘纹主位效果 | `Lv.1` | 仅取 GameKee；提问「满叠」取最高档 `Lv.6` |
| 秘纹协奏效果 | `Lv.1` 概览 | 附完整音符门槛；未报齐音符时不判定为「已激活」，提问「满叠」取 `Lv.5` |
| 秘纹辅位效果 | `Lv.0` | 支持指定 `0–8` 级或「满叠」，返回音符枚数与单枚效果 |
| 天赋 / 道具 / 礼物 | 无等级 | 指定 `N 星魂 / N 命` 仅返回第 `N` 天赋 |

---

## 常见问题与已知限制

**Q：为什么启用了 MaiBot 的 Focus 模式后，自然语言问攻略、查榜或查资料都没反应？**
> 在 Focus 模式下，planner 请求不携带具体会话身份，插件无法判断平台与黑白名单权限，因此不会向模型暴露任何工具。此时仍可使用 `/st_bb`、`/st_fe`、`/st_update`、`/st_status` 等斜杠命令；普通群聊与私聊则完全不受影响。

**Q：同一轮对话里为什么通常不会既发攻略图又查文字资料？**
> 插件工具描述中已引导模型在同一轮内择一调用（询问一图流或队伍码时优先使用 `stellasora_how`），且 `stellasora_what` 本身绝不会发送图片或队伍编成码。

**Q：缺少向量库依赖或启用嵌入时调用失败，或者开启 `bili` 源时缺少 WebP 支持会怎样？**
> 本插件遵循「失败即暴露」原则：缺少 `numpy`/`faiss-cpu`、宿主未挂载 `llm.embed` 或配置 `embedding_enabled = false` 时，WHAT 会以合法的 `lexical_only` 模式运行并在 `/st_status` 写明原因；若 `embedding_enabled = true` 且依赖就绪但实际向量生成/校验失败，建库期会停在向量阶段阻断发布（保留旧代），查询期则显式回退纯词面检索。`bili` 源若遇依赖缺失或动态未收录，会直接向用户给出对应提示，不会静默发原图或偷偷替换为 GameKee 来源。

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

### 常用维护脚本与手动回退

以下命令请在插件根目录（`plugins/ggsfly_stellasora-plugin`）下执行：

```bash
# 离线重建 WHAT 双源资料库（全局选项须写在 build 之前，--build-dir 需指向新目录）
python -B tools/what_offline.py --snapshot "<GameKee快照>" --wiki-snapshot "<xtlrwiki快照>" --build-dir "<新目录>" build

# 1.6.1 只读判题重放（mode=ro 打开库，支持 --round 1 与 --round 2，校验状态/主体/数字/出处/禁项，失败返回非零码）
python -B tools/what_replay_161.py --db "<资料库.sqlite3>" --cases "<题库.json>" --round 1
python -B tools/what_replay_161.py --db "<资料库.sqlite3>" --cases "<题库.json>" --round 2

# B 站猫猫球清单核验（仅输出可粘贴候选报告，不修改 assets/bili_guides/manifest.json）
python tools/bili_update.py --ids "opus_id1,opus_id2"
python tools/bili_update.py --dry-run
```

> **操作员安全重建步骤（含旧库/三族实验快照迁移）**：
> 1. 停止 MaiBot 宿主进程，防止写入并发；
> 2. 在宿主运行日志中确认分配给本插件的数据目录（通常为 `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/`）；
> 3. 手工将 `what/` 目录完整备份并移出至未占用的备份路径（如 `what.bak.<日期>/`；切勿依赖脚本删库，也不破坏同目录下的 `gamekee/` 与 `leaderboard/`）；
> 4. 升级至 `1.6.1` 插件代码后重启宿主，核对 `[what] enabled = true` 及宿主 `permission` 操作员权限；
> 5. 由操作员执行 `/st_update`，通过日志、`what/current.json`（确认指向新 `kb-*.sqlite3` 且 `source_policy` 为 `gk-sigil_xw-3000-3004/v1`）及 `/st_status` 验证建库成功；
> 6. 在 QQ 中做交互验收（例如发送 1 条秘纹协奏问句 + 1 条礼物喜好/默契问句确认双源检索与出处正常）。
>
> **操作员手动回退步骤**：若升级或同步失败，请保留脱敏报错阶段与指针记录（勿覆写备份），停止 MaiBot 宿主进程后，将与原库版本匹配的 `1.6.0` 插件代码与对应的 `what/` 备份目录一并恢复再重启宿主，并用 `/st_status` 确认版本与库代一致（严禁将 `1.6.0` 代码或指针直接指向不匹配的 `1.6.1` / dev 库）。

### 猫猫球新攻略如何收录

- 仅 `bili` / `all` 模式启用。插件启动后约 60 秒首次检查，之后每 24 小时检查一次；也可由操作员用 `/st_update` 立即检查。手动与定时同时触发时共用同一次扫描。HOW 查询命中前不扫描 B 站；扫描失败不安排额外重试。
- 只扫描固定作者的新增动态，核验详情作者、标题中的完整旅人名和图片。旅人身份由 GameKee 或 xtlrwiki 图鉴确认，不依赖 WHAT 建库；只有 GameKee 确认时可以按姓名查，不猜该旅人的属性。暂未确认的旅人留待下一次正常同步复核。
- 新攻略和扫描锚点保存到 `<data_dir>/bili_guides/discovery.json`，不会改插件内置清单。有新增时 `/st_update` 报条数；没有新增不额外发提示，失败保留旧清单并报告。遇到超出常规翻页预算或持续不可读的详情，应查看运行日志，不手工跳过锚点。

### 运行测试

以下命令同样在插件根目录（`plugins/ggsfly_stellasora-plugin`）下执行（Windows 下可用宿主虚拟环境 Python，如 `F:/MaiBot/.venv/Scripts/python.exe`）：

```bash
# 运行全部单测、集成测试与 1.6.1 第一轮 / 第二轮专题验收
python -X utf8 -B -m pytest -p no:cacheprovider -q

# 单独运行插件集成（含向量发布、/st_update、/st_status、取消与租约）
python -X utf8 -B tests/test_all.py

# 定向运行 WHAT 端到端、组合问法和发布闸门测试
python -X utf8 -B -m pytest -p no:cacheprovider -v tests/test_what.py -k 'e2e or clauses or staging'

# 按节快速回归（可用节：A B G I J K R S E T U V W）
python -X utf8 -B tests/test_all.py G S E U V W

# 单独运行 WHAT 内核与 Wiki 采集/解析/合库/查询测试
python -X utf8 -B tests/test_what.py
```

- `tests/test_what.py` 集中覆盖 WHAT 内核、来源策略、FTS 数据一致性、分批向量缓存、组合问句及 Q01–Q27 合成端到端回归。
- `tests/test_all.py` 覆盖插件接线、刷新与状态回执、向量流水线、取消及写租约。
> - 依赖本地离线研究快照（`.zcode/what-research/20261125-full/` 与 `.zcode/what-research/20261125-offline-eval/gold.json`）的全量真实语料回归用例，在干净仓库中缺少该快照时会自动跳过（`SKIP`），其余测试均正常执行。

---

## 开源协议与数据来源

- 开源协议：[GPL-3.0-or-later](https://github.com/ggsfly/stellasora-plugin/blob/main/LICENSE)
- 攻略图版权：[@星塔攻略组（GameKee）](https://www.gamekee.com/stellasora) · [@铃儿的猫猫球（B 站）](https://www.bilibili.com/)
- 数据来源：[GameKee 星塔旅人 wiki](https://www.gamekee.com/stellasora) · [星塔旅人 WIKI（xtlrwiki）](https://www.xtlrwiki.cc/) · `ssleaderboard`
