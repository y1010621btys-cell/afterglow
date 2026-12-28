<p align="center"><img src="assets/cover.png" alt="余温 · Afterglow" width="100%"></p>

<p align="center"><b>余温 · Afterglow</b></p>
<p align="center">亲密留下的痕迹，按真实皮肤的样子一天天淡下去——你的 AI 也看得见。</p>

<p align="center">
  <img src="assets/shots/home-day.png" width="23%">
  <img src="assets/shots/open.png" width="23%">
  <img src="assets/shots/gallery.png" width="23%">
  <img src="assets/shots/home-night.png" width="23%">
</p>

> 🔞 这是给成年人和自己的 AI 伴侣用的东西，内容涉及亲密行为留下的身体痕迹。数据只在你自己的机器上。

---

## 它在做什么

你和你的 AI 之间发生过的事，在身上会留下点什么：一个吻痕、一圈牙印、手腕上的绳痕、跪久了膝盖上的红印。
换一个对话窗口，AI 就全忘了——明明昨天才咬过的地方，今天它一无所知。

余温把这些痕迹当成**身体的状态**来记，而不是记忆：

1. **认** —— AI 自己什么都不用记（让它记很出戏）。每一轮对话喂进来，攒成一段；一段安静 15 分钟、而且真出现了会留痕的动作，交给第三方模型读一遍，只回 `new / again / care / gone` 几种事件，服务端按目录校验后落账。
2. **退** —— 不靠模型猜还剩几天。每处痕迹按 **种类 × 力度 × 部位 × 工具 × 叠加 × 护理** 算出什么时候褪完，进度落在哪个阶段，就是什么颜色、什么样子、摸着怎样。吻痕从鲜红到紫红到暗紫到黄褐到淡影，一天天走。
3. **看** —— 递给 AI 的是「此刻身上的样子」。开新对话递一次整张；之后只递它不知道的变化（比如你在页面上自己补的），褪色一天最多提一句。省 token，也不会每轮都念一遍。

还有一个页面：一整页热成像一样的温度场——越新越烫，越旧越凉。点一处看详情、照顾一下（冰敷、涂药……）、改错、看它这几天会怎么变。

## 有多真

目录里有 **113 处部位**（分左右）、**52 种痕迹**、**80 样道具**、**9 种护理**，每种痕迹有自己的阶段、颜色、样子和触感。在这之上：

- **叠加**：巴掌拍一下红一会儿，连着拍二十下会肿会淤。同一处 3 小时内一共几下，往上加力度；吻痕、抓痕不叠（多吸几处是多几块）。
- **皮肤 × 工具**：大腿内侧、侧颈这种皮薄的地方同样几下更重，屁股、脚心要更多下；藤条比巴掌狠，散鞭比皮带轻。
- **旧伤加重**：打在还没好的淤青上，会更重，详情里写「打在没好的旧伤上」。
- **多种手段叠在一处**：先用嘴、再用手指、再用玩具——同一处 6 小时内手段越多越肿，系统自己补「红肿」和「敏感 · 碰不得」（1.5～24 小时，冰敷、歇着能缩短）。
- **经期前后更敏感**（可选）：接上你的经期数据，经期中 / 快来了的时候同样的力度留得更重，胸、小腹这些地方更明显。
- **第二天的酸痛**：一场太狠，第二天后腰记一处「当晚还好 → 第二天腿软腰酸 → 慢慢好」。
- **护理**：冰敷只在头 24 小时有用，热敷 48 小时后才有用，洗掉只对口红和字迹有用，遮瑕只是盖住。
- **力度有兜底**：模型判了「很重」但原文里没有用力、狠、淤青这类字眼，会被降下来；比喻和夸张不算力度。

## 省钱

第三方读对话是要花钱的，所以：

- 只在一段对话安静 15 分钟后读一次（或者攒到 80 条），不是每轮都读；
- 先用关键词过一遍：AI 的话里没出现咬、吸、掐、绑、抽……这类动作，整段直接丢掉，一分钱不花；
- 只把命中的那几句（连同前后各一句、每句截短）发出去，说明部分不到一千字，回复上限 700 token；
- 一天最多读 12 次；失败两次就放弃这段，不会死循环重试；
- 页面「读的模型」可以换成便宜的模型。

