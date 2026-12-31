# 开奖仓库维护说明

README 面向外部使用者，只介绍 GitHub 镜像；项目自用云服务不作为公共 API。源码和维护文档仍公开，减少 README 展示不是访问控制，实际保护靠读取密钥、数据库权限和网关限流。

## 数据链路与责任文件

| 环节 | 维护位置 | 约束 |
| --- | --- | --- |
| 抓取和补抓 | `cloudbase/src/handler.mjs`、`repository.mjs`、`config/lotteries.json` | 已完整彩种跳过；自动调用共享预算；号码和奖级都完整才结束补抓 |
| 自用 API | `cloudbase/src/api-handler.mjs`、`api-access.mjs` | GET/HEAD 先验证读取密钥，再访问数据库；不返回或记录密钥 |
| 开奖推送 | `cloudbase/src/draw-push.mjs`、`apns.mjs` | 号码落库后给所有开启通知的设备推送，已被 APNs 接受的设备不重发；通知带开奖号码和奖级金额，中没中由手机本机核对；**云端不存任何票据**；失败只记进 `results[].notification`，不得让抓取失败 |
| 网关限流 | `config/lottery-gateway-access.json` | 仅 `/lottery`：每 IP 10 QPS，总计 100 QPS；不影响同环境其他项目 |
| 数据库权限 | `cloudbase/migrations` | 匿名/普通认证角色不直接读取开奖表；保留服务角色；新增版本迁移，不重放历史迁移 |
| GitHub 同步 | `.github/workflows/update-lottery-data.yml` | 北京时间 08:14 补前一天未完成数据、导出、生成日历、提交镜像；排队会延迟 |
| 年度日历 | `scripts/build_draw_calendar.py`、`config/closures.json` | 春节/国庆休市由生成端体现；客户端不能按星期补猜 |
| 旧版 App 别名 | `scripts/sync_legacy_mirror.py` | 保留 `/public_data/v2/v2/...`；从规范目录同步，禁止递归复制别名 |

## 密钥、修改与发布

- `LOTTERY_READ_API_KEY` 在本仓库和 `lottery-ios` 分别存为 Actions Repository Secret，值相同；32–128 位英文字母、数字、`_`、`-`，建议 64 位随机十六进制。它不是云管理凭据 `CLOUDBASE_API_KEY` 或上游 `JISU_APPKEY`。
- App 构建、服务端校验及验收脚本统一去除 Secret 首尾空白，兼容复制带换行；内部空白/其他非法字符仍拒绝。不得对请求头随意宽松转换。
- 禁止将真实密钥写入源码、工作流参数、测试 fixture、日志、Issue、文档。固定 App 读取密钥可能被从安装包提取，只提供基础限制。
- 改字段前读 [DATA_SCHEMA.md](DATA_SCHEMA.md)，同时核对 iOS 的 DTO/Mapper：云端与 GitHub 使用同一 V2 JSON 契约。
- CloudBase 功能先读官方 cloudbase-guidelines；部署只走 git → GitHub Actions。MCP 只用于查数据、日志和排查。
- 验证命令：`npm --prefix cloudbase ci`、`npm --prefix cloudbase test`、`python -m unittest discover -s tests`、`python scripts/validate_public_data.py`。
- 腾讯云网关会追加或替换缓存头为 `no-store, no-cache, must-revalidate, max-age=0`。验收按指令含义判断：拒绝响应必须有 `no-store`；成功响应必须有 `private` 或更严格的 `no-store`。不要求整串响应头与函数代码完全一致，也不能接受公开共享缓存。
- **Deploy CloudBase lottery functions**：部署函数 → 更新并回读限流 → 验证缺失/错误密钥 401 与正确密钥 200 → 执行本次权限迁移 → 再验收。工作流绿色不代表已部署，deploy job 可能因缺 Secret 跳过。
- 普通 push/PR 只检查。云端部署需在 main 手动运行工作流；如果手动入口不可用，可合入标题以 `deploy: lottery access protection` 开头的明确发布提交。仅这个前缀的 main push 会启用部署，不对普通文档/配置更新自动部署。合入这种发布提交之前必须确认带密钥的 TestFlight 已上传。格式失败日志不显示密钥。
- 权限迁移在隔离目录运行；该目录重新登录 API Key，先 fetch 远端已应用迁移，再 preview/up。不能把本仓库未应用的历史 SQL 一起推上去，也不能把迁移登录失败当成权限已完成。
- 首次启用/轮换密钥先构建并安装带新密钥的 App，再启用云端对应密钥。详细步骤见 [API_ACCESS_CONTROL.md](API_ACCESS_CONTROL.md)。
- 改休市配置后重新生成受影响年份日历、跑测试和结构验证、同步兼容别名；没有权威新年度安排时不假称已确认。

