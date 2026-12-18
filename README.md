# mini —— 352 行看懂 Agent Loop

单文件、只依赖 `openai`、四个工具。它**只保留 Agent 的本质**：

```
用户提问 → 模型决定调工具 → 程序真正执行 → 结果喂回模型 → 模型给答案
```

没有压缩、没有多 Agent、没有任务板 —— 那些是更完整版本的 Agent Harness 的主题。
先把这 352 行吃透，再去读更完整的项目，你会发现只是同一套骨架长出了血肉。

## 它算 harness 吗

算。**模型只会吐 token；harness 负责把 token 变成"能干活的进程"。**

具体是四件事，这个文件四件都做了，只是每件都只做了最朴素的一版：

| harness 的职责           | mini 里的对应                                                  |
| ------------------------ | -------------------------------------------------------------- |
| 决定什么时候停           | 没有 `tool_calls` 就返回；`MAX_STEPS` 兜底                 |
| 把 JSON 参数变成函数调用 | `TOOLS` 说明书 + `HANDLERS` 真执行 + `execute_tool` 解析 |
| 把执行结果塞回上下文     | `messages.append({"role": "tool", ...})`                     |
| 守住边界                 | `safe_path` 沙箱、危险命令黑名单、`MAX_CHARS` 截断         |

一条判断标准：**把 `MODEL` 从 `deepseek-flash` 换成别的模型，代码一行都不用改** —— 这就是 harness 的标志（模型是可替换部件，不是程序本身）。

## 架构图

```
main()  入口
  ├─ --demo → FakeClient       假模型：不花钱、不用 key
  └─ 默认    → make_client()   真 DeepSeek
        │
        │  ask()   ← 错误兜底在这里，不在循环里
        ▼
run_agent()   唯一状态 = messages[]
  ① call_model(messages) ───────► LLM ───────► assistant 消息
  ② messages.append(assistant)                ← 含 tool_calls
  ③ 有 tool_calls？
       ├─ 否 ──► return content（结束）
       └─ 是
  ④ execute_tool(call) ─────────► HANDLERS[name](**args)
  ⑤ messages.append(role="tool", tool_call_id=call.id)
  ⑥ 回到 ①  ↺
        │
        ▼
TOOLS（说明书，给模型看）            HANDLERS（真函数，程序执行）
  read_file      ──────────►       tool_read_file
  write_file     ──────────►       tool_write_file
  list_files     ──────────►       tool_list_files
  run_bash       ──────────►       tool_run_bash
```

## 一轮对话里，`messages` 是怎么长起来的

这张表是理解一切的关键 —— Agent 没有隐藏状态，只有这个不断变长的列表。

| 步骤 | 谁写的   | `messages` 变成                          | 说明                        |
| ---- | -------- | ------------------------------------------ | --------------------------- |
| 0    | 你       | `[user]`                                 | 提问                        |
| 1    | 模型     | `[user, assistant{tool_calls}]`          | 它说"我要调 `list_files`" |
| 2    | 你的程序 | `[..., tool{tool_call_id, "README.md"}]` | 真执行，结果回填            |
| 3    | 模型     | `[..., assistant{"我看到 README.md"}]`   | 没有 `tool_calls` → 结束 |

## 跑起来

需要 Python 3.10+（代码用到 `X | None` 注解与 `Path.is_relative_to`）。
以下命令都在本仓库根目录执行。

```bash
# 0) 安装依赖（只需一次）
pip install -r requirements.txt

# 1) 离线演示：用假模型走完整 Loop，不花钱、不需要 key
python mini_agent.py --demo

# 2) 真跑（需要 DEEPSEEK_API_KEY 环境变量，或同目录 .env）
python mini_agent.py

# 3) 单次提问
python mini_agent.py "看看当前目录有哪些 py 文件"
```

真跑之前，复制 `.env.example` 为 `.env` 并填入你的 DeepSeek API Key：

```bash
cp .env.example .env    # Windows: copy .env.example .env
```

> 也可以直接设环境变量 `DEEPSEEK_API_KEY`；程序会优先读环境变量。

