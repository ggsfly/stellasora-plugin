# 更新日志

本文件记录插件的显著变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [1.6.0] - 2026-11-29

### 主要功能

- **资料查询（WHAT）**：新增默认关闭的 `stellasora_what`。开启并执行过 `/st_update` 建库后，按问题原文返回 GameKee 客观文字证据与完整出处（每行带 `gamekee.com/stellasora/<cid>.html`），不发图、不附队伍码、不停轮，交给 planner 用自然语言回复；纯感叹/抱怨直接收口为 `no_request`。
- **检索链路与嵌入开关（WHAT）**：SQLite FTS5 词面检索 + 宿主 `llm.embed` 向量召回 + FAISS 余弦混合排序（RRF 融合），外加确定性硬护栏（纯感叹、未来卡池、口头查榜、兑换码、专题、结构化字段/等级）——硬护栏命中的查询绝不触发远程 embedding；新增 `[what] embedding_enabled` 开关（`config_version 1.5.0 → 1.6.0`），支持用户自由关闭向量化。
- **状态诊断指令（`/st_status`）**：新增操作员指令 `/st_status`，不请求上游且不调用 embedding，本地汇报插件版本/配置、资料库代际、当前检索模式（混合检索或建库/运行期/配置关闭回退及原因）、攻略源索引及榜单本地缓存状态。
- **资料库更新（`/st_update`）**：按树/清单/详情/首页/`indexV2`/CDK 分阶段租约建库（`acquire_write_lease` → `prepare_staging_with_lease` → `build_faiss_for_staging` → `commit_prepared_with_lease` → `release_write_lease`），整批校验未通过则保留旧库；支持 v1→v2 迁移（v1 在线查询显式拒绝并提示重建）与指针回退；完成终报同步输出检索模式。

### 细节

- **攻略查询（HOW）**：移除对不存在的 `stop` 工具的文案指引，保留原有停轮语义（直发成功/未找到提示均以 `stop_after_execution` 结束本轮）。
- **能力声明与运行边界**：按顶层平台作用域契约对齐 SDK/Host 兼容基线，补齐 `component.enable`/`component.disable`/`llm.embed` 能力声明，`[what]` 开关可经组件能力热切换而不重启。
- **环境复用与向量降级**：直接复用 MaiBot 1.4.8+ 宿主内置环境（不额外携带 `requirements*.txt`）；缺可选 `numpy`/`faiss-cpu`（或无可用 embed 模型）时显式降级 `lexical_only` 并报告 `numpy_unavailable`/`faiss_unavailable`，词面检索与硬护栏不受影响。
- **建库取消竞态**：资料同步流水线改用 `asyncio.shield` 等待，外层取消不再把 `CancelledError` 注入正在写盘的工人；租约仅在 `acquired` 为真时由 `finally` 释放，且 acquire 后 / prepare 后各追加一次取消检查，做到取消时既不提前释放也不泄漏。
- **队伍码与泄码防护**：清洗逻辑改为 `what_rag` 的共享实现（`contains_team_code` / `url_contains_team_code` / `sanitize_content_text`），逐行丢弃含 36 位编成码（含 URL query/path 解码后）或 `队伍码：` 的行，插件侧只做转发，不再维护第二份正则与词表。
- **事件循环**：`on_load` 的建目录/读状态/捡索引快照收拢进 `_init_storage_sync()` 经 `to_thread` 执行；榜单目录改为纯路径拼接 `_lb_data_dir()`，`mkdir` 只发生在初始化与写盘线程；卸载时在线程池里清理 `what_rag`/`what_embed` 的运行时缓存。
- **单次查询开库次数**：预检与查询各自在 `to_thread` 内开关只读连接，跨 `await` 只携带 `expected_generation` 做代际校验（切代即丢弃旧代 FAISS 命中并标 `generation_switched`），语义查询路径由 3 次开库降为 2 次。
- **结构化检索输出优化（WHAT）**：修复查角色专武/秘纹或天赋效果时误附加「属于 traveler，不是秘纹」矛盾提示；补全旅人「秘纹特效」直查配套秘纹；秘纹主/辅位效果展示补齐技能名、分隔「激活条件」各音符等级并注明初始等级口径；个人档案字段读取中文标签（不再输出 `birthday`/`affiliation` 等英文键）；`资料截至` 统一转为东八区 `YYYY-MM-DD HH:MM`；确定性直查标注 `检索模式：structured` 并对单来源 URL 去重；CV 表未收录角色直接显式返回未收录，避免漏入全表片段。
- **状态诊断修复**：`/st_status` 在 GameKee 索引已加载（远程主机常态）时把索引对象传给了无参的 `gamekee.index_schema_version()`，抛 `TypeError` 导致整条命令失败；改为读取索引自身落盘的 `schema_version`，并与代码期望值分开展示——旧索引会标为「schema=N（期望 M，待重建）」。
- **测试**：`tests/test_what_runtime.py` 迁移到生产 v2 契约（`what_query.needs_semantic_search`/`query_text`、库侧租约 API、宿主环境复用与兼容范围断言、真实快照走 `what_rag._extract_fields_and_levels` + `what_query.run_query`）。

