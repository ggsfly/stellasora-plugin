# 星塔旅人攻略与排行榜 (Stella Sora Guide)

[![License](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

MaiBot 的星塔旅人（Stella Sora）攻略与排行榜插件，面向 QQ 群与私聊：

- 中文提问攻略，返回 [GameKee 星塔旅人 wiki](https://www.gamekee.com/stellasora)「一图流攻略」原图（@星塔攻略组），也可选 B 站猫猫球来源；
- `/st_bb`・`/st_fe` 命令与自然语言工具 `stellasora_leaderboard` 发送当期排行榜，支持全部服务器（国服/日服/国际服/韩服/台服/全球总榜；图片或纯文字，由配置决定）；
- 开启 `stellasora_what` 后，还可按问题返回 GameKee 与星塔旅人 WIKI（xtlrwiki）的客观资料文字证据与出处——包括能力/潜能倍率、逐级面板、秘纹效果、道具、礼物喜好。

## 功能

| 入口 | 回答的问题 | 形态 |
|------|-----------|------|
| `stellasora_how` 工具 | "XX攻略 / XX怎么玩 / 风队怎么玩"——角色/属性的一图流攻略 | 攻略图直发（合并转发；来源按 `[how] source` 选 GameKee / 猫猫球 / 双源） |
| `stellasora_what` 工具（默认关闭） | "优叶90级攻击 / 晴之花特效 / 这期卡池是谁 / 兑换码 / 艾蕾扫堂突进倍率 / 乙叶喜欢什么礼物"——客观资料与战斗数值（不含实时名次） | 默认把文字证据交给回复器整理；也可配置为直接合并转发原文卡（不发图、不附队伍码） |
| `stellasora_leaderboard` 工具 | 自然语言问榜：「发一下当期联合讨伐榜」「日服终焉绝响排行榜」「BB 榜全球第几」；参数 `mode=bb`（联合讨伐）或 `fe`（终焉绝响），可选 `servers` 区服数组（可一次传多个，标准代码见[榜单指令参数](#榜单指令参数)） | 直发当期整榜（单服按上游通常 Top100，全球总榜 Top500；不足时按实际条数；合并转发，与命令共用图/文开关） |
| `/st_bb` | 当期联合讨伐（Boss Blitz）榜，可加区服参数（[榜单指令参数](#榜单指令参数)），不填默认国服 | 图片或文字榜单（合并转发） |
| `/st_fe` | 当期终焉绝响（Finale Echoing）榜，参数同 `/st_bb` | 图片或文字榜单（合并转发） |
| `/st_update`（操作员） | 强刷两榜数据 + 探查 GameKee 攻略源更新（`[what]` 开启时另起一路资料建库） | 文本报告 |
| `/st_status`（操作员） | 查看插件版本、配置、攻略/榜单缓存及 WHAT 检索模式（混合检索或降级原因） | 文本报告 |

> **已知限制：不支持 MaiBot 的 Focus 模式。** 启用 Focus 模式的群聊中，planner 请求不带会话身份，插件无法完成平台与名单判定，因此不会向 planner 暴露本插件的任何工具——攻略、资料、排行榜的**自然语言调用全部不可用**。命令（`/st_bb`、`/st_fe`、`/st_update`、`/st_status`）不经过 planner 工具清单，仍可正常使用。普通群聊与私聊不受影响，工具是否可以自然语言调用只取决于 `[what]` 等开关与黑白名单。

### 特性

| 特性 | 说明 |
|------|------|
| **GameKee 中文源** | 水/火/光/暗/风/地六大属性一图流，结构化 API 解析，不爬 SPA 页面 |
| **猫猫球 B 站源** | B 站 @铃儿的猫猫球 动态一图流，按内置清单 opus_id 精确取详情，只覆盖清单内已审核动态 |
| **攻略来源可选** | `[how] source`：`gamekee`（默认，含队伍码）/ `bili` / `all` 双源同查；WebUI 保存即热切换 |
| **原尺寸 WebP** | GameKee 走 CDN webp 转换（`prefer_webp` 可关）；猫猫球原图本地压 webp；多图按原顺序全发 |
| **队伍码随图** | GameKee 源查攻略即发图也同时发该属性页的队伍码（页级公共编成码段；页无码时静默跳过） |
| **资料文字证据（WHAT）** | 默认关闭。启用 + 操作员 `/st_update` 建库后，SQLite FTS5 词面检索 + 宿主 `llm.embed` 向量 + FAISS 混合检索，命中即返回客观事实与出处；确定性问法（纯感叹/未来卡池/口头查榜/兑换码/专题/结构化字段）不请求向量 API，向量可由 `embedding_enabled` 关闭 |
| **零外泄口径** | 资料查询不发图、不附队伍码、不回显问句原文与调试信息；含 36 位编成码或「队伍码：」的行整行丢弃 |
| **向量可选** | 缺 `numpy`/`faiss-cpu`、宿主无可用 embed 模型或配置关闭向量时，WHAT 仅用词面检索，并在回复/建库结果中报告原因（`numpy_unavailable`/`faiss_unavailable`/`embed_unavailable`/配置关闭）；确定性规则不受影响 |
| **自然语言榜单** | planner 在 QQ 用户自然语言问榜时调用 `stellasora_leaderboard`，与命令共用数据、缓存、图/文开关与合并转发；同一聊天流同一榜从确认送达起约 10 秒内短去重（命令与工具都适用，含未开榜等提示）；未确认送达的投递不计为已发送，工具会返回失败 |
| **图片榜单** | HTML 表格经宿主浏览器渲染：名次不补零、分数右对齐千分位完整、长昵称截断不挤分数列；节点只发图（标题/人数/抓取时间/页码在图内），同数据复用上次渲染结果；`render_images=false` 时按配置改发文字榜 |
| **懒刷新索引** | 内存索引 + TTL（默认 6h）懒刷新；后台每 24h 探查更新（`updated_at` 比对，无变化不重建）；`bili` 单源时后台任务不启动 |
| **攻略图永久缓存** | 猫猫球 webp 落 `runtime_dir/cache/bili_guides/<opus_id>/`，无 TTL/无淘汰，二次查询零网络 |
| **失败即暴露** | 索引不可用/图片下载失败/未收录角色均有明确用户提示，未收录与加载失败分开提示；刷新失败时只复用已发布的快照（攻略索引旧快照、资料库旧代、榜单陈旧缓存），不静默换源 |
| **权限控制** | 群聊/私聊黑白名单；仅 QQ 平台；未授权会话在 planner 请求前隐藏本轮的插件工具 schema（不向模型暴露该工具），执行层仍会再校验——这不代表整个 token 或对话历史零痕迹 |

## 安装

### 插件市场（推荐）

MaiBot WebUI → 插件市场 → 搜索"星塔旅人" → 安装

### 手动安装

```bash
cd MaiBot/plugins
git clone https://github.com/ggsfly/stellasora-plugin.git ggsfly_stellasora-plugin
```

重启 MaiBot 后插件自动加载。**无需数据初始化**——攻略索引在首次查询时自动拉取，`/st_update`（操作员）可立即强刷两榜与攻略源。资料查询（`stellasora_what`）默认关闭，须先在配置里开启并由操作员执行一次 `/st_update` 建库，之后也只按这个命令更新。

### 宿主要求与依赖

- 兼容范围以 `_manifest.json` 为准：MaiBot host **1.4.4–1.4.99**、SDK **2.23.0–2.23.99**。
- 插件直接复用宿主环境，**无需额外 `pip install`**，也不随包携带 `requirements*.txt`。各包的用途与缺失时的表现：

  | 包 | 用途 | 缺失时 |
  |----|------|--------|
  | `pillow`（含 WebP） | `bili` 源把 B 站原图压成 webp | `bili` 查询明确报错，不降级发原图 |
  | `jieba` / `rapidfuzz` / `pypinyin` | WHAT 建库与检索 | 对应调用显式报错，不静默兜底 |
  | `numpy` + `faiss-cpu`（可选） | WHAT 向量检索 | WHAT 降级为词面检索并报告原因，其余功能不受影响 |

  Pillow 的 WebP 验证：`python -c "from PIL import features; print(features.check('webp'))"` 输出 True。
- 向量检索还需宿主模型配置里有可用的 embed 模型（`llm.embed`）。
- 排行榜图片渲染依赖宿主 `plugin_runtime.render`（默认开启）：宿主机需有 Chrome/Edge（自动探测）或配置 `browser_ws_endpoint`。
- manifest capabilities：`send.text` / `send.forward` / `render.html2png` / `chat.get_all_streams` / `component.enable` / `component.disable` / `llm.embed`。

## 配置

`config.toml`（WebUI 插件配置页可改，热更新生效）：

```toml
[plugin]
enabled = true
config_version = "1.6.1"

[access_control]
mode = "off"          # off / whitelist / blacklist
whitelist = []
blacklist = []

[leaderboard]
ttl_minutes = 10      # 榜单正文瘦身缓存有效期（分钟）；0=每次非去重调用都强制刷新榜单正文
render_images = true  # 命令与工具共用：true=图片榜单；false=纯文字榜单
proxy = ""            # 仅用于 ssleaderboard 上游；留空强制直连（不读环境变量）

[gamekee]
index_ttl_minutes = 360   # 攻略索引 TTL（分钟）：查询时过期先刷新
prefer_webp = true        # 攻略图 CDN webp 转换；关闭发原 PNG（约 2MB/张）

[how]
source = "gamekee"    # gamekee=GameKee（含队伍码）/ bili=猫猫球 B站 / all=双源同查

[what]
enabled = false          # 开启后 stellasora_what 才进 planner 工具清单
stale_warn_hours = 168   # 资料库超过此时长只在答复里提示「资料可能过时」，不自动更新
embedding_enabled = true # 向量嵌入开关；关闭后跳过向量化，仅用词面检索与确定性规则
reply_mode = "replyer"   # replyer：由回复器整理；direct：原文合并转发

[[overrides.aliases]]    # 中文别名 → 官方名，可重复多条
alias = "春科"
official = "科洛妮丝（新春）"

[[overrides.aliases]]
alias = "土"
official = "地"
```

`ttl_minutes` 只管榜单**正文**缓存：有效期内直读本地缓存；赛季指针通常仍会向上游查询，所以 TTL 内并非零网络。`0` 表示每次非去重调用都强制刷新榜单正文（同一聊天流同一榜从确认送达起约 10 秒内的重复调用仍会被短去重）。

### 建议配置

公开部署建议白名单模式 + 宿主 `bot_config.toml` 配置操作员：

```toml
[plugin]
permission = ["qq:你的QQ号"]  # /st_update、/st_status 仅操作员可触发
```

### 代理

榜单与攻略源的代理是**分开**的：

- `[leaderboard] proxy` 只管 ssleaderboard 上游拉取。**留空即强制直连，不读 `HTTPS_PROXY`/`HTTP_PROXY`**。原先靠环境变量代理拉榜的实例，升级后请显式填写（如 `proxy = "http://127.0.0.1:7890"`），否则会因直连失败而拉不到榜。
- GameKee 与 B 站攻略源不受该设置影响，仍按环境变量代理链（无则直连）。

### 资料查询（`stellasora_what`，默认关闭）

开启步骤：WebUI 打开 `[what] enabled`（保存即热切换组件，无需重启）→ 操作员执行一次 `/st_update` 建库。之后**只按这个命令更新**；开启开关或提问都不会自行建库。若已有可用旧库，更新失败时仍可查询旧版资料。

试问「优叶 90 级攻击」「晴之花特效是啥」「星塔旅人有什么兑换码」。用 `[what] reply_mode` 选一种回复方式：

- **`replyer`（默认）**：Planner 可见本次查询的短版预览，但只需转交一次性证据引用（主动回复时放入 `reply` 参数，被动回复时放入 Planner 最终正文）；引用有效时，插件把本次选中的完整证据与出处交给宿主回复器，由它组织并发送。不是让 Planner 摘要，也不保证模型输出逐字等于原文。若 Planner 未转交引用、引用失效或宿主未执行钩子，完整证据不会进入回复器；插件不会自动补发。
- **`direct`**：插件把本次选中的证据和出处合并转发到当前会话，确认发送后停轮。不调用生成模型整理、不注入人格；资料检索是否调用向量嵌入仍由 `embedding_enabled` 决定。

两种模式都不发图、不附队伍码。纯感叹不发送，拒答或引导不一定带出处。

- **不处理实时排名**：问「前 100 名」「多少分才能进榜」属于榜单工具的范围；WHAT 识别到这类查榜请求时只给出使用榜单入口的引导，不猜测名次或分数，也不代为查询。
- **不报具体养成消耗**：具体材料及数量不入库，泛问材料只引导用户查看 GameKee 总表；HOW 也只查攻略图与队伍码，不查具体养成消耗。
- **检索模式与降级**：状态头标明 `structured`（确定性直查）、混合检索或词面检索；向量被关闭或不可用时，回复明确标出仅词面检索及原因。
- 未建库 / 建库中 / 库损坏 / v1 代待重建（schema 升级）分别给出对应短句，绝不冒充「未收录」；
- 纯感叹、抱怨（如「翠煌之刃太难打了吧~」）直接返回 `no_request`，零开库、零发送；
- 同一轮不要同时调用 `stellasora_how` 与 `stellasora_what`；问一图流攻略/队伍码优先用 how。
- 「xx 角色/旅人的约会事件选什么」不调用查询工具，直接告知「约会选项已经可以直接看到选什么」。

**资料来源与默认等级**：资料来自 GameKee（长篇档案、立绘、中/日语音、CV）与星塔旅人 WIKI（xtlrwiki，能力/潜能倍率、逐级面板、秘纹效果、道具、礼物喜好）。同一事实两边冲突时以 wiki 为准，GameKee 被覆盖的原文保留可追溯。玩家没说等级时的默认档：

| 问什么 | 默认档 |
|---|---|
| 旅人面板 / 秘纹面板 | Lv.90 |
| 旅人能力（普/主/援/绝，也说「技能」） | Lv.10（11–13 无原文不答） |
| 核心潜能（有分级） | Lv.10；只到 9 级则取 9 并注明 |
| 核心潜能（无分级） | 直接给固定描述，不标等级 |
| 稀有 / 普通潜能 | Lv.6 |
| 秘纹主位效果 / 协奏 | 效果 Lv.1（协奏附完整音符门槛）；「满叠」才取最高档 |
| 秘纹辅位 | 不取等级，给初始音符和每个音符效果 |
| 天赋 / 道具 / 礼物 | 无等级 |

显式等级优先；点名的档位没收录时直说，不拿别的档顶替。能力 11–13 需纹章提升，wiki 无对应原文故不收录。

**礼物喜好**：直接答具体礼物名（不答类别），默契点数照道具说明。例如「送乙叶奢豪风枪加多少默契？」→「奢豪风枪能增加 2000 点默契」；也可问「乙叶喜欢什么礼物」「欢心爱烛适合送谁」。

**建库**：开启 `[what] enabled` 后仍需操作员 `/st_update` 建库，现在会在同一轮同步两源（先完成 xtlrwiki 快照采集，再拉 GameKee；同修订不重下正文）；整批校验通过才发布，失败或取消保留上一发布库。离线重建可用 `python -B tools/what_offline.py --snapshot "<GameKee快照>" --wiki-snapshot "<xtlrwiki快照>" --build-dir "<新目录>" build`（全局选项须写在 `build` 之前）；省略 `--wiki-snapshot` 只建 GameKee 单源库，`--build-dir` 下已有正式库时不覆盖、请换新目录重建。首次从旧版升级，资料库 schema v2→v3，需执行一次 `/st_update` 全量重建；重建前旧库仍可只读查询旧字段。过期邀约选项不入库。

## 榜单指令参数

`/st_bb`（联合讨伐）与 `/st_fe`（终焉绝响）参数完全相同，只在榜单不同：

```
/st_bb [区服]     当期联合讨伐（Boss Blitz）榜
/st_fe [区服]     当期终焉绝响（Finale Echoing）榜
```

`[区服]` 是可选标记，**不需要输入方括号**；整条命令只收一个区服，空缺等于国服。

| 服务器 | 标准代码 | 也可写 | 示例 |
|---|---|---|---|
| 国服（默认） | `cn` | `国服`、`國服` | `/st_bb`、`/st_bb cn` |
| 日服 | `jp` | `日服`、`日本服`、`日` | `/st_bb 日服` |
| 国际服 | `en` | `国际服`、`國際服`、`美服`、`英语服` | `/st_bb en` |
| 韩服 | `kr` | `韩服`、`韓服`、`韩国服` | `/st_fe 韩服` |
| 台服 | `tw` | `台服`、`臺服`、`港澳台服` | `/st_bb 台服` |
| 全球总榜 | `all` | `全球总榜`、`全球`、`全球榜`、`全服`、`全部` | `/st_bb 全球` |

- 代码不分大小写、全半角通用：`EN`、`ｅｎ`、`J P` 都能识别。
- 一条命令只查一个服：`/st_bb 日服 韩服` 会提示分两条发送；想一次问多个服请用自然语言（工具的 `servers` 可传多个）。
- `en` 是国际服单服榜（上游 Top100），`all` 是跨服总榜（Top500），**两者不是一回事**。
- 认不出的写法一律提示「不认识这个服务器」并列出可选值，不会退回国服；此时只发这一条参数提示，不取数、不渲染，也不发送榜单。

## 使用示例

```
艾蕾攻略                → 艾蕾一图流（gamekee: 单节点图文+水页队伍码）
                        （bili:    猫猫球艾蕾图，署名 B站@铃儿的猫猫球）
水系攻略                → 水系全部角色图（每角色一节点）+ 水页队伍码
优叶90级攻击            → 资料文字证据（需启用并建库；回复器整理或合并转发由配置决定）
发一下当期联合讨伐榜    → stellasora_leaderboard(mode=bb)：国服整榜（图或文取决于 render_images）
日服联合讨伐榜看看      → stellasora_leaderboard(mode=bb, servers=["jp"])
国服和日服的榜都发      → stellasora_leaderboard(mode=bb, servers=["cn", "jp"])：一次发两份
全球总榜前十是什么      → stellasora_leaderboard(mode=bb, servers=["all"])：跨服 Top500
终焉绝响排行榜          → stellasora_leaderboard(mode=fe)
/st_bb                  → 联合讨伐国服榜（图或文，同上）
/st_bb 日服             → 联合讨伐日服榜
/st_bb 全球             → 跨服总榜（Top500）
/st_fe 韩服             → 终焉绝响韩服榜
/st_update              → 强刷两榜 + 探查攻略源（操作员；what 开启时另起一路建库）
/st_status              → 查看插件运行状态与 WHAT 检索模式/降级诊断（操作员）
```

自然语言榜单与命令共用同一份数据、缓存与发送形态；同一聊天流同一榜从确认送达起约 10 秒内的重复调用会被合并（去重表有容量上限，是已知边界，不保证任何情况下都只发一次）。

区服代码、别名与命令限制见上文[榜单指令参数](#榜单指令参数)。自然语言工具可用 `servers` 一次问多个区服，同一请求内只解析一次赛季指针、只下载一次榜单正文。国服的图片与文字输出与加入区服支持前完全一致，其它区服在图上追加区服前缀。

攻略图与队伍码同次发送：命中角色/属性所在页有几页带队伍码就附几个文本节点，页无码时静默跳过。队伍码只属 GameKee 源；`bili` 源不发码，`all` 源两者都发。

`bili` 源的未收录与加载失败分开提示（「猫猫球暂未收录」/「加载失败」），不会悄悄换成 GameKee 的图；`all` 源在某侧失败时会照发另一侧，并在转发里标注哪一侧不可用。

## 数据目录

| 路径 | 内容 |
|---|---|
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/gamekee/` | state.json（探查时间戳）+ index.json（索引快照） |
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/leaderboard/` | 榜单瘦身缓存（meta/season/{sid}_top.json） |
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/what/` | 发布库（查询只读这里）：`current.json` 指针 + 已发布代 `kb-*.sqlite3`（及可选的向量索引 `kb-*.faiss`）+ `staging/`；从旧版升级后才会出现 `current.v1.bak.json`（内部迁移备份，不代表可回退并在线查询 v1，v1 库仍需 `/st_update` 重建） |
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/what/wiki-snapshot/` | xtlrwiki 采集快照（三族 `manifest.json` + 逐页正文与修订）：`/st_update` 只按修订更新这里，再以它整批建库，不直接改写已发布库 |
| `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/what/embed_cache.sqlite3` | 向量缓存（5 元指纹：task_name/model_name/dim/embed_epoch/preprocess_version），换模型不会误用旧向量 |
| `<MaiBot>/temp/plugins/ggsfly.stellasora-plugin/cache/gamekee_images/` | GameKee 攻略图缓存（SHA-256 文件名，7 天/128MiB 回收） |
| `<MaiBot>/temp/plugins/ggsfly.stellasora-plugin/cache/bili_guides/` | 猫猫球攻略图缓存（`<opus_id>/*.webp` + meta.json；**无 TTL/无淘汰**，卸载不清理） |

猫猫球缓存位于宿主 `runtime_dir`（常见为 `temp/plugins/...`）。清空临时目录或重装插件后缓存自然丢失，下次查询重新抓取并压缩——这是有意为之：攻略图是静态内容，长期缓存省流量，临时目录本身就不承诺持久。

攻略清单随包发放于 `assets/bili_guides/manifest.json`。新增动态需人工确认后改清单并提交，维护脚本 `tools/bili_update.py` 只出候选报告（不下载图、不改清单、不自动推送）：

```bash
python tools/bili_update.py --ids <opus_id1>,<opus_id2>   # 推荐：走详情接口核验，输出可粘贴片段
python tools/bili_update.py --dry-run                     # 尝试列表扫描（受 B 站匿名风控限制）
```

## 测试

```bash
F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B -m pytest -p no:cacheprovider tests -v     # 统一跑全量（test_all.py + test_what.py）
F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B tests/test_all.py G S E U V W            # 指定节快速回归（现有节：A B G I J K R S E T U V W）
F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B tests/test_what.py                          # 单独跑 what 内核 + Wiki 采集/解析/合库/查询/集成单测
```

> 说明：Wiki 采集、解析、合库、查询与集成用例已并入 `tests/test_what.py`（采集用例类以 `TestWikiCollect*` 命名，其余函数以 `test_wiki_*` 命名），原先的 `test_wiki_*.py` 不再单独存在；直接运行 `tests/test_what.py` 会转交 pytest 并返回其退出码。

> 说明：全量真实语料回归（`RealCorpusTests`、`GoldCorpusTests`、`RealSnapshotRagTests` 与 `W7e/W7f`）依赖本地 `.gitignore` 忽略的离线研究快照 `.zcode/what-research/20261125-full/` 与 `.zcode/what-research/20261125-offline-eval/gold.json`；在干净检出仓库中缺少该快照时，上述依赖快照的用例会自动跳过（`SKIP`），其余单测与插件接线测试仍全部执行。

## 许可

GPL-3.0-or-later。攻略图版权归 @星塔攻略组（GameKee）与 @铃儿的猫猫球（B 站）所有。