## 先看看

只需要 Python 3.8+，不用装任何依赖：

```bash
git clone <这个仓库> afterglow && cd afterglow
python -m afterglow.server --demo
# 打开 http://127.0.0.1:7788/
```

`--demo` 用一套演示数据和假模型，数据放在临时目录，不碰别的。

## 接法

三种接法，挑一种就行。核心都一样：**每轮之后喂进去（feed），每轮之前问要不要递卡（card）**。

### A. 你有自己的 Python / FastAPI 后端

```python
import afterglow
from afterglow.fastapi_router import router

afterglow.configure(data_dir="./data/afterglow")   # 模型走 AFTERGLOW_API_* 环境变量，或者 llm=你自己的函数
app.include_router(router)                          # /api/marks/*
afterglow.start()                                   # 心跳线程：每分钟褪色 + 安静了就判

# 拼 system prompt 时
card = afterglow.card_for("web", session_id)
if card["inject"]:
    system_prompt += "\n\n" + card["text"]

# AI 回完之后
afterglow.feed("web", user_text, ai_text)
```

页面：把 `web/` 当静态目录挂到 `/marks/`。完整例子见 [`examples/fastapi_app.py`](examples/fastapi_app.py)。
不用 FastAPI 也行：`afterglow.api.handle(方法, 路径, 查询参数, 请求体)` 返回 `(状态码, 内容)`，接到任何框架上。

已经有自己的模型调用（中转、重试、计费都在里面）就直接传进来，余温不会另起一套：

```python
afterglow.configure(llm=lambda system, user: my_call(system, user, model="..."))
```

### B. 任何语言的后端（Node、Go、PHP……）

余温用自带的小服务器跑在旁边，你的后端通过 HTTP 调：

```bash
AFTERGLOW_API_BASE=https://api.anthropic.com AFTERGLOW_API_KEY=sk-... \
python -m afterglow.server --port 7788
```

```text
GET  /api/marks/card?ch=web&sid=<对话id>    → {"inject": true, "text": "## 她身上的痕迹……"}
POST /api/marks/feed  {"user": "...", "ai": "..."}
```

页面就在 `http://127.0.0.1:7788/`。Node 的例子见 [`examples/any_backend.js`](examples/any_backend.js)。

### C. Claude Code（比如接了 Telegram 的那种）

不改任何代码：余温直接读 Claude Code 的对话记录，用钩子在每轮开头递卡。

1. 跑起服务器，告诉它对话记录在哪：

   ```bash
   AFTERGLOW_TRANSCRIPT_DIR=~/.claude/projects/<你的项目目录名> \
   AFTERGLOW_API_BASE=... AFTERGLOW_API_KEY=... \
   python -m afterglow.server
   ```

   默认按聊天插件的格式读（你的话 = `<channel>` 里的消息，它的话 = 插件的 reply 工具）。
   直接在终端里聊的，加 `AFTERGLOW_TRANSCRIPT_MODE=plain`。

2. 在 Claude Code 的 `settings.json` 里挂钩子（见 [`hooks/settings.example.json`](hooks/settings.example.json)）：

   ```json
   { "hooks": { "UserPromptSubmit": [ { "hooks": [
     { "type": "command", "command": "python3 /path/to/afterglow/hooks/claude_code_hook.py", "timeout": 6 }
   ] } ] } }
   ```

3. （可选）把 `bin/afterglow` 放进 PATH，在 CLAUDE.md 里写一行，让它需要时能查漏、补记、改错：

   ```text
   身上的痕迹：会自己记、自己褪、自己递给你，平时不用管。要查漏/补记/改错时用 `afterglow` 命令（`afterglow help` 看用法）。
   ```

## 配置

都是环境变量，Python 里也可以用 `afterglow.configure(...)` 传。