## [1.5.2] - 2026-11-23

### 细节（修复与破坏性变更）

- **修复插件市场 manifest 校验失败**：`host_application` 与 `sdk` 的 `max_version` 写成 `1.99.99` / `2.99.99`，市场校验器拒绝「第一位和第二位为 99 或 999」的上限。按官方规范改为「已测试最高主.次版本 + .99」：host `1.4.99`、sdk `2.23.99`。功能零变化。

## [1.5.1] - 2026-11-22

### 主要功能

- **猫猫球（B 站）攻略源**：新增 `[how] source` 开关（`gamekee` / `bili` / `all`）。`bili` 走 B 站 @铃儿的猫猫球 的动态一图流：按内置清单的 `opus_id` 精确取详情、解析图片直链、本地转 webp 后合并转发，节点标注来源。`all` 两源都查并按可用性合并发送。
- **攻略图 webp 转码**：B 站原图为数 MB 的 PNG，下载后按原分辨率转 webp 再发送（体积约降到 1/5）。无原图兜底：Pillow 缺失或转码失败直接报错，不静默发原图。
- **攻略图永久缓存**：键为 `opus_id`，无 TTL、无容量淘汰、卸载不清理；同一 opus 二次查询零网络。宿主 `runtime_dir` 若在临时目录，清临时/重装后自然重抓。
- **攻略来源热切换**：WebUI 保存配置即生效，无需重启。切到 `bili` 时后台 GameKee 探查停止排程；切回 `gamekee`/`all` 时恢复。`bili` 模式下 `/st_update` 仍显式探查 GameKee，但更新结束后不会把后台任务悄悄恢复。

### 细节（修复与破坏性变更）

- **新增配置，旧配置缺省保持 GameKee**：`config_version 1.4.1 → 1.4.2` 新增 `[how] source`（Runner 自动补键，缺省值 `gamekee` 即原行为）与 `[leaderboard] proxy`（缺省空串=直连）。
- **榜单"更新于"始终显示月日和时分**：图片榜 meta 的时间从"当天只写 HH:MM"改为恒为 `MM-DD HH:MM`——跨午夜后仍能看出数据是哪天抓的；刷新失败降级展示缓存数据时，显示的也是该数据的实际抓取时间。
- **新增 `[leaderboard] proxy`**：仅用于 ssleaderboard 上游拉取；留空强制直连（不读环境变量）。**原先依赖环境变量代理拉榜的实例请显式填写**——GameKee 与 B 站不受此设置影响，仍走环境变量链。
- **清单与官方角色名对齐**：`roles` 快照取 GameKee 官方旅人图鉴（pid=211502）的 42 个角色，规范名用官方半角括号写法；匹配时做全角↔半角归一，并叠清单内的 B 站译名映射。
- **清单纪律：疑似其他游戏内容不入库**：曾误收其他游戏的「一图流」动态。现由严格角色名匹配排除；维护脚本对"标题含攻略类词但不含任何官方角色名"的动态显式标注排除。
- **维护脚本 `tools/bili_update.py`**：只出候选报告，不下载图、不改清单、不自动推送。列表扫描走匿名可用的 `opus/feed/space`；边界确认不到时不推进 checkpoint。
- **网络层收敛**：新增公共 `read_http_bytes`（统一代理/状态码/长度上限/受限跳转），GameKee 与猫猫球共用；图片下载必须命中主机白名单，跳转目标同样受限。
- **修复代理环境下的 opener 构造**：`build_opener` 解析代理时用了原始参数而非解析结果，环境变量存在代理时构造出 `None` 代理串并抛 TypeError（影响全部网络路径）。
- 未收录与加载失败分流：`bili` 模式未收录提示「猫猫球暂未收录」；已收录但抓取失败提示「加载失败（不是未收录）」，不隐式回退 GameKee。

## [1.5.0] - 2026-11-22

### 主要功能

