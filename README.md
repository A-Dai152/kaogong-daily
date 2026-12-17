# 公考晨读 · 昨日积累（官网源版）

每天北京时间 07:00 左右，抓取**昨天**官网的时政与评论文章，自动整理成一条晨读卡片，推送到微信。

- **0 元/月**：GitHub Actions（public 仓库免费）+ Server酱 免费档（5 条/天，只发 1 条）
- **0 服务器**：不依赖微信公众号 RSS，直接抓公开官网页面
- **0 token（默认）**：纯模板拼装；想用 AI 再填免费的 GLM-4-Flash Key（每天最多 1 次）
- **流程**：官网列表页/接口 → 昨日文章 → 正文片段 → 开源成语词典挑成语 → 可选 AI 总结 → Server酱 → 微信

## 数据源（都在 `config.yaml` 里，可改）

| 来源 | 类型 | 抓什么 |
| --- | --- | --- |
| 中国政府网·要闻 | JSON 接口 | 昨日要闻标题+链接 |
| 新华网·时政 | HTML 列表页 | 按 URL 里的日期筛昨日文章 |
| 半月谈网 | HTML 首页 | 昨日文章 |
| 人民网·观点 | HTML 首页 | 昨日评论（人民锐评/时评等），归入「申论金句」 |
| 求是网 | HTML 首页 | 昨日理论文章，归入「申论金句」 |

- **成语**：取上面抓到的文章正文，用开源词典 [`chinese-xinhua`](https://github.com/pwxcoo/chinese-xinhua)（MIT，`data/idioms.tsv.gz` 已内置 29502 个四字成语）扫出当日出现的成语，取高频前 3 个，附释义 + 文章原句例句。
- 每个来源抓正文只取前 2000 字，整份送 AI 的内容不超过 3000 字。

## 目录

```
config.yaml                     # 数据源 + 抓取参数
scripts/daily.py                # 抓取、成语提取、模板/AI 总结、推送
data/idioms.tsv.gz              # 精简成语词典（word / pinyin / explanation）
.github/workflows/daily.yml     # 每天 22:40 UTC（北京 06:40）触发
tests/test_daily.py             # 单元测试
requirements.txt
```

## 一次性准备

### 1. 建 GitHub 仓库并推送

新建一个 **public** 仓库（public 仓库的 Actions 标准 runner 免费不限分钟），把本目录推上去：

```sh
git init -b main
git add .
git commit -m "init kaogong daily"
git remote add origin git@github.com:<你的用户名>/kaogong-daily.git
git push -u origin main
```

### 2. Server酱（推微信，必填）

打开 <https://sct.ftqq.com>，微信扫码登录，复制 SendKey，并关注其服务号。免费 5 条/天。

### 3. 可选：智谱 GLM-4-Flash（免费 AI 总结）

不配置也能跑（走模板）。想用 AI：

1. 在 <https://open.bigmodel.cn> 注册，创建 API Key；
2. 在仓库 Secrets 里加 `ZHIPU_API_KEY`。

### 4. 配置 Secrets

仓库 → Settings → Secrets and variables → Actions → New repository secret：

| Secret | 必填 | 说明 |
| --- | --- | --- |
| `SENDKEY` | 是 | Server酱 SendKey（`sctp` 开头或 `SCT` 开头都支持） |
| `ZHIPU_API_KEY` | 否 | 智谱免费 API Key |
| `PUSHPLUS_TOKEN` | 否 | 备用通道（PushPlus 实名后免费 200 条/天） |

### 5. 验证

Actions → 公考晨读 → Run workflow，手动跑一次；微信收到卡片即成功。
定时为 `40 22 * * *`（UTC）= 北京 06:40 触发，GitHub 常有 5–20 分钟延迟，约 07:00 到。

## 本地试跑

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
python scripts/daily.py --date 2026-12-17 --dry-run --no-llm   # 只打印不推送
```

## 配置说明（config.yaml）

- `sources[].type`：`json_list` / `html_links` / `rss`
- `sources[].max_items`：该源每天最多取几条
- `snippet_chars`：每条片段截断长度（默认 150）
- `article_chars`：每篇正文抓取上限（默认 2000）
- `max_context_chars`：送给 AI 的总字数上限（默认 3000；想更省 token 可调小）
- `idioms.enabled` / `idioms.limit`：成语提取开关与个数
- 某个源失效或想换源：直接改 `sources`，单源失败不会影响其他源

## 成本

| 项目 | 费用 |
| --- | --- |
| GitHub Actions | public 仓库免费不限分钟；private 仓库 2000 分钟/月 |
| Server酱 | 免费 5 条/天（本流程每天 1 条） |
| GLM-4-Flash | 免费；高峰可能限流，失败自动降级模板 |
| 总 | **0 元/月** |

## 注意

- 官网页面结构可能改版，源失效时看 Actions 日志（单源失败不影响其他源）；`config.yaml` 里的源可直接替换。
- GitHub 对 60 天无提交的仓库可能自动停用定时工作流；若收到停用邮件，在 Actions 页重新 Enable 即可。
- Server酱依赖微信服务号模板消息，政策变化可能影响推送；建议同时配置 `PUSHPLUS_TOKEN` 做备用。
- 公告类暂无稳定的官网列表源；有公告 RSS 时在 `config.yaml` 里按 `type: rss` 加一条即可。
- 只抓公开页面，每天一次的低频访问；请勿提高频率。
- 成语词典数据来自 `pwxcoo/chinese-xinhua`（MIT License）。