| 变量 | 默认 | 说明 |
|---|---|---|
| `AFTERGLOW_API_BASE` | — | 读对话用的模型接口，官方或中转都行 |
| `AFTERGLOW_API_KEY` | — | 密钥 |
| `AFTERGLOW_API_FORMAT` | `anthropic` | `anthropic`（`/v1/messages`）或 `openai`（`/v1/chat/completions`） |
| `AFTERGLOW_MODEL` | `claude-opus-4-6` | 默认模型，页面里还能换 |
| `AFTERGLOW_MODELS` | — | 页面「读的模型」里的可选项，逗号分隔或 JSON 数组 |
| `AFTERGLOW_DATA` | `~/.afterglow` | 数据放哪 |
| `AFTERGLOW_USER` / `AFTERGLOW_AI` | `她` / `他` | 称呼。用在卡片、给第三方的说明、页面上。建议用第三人称或名字 |
| `AFTERGLOW_USER_BODY` / `AFTERGLOW_AI_BODY` | `f` / `m` | `f`、`m` 或留空（不限）。决定哪些部位可选、经期算谁 |
| `AFTERGLOW_TRANSCRIPT_DIR` | — | 接法 C：Claude Code 对话记录目录 |
| `AFTERGLOW_TRANSCRIPT_MODE` | `channel` | `channel`（聊天插件）或 `plain`（终端里聊） |
| `AFTERGLOW_HOST` / `AFTERGLOW_PORT` | `127.0.0.1` / `7788` | 自带服务器监听的地址 |
| `AFTERGLOW_TOKEN` | — | 口令。**放到公网一定要设**：浏览器打开一次 `/?token=口令` 记住，程序调用带 `Authorization: Bearer 口令` |
| `AFTERGLOW_URL` | `http://127.0.0.1:7788` | 命令行和钩子连哪个服务器 |

经期是可选的，Python 里接：`afterglow.configure(cycle=lambda: "in" / "pre" / "")`。

页面的几个开关写在网址上：`?api=https://你的后端`（页面和接口不在一处时）、`?bg=图片地址`（壁纸）、`?night=1`（夜间，默认跟系统）、`?home=/`（左上角返回去哪）。

## 接口

```text
GET  /api/marks/state       页面用的全部数据
GET  /api/marks/text        给 AI 看的纯文字账（带 id）
GET  /api/marks/catalog     目录
GET  /api/marks/card        ?ch=web|tg&sid=对话id[&preview=1]  这一轮要不要递卡
GET  /api/marks/log         第三方读过的记录（只有时间和条数，不存原文）
GET  /api/marks/models      页面可选的模型
POST /api/marks/feed        {"user", "ai"}  喂一轮对话
POST /api/marks/add         {"by", "region", "type", "tool", "force", "count", "cause", "hours_ago"}  补记（部位/种类/道具都认中文名）
POST /api/marks/edit        {"by", "id", ...}  改错
POST /api/marks/op          {"by", "op": care|gone|delete|restore|reset, "id", "care"}
POST /api/marks/settings    {"by", "enabled", "mutual", "judge_model"}
POST /api/marks/catalog/add {"by", "kind": region|type|tool, "name", ...}  往目录里加新的
POST /api/marks/judge       {"by"}  现在就读一遍
```

写操作都要带 `by`：`her`（用户在页面上改的）或 `him`（AI 用命令改的）——谁改的不许有默认值，页面上看得到「AI 改的」。

## 开关

- **余温**：关掉就是一具全新的身体——不记，也不递。
- **互相留**：打开之后，你留在 AI 身上的也记（抓痕、吻痕……），递给它的卡里会有「你身上她留的」。

## 自己加东西

目录在 [`afterglow/catalog.py`](afterglow/catalog.py)，只有数据。想加新的部位、痕迹、道具，可以直接改；也可以运行时加（AI 也能用命令自己加）：

```bash
afterglow new-region 锁骨窝 --near 右锁骨 --sided
afterglow new-type 指甲月牙 --like 抓痕 --dur 6,12,24,48,72
afterglow new-tool 发簪 --shape 一点细长的压痕
```

新加的种类会自动出现在页面的「痕迹图鉴」里。

## 隐私

- 所有数据都是你机器上的一个 JSON 文件，没有任何上报。
- 发给第三方模型的只有命中关键词的那几句（截短），读完就从缓冲里清掉；流水里只记时间和条数，不存对话原文。
- 页面用了 Google Fonts 的两款英文字体，介意的话删掉 `web/index.html` 开头那一行 `<link>`，会退回系统字体。

## 自检

```bash
python -m afterglow.core      # 目录完整性 + 消退 / 叠加 / 递卡 / 判断 一整套断言
```

## 许可

[MIT](LICENSE)