- **攻略查询迁移至 GameKee 中文源**：`stellasora_how` 重写为"一图流攻略"查询——从 GameKee 星塔旅人 wiki 的六大属性页（水/火/光/暗/风/地，@星塔攻略组）解析角色小节，返回攻略原图直发（合并转发）。结构化 API（`/v1/content/detail` + `game-alias` 头）替代 SPA 页面抓取；`content_json` 节点解析（header2 小节 → 角色小节全部图片）；支持中文别名、分篇点名（"直伤篇"）与属性泛查（"风队"）。
- **攻略查询同发队伍码**：查攻略时即发图也同时发队伍码，不作关键词区分——命中角色/属性所在页各附一个页级公共编成码文本节点（页无码则不附、不提示）。GameKee 队伍码区（header1 含"队伍码"之后）不再整段丢弃：编队名 + 下一段 36 位 ASCII 码严格匹配，格式异常或标题缺码直接报错。索引 `schema_version=2`，旧 v1 索引即使 TTL 内 fresh 也自动迁移重建（schema 升级与上游 `updated_at` 无关）。
- **榜单文字开关**：`[leaderboard] render_images`（默认 `true`）。开启出图（HTML 渲染合并转发）；关闭发纯文字榜（表头节点 + 每 25 名一节点，`render_text_board_nodes`）。数据行"分数先行"（`{分数} ｜ #{名次} {昵称}`）——QQ 纯文本非等宽字体下三列无法对齐，分数固定行首让长短昵称不影响分数位置；表头"更新于"与图片版同口径（精确到分）。开关只切输出形态，数据层与失败短文本路径不变。
- **排行榜图片化**：`/st_bb`・`/st_fe` 改为 HTML 表格经宿主浏览器渲染（`render.html2png`）出图、合并转发发送——名次不补零、分数右对齐千分位完整、长昵称截断不挤分数列（文本榜排版已被聊天侧否决）。数据层语义不变（赛季指针/BB meta 降级/FE 不猜赛季/TTL 瘦身缓存/失败降级陈旧缓存）。
- **`/st_update` 重定义**：强刷当期两榜（绕过内容 TTL、两榜独立报告）+ 探查 GameKee 攻略源更新 + 重置每日探查计时；不再 reload 插件（字典已删，数据落盘即时生效）。
- **GameKee 更新探查机制**：三时间戳（last_probe_attempt/last_verified/index_built_at）持久化 state.json；后台每 24h 探查（比对 updated_at，无变化不重建索引）；查询懒刷新（索引 TTL 默认 6h）；探查失败 30 分钟重试（不连拉不断停摆）；single-flight 并发合并（并发入口共享同一批结果，失败同样合并）。
- **攻略图片缓存**：CDN webp 转换（不缩分辨率，原图 2.1MB → 230KB），SHA-256 文件名磁盘缓存（7 天/128MiB 按最旧回收），域名白名单 + 魔数校验（HTML 拦截页明确报错）。

### 细节（修复与破坏性变更）

- **修复 MaiBot 1.4.8 下攻略工具失效**：`stellasora_how` 显式声明 `visibility="visible"` 进 planner 原生 tools 数组。宿主 1.4.x 起 planner 请求只携带 `visibility=visible` 的插件工具 schema，未声明默认 deferred（仅可经 tool_search 发现、schema 不出站）——实测 planner（Responses 协议模型）对这种仅上下文出现的工具发不出带参调用，连续空 args 触发重复调用熔断，攻略查询完全不可用。1.5.0 重写时遗漏了旧版经 deferred 链路仍可用的前提，本版恢复原生暴露；未授权会话的剔除仍由 `maisaka.planner.before_request` Hook 与执行层双闸承担，零 token 暴露口径不变。
- **攻略多图小节按相册原顺序全发**：`handle_how` 从取 `image_urls[-1]` 改为每角色一个转发节点内多 image 段（`filename` 带 `_p{n}` 后缀）。旧"末张=完整版长图"假设实测只对部分角色成立，纯多图相册取末张会丢前 N-1 张。单张下载失败只跳该图保其余，整节全败省略该节点并附"（N 张中 M 张下载失败未发送）"说明；返回摘要按实际张数计。
- **修复攻略图节点文本混入轮播提示**：`parse_content_json` 的 note 提取加图前位置闸——只取图片之前的首个非空段落。实机火页冬香、希娅、风影、花原、格芮地队·直伤篇共 5 处小节把相册后的网页提示「左右滑动可以查看下一张图！！」收成了备注；QQ 转发里相册图已逐段展示，图后段落属网页交互噪声。位置闸优于文案黑名单（不猜文案，也不误删图前真正备注，如地页优叶原文含连续码的段落）。存量已污染的 v2 索引走展示端窄兼容：发送处对整句精确匹配剔除，不 bump schema 触发全量联网重建。
- **修复 v1 索引迁移后永久缺队伍码**：`_probe_batch_execute` 的 `changed=False` 分支补 schema 条件——内存索引 `schema_version` 低于当前版本时，上游 `updated_at` 无变化也执行完整重建（复用同一发布/落盘/回滚纪律）。此前实机 v1 索引触发迁移探查 → 六页无变化 → 返回无 `team_codes` 的旧快照，导致「猫眼攻略」「冬香攻略」等火页角色虽解析出 6 套码却始终不发。
- **修复懒刷新失败重试纪律缺口**：`ensure_gamekee_index` 原先宣称 30 分钟内不重拉，实际缺门——每次查询都会再探查一次失败中的上游。现失败后（`last_failure_at` 晚于 `last_verified` 且距 30min 重试点未到）直接带旧快照返回，成功后纪律自动解除。
- **榜单图片节点只发图**：`/st_bb`・`/st_fe` 的图片榜转发节点去掉每页的 text 段。赛季标题、总人数、更新时间、页码信息本就渲染在图内（HTML 的 title/meta/footer），再挂一段文字是重复。文字榜（`render_images=false`）节点结构与未开榜 notice 文本不变。
- **榜单更新时间改精确时间**：图片榜 meta 的"更新于"从相对时间（刚刚 / N 分钟前）改为抓取时刻的精确时间（当天 `HH:MM`、跨天 `MM-DD HH:MM`，24 小时制，由缓存 `timestamp` 反推）。相对时间每分钟都在变，同一份缓存数据在 TTL 内会渲染出逐分钟不同的图；精确到分钟后，数据不变则渲染输入完全一致。
- **榜单渲染结果复用**：渲染输入（sid + 抓取时刻 + 数据指纹）命中上次渲染时直接复用分页 PNG base64，TTL 内重复查询零渲染；实例内存只留最近一次，`on_unload` 清理，渲染失败不写缓存。
- **缺参返回明确失败**：query 缺失/空白时返回 `success=False` + 可引导错误（含字段名与 JSON 示例），宿主执行结果正确记为失败，替代原仅 content 的"成功"态；不做消息原文自动提取（不滥兜底）。
- query 参数描述前置"必填，非空"。
- **排行榜图片排版收紧（实机反馈）**：视口 720→480→360px 二轮收紧（昵称列贴住分数列，消除两列间大片空白），行距 5→4px、卡片/页边距收紧、分数列 130→112px——单屏信息密度提升，页高相应变短。
- **破坏性变更：旧数据源全家下线**——移除 `stellasora_what`/`lookup_game_term` 工具、中英字典（dict/names）、stelladb infodoc、预设码表、LLM 加工直发链路、每日 17:00 定时同步及全部相关模块（service/fetcher_*/sync_data/build_dict/update_dict/dict_lookup/team_table/term_replace/text_clean/cache，由 git 历史保存）。旧 offline 数据文件原地保留不再读取。
- **破坏性变更：QQ 限定收紧**——how 工具与三命令执行层校验平台（Hook 可见性 + 执行层双闸），非 QQ 或平台未知保守拒绝且不发起网络请求。
- **破坏性变更：manifest**——version 1.5.0；host min **维持 1.3.15**、sdk min **维持 2.16.0**（全部新特性 render.html2png/send.forward/hook spec 在该版本已具备——宿主 git tag 与 SDK 官方 CHANGELOG 逐项核实，无钉死 1.4.8 的必要）；capabilities 收窄为 `send.text/send.forward/render.html2png/chat.get_all_streams`（移除 config.get/llm.generate/component.reload_plugin/send.image）。
- **配置破坏性变更**：`config_version 1.3.0 → 1.4.1`，移除整个 `[query]`（direct_send/dedup_window/answer_cache_ttl/llm_model/inject_persona），新增 `[gamekee]`（index_ttl_minutes=360、prefer_webp=true）与 `[leaderboard] render_images`；Runner 自动归一化旧配置。
- **榜单缓存路径变更**：`offline/ssleaderboard/` → `<data_dir>/leaderboard/`（满足旧 offline 不读写）；升级后首次 `/st_bb` 需联网重建，属预期。
- **修复：/st_update 在飞闸门登记时机**——提前到 await 发送进度消息之前（旧实现连发两调用可同时通过闸门双写数据）。
- **修复：Hook 反查顺带缓存平台**——session→platform 缓存供执行层校验复用（直调工具不经 Hook 时主动反查一次）。
- 测试重写：G/I/J/K/R/S/T/U/V 九节（GameKee 解析匹配、探查调度 single-flight、图片下载契约、榜单数据层/图片链路、st_update 三路独立报告）；测试持久目录与运行目录全隔离（不触真实宿主数据）；MockSend 支持 image 段断言。

