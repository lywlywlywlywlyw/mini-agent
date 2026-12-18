#!/usr/bin/env python3
r"""mini_agent.py —— 约 350 行的最小编码 Agent，一个文件看懂 Agent Loop。

它只做一件事，并反复做这件事：

    用户提问  ->  模型决定调工具  ->  程序真正执行  ->  结果喂回模型  ->  模型给答案

刻意省略的东西（都在更完整的 Agent Harness 里，不在这里）：
    上下文压缩、多 Agent 协作、任务板、Worktree、MCP、定时任务

用法：
    pip install -r requirements.txt
    
    python mini_agent.py               # 交互式对话
    
    python mini_agent.py --demo        # 用假模型跑一遍，不需要 API key、不花钱
    python mini_agent.py "看看有哪些文件"

依赖：openai、httpx（见 requirements.txt）
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
from openai import AuthenticationError, OpenAI


# ============================================================================
# 1. 配置
# ============================================================================

WORKDIR = Path.cwd().resolve()   # 所有文件操作的根目录
MODEL = "deepseek-flash"
MAX_STEPS = 15                   # 最多几轮工具调用，防止模型死循环
MAX_CHARS = 4000                 # 单条工具结果最多回传多少字符（防止撑爆上下文）
MAX_TOKENS = 8000                # 单次回复最多生成多少 token


def load_api_key() -> str:
    """从环境变量或 .env 读 key。手写解析，避免多依赖一个 python-dotenv。"""
    key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not key or key == "sk-your-key-here":
        for base in (Path(__file__).parent, Path(__file__).parent.parent):
            env_file = base / ".env"
            if not env_file.is_file():
                continue
            for line in env_file.read_text(encoding="utf-8").splitlines():
                name, sep, value = line.strip().partition("=")
                if sep and name.strip() == "DEEPSEEK_API_KEY":
                    key = value.strip().strip('"').strip("'")
    if not key or key == "sk-your-key-here":
        sys.exit("缺少 API Key：请在 .env 里填写 DEEPSEEK_API_KEY")
    return key


def make_client() -> OpenAI:
    return OpenAI(
        api_key=load_api_key(),
        base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        # trust_env=False：忽略系统代理，避免代理环境变量格式不对导致 httpx 报错。
        http_client=httpx.Client(trust_env=False),
    )


# ============================================================================
# 2. 工具层：一半给模型看（TOOLS），一半真正干活（HANDLERS）
#
#    这是整个 Agent 工程最重要的一条分界线：
#    TOOLS 是"说明书"，模型据此决定调什么、传什么参数；
#    HANDLERS 是"真手"，程序自己执行，模型永远碰不到你的进程。
# ============================================================================

def safe_path(raw: str) -> Path:
    """把用户给的相对路径锁死在 WORKDIR 内，防止 ../../ 越界。"""
    path = (WORKDIR / raw).resolve()
    if not path.is_relative_to(WORKDIR):
        raise ValueError(f"路径越界，拒绝访问：{raw}")
    return path


def tool_read_file(path: str, offset: int = 0, limit: int = 2000) -> str:
    lines = safe_path(path).read_text(encoding="utf-8").splitlines()
    chunk = lines[offset: offset + limit]
    if not chunk:
        return "(空文件或偏移超出文件末尾)"
    return "\n".join(chunk)


def tool_write_file(path: str, content: str) -> str:
    target = safe_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"已写入 {len(content)} 个字符到 {path}"


def tool_list_files(pattern: str = "*") -> str:
    matches = []
    for item in sorted(WORKDIR.glob(pattern)):
        if item.is_file() and not any(part.startswith(".") for part in item.parts):
            matches.append(str(item.relative_to(WORKDIR)))
    if not matches:
        return "(没有匹配的文件)"
    return "\n".join(matches[:200])


FORBIDDEN = ("rm -rf /", "mkfs", "dd if=", "shutdown", "reboot", "format c:")


def tool_run_bash(command: str) -> str:
    lowered = command.lower()
    for word in FORBIDDEN:
        if word in lowered:
            return f"拒绝执行：命令里包含危险片段 {word!r}"
    try:
        done = subprocess.run(
            command, shell=True, cwd=WORKDIR,
            capture_output=True, text=True, timeout=60,
        )
    except subprocess.TimeoutExpired:
        return "错误：命令超时（60 秒）"
    output = (done.stdout + done.stderr).strip() or "(无输出)"
    if done.returncode != 0:
        output = f"退出码 {done.returncode}\n{output}"
    return output


# 给模型看的：JSON Schema 描述。名字、说明、参数类型都必须写准，
# 因为模型完全是靠这段文字决定怎么调用的。
TOOLS = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": "读取文件内容。路径相对于工作目录。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "offset": {"type": "integer", "description": "起始行，默认 0"},
            "limit": {"type": "integer", "description": "最多读多少行，默认 2000"},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "写入文件（覆盖）。父目录会自动创建。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        }, "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "list_files",
        "description": "按 glob 模式列出文件，例如 '*.py' 或 '**/*.md'。",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string"},
        }, "required": ["pattern"]}}},
    {"type": "function", "function": {
        "name": "run_bash",
        "description": "执行一条 shell 命令并返回输出。仅用于查看、运行、测试。",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"},
        }, "required": ["command"]}}},
]

# 真正干活的：名字 -> Python 函数
HANDLERS = {
    "read_file": tool_read_file,
    "write_file": tool_write_file,
    "list_files": tool_list_files,
    "run_bash": tool_run_bash,
}


def execute_tool(call) -> str:
    """执行一次工具调用，永远返回字符串 —— 出错也返回，不能抛崩。"""
    handler = HANDLERS.get(call.function.name)
    if handler is None:
        return f"错误：没有名为 {call.function.name} 的工具"
    try:
        arguments = json.loads(call.function.arguments or "{}")
    except json.JSONDecodeError as exc:
        return f"错误：参数不是合法 JSON（{exc}）"
    if not isinstance(arguments, dict):
        return "错误：参数必须是一个 JSON 对象"
    try:
        return str(handler(**arguments))
    except TypeError as exc:
        return f"错误：参数和工具定义不匹配（{exc}）"
    except Exception as exc:  # 关键设计：把异常变成"工具结果"还给模型，它自己会改
        return f"错误：{type(exc).__name__}: {exc}"


# ============================================================================
# 3. 模型调用
# ============================================================================

SYSTEM_PROMPT = (
    "你是一个编码助手。先动手查看文件，不要凭空猜测。"
    f"工作目录是 {WORKDIR}。回答用中文，简洁。"
)


def call_model(client, messages):
    """发一次请求。注意：thinking 显式关闭。

    DeepSeek 默认开启思考模式；一旦开启，带 tools 的请求必须在后续每轮
    原样回传 reasoning_content，否则 400。最小版本直接关掉，绕开这件事。
    """
    return client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": SYSTEM_PROMPT}, *messages],
        tools=TOOLS,
        max_tokens=MAX_TOKENS,
        extra_body={"thinking": {"type": "disabled"}},
    )


def to_message_dict(message) -> dict:
    """把 SDK 返回的 assistant 消息转成可以回传的普通 dict。

    这里有个容易被忽略的协议要求：assistant 消息必须连 tool_calls 一起回传，
    否则下一轮 role=tool 的消息找不到对应的 tool_call_id，接口会报错。
    """
    result = {"role": "assistant", "content": message.content or ""}
    reasoning = getattr(message, "reasoning_content", None)
    if reasoning:  # 万一开了思考模式，别把这段丢了
        result["reasoning_content"] = reasoning
    if message.tool_calls:
        result["tool_calls"] = [{
            "id": call.id,
            "type": "function",
            "function": {"name": call.function.name,
                         "arguments": call.function.arguments or "{}"},
        } for call in message.tool_calls]
    return result


# ============================================================================
# 4. Agent Loop —— 整个项目就这 30 行，看懂它就看懂了一切
# ============================================================================

def run_agent(question: str, client=None, verbose: bool = True) -> str:
    # messages 是唯一的状态：每一轮都把"新增了什么"追加进去，再整包发回模型。
    messages = [{"role": "user", "content": question}]
    caller = client if client is not None else make_client()

    for step in range(1, MAX_STEPS + 1):
        response = call_model(caller, messages)
        message = response.choices[0].message

        # 1) 先把 assistant 自己的话记进历史（含 tool_calls）
        messages.append(to_message_dict(message))

        if verbose:
            usage = response.usage
            print(f"\n[第 {step} 轮] 输入 {usage.prompt_tokens} / "
                  f"输出 {usage.completion_tokens} tokens")

        # 2) 没有工具调用 = 模型认为可以回答了，循环结束
        if not message.tool_calls:
            return (message.content or "").strip()

        # 3) 有工具调用：逐个执行，把结果作为 role=tool 追加进历史
        for call in message.tool_calls:
            if verbose:
                print(f"  → 调用 {call.function.name} {call.function.arguments}")
            result = execute_tool(call)
            if verbose:
                first_line = result.splitlines()[0][:120] if result.strip() else ""
                print(f"  ← {first_line}")
            # 截断：工具结果可能极长，全塞回去会挤爆上下文
            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": result[:MAX_CHARS],
            })

    return f"（达到最大轮数 {MAX_STEPS}，已停止）"


# ============================================================================
# 5. 入口
# ============================================================================

def fake_model(messages):
    """--demo 用的假模型：第一次要求列文件，第二次直接给答案。

    它让我们在不花钱、不需要 key 的情况下，把 Agent Loop 完整走一遍。
    """
    already_called = any(m.get("role") == "tool" for m in messages)
    if not already_called:
        call = SimpleNamespace(
            id="call_demo_1",
            function=SimpleNamespace(name="list_files",
                                     arguments='{"pattern": "*.md"}'),
        )
        message = SimpleNamespace(content="", reasoning_content=None,
                                  tool_calls=[call])
    else:
        message = SimpleNamespace(content="演示结束：我看到上面列出的文件了。",
                                  reasoning_content=None, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
    )


class FakeClient:
    """冒充 OpenAI 客户端，形状必须和真的一致：client.chat.completions.create(...)。"""

    def __init__(self):
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        return fake_model(kwargs["messages"])


def ask(question: str, client=None) -> str:
    """入口处的错误兜底：把异常翻译成一句人话，而不是甩一屏 traceback。

    注意这个分工：run_agent 保持纯粹（出错就抛），错误处理放在最外层。
    """
    try:
        return run_agent(question, client=client)
    except AuthenticationError:
        return "API Key 无效：请检查 .env 里的 DEEPSEEK_API_KEY 是否填对。"
    except Exception as exc:
        return f"请求失败：{type(exc).__name__}: {exc}"


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--demo"]
    demo = "--demo" in sys.argv[1:]
    client = FakeClient() if demo else None

    if args:
        print(ask(args[0], client=client))
        return

    print("mini agent —— 输入 q 退出" + ("（演示模式：假模型，不花钱）" if demo else ""))
    while True:
        try:
            question = input("\n你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() in ("q", "quit", "exit", ""):
            break
        print("\n助手 >", ask(question, client=client))


if __name__ == "__main__":
    main()