## 代码地图

| 区块                | 行号                     | 你要理解的东西                                                          |
| ------------------- | ------------------------ | ----------------------------------------------------------------------- |
| 1. 配置             | [34](mini_agent.py#L34)   | `WORKDIR` 为什么用 `cwd`；三个上限各自防什么                        |
| 2. 工具层           | [71](mini_agent.py#L71)   | **Schema 与执行分离**；`safe_path` 沙箱；错误变成结果而不是崩溃 |
| ├ `execute_tool` | [173](mini_agent.py#L173) | 四层防御：未知工具 / 坏 JSON / 参数不符 / 任意异常                      |
| 3. 模型调用         | [193](mini_agent.py#L193) | `tools` 怎么传；`to_message_dict` 为什么必须带 `tool_calls`       |
| 4. Agent Loop       | [238](mini_agent.py#L238) | **唯一状态是 messages**；三种出口：答完了 / 要调工具 / 到上限     |
| 5. 入口             | [281](mini_agent.py#L281) | 错误兜底放最外层；`--demo` 用伪造客户端注入                           |

## 五个练习（由易到难）

1. **加一个工具 `delete_file`** —— 然后想清楚：为什么大多数 Agent 默认不给模型删文件的权限？
2. **让 `run_bash` 执行前询问 y/N** —— 想清楚该拦在哪一层：`execute_tool` 里，还是 `run_agent` 的调用点上？
3. **超长结果落盘** —— 把 `result[:MAX_CHARS]` 换成"存文件 + 只回传路径"。这是上下文压缩的起点。
4. **统计花费** —— 累计 `usage` 里的输入/输出 token，按 DeepSeek 单价算钱并打印。
5. **会话持久化** —— 把 `messages` 存成 JSON，支持下次继续上次的对话。

## 再往上长会是什么样

这个 352 行的版本刻意停在"最小可运行"：能循环、能调工具、能回传结果、有基本边界。
真实的编码 Agent（Claude Code / Codex / DeepSeek Harness 等）在这套骨架上继续加：

| mini 里的                          | 成熟版里会长成                                                   |
| ---------------------------------- | ---------------------------------------------------------------- |
| `run_agent` 的 `for` 循环      | 事件驱动的调度循环（定时任务、后台任务、团队消息注入）              |
| `execute_tool` 的 `try/except` | 统一工具注册表 + 分层权限 / 审批 / Hooks                           |
| `TOOLS` 那 4 个                  | 十到几十个工具，含文件状态跟踪、搜索、沙箱执行、子 Agent            |
| `result[:MAX_CHARS]`             | 多层上下文压缩（结果预算 → 截断旧消息 → 模型摘要交接）              |
| `safe_path`                      | 路径沙箱 + 敏感文件拒绝 + 写入范围限制 + 命令审批                   |
| `to_message_dict`                | 序列化 assistant 消息时保留 `reasoning_content` 等扩展字段          |
| `ask()` 的错误兜底               | 429/5xx 退避重试、备用模型降级、上下文超长应急压缩                 |

## 离工业级还差什么

同样是 harness，成熟度差在这几块。做完一个，你就在简历上多一句能讲的话。

| 能力                   | mini               | 成熟版编码 Agent（Claude Code / Codex 等） |
| ---------------------- | ------------------ | ----------------------------------------- |
| 工具调用循环           | ✅                 | ✅                                        |
| 说明书与执行分离       | ✅（4 个）         | ✅（十到几十个 + 动态工具）               |
| 上下文压缩             | ⚠️ 只有截断      | ✅ 多层压缩 + 缓存友好裁剪                |
| 权限 / Hooks           | ⚠️ 只有黑名单    | ✅ 沙箱 + 审批流 + 事件钩子               |
| 重试与降级             | ❌                 | ✅                                        |
| 多 Agent               | ❌                 | ✅                                        |
| 持久化 / 恢复          | ❌                 | ✅                                        |
| 流式输出               | ❌                 | ✅                                        |
| 可观测性（成本、轨迹） | ⚠️ 只有 token 数 | ✅                                        |

> 缺口就是练习入口：每补上一格，你对 Agent Harness 的理解就深一层。

## 读完自测（含答案）

先自己回答，再点开对照。**答不上来就说明还没吃透，别急着去看更复杂的实现。**

### 1. 如果把 `messages.append(to_message_dict(message))` 这行删掉，会发生什么？

<details>
<summary>展开答案</summary>

**现象：下一轮请求直接被拒（HTTP 400）。**

因为历史里会出现"孤儿"工具结果 —— 一条 `role="tool"` 的消息带着 `tool_call_id`，
却找不到那个发起调用的 `assistant` 消息。OpenAI 兼容协议要求：

> assistant 消息带 `tool_calls` 之后，每个 `call.id` 都必须紧跟一条对应的 `tool` 消息。

**更深一层：即使接口容忍，Agent 也会变傻。**
模型看到"有这样一段工具输出"，却看不到"是谁、为了什么要的"。
它会开始瞎猜，或者重复调用同一个工具。

**一句话**：assistant 消息是工具结果的"收件人存根"，省掉存根，结果就没有主。

**想亲眼看到**：删掉那行，真跑一次 `python mini_agent.py "列出 py 文件"`，
第二轮就会 400。跑完记得加回来。

</details>

### 2. 为什么工具执行出错要 `return` 字符串，而不是 `raise`？

<details>
<summary>展开答案</summary>

`raise` 会同时造成三个后果：

1. **整个循环中断** —— 用户只看到一屏 traceback，而不是"这台 Agent 失败了但知道为什么"。
2. **历史结构被破坏** —— 那条 `tool_call` 永远等不到回复，历史里留下一个空洞。
3. **剥夺了模型自愈的机会** —— 而自愈恰恰是 Agent 最值钱的能力。

`return` 让错误变成**可被推理的信息**：

| 模型看到的错误                  | 它通常会怎么做                       |
| ------------------------------- | ------------------------------------ |
| `FileNotFoundError: nope.txt` | 换一个路径，或先 `list_files` 看看 |
| `参数和工具定义不匹配`        | 按 schema 重新组织参数               |
| `退出码 1 + stderr`           | 改命令、补依赖、换语法               |

**关键区分**（这是设计要点，不是随口一说）：

- **工具失败** → 模型能修 → `return`，让它在循环里自己解决。
- **运行时失败**（网络断了、key 错了、配额没了）→ 模型修不了 → `raise` 到最外层，
  由 [`ask()`](mini_agent.py#L318) 翻译成一句人话。

这就是为什么 `execute_tool` 里层层 `try/except`，而 `ask()` 里还有一层兜底 ——
两者管的是**不同种类**的失败。

</details>

### 3. `MAX_STEPS` 去掉会怎样？现实里更稳的做法是什么？

<details>
<summary>展开答案</summary>

**去掉之后**：模型可能陷入死循环 —— 反复调用同一个失败的工具，或者在自己的输出里打转。
后果是 token 无限消耗、程序卡死、钱包同时受伤。**模型自己不会主动认输。**

现实里通常叠三层防线：

| 层         | 做法                                                                               | 作用                         |
| ---------- | ---------------------------------------------------------------------------------- | ---------------------------- |
| 硬上限     | `MAX_STEPS`                                                                      | 最后防线，保证进程一定能退出 |
| 预算       | 时间 / token / 费用任一超限即停                                                    | 防止"合法但昂贵"的失控       |
| 无进展检测 | 连续 N 次相同 `(工具, 参数)`，或结果与上次完全相同 → 打断并告知模型"你已经试过" | 治"看起来在干活"的空转       |
| 软引导     | system prompt 写清停止条件；提供 `final_answer` 之类的收敛工具                   | 让它主动收尾，而不是被掐断   |

**一个诚实的对照**：不少教学版 Harness 用的是 `while True`，
**其实没有轮数上限**，靠"没有 `tool_calls` 就返回" + 上下文压缩兜底。
这是一个真实的设计缺口 —— 如果你在别人的实现里把它补上，就是一条"我发现并修复了进程无限循环风险"的经历。

</details>