## [1.4.2] - 2026-09-30

### 新功能

- **planner 工具暴露的前置过滤（Hook）**：新增 `maisaka.planner.before_request` Hook——黑白名单判定从工具 handler 内前移到 planner 工具清单层，未授权聊天的请求在发送给模型前剔除本插件全部工具定义（token 零暴露；原机制下 planner 先为工具描述付 token、调用后才收到拒绝文本，白耗约 2 个规划轮）。会话身份经 `chat.get_all_streams` 反查并缓存（每 planner 内部轮触发一次，命中缓存后零 RPC）；查询失败 fail-open 放行，漏拦由工具 handler 内 `_denied` 兜底。
- **工具 description 精简（1083/596 字 → 约 150/105 字）**：deferred 池每轮向 planner 注入"工具名： 描述全文"，长文是大头。输出约定（直发/回传说明、"调 wait"指引）整段删除——已由工具返回文本承担；"同一轮只调本组工具之一"挪入直发返回文案；传参细节挪进参数 description（不进提醒、发现后才注入）。工具定位、相互导流与关键词保留（`tool_search` 词面匹配依赖）。
- **`platforms="qq"` + `lookup_game_term` 声明 `core_tool=True`**：非 QQ 平台零注入且执行层拒绝；高频短描述的查词工具进每轮可见清单，省一次 tool_search 往返。

### 修复

