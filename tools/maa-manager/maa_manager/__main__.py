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

    doctor = commands.add_parser("doctor", help="检查环境：MAA、adb、数据表、密钥、模拟器连接")
    doctor.add_argument("--connect", action="store_true", help="顺便测试连接模拟器")
    doctor.add_argument("--fetch", action="store_true", help="下载缺少的官方数据表")

    scan = commands.add_parser("scan", help="用 MAA 识别干员和仓库并记录（游戏需停在首页）")
    scan.add_argument("--box", action="store_true", help="只扫干员")
    scan.add_argument("--depot", action="store_true", help="只扫仓库")

    push = commands.add_parser("push", help="推还没三星的关卡攒源石（不需要大模型）")
    push.add_argument("--stages", type=int, default=10, help="本次最多尝试的关卡数，默认 10")
    push.add_argument("--sanity", type=int, default=120, help="理智预算，默认 120")
    push.add_argument("--no-support", action="store_true", help="不借助战")
    push.add_argument("--no-inferred", action="store_true", help="不用同分支干员替代（默认会替代缺失或练度不够的干员）")
    push.add_argument("--strict-skills", action="store_true", help="技能等级/模组未知时不当作满足")
    push.add_argument("--no-hard", action="store_true", help="不打磨难/险地（默认会打）")
    push.add_argument("--potions", type=int, default=0,
                      help="理智不足时最多使用几瓶理智药，默认 0（任何情况下都不会使用源石）")
    push.add_argument("--plan", action="store_true", help="只列出待推关卡，不执行")

    tool = commands.add_parser("tool", help="直接调用一个工具")
    tool.add_argument("name")
    tool.add_argument("arguments", nargs="?", default="{}", help="JSON 参数")

    args = parser.parse_args(argv)
    from .gamedata import load_config

    load_config()
    if args.command == "serve":
        from .server import main as serve

        serve()
        return 0
    if args.command == "doctor":
        from .doctor import run

        return run(connect=args.connect, fetch=args.fetch)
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
    if args.command == "scan":
        both = not (args.box or args.depot)
        result = {}
        if both or args.box:
            result["box"] = server.call("scan_box", {})
        if both or args.depot:
            result["depot"] = server.call("scan_depot", {})
        print(json.dumps(result, ensure_ascii=False, indent=1, default=str))
        return 0
    if args.command == "push":
        import time

        name = "push_plan" if args.plan else "push_stages"
        arguments = {"include_hard": not args.no_hard}
        if not args.plan:
            arguments.update(request_id=f"cli-push-{time.strftime('%Y%m%d%H%M%S')}", max_stages=args.stages,
                             max_sanity=args.sanity, allow_support=not args.no_support,
                             allow_inferred=not args.no_inferred,
                             assume_skills=not args.strict_skills, sanity_potions=args.potions)
        print(json.dumps(server.call(name, arguments), ensure_ascii=False, indent=1, default=str))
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
