"""Command line: the strategist agent, the MCP server and direct tool calls."""

import argparse
import json
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(prog="maa-manager", description="明日方舟参谋：MAA + MCP + DeepSeek")
    commands = parser.add_subparsers(dest="command", required=True)

    agent = commands.add_parser("agent", help="与明日方舟参谋对话（DeepSeek）")
    agent.add_argument("-p", "--prompt", help="单次提问；省略则进入交互模式")
    agent.add_argument("--yes", action="store_true", help="自动批准消耗资源的操作（谨慎）")
    agent.add_argument("--farm-budget", type=int, default=30, help="本次会话最多刷图次数，默认 30")
    agent.add_argument("--model", default=None, help="DeepSeek 模型名，默认 deepseek-flash")
    agent.add_argument("--effort", choices=("low", "high", "max"), default="high")
    agent.add_argument("--no-thinking", action="store_true", help="关闭思考模式")

    commands.add_parser("serve", help="启动 stdio MCP 服务")
    commands.add_parser("tools", help="列出全部工具")

    tool = commands.add_parser("tool", help="直接调用一个工具")
    tool.add_argument("name")
    tool.add_argument("arguments", nargs="?", default="{}", help="JSON 参数")

    args = parser.parse_args(argv)
    if args.command == "serve":
        from .server import main as serve

        serve()
        return 0
    from . import server

    if args.command == "tools":
        for schema in server.schemas():
            function = schema["function"]
            print(f"{function['name']:<20} {function['description'].splitlines()[0]}")
        return 0
    if args.command == "tool":
        result = server.call(args.name, json.loads(args.arguments))
        print(json.dumps(result, ensure_ascii=False, indent=1, default=str))
        return 0

    from .agent import MODEL, Agent, approve_all, ask_terminal, deny_all, repl

    if args.yes:
        approve = approve_all
    elif sys.stdin.isatty():
        approve = ask_terminal
    else:
        approve = deny_all
    assistant = Agent(approve=approve, farm_budget=args.farm_budget, model=args.model or MODEL,
                      effort=args.effort, thinking=not args.no_thinking)
    if args.prompt:
        print(assistant.ask(args.prompt))
    else:
        repl(assistant)
    return 0


if __name__ == "__main__":
    sys.exit(main())