- **直发后的 planner 结束指引由 wait 改为 stop**：宿主 1.3.15 planner 循环中 `wait` 语义是"等待后回来继续思考"（返回文本明确要求继续下一轮），按旧指引调 wait 的 planner 醒来后仍会对已直发的问题补 `reply`，造成"攻略/提示与人格短评并存"。现直发成功、未找到提示、去重拦截三处返回文本统一指引 `stop`（结束本轮思考、不发送回复），直发后不再有追加 reply。
- **未找到路径缺失去重**：how 未找到的直发提示不走去重守卫（检查位于短路之后），planner 同主题重试时"攻略库里没有查到相关内容"重复发送（实例故障：新角色未入库时连发两条）。现去重检查前移到短路之前、提示直发后登记去重键——窗口内同 query 重复未找到只发一条提示，第二次直接返回"已发送过，调 stop"。
- **形态后缀角色误判联合查询**：`count_character_names` 朴素子串计数把"尘沙（源初）"问句同时算作"尘沙"与"尘沙（源初）"两个角色（count=2），what 链路被联合查询保护误强制回传给 replyer（实例故障：尘沙（源初）/科洛妮丝（新春）/薇洛（盛夏）等全部资料走 reply 而非直发）。现计数改走与 `find_character_names_ordered` 同源的掩码去重叠扫描——长名保留、旧名子串剔除，同时顺带支持别名命中参与联合查询判定。

### 破坏性变更

- **host_application min_version 1.2.0 → 1.3.15**（max 放宽至 1.99.99，sdk min → 2.16.0）：Hook 注册要求宿主 hook 目录含 `maisaka.planner.before_request` spec，更旧宿主上插件会加载失败。SDK 2.16.0 的 `@Tool` 正式支持 platforms/core_tool。

### 说明

- 未授权聊天的 deferred 提醒仍会残留精简后的一行工具名（约 150 字/批）——提醒文本不经 Hook，属已知边界；模型即使通过 `tool_search` 发现也拿不到参数定义，实际无法调用。
- 体验变化：未授权聊天问攻略时，planner 不再调用本插件工具（原先会收到"当前聊天不在允许范围内"），改为普通对话回复。
- manifest capabilities 新增 `chat.get_all_streams`。

## [1.4.1] - 2026-09-30

### 新功能

- **`/st_update` 全权化：字典重建并入 + 完成后插件自动重载**。修复"更新后新角色必须重启 MaiBot 才生效"：运行中进程的中英字典是进程内单例（只解析一次），`update_dictionary.bat` 重建 dict.json 后旧进程永远读旧字典，新角色在"名字→角色ID"一步就被挡住（离线数据本身一直是即时生效的）。现在操作员发 `/st_update` 即一条命令完成全部：字典重建（本地 ss-data 克隆优先，否则 GitHub remote）→ 离线数据全量同步 → 表/成品缓存失效接线 → **插件自 reload**（`ctx.component.reload_plugin`，宿主 purge 插件模块重 import，新字典即时捡新），不再需要重启 MaiBot。
- **在飞闸门**：更新全程转后台执行（handler 秒回，规避宿主组件 RPC 超时），执行中重复触发 `/st_update` 被拒（"已有更新任务进行中"）；进度与结果消息发到触发流（含字典新增词条数、失败截断原因、重载未生效时提示重启 MaiBot）。
- **字典落盘原子化**：`write_json` 改临时文件+replace——运行中进程的并发查询不会在重建窗口读到半截 dict.json。
- 每日 17:00 定时同步保持离线数据（不含字典、不触发重载）；新角色入库仍需一次 `/st_update`。

### 破坏性变更

- **移除 `update_dictionary.bat`**：其全部职责（字典优先路径重建、离线全量同步）已由 `/st_update` 承接。命令行方式（`tools/update_dict.py` / `tools/sync_data.py`）保留可用，但经命令行重建的字典需重启 MaiBot 才生效（自动重载仅 `/st_update` 触发）。
- `_manifest.json` capabilities 新增 `component.reload_plugin`（宿主强制鉴权声明）。

## [1.4.0] - 2026-09-25

### 变更

- **排行榜 `/st_bb`・`/st_fe` 改为合并转发发送**：渲染层（`query_lb_board`/`_lb_render_mode`）改为返回 `(nodes, notice)` 结构——单行提示（当期未开榜/指针缺失/拉取失败/国服空/参数错误）仍走纯文本，榜单走 `ctx.send.forward` 合并转发卡：表头节点（赛季 + 实际上榜条数 + 总人数 + 数据年龄）+ 每 25 名一个节点，长榜单收进转发卡不刷群聊屏幕。发送失败（forward 返回 False）记日志并返回失败摘要，不回退文本。
- **how 链路直发改为合并转发（整卡单节点）**：`_direct_send` 新增 `use_forward` 参数并抽出的统一发送出口 `_send_direct_answer`——how 成品以单节点合并转发卡送达（`processed_plain_text` 传前 120 字摘要供消息历史展示），what 链路维持普通文本；未找到提示与 `/st_update` 进度提示仍为单行文本。forward 返回 False 时维持既有失败语义（不写成品缓存、不登记去重），无文本兜底。

### 修复

- **`_manifest.json` 补声明 `send.forward` 能力**：宿主对插件能力按 manifest 强制鉴权，漏声明时 `send.forward` 调用会被拒绝——本次随功能一并声明。

### 测试

- `test_all.py` 精简与适配（245 项断言）：MockSend 拆分 `sent`/`forwarded` 双通道（防"该转发却发文本"回归掩盖）；R 节改断言 `(nodes, notice)` 与新表头格式；S 节桩改返回节点数组、断言 forward 通道，拒绝路径增补双通道不发送校验；新增 G1b 转发卡单节点结构断言。精简重复用例：删 G29/G30（与 K20/L11 完全重复）、G22/G27（LLM 降级与 G5/G4 同质），未找到提示三处断言（G9c/G9d/P4d）保留 text 断言；原 C 节并入 D（中文归一化主题）、原 Q 节挂 N 节末尾，调度表与模块 docstring 同步。

