# hires 吧帖子采集与本地检索工具 V1.1

抓取百度贴吧 hires 吧**最近 6 个月**的帖子（按发布时间/最新排序），存入本地 SQLite 数据库，
并通过一个现代化 Web 界面检索：即时搜索、多维筛选、收藏管理、一键跳转原帖。

## 快速下载

不想装 Git？直接到 [Releases](https://github.com/Zer00n/tieba-hires/releases/latest)
下载 `tieba-hires-V1.1.zip`，解压后**双击 `run.bat`** 即可（首次运行自动装依赖）。
发布包只含代码与配置模板，不含数据库、图片缓存，也不含任何大模型密钥。

### 从 V1.0 升级

1. 关闭旧版的抓取和 Web 服务窗口
2. 把旧目录里的 `hires.db`、`images/`、`llm_config.txt`（如有）**复制**到新目录，旧目录留作备份
3. 双击新目录的 `run.bat`，数据库会自动升级，收藏和已读都会保留
4. 在新目录打开命令行，依次运行一次：
   - `python crawler.py --retry-failed`：补抓 V1.0 在断网或被风控时误存成空正文的帖子
   - `python crawler.py --reclassify`：修正 V1.0 的分类误判

## 功能

### 采集（crawler.py）
- 按发布时间（"最新"）排序抓取帖子列表，自动停在 N 个月前，支持中断续抓
- 抓取每个帖子首楼正文与图片（原图链接），逐条入库；失败的帖子下次自动重试，
  非网络原因失败 3 次（多半已被删除）后跳过
- 标题自动分类：
  - 歌手类型：男歌手 / 女歌手 / 组合
  - 地区：内地 / 港澳台 / 日韩 / 欧美 / 其他
  - 词典 + 正则双层匹配，可用 Mistral API 智能补全"未知"

### Web 界面（app.py，2026 现代风格）
- **暗色主题默认**，一键切换亮色（右上角 🌙，快捷键 T），偏好本地记忆
- **即时搜索**：输入 300ms 防抖自动搜索，匹配标题+正文中的任意片段，多词 AND
- **筛选 chips**：歌手类型 / 地区 / 时间段 / 只看收藏，组合使用
- **排序**：最新发帖（默认）/ 最早发帖 / 最近回复 / 回复最多 / 艺人名称 A-Z（中文按拼音，
  未识别出艺人的排在最后）；回复数据在每次抓取时更新，导出 CSV 沿用当前排序
- **统计仪表盘**：帖子总数、收藏数、含图数、待分类数、地区分布条形图
- **卡片流**：封面图（无图自动生成渐变封面）、彩色分类徽章、两行摘要、悬浮微动效
- **详情抽屉**：点卡片右侧滑出，看全文和全部图片，按钮直达原帖
- **收藏**：卡片右上角 ★ 一键收藏
- **已读标记**：点开帖子（详情抽屉或标题跳转）即记为已读，封面右下角出现青色
  `✓ 已读` 角标、卡片整体褪色（悬浮恢复）；「✓ 只看未读」可用来清未读，统计卡显示已读数
  已读状态存在数据库 `posts.is_read`，刷新、换浏览器都保留
- **导出 CSV**：按当前筛选条件导出，Excel 直接打开
- 图片经本地代理绕过贴吧防盗链，缓存到 `images/`（只代理百度图床的图片）
- 键盘快捷键：`/` 聚焦搜索，`Esc` 关闭抽屉，`T` 切换主题

## 环境要求

- Python 3.11 及以上（Windows 安装时勾选 "Add Python to PATH"）
- 现代浏览器（Chrome / Edge / Firefox 均可）

```bat
pip install -r requirements.txt
```

## 使用步骤

### 0. 一键启动（推荐）

**双击 `run.bat`** 即可，它会：

- 自动检查 Python 和依赖（首次运行自动安装）
- 显示菜单：启动 Web 服务 / 抓取最新帖子 / 大模型智能分类 / 全自动流程
- **15 秒不操作自动启动 Web 服务**并打开浏览器
- 大模型配置：把 `llm_config.example.txt` 复制为 `llm_config.txt`，填入你的
  接口地址、Key 和模型名，菜单里的 [3] [5] 智能分类功能才会启用
- 服务在独立窗口运行，关闭该窗口即停止服务

以下为手动方式（效果相同）：

### 1. 抓取数据（首次运行约几十分钟，取决于帖子量）

```bat
python crawler.py
```

- 默认抓取 hires 吧最近 6 个月；可改：`python crawler.py --months 3`
- 中断后重新运行会**增量续抓**
- 数据保存在同目录 `hires.db`

- 每次抓完列表会自动与贴吧核对：缺几条、多几条、先后顺序是否一致。
  只想核对不想抓取时运行 `python crawler.py --check`（加 `--months 1` 更快）

### 2. 打开 Web 界面

```bat
python app.py
```

浏览器访问 <http://127.0.0.1:5000>。

### 3. （可选）大模型智能分类

支持任何 OpenAI 兼容接口（Mistral / 蚂蚁数科 DTMaaS / DeepSeek / 智谱等），用环境变量切换。

Mistral 官方：
```bat
set MISTRAL_API_KEY=你的密钥
python mistral_classify.py
```

蚂蚁数科 DTMaaS（maas.antdigital.com 控制台创建 API Key，模型名以控制台"模型广场"为准）：
```bat
set LLM_API_BASE=https://maas-api.antdigital.com/v1
set LLM_API_KEY=sk-你的key
set LLM_MODEL=模型ID
python mistral_classify.py
```

处理过的标题不会重复发送；换了模型想重跑仍为"未知"的，加 `--retry`。

### 4. （可选）扩充歌手词典后重新分类

编辑 `singers.json`，然后：

```bat
python crawler.py --reclassify
```

词典和正则优先，它们判断不了的沿用大模型给出过的结果。

## 常见问题

- **抓取被拦截/出现验证码**：运行太频繁或网络环境触发风控。等待几小时再试，或加
  `--sleep-min 5 --sleep-max 10` 放慢速度。连续失败 10 次会自动停止。
- **图片不显示**：确认运行 `app.py` 时本机能访问百度图床（代理路由会自动缓存）。
- **数据库在哪**：`hires.db` 是标准 SQLite 文件，也可用 DB Browser for SQLite 直接打开。
  备份前先停止抓取和 Web 服务，否则最新数据可能还在 `hires.db-wal` 里。
- **想改每页卡片数**：编辑 `search.py` 里的 `PER_PAGE`（默认 24）。
- **run.bat 菜单乱码或报"不是内部或外部命令"**：说明 run.bat 被改成了 UTF-8 编码。
  中文批处理必须保持 **GBK（ANSI）编码**，用记事本编辑时不要选"另存为 UTF-8"。

- **和贴吧页面顺序不一样**：贴吧有"按发布时间"和"按回复时间"两种顺序，分别对应本工具的
  "最新发帖"和"最近回复"。另外贴吧会把置顶帖放在最前，已删除的帖子本地仍会保留，
  上次抓取之后的新帖要重新抓取才有。

## 合规提示

仅采集公开数据、默认每请求间隔 2-4 秒、请用于个人研究用途，遵守百度贴吧用户协议，
勿大规模抓取或对外传播数据。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `crawler.py` | 采集脚本：最新排序抓列表、抓正文图片、入库、重新分类 |
| `app.py` | Web 服务：JSON API（含 `POST /api/read/<tid>` 标记已读）+ 静态页面 |
| `db.py` | 数据库层：建库与老库自动升级 |
| `search.py` | 查询层：搜索、筛选、排序、分页、统计 |
| `classifier.py` | 标题分类器：词典 + 正则 |
| `singers.json` | 歌手词典（可扩充） |
| `mistral_classify.py` | 可选：大模型 API 智能补全"未知"分类（OpenAI 兼容，支持蚂蚁 DTMaaS/Mistral 等） |
| `tests/` | 自动化测试：`python -m unittest discover tests` |
| `static/` | 前端三件套：index.html / style.css / app.js |
| `run.bat` | 一键启动脚本（双击运行，菜单式操作） |
| `llm_config.example.txt` | 大模型配置模板（复制为 llm_config.txt 启用智能分类） |
| `hires.db` | 数据库（运行后生成） |
| `images/` | 图片缓存（运行后生成） |
