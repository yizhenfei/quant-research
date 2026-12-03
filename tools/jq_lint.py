#!/usr/bin/env python3
"""
JoinQuant (聚宽) strategy pre-flight static linter.
Catches JoinQuant cloud environment pitfalls locally in <0.1s before running a backtest.

Usage:
    python3 tools/jq_lint.py <strategy.py> [--strict]

Exit codes:
    0: No ERRORs (may have WARN/INFO unless --strict)
    1: One or more ERRORs (or WARNs under --strict)
"""
import ast
import io
import tokenize
import re
import sys
from pathlib import Path


def lint_file(path: Path):
    errors = []
    warnings = []

    src = path.read_text(encoding="utf-8")

    # 1. Syntax check
    try:
        tree = ast.parse(src, filename=str(path))
    except SyntaxError as e:
        errors.append(f"L{e.lineno}: SyntaxError: {e.msg}")
        return errors, warnings

    # 2. Check initialize(context)
    top_funcs = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
    }
    if "initialize" not in top_funcs:
        errors.append("Missing required JoinQuant entrypoint `def initialize(context):`")

    # 3. Check `from jqdata import *` shadowing built-in `sum()` with `numpy.sum`
    has_jqdata_star = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "jqdata":
            if any(alias.name == "*" for alias in node.names):
                has_jqdata_star = True
                break

    if has_jqdata_star:
        # Check if user explicitly restored built-in sum (e.g. `sum = builtins.sum` or `from builtins import sum`)
        restored_sum = bool(
            re.search(r"from\s+builtins\s+import\s+.*\bsum\b", src)
            or re.search(r"^\s*sum\s*=\s*builtins\.sum\b", src, re.M)
        )
        if not restored_sum:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sum":
                    if node.args:
                        arg0 = node.args[0]
                        # sum(d.values()) / sum(d.keys()) -> guaranteed TypeError under numpy.sum!
                        if (
                            isinstance(arg0, ast.Call)
                            and isinstance(arg0.func, ast.Attribute)
                            and arg0.func.attr in ("values", "keys")
                        ):
                            errors.append(
                                f"L{node.lineno}: `sum(...{arg0.func.attr}())` fails under `from jqdata import *` "
                                "(numpy.sum shadows Python built-in sum). Use `builtins.sum(...)` instead."
                            )
                        elif isinstance(arg0, ast.GeneratorExp):
                            warnings.append(
                                f"L{node.lineno}: `sum(<generator>)` may trigger numpy.sum deprecation/error under "
                                "`from jqdata import *`. Prefer `builtins.sum(...)`."
                            )

    # 4. Multi-account index_futures margin check
    if "index_futures" in src:
        if "futures_margin_rate" not in src:
            warnings.append(
                "Uses `index_futures` without `set_option('futures_margin_rate', ...)`: "
                "JoinQuant defaults to 15% margin (too high for Treasury futures T/TF/TL ~2%-3.5%)."
            )

    # 5. transfer_cash without transferable_cash check
    if "transfer_cash(" in src and "transferable_cash" not in src:
        warnings.append(
            "Calls `transfer_cash(...)` without checking `transferable_cash`, which may fail on unsettled funds."
        )

    # 6. MMF (511880 / 511990) cost modeling check
    if ("511880.XSHG" in src or "511990.XSHG" in src) and "FixedSlippage" not in src:
        warnings.append(
            "Trades money-market ETF (`511880`/`511990`) without explicit `FixedSlippage` (`ref=...`): "
            "default ETF slippage can wipe out MMF interest."
        )

    # 7. avoid_future_data reminder
    if "avoid_future_data" not in src:
        warnings.append(
            "Missing `set_option('avoid_future_data', True)` (recommended to prevent look-ahead bias)."
        )

    # 8. The unlock table has no unlimit_date field.
    nodes = list(ast.walk(tree))
    if "STK_LIMITED_SHARES_UNLIMIT" in src:
        for node in nodes:
            if isinstance(node, ast.Attribute) and node.attr == "unlimit_date":
                errors.append(f"L{node.lineno}: 聚宽解禁表字段应为 actual_unlimited_date。")

    # 9. STAR Market stock orders need an explicit price protection style.
    calls = {n.func.id if isinstance(n.func, ast.Name) else n.func.attr
             for n in nodes if isinstance(n, ast.Call)
             and isinstance(n.func, (ast.Name, ast.Attribute))}
    stock = "get_index_stocks" in calls or any(
        isinstance(n, ast.keyword) and n.arg == "type"
        and isinstance(n.value, ast.Constant) and n.value.value == "stock" for n in nodes)
    def star_prefix(test):
        return (isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute)
                and test.func.attr == "startswith" and test.args
                and any(isinstance(a, ast.Constant) and a.value == "688"
                        for a in ast.walk(test.args[0])))

    excludes_star = any(
        (isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not) and star_prefix(n.operand))
        or (isinstance(n, ast.If) and star_prefix(n.test)
            and any(isinstance(stmt, (ast.Continue, ast.Return)) for stmt in n.body))
        or (isinstance(n, ast.Compare) and isinstance(n.ops[0], ast.NotEq)
            and isinstance(n.left, ast.Subscript) and isinstance(n.comparators[0], ast.Constant)
            and n.comparators[0].value == "688")
        for n in nodes)
    if (stock and calls & {"order", "order_target", "order_target_value"}
            and not calls & {"MarketOrderStyle", "LimitOrderStyle"} and not excludes_star):
        warnings.append("2020 年后科创板市价单缺少保护限价会被拒单。")

    # 10. JoinQuant spells the forecast table FORCAST.
    allow_intraday = False
    for token in tokenize.generate_tokens(io.StringIO(src).readline):
        if token.type in {tokenize.NAME, tokenize.STRING} and re.search(r"\bSTK_FIN_FORECAST\b", token.string):
            errors.append(f"L{token.start[0]}: 聚宽表名为 finance.STK_FIN_FORCAST。")
        if token.type == tokenize.COMMENT and token.string.strip() == "# jq_lint: allow-intraday":
            allow_intraday = True

    # 11. A concrete intraday hook requires minute-frequency simulation.
    if not allow_intraday:
        for call in nodes:
            if not isinstance(call, ast.Call) or getattr(call.func, "id", getattr(call.func, "attr", "")) != "run_daily":
                continue
            time = next((kw.value for kw in call.keywords if kw.arg == "time"),
                        call.args[1] if len(call.args) > 1 else None)
            if not isinstance(time, ast.Constant) or not isinstance(time.value, str):
                continue
            if not re.fullmatch(r"\d{1,2}:[0-5]\d", time.value):
                continue
            clock = time.value.zfill(5)
            if "09:30" < clock <= "11:30" or "13:00" <= clock < "15:00":
                warnings.append(f"L{call.lineno}: {time.value} 盘中钩子需要分钟频回测，算力/积分约为日频的 15 倍；"
                                "日频下聚宽可能改到 09:30 或告警。")

    return errors, warnings


def main():
    args = sys.argv[1:]
    strict = "--strict" in args
    files = [a for a in args if not a.startswith("--")]
    if not files:
        print("Usage: python3 tools/jq_lint.py <strategy.py> [--strict]", file=sys.stderr)
        sys.exit(2)

    total_errors = 0
    total_warnings = 0
    for f in files:
        p = Path(f)
        if not p.exists():
            print(f"[ERROR] File not found: {f}", file=sys.stderr)
            total_errors += 1
            continue
        errors, warnings = lint_file(p)
        total_errors += len(errors)
        total_warnings += len(warnings)
        if not errors and not warnings:
            print(f"[OK] {p.name}: 0 errors, 0 warnings")
        else:
            for e in errors:
                print(f"[ERROR] {p.name}: {e}")
            for w in warnings:
                print(f"[WARN]  {p.name}: {w}")

    if total_errors > 0 or (strict and total_warnings > 0):
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