## [1.3.0] - 2026-09-25

### 新功能

- **排行榜命令 `/st_bb`・`/st_fe`**：分别查询当期联合讨伐（Boss Blitz）/ 终焉绝响（Finale Echoing）赛季排行榜**国服 Top100**，纯文本回复、无 LLM 参与。两榜独立成命令，避免单条消息过长；面向所有人可用，插件黑白名单（`access_control`）作为聊天范围约束照常生效。
- **当期赛季指针跟随**：每次触发强刷 `season.json` 定位当期 `FE_SEASON`/`BB_SEASON`，不写死赛季号，赛季轮换自动跟随；终焉绝响赛季初上游未发布榜单时输出"当期未开榜"提示。
- **拉取后就地瘦身落盘**：上游赛季文件为 20MB 级单体 JSON（95% 体积为潜能/道具明细），仅在拉取时提取各服玩家榜 Top 列表（排名/UID/昵称/分数），瘦身结果（<200KB）持久化到 `offline/ssleaderboard/{sid}_top.json`，原始大文件不落盘。
- **TTL 缓存**：瘦身缓存有效期可配（`[leaderboard] ttl_minutes`，默认 10 分钟），有效期内重复触发零网络；拉取失败时降级展示本地缓存并以"更新于"标注数据年龄。

### 修复

- **`/st_bb`・`/st_fe` 白名单模式全拒**：命令 handler 调共用体时未透传 kwargs，`_denied` 拿到空身份（group_id/user_id 皆空），白名单模式下对任何聊天一律拒绝（mode=off 因短路放行不受影响）。现 kwargs 完整透传，鉴权按聊天身份正常工作。
- **排行榜命令结果不发送**：宿主对命令返回值只记日志、不自动发送（`/st_update` 同款 self-send 约定），原实现把榜单全文放在返回值里导致聊天无输出。现榜单文本经 `ctx.send.text` 主动送达命令流，返回值改为执行摘要；发送失败返回失败摘要。新增 S 节回归覆盖 kwargs 透传与 self-send 契约。
- **N 节测试对上游锚点改名崩溃**：上游把 `Freesia (Main Skill)` 队伍锚点改名为 `Freesia (Main Skill) WIP`，N19 对 `extract_block_by_name` 返回的 `None` 直接下标导致 traceback 中断整个测试节。现 N17–N19 取块均加 None 守卫（上游漂移时报 FAIL 而非崩溃，后续节可继续执行），Freesia 主技能队按锚点前缀解析（兼容 WIP 后缀变化）。
- **aqua 误标补丁层经复验保留**：上游 9 月下旬曾自改 Teresa→Freesia 误标后又回退（线上状态反复横跳），`_INFODOC_FIXES` 补丁层继续保留——无论上游处于哪一状态，每次同步落盘前自动修正保证本地数据恒正确；N16/N16b 补丁单测与 N16c 存量断言相应保留。

### 说明

- 排行榜查询不暴露给 planner（无 @Tool、不进 what/how 路由词表），仅 `/st_bb`・`/st_fe` 斜杠命令可用；数据仅在用户触发时拉取，不进每日 17:00 定时同步与 `/st_update`。

## [1.2.1] - 2026-09-15

### 权限收紧

- **`/st_update` 升级为操作员级别命令**：`@Command` 声明 `permission="operator"`，由宿主（MaiBot 1.2.0+）统一鉴权。未在宿主 `bot_config.toml` 的 `[plugin].permission` 操作员列表（或命令级放行规则）中的用户无法触发全量同步落盘；插件内黑白名单仍作为聊天范围约束叠加生效。

### 数据目录迁移（宿主授权目录）

- **运行时数据彻底迁出插件源码目录**：字典（dict/names）、离线攻略 `offline/`、更新报告全部写入宿主分配的 `<MaiBot>/data/plugins/ggsfly.stellasora-plugin/`，网络缓存与直发成品缓存写入 `<MaiBot>/temp/plugins/ggsfly.stellasora-plugin/`，插件安装目录不再产生任何持久化写入，避免插件更新时的 git/权限冲突。
- **删除插件源码内 `data/` 目录**；`overrides.json` 移至插件根目录，所有读取统一指向根目录与宿主目录，**不做任何旧路径回退**。
- `tools/sync_data.py` / `tools/update_dict.py` / `tools/build_dict.py` 默认输出与 `update_dictionary.bat` 全部对齐宿主持久目录。
- **依赖版本声明**：`sdk.min_version` 保持 `2.8.1`；`host_application.min_version` 提高至 `1.2.0`（操作员命令统一鉴权自此版本支持）。

> 版本跨度为 1.1.0 → 1.2.0：本次将原 1.1.x 开发分支的全部变更合并为 1.2.0 发布。

### 主要功能

