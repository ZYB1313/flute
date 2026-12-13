"""V2.0.0 solve services: whitelist LaTeX conversion + sandboxed symbolic check.

V-D1 四层判定的服务端确定性层在这里；V-E1 符号计算绝不跑在 API worker
（symbolic.py 起一次性能子进程）；V-H1 用户输入只走白名单转换，
绝不 sympify/eval。
"""
