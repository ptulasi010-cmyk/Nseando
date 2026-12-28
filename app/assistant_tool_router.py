"""Assistant & Tool-Calling Integration Layer for Node709 (PAPER_ONLY)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

from liquidity_sweep_pipeline import run_liquidity_sweep_pipeline
from strategies_registry import MarketBarContext, scan_all_19_strategies
from version import APP_VERSION
from vision_2050_engine import audit_sebi_nse_api_readiness, build_equal_weight_nifty200_snapshot

ToolFn = Callable[[dict[str, Any]], dict[str, Any]]


def format_sse_event(event_type: str, payload: dict[str, Any]) -> str:
    body = json.dumps({"event": event_type, **payload}, default=str)
    return f"data: {body}\n\n"


def _tool_nifty200_snapshot(args: dict[str, Any]) -> dict[str, Any]:
    from datetime import date

    raw_date = str(args.get("effective_date", date.today().isoformat()))
    eff_date = date.fromisoformat(raw_date)
    snap = build_equal_weight_nifty200_snapshot(eff_date)
    return {
        "mode": "PAPER_ONLY",
        "version": APP_VERSION,
        "effective_date": snap.effective_date.isoformat(),
        "review_cutoff": snap.review_cutoff,
        "cycle_label": snap.cycle_label,
        "active_count": len(snap.active_symbols),
        "total_weight_pct": str(snap.total_weight_pct()),
    }


def _tool_compliance_audit(args: dict[str, Any]) -> dict[str, Any]:
    orders_per_sec = int(args.get("orders_per_sec", 2))
    if orders_per_sec < 1 or orders_per_sec > 50:
        raise ValueError("orders_per_sec out of valid bounds (1..50)")
    report = audit_sebi_nse_api_readiness(
        paper_only=True,
        static_ip=str(args.get("static_ip", "")),
        orders_per_sec=orders_per_sec,
        algo_tag=str(args.get("algo_tag", "99999")),
    )
    return {
        "mode": "PAPER_ONLY",
        "passed": report.passed,
        "algo_tag": report.algo_tag,
        "orders_per_sec_cap": report.orders_per_sec_cap,
        "notes": report.notes,
    }


def _tool_sweep_gate_preview(args: dict[str, Any]) -> dict[str, Any]:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    ist = ZoneInfo("Asia/Kolkata")
    ctx = MarketBarContext(
        symbol=str(args.get("symbol", "RELIANCE")).upper(),
        sector=str(args.get("sector", "ENERGY")).upper(),
        timestamp=datetime(2026, 12, 10, 10, 15, tzinfo=ist),
        ltp=Decimal(str(args.get("ltp", "1006.50"))),
        open_price=Decimal(str(args.get("open_price", "1002.00"))),
        high_price=Decimal(str(args.get("high_price", "1010.00"))),
        low_price=Decimal(str(args.get("low_price", "994.00"))),
        prev_close=Decimal(str(args.get("prev_close", "1001.00"))),
        ema_20=Decimal(str(args.get("ema_20", "1003.00"))),
        ema_50=Decimal(str(args.get("ema_50", "998.00"))),
        sma_25=Decimal(str(args.get("sma_25", "1001.50"))),
        vwap=Decimal(str(args.get("vwap", "1004.00"))),
        orb_15m_high=Decimal(str(args.get("orb_15m_high", "1012.00"))),
        orb_15m_low=Decimal(str(args.get("orb_15m_low", "1000.00"))),
        adx_14=Decimal(str(args.get("adx_14", "28.00"))),
        rsi_14=Decimal(str(args.get("rsi_14", "56.00"))),
        atr_14=Decimal(str(args.get("atr_14", "8.00"))),
        rvol=Decimal(str(args.get("rvol", "1.85"))),
        alpha_score=Decimal(str(args.get("alpha_score", "74.00"))),
        breadth_adv_dec_ratio=Decimal(str(args.get("breadth_adv_dec_ratio", "1.60"))),
    )
    res = run_liquidity_sweep_pipeline(ctx, auto_execute_paper=False)
    matched = [s["strategy_id"] for s in scan_all_19_strategies(ctx)]
    return {
        "mode": "PAPER_ONLY",
        "symbol": res.symbol,
        "sweep_side": res.sweep.side if res.sweep else None,
        "analyst_approved": res.analyst.approved,
        "guardian_approved": res.guardian.approved,
        "guardian_reason": res.guardian.reason_code,
        "position_qty": res.guardian.position_qty,
        "entry_price": str(res.analyst.entry_price),
        "stop_loss": str(res.analyst.stop_loss),
        "target_1": str(res.analyst.target_1),
        "matched_19_strategies": matched,
    }


ALLOWED_TOOLS: dict[str, ToolFn] = {
    "nifty200_snapshot": _tool_nifty200_snapshot,
    "compliance_audit": _tool_compliance_audit,
    "sweep_gate_preview": _tool_sweep_gate_preview,
}


def call_llm_provider(prompt: str, *, timeout_sec: float = 8.0) -> tuple[str, str]:
    allow_cloud = os.environ.get("ALLOW_CLOUD_AI", "false").strip().lower() in ("1", "true", "yes")
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip() if allow_cloud else ""
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip() if allow_cloud else ""
    local_url = os.environ.get("LOCAL_LLM_BASE_URL", "").strip().rstrip("/")
    local_model = os.environ.get("LOCAL_LLM_MODEL", "qwen2.5-coder:7b").strip()
    system_msg = (
        "You are an analytical assistant for Node709 (PAPER_ONLY NSE Nifty 200 paper desk). "
        "Be concise, factual, and never advise live real-money execution."
    )

    try:
        if anthropic_key:
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=json.dumps({
                    "model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5-20250929"),
                    "max_tokens": 512,
                    "system": system_msg,
                    "messages": [{"role": "user", "content": prompt}],
                }).encode("utf-8"),
                headers={
                    "x-api-key": anthropic_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                blocks = data.get("content") or []
                text = " ".join(b.get("text", "") for b in blocks if isinstance(b, dict)).strip()
                return "anthropic_api", text or "(empty response)"

        if local_url or openai_key:
            base = local_url or "https://api.openai.com/v1"
            endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
            model_name = local_model if local_url else os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
            headers = {"content-type": "application/json"}
            api_key = openai_key or os.environ.get("LOCAL_LLM_API_KEY", "").strip()
            if api_key:
                headers["authorization"] = f"Bearer {api_key}"
            req = urllib.request.Request(
                endpoint,
                data=json.dumps({
                    "model": model_name,
                    "messages": [
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.2,
                }).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                choices = data.get("choices") or []
                msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
                text = str(msg.get("content", "")).strip()
                return ("local_openai_compatible" if local_url else "openai_api"), text or "(empty response)"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        return "offline_fallback", f"LLM endpoint unavailable ({exc}); deterministic tools remain active."

    return "deterministic_local_agent", ""


@dataclass(frozen=True, slots=True)
class AssistantTurnResult:
    mode: str
    provider_mode: str
    reply: str
    tool_calls_executed: list[dict[str, Any]]
    llm_response: str = ""


def run_assistant_turn(
    prompt: str,
    *,
    requested_tools: list[dict[str, Any]] | None = None,
    max_tool_steps: int = 4,
    invoke_llm: bool = True,
) -> AssistantTurnResult:
    executed_calls: list[dict[str, Any]] = []
    steps = 0
    for call in (requested_tools or []):
        if steps >= max_tool_steps:
            break
        steps += 1
        name = str(call.get("name", "")).strip()
        args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        fn = ALLOWED_TOOLS.get(name)
        if fn is None:
            executed_calls.append({"tool": name, "status": "REJECTED_UNKNOWN_TOOL"})
            continue
        try:
            output = fn(args)
            executed_calls.append({"tool": name, "status": "OK", "output": output})
        except Exception as exc:
            executed_calls.append({"tool": name, "status": "ERROR", "error": str(exc)})

    llm_text = ""
    provider_mode = "deterministic_local_agent"
    if invoke_llm:
        provider_mode, llm_text = call_llm_provider(prompt)

    parts: list[str] = []
    if llm_text:
        parts.append(llm_text)
    if executed_calls:
        summary_lines = [f"Executed {len(executed_calls)} allowlisted tool call(s) for: {prompt.strip()}"]
        for item in executed_calls:
            summary_lines.append(f"- {item['tool']}: {item['status']}")
        parts.append("\n".join(summary_lines))
    elif not llm_text:
        parts.append(
            f"Node709 Assistant ({APP_VERSION}, PAPER_ONLY) ready. "
            f"Set ANTHROPIC_API_KEY, OPENAI_API_KEY, or LOCAL_LLM_BASE_URL (Ollama/vLLM/llama.cpp) "
            f"for live LLM responses, or invoke tools ({', '.join(sorted(ALLOWED_TOOLS.keys()))})."
        )

    return AssistantTurnResult(
        mode="PAPER_ONLY",
        provider_mode=provider_mode,
        reply="\n\n".join(parts),
        tool_calls_executed=executed_calls,
        llm_response=llm_text,
    )