- **数据源迁移至 ss-data**：字典与游戏数据集构建源从原解包仓库切换至 [`AutumnVN/ss-data`](https://github.com/AutumnVN/ss-data)；重建字典 4.8 万余条，角色中文名完整保留。
- **stellasora_what 资料能力扩展**：新增秘纹资料与列表（主调/强音）、卡池资讯（起止时间）、首领怪物机制与弱点、当期联合讨伐首领、巅峰秀场（duel）首领查询。
- **模块化选段查询**：按用户问题意图只向 LLM 提供相关模块——角色七模块（常驻卡/面板与升级材料/技能/潜能/天赋/礼物/约会）、秘纹三模块（常驻卡/面板/旋律）、怪物三模块（概览/数值/机制）；无模块词时仅回常驻卡（概览优先），资料整段输出不截断。
- **官方中文输出**：角色与装备描述全面采用官方中文字段（`descCN`/`nameCN`），新增 `strip_game_markup` 清洗 `<color>`、`&Param...` 等游戏富文本标签。
- **热门队伍优先级与纯属性泛查**：`team_priorities` 标记热门队伍（热门全出、不足 3 组按表序补齐，问句含「全部/所有/完整/详细」时展示全量）；问句含「元素词 + 队/系/属性」（如「风队」）时返回该元素全量候选并应用同一规则。
- **what/how 提示词分治**：how 用 `docs/prompts_how.md`（内联游戏机制知识），what 用 `docs/prompts_what.md`（模块化材料说明与输出规则）。

### 细节与修复

- **参数占位符回填**：技能/潜能/天赋（`&ParamN&`）与秘纹（`{N}`）按 stelladb 站点默认滑块档位回填技能倍率、持续时间、叠加层数与技能名引用；剥离数据源的参数审计尾注；补齐属性名中文。
- **面板等级上限修正**：旅人与秘纹均正确显示 90 级满级面板（原显示 91 级 / 98 级）。
- **概念词实体优先**：「角色的秘纹」等混合查询正确解析为具名实体（原会返回与角色无关的秘纹列表）；纯概念词仍走概念页。
- **联合讨伐按模块选段**：弱点/属性类问句只输出概览行，命中机制词才附机制明细。
- **材料类问题**：`details` 模块补「突破」「素材」触发词；提示词要求材料按满级累计总量回答。
- **获取途径中文化**：修复 `Recruit` 译名带空格瑕疵，补齐 `BP/AFE/CS/SS` 等缩写与未覆盖枚举的中文。
- **工具描述与提示词职责划分**：工具 `description`（planner 系统提示）承担「是否调用」判定并标注调用边界；提示词仅承担输出表达约束。
- **duel boss 同名变体识别**：巅峰秀场首领与旅人同名（如「猫眼？？？」），按赛季前缀剥离后内层名反查中文收录名，头部显示官方中文名。
- **全链路移除文本截断**：what 与 how 路径删除全部截断逻辑，配置项 `default_max_length` 一并移除；资料整段输出，长度控制交由提示词与模块选段。
- **排行榜查询删除**：移除 leaderboard 意图路由与渲染，保留赛季数据抓取供当期讨伐定位。
- **离线同步扩展**：`sync_data.py --all` 覆盖 ss-data 数据集（character/disc/gacha/raid/blitz/duel）与榜单数据（meta/blitz_season），每日 17:00 与 `/st_update` 一并更新。
- **预设码解析修正**：补齐字符集（找回丢失码）、嵌套子标题不再覆盖主标题、新增 `team_overrides` 人工修正层。
- **描述字段按需输出**：how 回答中角色「描述」仅在问句含「完整/详细」时输出。
- **未找到直发提示**：how 未命中时直发模式直接发送提示文本，不再回传 planner 组织否定回复。
- **共享服务预热**：插件加载后后台预热字典/替换引擎/队伍表，消除首次查询冷启动。
- **缓存过期即驱逐**：过期条目即时清理，内存条目加 128 条硬上界。
- **答案指纹修复**：直发缓存的配置指纹正确纳入别名变更，别名修改后旧答案自动失效。
- **配置精简**：移除 `inject_knowledge`、`default_max_length` 等失效配置项。
- **代码与测试**：清理死代码、合并重复渲染逻辑、补齐类型标注；回归测试扩至 A–P 共 16 节数百项断言。

## [1.1.0] - 2026-09-07

### 主要功能

- **本地离线架构与自动更新**：支持全量离线运行（`data/offline/`），解除对外部网络的实时依赖；支持每日 17:00 定时静默更新与群聊 `/st_update` 管理员手动同步。
- **统一队伍-槽位表驱动攻略查询**：重构配队检索体系（`team_table.json`），基于成员交集精准定位配队与攻略区块，大幅降低上下文 Token 消耗。
- **智能排版与详略展示**：同区块队伍自动按编号合并并以并集列出队友（避免重复刷屏）；问询角色展示详细配置（技能/纹章/秘纹/手法），队友简列定位。
- **多角色联合查询与别名映射**：支持空格分隔多角色联合提问（如「小禾 格芮」），完善俗称/简称映射与跨角色识别。
- **纹章推荐精准对齐**：采用绝对列索引对齐模型，彻底修复 70/80/90 级纹章词条跨档错位与重复问题。

### 细节与修复

- **攻略文本清洗**：过滤源文本行号碎片与多余空行，同等级相同纹章词条自动合并去重。
- **容错降级机制**：LLM 处理异常时降级回传原始攻略数据，避免误报“未找到”，且异常数据不写入 24 小时成品缓存。
- **提示词规范化**：直发提示词收敛至 `docs/prompts.md` 单一事实源，规范同角色多队伍与多 build 输出。
- **工具契约修正**：`stellasora_how` 规范必须透传用户原始问句以保证问询重点角色排序准确，移除未支持的元素名查询伪指令。

## [1.0.1] - 2026-09-07

### 重构

- **移除 model_resolver 私有依赖**：LLM 调用改为 SDK 直接透传 `ctx.llm.generate(model=llm_model)`，不再依赖主程序内部类，符合插件 SDK 跨仓库边界规范
- **测试合并精简**：11 个测试文件合并为单一 `tests/test_all.py`（A-J 十节、64 项断言），共享 Mock 脚手架，支持按节运行（如 `python tests/test_all.py B G J`）

### 修复

- **移除 markdown 清洗兜底**：默认完全信任 LLM 处理结果，仅在 prompt 层保留禁止 markdown 输出的约束
- **修复群聊攻略查询回退问题**：`stellasora_how` 的 `query` 参数描述明确要求只传角色名/元素名本身、禁止附带「攻略」「配队」「秘纹」等后缀词；避免 Planner 将整句原文透传导致字典查无此词、回退到 `stellasora_what`
- **修复支援位角色名漏译**：索引页文本补过字典替换（Ann→杏子、Nazuka→夏花）
- **修复队伍槽位列错位**：索引页不再整页下发——多元素并排大表折叠空单元格后列归属丢失，导致相邻队伍的支援位成员被误配（如把风影队的成员安给猫眼）。改为：详细页队伍区块内第一个角色即主控位、后续角色均为支援位（stelladb 排版约定），不再回查索引页位置信息；问询角色不预设为主控位，支援位角色问询时自动定位其所属配队
- **修复队名角色误判为主控**：区块锚点行（队名）不再参与成员提取——队伍命名可以不等于主控角色（如暗队 Otoha (Laser)/Otoha (Weeping Sky)/Mistique (Minion) 的主控是珂赛特，火队 Snowish Laru (Cannon) 的主控是紫槿），主控以区块体内首个角色详情段为准；同角色多 build 的区块自动合并成员
- **输出手法（Rotation）按段提取**：Rotation 仅索引页提供，按队名锚点定位所在列段提取，不再整页下发；段数错位时安全省略
- **发送内容大幅精简**：角色查询资料由"索引页整页+详细页"缩减为"详细页队伍区块+槽位块+Rotation 段"（实测约 24k → 5k 字符，缩减约 80%），元素查询去掉索引页整页；清理 HTML 表格行号碎片；删除 Potentials 标签行（防 LLM 自行整理"优先潜能/可选潜能"章节）
- **config_version 变更**：旧格式直发缓存自动失效（含缺槽位块的珂赛特等旧答案）

## [1.0.0] - 2026-09-05

### 首次发布

- **3 个 LLM 工具**：`stellasora_what`（角色/技能/素材信息）、`stellasora_how`（配队/纹章/秘纹/技能优先度）、`lookup_game_term`（游戏术语中英查词）
- **直接发送模式**（默认开启）：攻略正文由插件内部 LLM 加工成中文成品后直接发送到聊天，不经 MaiBot reply 生成器，杜绝答非所问
- **官方中文输出**：内置 47,504 条全字段中英对照字典（来自游戏解包数据），技能/潜能/秘纹/素材名全部替换为官方中文译名
- **单遍交替正则替换**：基于 Trie 编译的单遍交替正则引擎，大文本术语替换一次扫描完成
- **字典单例与索引缓存**：字典单进程单次加载，小写英汉反向索引与角色名专用缓存，查词 O(1) 命中
- **异步与线程池调度**：同步网络抓取与长文本正则替换移入线程池执行，不阻塞 runner 异步事件循环
- **同流同主题去重守卫**：`dedup_window`（默认 60 秒）对同一会话流与查询词的重复直发请求短路拦截，消除双直发刷屏
- **直发成品缓存**：`answer_cache_ttl`（默认 24 小时），重复提问秒级命中本地缓存直接发送
- **游戏机制知识注入**：`docs/game_knowledge.md` 知识库按 `inject_knowledge` 开关注入直发 prompt，保证单一事实源
- **黑白名单鉴权**：白名单/黑名单模式可切换，群聊按群号、私聊按用户号判定，配置热更新
- **预设码按需查询**：仅在用户明确要求"预设码"时访问社区预设码文档
- **本地双层缓存**：攻略页 1 小时、预设码 24 小时缓存
- **人工修正层**：`data/overrides.json` 维护上游解包数据笔误修正，构建时自动应用
- **字典增量更新**：`tools/update_dict.py`（local/remote 双模式）与一键更新脚本 `update_dict.bat`
- **零第三方依赖**：全部使用 Python 标准库