## 年度日历预测

- **Forecast draw calendar** 不再独立定时运行，仅作为 **Sync draw calendar to CloudBase** 的 `workflow_call` 兜底任务：当目标年份尚无正式配置，且财政部公告抓取、解析或核验失败时，才自动预测同年并只在内容变化时提交 `forecasts/YYYY.json`。若公告已核验但后续校验、提交或云端同步出错，不触发预测。
- 本地可运行 `python scripts/forecast_draw_calendar.py`（自动选下一年，一月选当年）或加 `--year 2027` 复现；指定已配置年份时仅回测。初一取自[香港天文台公历与农历对照表](https://www.hko.gov.hk/tc/gts/time/conversion.htm)。从省心日历和 Cadeno 共用的只读节假日接口取春节连休，按索引核对年度文件，跳过补班日。
- 节假日索引尚未覆盖目标年时，`weekend_estimate` 先假设除夕起休 8 天，除夕逢周一或周五时分别多接前一个周日或后一个周六。收录后切换为 `holiday_api`。源数据异常时任务失败，保留旧稿，禁止退回较早的估算。
- 预测时先把除夕纳入连休，再向前后补足 10 天，奇数多出的 1 天放在节前。国庆暂按 10 月 1–4 日预测。两阶段都标记 `verified: false`。预测任务不抓取财政部公告，不改正式配置、App 镜像或生产数据库。过往预测可留作对比，最终日期以正式配置为准。

## 年度日历发布

- 只读自检用 `python scripts/build_draw_calendar.py --check`，默认遍历全部配置年份，也可加 `--year 2027`。生成和验收默认按北京时间选取当年，线上只读工作流按目标年镜像逐条核对。
- 春节和国庆均以财政部当年公告为准。近年春节有初一前 3 天至初七、初一前 2 天至初八两种排法。国庆也有过 7 天的安排。不得把历史规律当作已确认的休市配置。每段都要记录来源、首尾日期和含首尾的天数，核实后设 `verified: true`。

1. **Sync draw calendar to CloudBase** 计划于每年 **12 月 29–31 日北京时间 17:47** 运行（2020–2027 年财政部官网均在 12 月 4–27 日发布，29 日留出 2 天余量，30–31 日顺带复查重试；排队可能延迟）。自动查询财政部综合司、财政部公告和政府信息公开栏目，12 月处理下一年，1 月手动留空触发时继续处理刚开始的当年；填写年份则只补同步仓库已有的正式日历。
2. `python scripts/mof_calendar.py` 按标题查找年度公告，核对财政部文号、目标年份、两个完整的全天区间及含首尾的天数。只在新年份写入 `config/closures.json` 和两条日历路径。未找到公告、栏目不可达、检测到调整公告、正文格式变化或多份内容冲突时立即报错；若目标年份尚无正式配置，同时输出 `fallback_year` 触发两段兜底：
   - **春节前安全期不断档（`safety_window`）**：先只把 **1 月 1 日至 1 月 15 日**（早于历史上所有可能的正月初一前休市，不依赖外部网络）写入双镜像并同步到 CloudBase `lottery_calendar`（`source = pre_spring_safety_window`），且不改动 `config/closures.json`。每日 08:14 镜像任务在 1 月 1–15 日内自动核验并保留该安全期，保障元旦至 1 月中旬开奖抓取、推送与 App 不断档；超过 1 月 15 日仍无正式配置则强制报错。**一旦正式休市写入 `config/closures.json`，安全期机制彻底失效，正式同步会无缝将安全期替换为全年日历并仅补齐 1 月 16 日及以后的云端缺期。**
   - **全年预测稿（`forecast`）**：随后调用 `forecast-draw-calendar.yml` 生成或更新 `forecasts/YYYY.json`，与正式镜像和云端保持隔离。
3. CI 运行测试并预查数据库冲突，再提交配置和两份镜像，最后只向 `lottery_calendar` 补齐缺失期次，逐条核对数据库和 App 接口。已发布日期不一致时停止，不自动替换历史期次。GitHub 提交后云端失败可在后续重试继续，也可以手动重跑。
4. 需要人工维护时按财政部公告更新配置，运行 `python scripts/build_draw_calendar.py --year 2027`（替换为目标年份）、`python scripts/sync_legacy_mirror.py` 和只读自检，提交到 main 后再按指定年份补同步。禁止整库重导历史。
5. 每日镜像任务从 CloudBase 导出日历和下一期信息。跨年时各彩种的当年历史文件从实际首期开奖后才开始生成。

## 开奖日历异常提醒

- **Calendar alerts** 监听 main 的 **Sync draw calendar to CloudBase**（包括定时和手动运行，以及失败后触发的安全期与预测子任务）。任务失败、超时或被取消时，GitHub Actions 会创建 Issue，指派并提及仓库所有者。提醒只写失败环节、运行状态和链接，不复制日志或错误原文。
- 公告抓取或核验失败会立即提醒（即使安全期同步和同年预测均成功，整体运行仍为失败，告警不会被掩盖，并会在正文中分别注明安全期日历与预测稿状态）。正式同步与指定年份的手动补同步分别跟踪，持续失败只更新已有机器人 Issue 的正文，仅在正式全年同步通过 App 接口回读后自动关单（安全期接口核对不会关单）。
- 通知渠道由 GitHub 个人设置控制。任务被禁用或根本未启动时没有完成事件，本提醒也不会运行。排查时在 Actions 查看 **Calendar alerts** 以及上游任务。

## 开奖推送

- TestFlight 走 APNs Production。将可用于 Production 的 APNs 密钥填入 Actions Secrets `APNS_PRODUCTION_KEY_ID` 和 `APNS_PRODUCTION_KEY_P8`（.p8 的单行 Base64）。现有 `APNS_KEY_ID` 和 `APNS_KEY_P8` 供 Sandbox 使用。旧版可同时用于两个环境的密钥仍兼容。Apple 返回 `BadEnvironmentKeyInToken` 时核对密钥的 APNs 环境。
- 两种环境共用 `APNS_TEAM_ID`，与 `lottery-ios` 的 `APPLE_TEAM_ID` 同值。Bundle ID 在 `cloudbaserc.json` 的 `APNS_TOPIC`。上传 TestFlight 用的 App Store Connect 密钥不能当推送密钥用。
- `push_devices` 保存令牌、环境和通知开关。旧 `lotteries` 字段只存固定的所有彩种或空列表。请求传 `enabled`，旧版带彩种列表的请求仍能开启或关闭通知。
- `draw_push_deliveries` 按期、按设备记录尝试和 APNs 接受状态。抓取和 GitHub 补抓即使跳过已完整数据，仍会补推未被 APNs 接受的通知。只补当天和前一天；短暂失败最多尝试五次。旧日志中已有成功的期次不补发。
- `POST /v2/devices` 是唯一的写接口，和读取共用 `X-Lottery-Api-Key`。
- 通知里的 `draw` 与 `/v2/draws` 的单条开奖同构；改字段要同时改 `lottery-ios` 的 `DrawPushPayload`。整条通知上限 4096 字节，奖级表放不下时整个不带。
- 开奖号码完整后，按期发给所有启用通知的设备。声明 `passive_draws` 的设备收到被动通知，`aps.mutable-content: 1` 允许 iOS 扩展在本机核对，有对应票据时升级为正常提醒。服务端只接收设备能力和开关，旧版本继续显示普通开奖通知。
- 没收到推送：先看 `lottery_ingest_runs.details.results[].notification` 的 `not_configured`、`no_pending_devices`、`push_errors` 或 `record_failures`，再查设备是否已启用及其最近错误。APNs 接受表示苹果接收请求，真机显示仍需验收。

## 排查顺序

- GitHub 数据未更新：检查 08:14 工作流和文件生成时间，镜像通常次日更新，不能代答云端实时状态。
- 401：检查两个仓库 Secret 是否一致、TF 构建是否在设置 Secret 后生成，禁止打印值。
- 503：检查函数读取密钥环境变量，缺配置时必须拒绝读取。
- 429：查 `/lottery` 限流；App 可回落 GitHub/缓存，不随意取消限制。
- 旧版兜底失败：检查镜像别名同步；新版应使用规范路径。
- 日历漏下半年：检查分页、完整性校验、年度文件；不改用星期掩盖缺数据。

技术接口细节见 [LOTTERY_API.md](LOTTERY_API.md)；访问保护和权限回退 SQL 见 [API_ACCESS_CONTROL.md](API_ACCESS_CONTROL.md)。
