from __future__ import annotations

import ast
import re
from pathlib import Path

ALLOWED_BROKER_MODULES: set[str] = {
    "SmartApi",
    "SmartApi.smartConnect",
    "SmartApi.smartWebSocketV2",
}

FORBIDDEN_BROKER_MODULES: set[str] = {
    "kiteconnect",
    "dhanhq",
    "upstox_client",
    "fyers_apiv3",
    "alice_blue",
    "breeze_connect",
    "py5paisa",
    "icicidirect",
    "kotak_neo",
    "finvasia",
}


def _forbidden_order_methods() -> set[str]:
    return {
        "".join(["place", "Order"]),
        "".join(["modify", "Order"]),
        "".join(["cancel", "Order"]),
        "".join(["place", "_", "order"]),
        "".join(["modify", "_", "order"]),
        "".join(["cancel", "_", "order"]),
        "".join(["order", "_", "place"]),
    }


def _forbidden_url_patterns() -> list[re.Pattern[str]]:
    patterns = [
        r"apiconnect\.angelone\.in/rest/secure/angelbroking/" + "order",
        r"api\.kite\.trade/" + "orders",
        r"api\.dhan\.co/v2/" + "orders",
        r"api\.upstox\.com/v2/" + "order",
        r"api-t1\.fyers\.in/api/v3/" + "orders",
    ]
    return [re.compile(p, re.IGNORECASE) for p in patterns]


def audit_codebase_guardrails(root_dir: str | Path) -> list[str]:
    root = Path(root_dir).resolve()
    self_file = Path(__file__).resolve()
    issues: list[str] = []
    forbidden_methods = _forbidden_order_methods()
    url_patterns = _forbidden_url_patterns()

    for py_file in root.rglob("*.py"):
        resolved = py_file.resolve()
        rel_parts = resolved.relative_to(root).parts
        if resolved == self_file or "__pycache__" in rel_parts:
            continue
        if rel_parts and rel_parts[0] == "tests":
            continue

        text = resolved.read_text(encoding="utf-8")
        for pat in url_patterns:
            m = pat.search(text)
            if m:
                issues.append(f"{py_file}: forbidden live broker order URL '{m.group(0)}'")

        try:
            tree = ast.parse(text, filename=str(py_file))
        except SyntaxError as exc:
            issues.append(f"{py_file}: syntax error during guardrail audit ({exc})")
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_mod = alias.name.split(".")[0]
                    if top_mod in FORBIDDEN_BROKER_MODULES:
                        issues.append(f"{py_file}: disallowed broker SDK import '{alias.name}'")
                    elif top_mod == "SmartApi" and alias.name not in ALLOWED_BROKER_MODULES:
                        issues.append(f"{py_file}: unapproved SmartApi submodule '{alias.name}'")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_mod = node.module.split(".")[0]
                if top_mod in FORBIDDEN_BROKER_MODULES:
                    issues.append(f"{py_file}: disallowed broker SDK import '{node.module}'")
                elif top_mod == "SmartApi" and node.module not in ALLOWED_BROKER_MODULES:
                    issues.append(f"{py_file}: unapproved SmartApi submodule '{node.module}'")
            elif isinstance(node, ast.Call):
                func = node.func
                attr_name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
                if attr_name in forbidden_methods:
                    issues.append(f"{py_file}: forbidden order execution call '{attr_name}'")

    return issues


if __name__ == "__main__":
    found = audit_codebase_guardrails(Path(__file__).resolve().parent)
    if found:
        for item in found:
            print(item)
        raise SystemExit(1)
